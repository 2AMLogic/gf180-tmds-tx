"""Batch backend tests -- a stubbed ``klt`` returns canned reports.

    python3 -m unittest sim.tests.test_batch_backend -v

No PDK, ngspice, AWS or network is used. The stub is a tiny Python script
standing in for ``klt``; it reads the request ``klt sim`` is given and answers
with a canned ``klt sim`` JSON envelope (or a failure) per point. Like ``klt
sim``, every canned corner echoes the request's process corner name and
temperature, which the batch reader checks against the point (issue #819).
A point's mode is one answer for every submit, or a list with one answer per
submit (the last repeats), whose job ids then name the submit that answered;
the stub counts each point's submits beside the modes file (issue #899).
"""

from __future__ import annotations

import contextlib
import copy
import dataclasses
import hashlib
import io
import json
import re
import stat
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

SIM_DIR = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
for _dir in (SIM_DIR, TESTS_DIR):
    if str(_dir) not in sys.path:
        sys.path.insert(0, str(_dir))

from _harness_fixtures import (  # noqa: E402
    DEFAULT_TRAN_LINE,
    LEGACY_SOURCES,
    NAMED_SOURCES,
    SHORT_TRAN_LINE,
    counted_byte_reads,
    counted_sources_reads,
    dut_testbench,
    fake_pdk,
    make_point,
    make_temp_dir,
    metadata_pdk,
    per_rate_testbench,
)
from harness import batch as batch_mod  # noqa: E402
from harness import cli as cli_mod  # noqa: E402
from harness import corners as corners_mod  # noqa: E402
from harness import evidence_store as evidence_store_mod  # noqa: E402
from harness import klt_envelope as envelope_mod  # noqa: E402
from harness import report as report_mod  # noqa: E402
from harness import runner as runner_mod  # noqa: E402
from harness import testbench as tb_mod  # noqa: E402

BATCH_FAULT = "batch backend failed: launch template eda-batch-runner does not exist"

STUB = '''#!{python}
import json, sys
argv = sys.argv[1:]
assert argv[0] == "sim" and "--backend" in argv and argv[argv.index("--backend") + 1] == "batch"
assert "--wait-for-capacity" in argv and argv[argv.index("--wait-for-capacity") + 1] == "600"
req_path = argv[1]
cid = req_path.rsplit("/", 1)[-1][: -len(".request.json")]
with open({modes!r} + "." + cid + ".submits", "a") as counter: counter.write("x")
submit = len(open({modes!r} + "." + cid + ".submits").read())
mode = json.load(open({modes!r})).get(cid, "ok")
per_submit = isinstance(mode, list)
if per_submit: mode = mode[min(submit, len(mode)) - 1]
if mode == "nojson":
    sys.stderr.write("batch_no_capacity: fleet is full\\n"); sys.exit(4)
if mode == "jsonerr":
    sys.stderr.write(json.dumps({{"error": {{"message": "retrying subnet lookup"}}}}) + "\\n")
    envelope = {{"schema_version": 1, "error": {{"command": "sim", "message": "{fault}"}}}}
    sys.stderr.write(json.dumps(envelope, indent=2) + "\\n"); sys.exit(1)
if mode.startswith("jsoncode:"):
    error = {{"command": "sim", "message": "{fault}", "code": mode.split(":", 1)[1]}}
    sys.stderr.write(json.dumps({{"schema_version": 1, "error": error}}, indent=2) + "\\n"); sys.exit(1)
request = json.load(open(req_path))
names = [m["name"] for m in request["measurements"]]
identity = {{"process": request["corners"]["process"][0]["name"],
            "temperature_c": request["corners"]["temperature_c"][0]}}
if mode.endswith("wrongcorner"): identity = {{"process": "ss", "temperature_c": 125.0}}
if mode.endswith("noidentity"): identity = {{}}
def corner(status="pass", drop=()):
    return {{"corner_id": cid, **identity, "status": status, "runtime_s": 1.5, "diagnostics": [],
            "measurements": [{{"name": n, "value": 1.0e-13, "status": "pass"}} for n in names if n not in drop]}}
corners = [corner()]
if mode == "missing": corners = []
if mode == "duplicate": corners = [corner(), corner()]
if mode == "failed": corners = [corner("error", drop=names[:1])]
env = {{"engine_version": "46", "remote": {{"job_id": "job-" + cid}}}}
if per_submit: env["remote"]["job_id"] += "-submit%d" % submit
if mode == "staged": env["remote"]["worker_environment"] = {{"pdk": {{"models_staged": True}}}}
if mode == "image": env["remote"]["worker_environment"] = {{"pdk": {{"models_staged": False}}}}
if mode == "noworkerenv": env["remote"]["worker_environment"] = None
if mode == "nostagedfield": env["remote"]["worker_environment"] = {{"pdk": {{}}}}
if mode == "legacypath": env["remote"]["pdk"] = {{"models_staged": True}}
if mode == "nojob": env["remote"].pop("job_id")
if mode == "shared": env["remote"]["job_id"] = "job-shared"
if mode.startswith("diagnostic:"):
    code = mode.split(":")[1]
    failed = corner("error", drop=names)
    failed["diagnostics"] = [{{"code": code, "message": "no result from worker"}}]
    print(json.dumps({{"status": "error", "corners": [failed], "environment": env}}))
    sys.exit(4)
print(json.dumps({{"status": "pass", "corners": corners, "environment": env}}))
'''


_MC_MEAS = [{"name": "swing_dc", "expr": "v(outn)-v(outp)"}]


def _bench_grid(tb: tb_mod.Testbench) -> list[corners_mod.PvtPoint]:
    return corners_mod.build_grid(
        corners_mod.resolve_corners(list(tb.corners)),
        list(tb.temperatures_c),
        corners_mod.supply_points(tb.nominal_supply_v, tb.supply_tolerance),
        list(tb.rates_mbps) or None,
    )


def _mc_request(**kw) -> dict:
    return batch_mod.build_mc_request(
        fake_pdk(),
        [corners_mod.CORNERS["ff"]],
        "b.spice",
        measurements=_MC_MEAS,
        temp_c=27.0,
        **kw,
    )


def _job_lines(text: str) -> list[str]:
    """The rendered ``batch job`` lines, in the order the record lists them."""
    return [line for line in text.splitlines() if line.startswith("  - batch job ")]


def _echoed_identity(request: dict) -> dict:
    """The identity ``klt sim`` echoes on a per-point report's corner: the
    request's one process corner name and its one temperature."""
    corners = request["corners"]
    return {"process": corners["process"][0]["name"], "temperature_c": corners["temperature_c"][0]}


@contextlib.contextmanager
def parsed_lists():
    """Collect the analysis lists ``batch._parse_analysis`` is given inside
    the block, in call order."""
    seen = []
    parse = batch_mod._parse_analysis

    def spy(bench, analyses):
        seen.append(analyses)
        return parse(bench, analyses)

    with mock.patch.object(batch_mod, "_parse_analysis", spy):
        yield seen


@contextlib.contextmanager
def stubbed_submit():
    """Replace ``klt sim`` with a canned ``pass`` report answering each
    request with its own measurement names; yields the requests seen."""
    seen = []

    def fake_exec(request_path, out_dir, *, resume=False, klt=None):
        request = json.loads(Path(request_path).read_text())
        seen.append(request)
        corner = {
            "corner_id": Path(request_path).name[: -len(".request.json")],
            **_echoed_identity(request),
            "status": "pass",
            "runtime_s": 1.5,
            "diagnostics": [],
            "measurements": [
                {"name": m["name"], "value": 1.0, "status": "pass"}
                for m in request["measurements"]
            ],
        }
        report = {
            "status": "pass",
            "corners": [corner],
            "environment": {"engine_version": "46", "remote": {"job_id": "job-x"}},
        }
        return subprocess.CompletedProcess([], 0, json.dumps(report), ""), ""

    with mock.patch.object(batch_mod, "_exec_klt", side_effect=fake_exec):
        yield seen


def verdict_exec(
    code: int,
    status: str,
    *,
    corner_status: str | None = None,
    corners: int = 1,
    drop: tuple[str, ...] = (),
    job_id: str | None = "job-x",
    value: float = 1.0e-13,
    diagnostics: tuple[dict, ...] = (),
):
    """An ``_exec_klt`` stand-in: a report of aggregate ``status`` holding
    ``corners`` copies of one corner that grades ``corner_status`` (the
    aggregate by default), answers every request measurement at ``value``
    except ``drop``, and carries ``diagnostics``, with process exit
    ``code``. Shapes ``klt sim``'s completed verdicts -- exit 3, a corner or
    measurement failed; exit 4, errored or inconclusive -- beside exits
    that disagree with the report they accompany."""
    def fake_exec(request_path, out_dir, *, resume=False, klt=None):
        request = json.loads(Path(request_path).read_text())
        names = [m["name"] for m in request["measurements"]]
        corner = {
            "corner_id": Path(request_path).name[: -len(".request.json")],
            **_echoed_identity(request),
            "status": corner_status or status,
            "runtime_s": 1.5,
            "diagnostics": [dict(d) for d in diagnostics],
            "measurements": [
                {"name": n, "value": value, "status": status}
                for n in names if n not in drop
            ],
        }
        remote = {} if job_id is None else {"job_id": job_id}
        report = {
            "status": status,
            "corners": [corner] * corners,
            "environment": {"engine_version": "46", "remote": remote},
        }
        return subprocess.CompletedProcess([], code, json.dumps(report), ""), ""

    return fake_exec


class BatchBackendTests(unittest.TestCase):
    def setUp(self):
        self.tmp = make_temp_dir(self)
        self.tb = tb_mod.load(SIM_DIR / "esd-clamp-cv")
        self.points = [make_point(temp_c=t) for t in (-40.0, 27.0, 125.0)]
        self.modes = self.tmp / "modes.json"
        self.set_modes({})
        self.klt = self.tmp / "klt-stub"
        self.klt.write_text(STUB.format(python=sys.executable, modes=str(self.modes), fault=BATCH_FAULT))
        self.klt.chmod(self.klt.stat().st_mode | stat.S_IEXEC)

    def set_modes(self, modes):
        self.modes.write_text(json.dumps(modes))

    def grid(self, points=None):
        return batch_mod.run_grid(
            self.tb, fake_pdk(), points or self.points, self.tmp / "work",
            jobs=2, klt=str(self.klt), log_dir=self.tmp / "logs",
        )

    def status(self, results):
        record = report_mod.build_record(
            tb=self.tb, points=self.points, results=results,
            env=report_mod.environment(
                mock.MagicMock(provenance=lambda: {}), batch_mod.engine_summary(results),
                self.tmp, {"commit": "x", "branch": "feature/x", "dirty": False},
            ),
            record_id="r", started_utc="t", wall_seconds=1.0, backend="batch",
        )
        return record

    def test_request_is_well_formed(self):
        request = batch_mod.build_request(self.tb, fake_pdk(), self.points[1], "b.spice")
        self.assertEqual(request["backend"], "batch")
        self.assertEqual(request["models"], {"pdk": "gf180mcuD", "lib": "libs.tech/ngspice/sm141064.ngspice"})
        self.assertEqual(request["corners"]["temperature_c"], [27.0])
        self.assertEqual(request["analysis"], {"kind": "ac", "args": "lin 1 100meg 100meg"})
        self.assertEqual([m["name"] for m in request["measurements"]], list(self.tb.measure))
        self.assertEqual(request["batch"]["capacity_wait_s"], 600)
        body = batch_mod.compose_body(self.tb, fake_pdk(), self.points[1])
        self.assertIn(".param vdd_val=3.3", body)
        self.assertNotIn(".control", body)
        self.assertNotIn(".end\n", body)

    def test_full_grid_ok_and_record_marks_batch(self):
        results = self.grid()
        self.assertEqual([r.status for r in results], ["ok"] * 3)
        self.assertEqual(results[0].job_id, "job-tt_-40c_3.30v")
        record = self.status(results)
        self.assertEqual(record["status"], "pass")
        self.assertEqual(record["environment"]["backend"], "batch")
        self.assertEqual(record["environment"]["ngspice"], "ngspice-46")
        # The jobs live in the point rows, one per point in grid order; the
        # environment carries no second copy to keep in step with them.
        self.assertEqual(
            [point["batch_job_id"] for point in record["points"]],
            [f"job-{p.corner_id}" for p in self.points],
        )
        for key in ("batch_job_ids", "batch_models_staged"):
            self.assertNotIn(key, record["environment"])

    def test_grid_classifies_options_once_and_matches_standalone_bodies(self):
        for options in (("method=gear",), ("NoInit = 0", " REFTRACE = 1 ")):
            with self.subTest(options=options):
                self.tb = dataclasses.replace(self.tb, options=options)
                with mock.patch.object(
                    runner_mod, "_normalized_option", wraps=runner_mod._normalized_option
                ) as normalize:
                    results = self.grid()
                self.assertEqual(normalize.call_args_list, [mock.call(o) for o in options])
                for result in results:
                    body = batch_mod.compose_body(self.tb, fake_pdk(), result.point)
                    path = self.tmp / "work" / f"{result.point.corner_id}.body.spice"
                    self.assertEqual(path.read_bytes(), body.encode())

    def test_batch_request_selects_per_finger_model_bins(self):
        for stage_models in (False, True):
            with self.subTest(stage_models=stage_models):
                request = batch_mod.build_request(
                    self.tb, fake_pdk(), self.points[1], "b.spice", stage_model_inputs=stage_models
                )
                self.assertEqual(
                    request["options"].get("ngspice_init"), ["set wnflag=1", "set num_threads=1"]
                )

    def test_missing_point_is_not_pass(self):
        self.set_modes({"tt_27c_3.30v": "missing"})
        results = self.grid()
        self.assertEqual(results[1].status, "error")
        self.assertIn("missing point", results[1].message)
        self.assertEqual(self.status(results)["status"], "error")

    def test_duplicate_point_is_not_pass(self):
        self.set_modes({"tt_27c_3.30v": "duplicate"})
        results = self.grid()
        self.assertEqual(results[1].status, "error")
        self.assertEqual(self.status(results)["status"], "error")

    def test_failed_point_is_not_pass(self):
        self.set_modes({"tt_125c_3.30v": "failed"})
        results = self.grid()
        self.assertNotEqual(results[2].status, "ok")
        self.assertTrue(results[2].missing)
        self.assertEqual(self.status(results)["status"], "error")

    def test_completed_limit_failure_is_graded_into_a_fail_record(self):
        """Exit 3 beside a ``fail`` report is ``klt sim``'s completed limit
        verdict (a corner or measurement failed, nothing errored): the point
        stays ``ok`` so ``report.build_record`` grades the harness's own
        ``checks`` over its values -- a ``fail`` record, never ``error``
        (issue #406). ``cap_w444_opv`` is this bench's one limited
        measurement, ``max`` 5e-11; every point reads 1e-9."""
        with mock.patch.object(
            batch_mod, "_exec_klt", side_effect=verdict_exec(3, "fail", value=1.0e-9)
        ):
            results = self.grid()
        self.assertEqual([r.status for r in results], ["ok"] * 3)
        self.assertEqual([r.message for r in results], [""] * 3)
        self.assertTrue(all("cap_w444_opv" in r.measurements for r in results))
        record = self.status(results)
        self.assertEqual(record["status"], "fail")
        self.assertEqual(record["grid"]["points_ok"], 3)
        self.assertFalse(record["checks"]["passed"])
        self.assertEqual(
            [(f["measurement"], f["kind"], f["at"]) for f in record["checks"]["failures"]],
            [("cap_w444_opv", "max", p.corner_id) for p in self.points],
        )

    def test_other_nonzero_exits_on_a_complete_report_stay_errors(self):
        """Only exit 3 beside a ``fail`` report is a verdict. Exit 3 beside
        any other status, and any other exit beside a ``fail`` report, is a
        run that cannot be trusted however complete its report looks."""
        for code, status in ((3, "pass"), (3, "not_checked"), (2, "fail"), (4, "fail")):
            with self.subTest(code=code, status=status):
                with mock.patch.object(
                    batch_mod, "_exec_klt", side_effect=verdict_exec(code, status)
                ):
                    results = self.grid()
                self.assertEqual([r.status for r in results], ["error"] * 3)
                for result in results:
                    self.assertEqual(
                        result.message,
                        f"klt sim exit {code} despite a complete report",
                    )
                record = self.status(results)
                self.assertEqual(record["status"], "error")
                self.assertEqual(record["grid"]["points_ok"], 0)

    def test_an_incomplete_or_errored_exit3_report_cannot_become_ok(self):
        """The verdict keeps a point ``ok`` only when ``_parse_report`` had
        already graded it ``ok``: a missing measurement, an errored corner,
        a report without the point or without a job id keeps its own
        non-``ok`` status under the same exit 3 and ``fail`` status."""
        cases = (
            ("missing measurement", verdict_exec(3, "fail", drop=("cap_w444_opv",)), "failed",
             "klt sim corner status 'fail'"),
            ("errored corner", verdict_exec(3, "fail", corner_status="error"), "error",
             "klt sim corner status 'error'"),
            ("missing point", verdict_exec(3, "fail", corners=0), "error", "missing point"),
            ("no job id", verdict_exec(3, "fail", job_id=None), "error",
             "report names no batch job_id"),
        )
        for case, exec_klt, status, message in cases:
            with self.subTest(case=case):
                with mock.patch.object(batch_mod, "_exec_klt", side_effect=exec_klt):
                    results = self.grid()
                self.assertEqual([r.status for r in results], [status] * 3)
                for result in results:
                    self.assertIn(message, result.message)
                self.assertEqual(self.status(results)["status"], "error")

    def test_missing_job_id_is_an_error_not_an_unattributed_pass(self):
        """A receipt that names no fleet job cannot be attributed, so its
        point is an error with an empty id -- the batch PVT missing-ID policy
        the shared reader leaves to its caller (issue #660)."""
        self.set_modes({"tt_27c_3.30v": "nojob"})
        results = self.grid()
        self.assertEqual(results[1].status, "error")
        self.assertEqual(results[1].job_id, "")
        self.assertIn("report names no batch job_id", results[1].message)
        self.assertEqual(self.status(results)["status"], "error")

    def test_an_unconfirmed_receipt_is_an_error_row_that_keeps_its_job_and_log(self):
        """A receipt that names another corner, or none, leaves the requested
        point in the record as an error: its row carries the diagnosis, the
        job that answered and the log holding the full receipt, and none of
        the returned measurements (issue #819)."""
        requested = "process='tt', temperature_c=27.0"
        for mode, message, receipt in (
            ("wrongcorner",
             f"identity mismatch: requested {requested}; "
             "report returned process='ss', temperature_c=125.0",
             '"corner_id": "tt_27c_3.30v", "process": "ss", "temperature_c": 125.0, "status"'),
            ("noidentity",
             "identity unverified: report corner names no process, temperature_c "
             f"(requested {requested})",
             '"corner_id": "tt_27c_3.30v", "status"'),
        ):
            with self.subTest(mode=mode):
                self.set_modes({"tt_27c_3.30v": mode})
                results = self.grid()
                self.assertEqual([r.status for r in results], ["ok", "error", "ok"])
                self.assertIs(results[1].point, self.points[1])
                record = self.status(results)
                self.assertEqual(record["status"], "error")
                self.assertEqual(record["grid"]["points_ok"], 2)
                row = record["points"][1]
                self.assertEqual(
                    {key: row[key] for key in
                     ("corner_id", "status", "message", "batch_job_id", "log", "measurements")},
                    {"corner_id": "tt_27c_3.30v", "status": "error", "message": message,
                     "batch_job_id": "job-tt_27c_3.30v", "log": "tt_27c_3.30v.log",
                     "measurements": {}},
                )
                self.assertNotIn("missing_measurements", row)
                log = (self.tmp / "logs" / "tt_27c_3.30v.log").read_text()
                self.assertIn(receipt, log)
                self.assertIn('"job_id": "job-tt_27c_3.30v"', log)

    def test_point_message_summarizes_the_first_three_diagnostics(self):
        """A non-``ok`` point's message is its corner's diagnostic summary
        -- at most three diagnostics, a code standing in for an empty
        message -- from the formatter the envelope verifier shares (issue
        #782). A missing job id appends its suffix after the summary."""
        diagnostics = (
            {"code": "E1", "message": "first"},
            {"code": "E2", "message": ""},
            {"code": "E3", "message": "third"},
            {"code": "E4", "message": "fourth"},
        )
        summary = "first; E2; third"
        cases = (
            ("errored corner",
             verdict_exec(3, "fail", corner_status="error", diagnostics=diagnostics),
             "error", [summary] * 3),
            ("missing measurement",
             verdict_exec(3, "fail", drop=("cap_w444_opv",), diagnostics=diagnostics),
             "failed", [summary] * 3),
            ("no job id",
             verdict_exec(3, "fail", corner_status="error", diagnostics=diagnostics, job_id=None),
             "error", [summary + "; report names no batch job_id"] * 3),
        )
        for case, exec_klt, status, messages in cases:
            with self.subTest(case=case):
                with mock.patch.object(batch_mod, "_exec_klt", side_effect=exec_klt):
                    results = self.grid()
                self.assertEqual([r.status for r in results], [status] * 3)
                self.assertEqual([r.message for r in results], messages)
                self.assertEqual(self.status(results)["status"], "error")

    def test_diagnostics_are_read_only_for_a_non_ok_point(self):
        """Batch PVT keeps its diagnostic parsing lazy: the shared formatter
        sees only the corner of a point that is not ``ok``, whose empty
        diagnostics fall back to the corner's status (issue #782)."""
        self.set_modes({"tt_27c_3.30v": "failed"})
        with mock.patch.object(
            batch_mod, "diagnostic_summary", wraps=batch_mod.diagnostic_summary
        ) as summarize:
            results = self.grid()
        self.assertEqual(
            [c.args[0]["corner_id"] for c in summarize.call_args_list], ["tt_27c_3.30v"]
        )
        self.assertEqual(
            [r.message for r in results], ["", "klt sim corner status 'error'", ""]
        )

    def test_submit_failure_is_loud_and_never_local(self):
        self.set_modes({"tt_27c_3.30v": "nojson"})
        with mock.patch("subprocess.run", wraps=subprocess.run) as run:
            results = self.grid()
        self.assertEqual(results[1].status, "error")
        self.assertIn("batch_no_capacity", results[1].message)
        for call in run.call_args_list:
            self.assertNotIn("ngspice", str(call.args[0][0]))

    def test_missing_klt_is_an_error_not_a_local_run(self):
        results = batch_mod.run_grid(
            self.tb, fake_pdk(), self.points[:1], self.tmp / "w", klt=str(self.tmp / "nope")
        )
        self.assertEqual(results[0].status, "error")
        self.assertIn("no local fallback", results[0].message)

    def test_run_point_logs_the_transcript_even_when_klt_prints_no_json(self):
        # The transcript is written before the report is parsed, so a submit
        # that came back without JSON still leaves its raw stdout/stderr on
        # disk -- the only evidence of what klt actually said.
        self.set_modes({"tt_27c_3.30v": "nojson"})
        self.grid()
        log = (self.tmp / "logs" / "tt_27c_3.30v.log").read_text()
        self.assertIn("exit=4\n--- stdout ---\n\n", log)
        self.assertIn("--- stderr ---\nbatch_no_capacity: fleet is full\n", log)

    def test_a_json_error_envelope_on_stderr_is_recorded_by_its_message(self):
        self.set_modes({"tt_27c_3.30v": "jsonerr"})
        results = self.grid()
        self.assertEqual(results[1].status, "error")
        self.assertEqual(results[1].message, f"klt sim exit 1, no JSON report: {BATCH_FAULT}")
        log = (self.tmp / "logs" / "tt_27c_3.30v.log").read_text()
        self.assertIn(f'"message": "{BATCH_FAULT}"\n  }}\n}}\n', log)

    def test_a_json_error_envelope_code_is_recorded_before_its_message(self):
        """The same fault text under two of klt's batch classifications: the
        code klt computed is the one thing separating the two records (issue
        #807)."""
        self.set_modes({"tt_-40c_3.30v": "jsoncode:batch_poll_timeout",
                        "tt_27c_3.30v": "jsoncode:batch_submit_failed"})
        results = self.grid()
        self.assertEqual([r.status for r in results], ["error", "error", "ok"])
        self.assertEqual([r.message for r in results[:2]], [
            f"klt sim exit 1, no JSON report: [{code}] {BATCH_FAULT}"
            for code in ("batch_poll_timeout", "batch_submit_failed")
        ])
        log = (self.tmp / "logs" / "tt_27c_3.30v.log").read_text()
        self.assertIn(f'"code": "batch_submit_failed"\n  }}\n}}\n', log)

    def test_assemble_rejects_missing_duplicate_unexpected(self):
        ok = [batch_mod._failed(p, "error", "x") for p in self.points]
        batch_mod.assemble(self.points, ok)
        with self.assertRaisesRegex(batch_mod.BatchError, "missing point"):
            batch_mod.assemble(self.points, ok[:2])
        with self.assertRaisesRegex(batch_mod.BatchError, "duplicate point"):
            batch_mod.assemble(self.points, ok + ok[:1])
        with self.assertRaisesRegex(batch_mod.BatchError, "unexpected point"):
            batch_mod.assemble(self.points[:2], ok)

    def test_assemble_returns_results_in_grid_order(self):
        ok = [batch_mod._failed(p, "error", "x") for p in self.points]
        out = batch_mod.assemble(self.points, list(reversed(ok)))
        self.assertEqual(len(out), len(ok))
        for got, want in zip(out, ok):
            self.assertIs(got, want)

    def test_assemble_reports_all_problems_in_diagnostic_order(self):
        a, b, c = (p.corner_id for p in self.points)
        _, rb, rc = (batch_mod._failed(p, "error", "x") for p in self.points)
        stray = [batch_mod._failed(make_point(corner=k), "error", "x") for k in ("ff", "sf")]
        x, y = (r.point.corner_id for r in stray)
        for name, results, problems in (
            ("stray first, two points twice", [stray[0], rc, rc, rb, rb],
             f"missing point {a}; duplicate point {b} (x2); duplicate point {c} (x2); "
             f"unexpected point {x}"),
            ("three copies, two strays", [stray[1], rb, rc, rb, stray[0], rb, stray[0]],
             f"missing point {a}; duplicate point {b} (x3); "
             f"unexpected point {y}; unexpected point {x}; unexpected point {x}"),
        ):
            with self.subTest(case=name):
                with self.assertRaises(batch_mod.BatchError) as caught:
                    batch_mod.assemble(self.points, results)
                self.assertEqual(
                    str(caught.exception), "batch grid not fully accounted for: " + problems
                )

    def test_grid_coverage_is_the_one_exact_once_rule_for_returned_grids(self):
        # Batch PVT and the signoff envelope both count returned ids through
        # this helper (issue #786): mismatches come back in grid order with
        # their entry counts, unexpected ids in arrival order keeping their
        # repeats, and the grid-ordered results only once the grid is whole.
        a, b, c = (p.corner_id for p in self.points)
        ra, rb, rc = (batch_mod._failed(p, "error", "x") for p in self.points)
        rx = batch_mod._failed(make_point(corner="ff"), "error", "x")
        x = rx.point.corner_id

        whole = batch_mod.grid_coverage([a, b, c], [rc, ra, rb])
        self.assertEqual((whole.mismatches, whole.unexpected), ((), ()))
        self.assertEqual([r.point.corner_id for r in whole.ordered], [a, b, c])
        self.assertIs(whole.ordered[1], rb)

        part = batch_mod.grid_coverage([a, b, c], [rb, rx, rc, rb, rx])
        self.assertEqual(part.mismatches, ((a, 0), (b, 2)))
        self.assertEqual(part.unexpected, (x, x))
        self.assertEqual(part.ordered, ())

    def test_dry_run_prints_every_request_and_submits_nothing(self):
        text = self._dry_run_output([])
        self.assertEqual(text.count("# point "), len(_bench_grid(self.tb)))

    def test_dry_run_requires_batch_backend(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertNotEqual(cli_mod.main(["esd-clamp-cv", "--dry-run"]), 0)

    def test_local_default_unchanged(self):
        args = cli_mod.build_parser().parse_args(["esd-clamp-cv"])
        self.assertEqual(args.backend, "local")
        point = make_point()
        d = runner_mod.PointResult(point=point, status="ok").as_dict()
        self.assertNotIn("backend", d)
        self.assertNotIn("batch_job_id", d)
        self.assertNotIn("models_staged", d)

    def test_stage_model_inputs_off_by_default(self):
        request = batch_mod.build_request(self.tb, fake_pdk(), self.points[1], "b.spice")
        self.assertNotIn("stage_model_inputs", request["options"])
        mc = _mc_request(n=3, seed=1)
        self.assertNotIn("stage_model_inputs", mc["options"])

    def test_stage_model_inputs_flag_sets_the_option(self):
        request = batch_mod.build_request(
            self.tb, fake_pdk(), self.points[1], "b.spice", stage_model_inputs=True
        )
        self.assertIs(request["options"]["stage_model_inputs"], True)
        mc = _mc_request(n=3, seed=1, stage_model_inputs=True)
        self.assertIs(mc["options"]["stage_model_inputs"], True)
        # A local single-unit request never stages: it already runs this
        # host's own models.
        local = _mc_request(n=1, seed=7, backend="local", stage_model_inputs=True)
        self.assertNotIn("stage_model_inputs", local["options"])

    def test_point_and_mc_requests_agree_on_options_key_order(self):
        # One request builder serves both paths, so the options block of a
        # per-point request and of a Monte Carlo request carrying the same
        # two optional keys must list them in the same order -- the drift
        # that made the two builders need lockstep edits. The per-point
        # document's whole key order is pinned too: it is what ``--dry-run``
        # prints, byte for byte.
        point = batch_mod.build_request(
            self.tb, fake_pdk(), self.points[1], "b.spice", stage_model_inputs=True
        )
        self.assertEqual(
            list(point),
            ["netlist", "engine", "backend", "models", "corners", "analysis",
             "measurements", "options", "batch"],
        )
        self.assertEqual(
            list(point["options"]),
            ["timeout_s", "keep_artifacts", "ngspice_init", "stage_model_inputs"],
        )
        mc = _mc_request(
            n=3, seed=1, ngspice_init=("set ngbehavior=hsa",), stage_model_inputs=True
        )
        self.assertEqual(list(mc["options"]), list(point["options"]))

    def _dry_run_output(self, extra):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("subprocess.run") as run, mock.patch.object(
            cli_mod, "find_pdk", return_value=fake_pdk()
        ), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli_mod.main(["esd-clamp-cv", "--backend", "batch", "--dry-run", *extra])
        self.assertEqual(code, 0)
        run.assert_not_called()
        self.assertIn("nothing submitted", err.getvalue())
        return out.getvalue()

    def test_dry_run_default_omits_stage_model_inputs(self):
        text = self._dry_run_output([])
        self.assertNotIn("stage_model_inputs", text)
        # ... and the printed document is exactly the canonical default
        # request per point, byte for byte.
        self.assertEqual(
            text, batch_mod.dry_run_text(self.tb, fake_pdk(), _bench_grid(self.tb))
        )

    def test_dry_run_with_stage_models_prints_the_option(self):
        text = self._dry_run_output(["--stage-models"])
        chunks = text.split("# point ")[1:]
        self.assertGreaterEqual(len(chunks), 1)
        for chunk in chunks:
            request = json.loads(chunk.split("\n", 1)[1])
            self.assertIs(request["options"]["stage_model_inputs"], True)

    def test_stage_models_requires_batch_backend(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertNotEqual(
                cli_mod.main(["esd-clamp-cv", "--stage-models", "--dry-run"]), 0
            )

    def test_record_distinguishes_worker_staging_states(self):
        cids = {p.corner_id for p in self.points}
        for mode, expected, note in (
            ("staged", True, "staged from this client"),
            ("image", False, "fleet image models"),
        ):
            with self.subTest(mode=mode):
                self.set_modes({cid: mode for cid in cids})
                results = self.grid()
                self.assertEqual({r.models_staged for r in results}, {expected})
                record = self.status(results)
                self.assertIs(record["environment"]["models_staged"], expected)
                self.assertEqual(record["points"][0]["models_staged"], expected)
                text = report_mod.render_record(record, self.tb.experiment)
                self.assertIn(f"- Model inputs: {note}", text)

    def test_record_marks_staging_unknown_for_older_receipts(self):
        # The default stub receipt carries no worker_environment.pdk.models_staged.
        results = self.grid()
        self.assertEqual({r.models_staged for r in results}, {None})
        record = self.status(results)
        self.assertIsNone(record["environment"]["models_staged"])
        self.assertIsNone(record["points"][0]["models_staged"])
        text = report_mod.render_record(record, self.tb.experiment)
        self.assertIn("- Model inputs: unknown (the receipt omits the worker staging field)", text)

    def test_missing_or_unavailable_worker_metadata_stays_unknown(self):
        # Not-yet-nested path, null worker_environment, absent field: all unknown.
        cids = {p.corner_id for p in self.points}
        for mode in ("legacypath", "noworkerenv", "nostagedfield"):
            with self.subTest(mode=mode):
                self.set_modes({cid: mode for cid in cids})
                results = self.grid()
                self.assertEqual({r.models_staged for r in results}, {None})

    def test_mixed_worker_staging_reports_are_called_out_per_point(self):
        pts = [p.corner_id for p in self.points]
        self.assertGreaterEqual(len(pts), 3)
        self.set_modes({pts[0]: "staged", pts[1]: "image"})  # the rest: unknown
        record = self.status(self.grid())
        self.assertEqual(record["environment"]["models_staged"], "mixed")
        text = report_mod.render_record(record, self.tb.experiment)
        self.assertIn("mixed worker reports", text)
        self.assertIn(f"`{pts[0]}` -- model inputs: staged", text)
        self.assertIn(f"`{pts[1]}` -- model inputs: image models", text)
        self.assertIn(f"`{pts[2]}` -- model inputs: unknown", text)

    def test_record_job_lines_come_from_the_point_rows(self):
        """The ``batch job`` lines are rendered from the record's own point
        rows, in grid order: one line per point that names a job, none for a
        point whose receipt named no job. That point still counts towards the
        grid-level staging summary -- ``mixed`` here only because of it."""
        pts = [p.corner_id for p in self.points]
        self.set_modes({pts[0]: "staged", pts[1]: "nojob", pts[2]: "staged"})
        results = self.grid()
        self.assertEqual(results[1].job_id, "")
        record = self.status(results)
        self.assertEqual(record["environment"]["models_staged"], "mixed")
        text = report_mod.render_record(record, self.tb.experiment)
        self.assertIn(
            "- Backend: batch; the ngspice version above is the one the runner reported\n"
            f"  - batch job `job-{pts[0]}`: `{pts[0]}` -- model inputs: staged\n"
            f"  - batch job `job-{pts[2]}`: `{pts[2]}` -- model inputs: staged\n"
            "- Model inputs: mixed worker reports (each point's state is listed with "
            "its batch job below)\n",
            text,
        )

    def test_record_job_lines_list_every_point_of_one_worker(self):
        """One worker may run several corners: each of its points keeps its
        own line, in grid order, beside the other workers'."""
        pts = [p.corner_id for p in self.points]
        self.set_modes({pts[0]: "shared", pts[2]: "shared"})
        record = self.status(self.grid())
        text = report_mod.render_record(record, self.tb.experiment)
        self.assertEqual(
            _job_lines(text),
            [
                f"  - batch job `job-shared`: `{pts[0]}`",
                f"  - batch job `job-{pts[1]}`: `{pts[1]}`",
                f"  - batch job `job-shared`: `{pts[2]}`",
            ],
        )


class PointIdentityTests(unittest.TestCase):
    """Issue #819: a batch PVT point takes a receipt's measurements only when
    the receipt's corner names the process and temperature it requested.

    The receipts are the 90 corner entries of the committed
    ``cml-driver-eye`` signoff envelope, each wrapped as the single-point
    report ``klt sim`` returns with a fixture job id and replayed through
    ``_parse_report``, ``assemble`` and ``evaluate_results``. Nothing is
    submitted and the envelope is only read.

    The grid and the measurement contract come from that envelope and its
    committed request, not from the live bench: the bench gains
    measurements and checks over time, and a recorded receipt does not.
    """

    ENVELOPE = SIM_DIR / "cml-driver-eye" / "envelopes" / "20261124-052134-d358846.json"
    REQUEST = ENVELOPE.with_name(f"{ENVELOPE.stem}.request.json")
    TT = ("tt", 27.0, 3.3, 270.0)
    SS = ("ss", 125.0, 3.3, 270.0)

    def setUp(self):
        self.entries = {}
        for entry in json.loads(self.ENVELOPE.read_text())["corners"]:
            params = entry["params"]
            key = (
                entry["process"], float(entry["temperature_c"]),
                float(params[envelope_mod.SUPPLY_PARAM]), float(params[envelope_mod.RATE_PARAM]),
            )
            self.entries[key] = entry
        self.points = [make_point(*key) for key in self.entries]
        names = [m["name"] for m in json.loads(self.REQUEST.read_text())["measurements"]]
        self.tb = dataclasses.replace(
            per_rate_testbench(self), measure={name: name for name in names}, checks={}
        )

    @staticmethod
    def key(point):
        return (point.corner.name, point.temp_c, point.vdd, point.rate_mbps)

    def point(self, key):
        [point] = [p for p in self.points if self.key(p) == key]
        return point

    def parse(self, point, entry, job_id="job-x"):
        remote = {} if job_id is None else {"job_id": job_id}
        report = {
            "status": "pass",
            "corners": [entry],
            "environment": {"engine_version": "47", "remote": remote},
        }
        return batch_mod._parse_report(point, self.tb, report, f"{point.corner_id}.log")

    def replay(self, swap=None):
        """Every grid point parsed from its own envelope entry -- or, for a
        key of ``swap``, from the entry of the key it maps to."""
        swap = swap or {}
        results = []
        for index, point in enumerate(self.points):
            key = self.key(point)
            entry = self.entries[swap.get(key, key)]
            results.append(self.parse(point, entry, job_id=f"job-{index:02d}"))
        ordered = batch_mod.assemble(self.points, results)
        verdict = report_mod.evaluate_results(self.tb, ordered, expected_points=len(self.points))
        return ordered, verdict

    def test_the_envelope_is_a_whole_grid_of_distinct_points(self):
        self.assertEqual(len(self.entries), 90)
        axes = [set(axis) for axis in zip(*self.entries)]
        self.assertEqual([len(axis) for axis in axes], [5, 3, 3, 2])
        self.assertEqual([self.key(p) for p in self.points], list(self.entries))

    def test_matching_receipts_confirm_every_point(self):
        results, verdict = self.replay()
        self.assertEqual([r.status for r in results], ["ok"] * 90)
        self.assertEqual([r.message for r in results], [""] * 90)
        for result in results:
            self.assertEqual(set(result.measurements), set(self.tb.measure))
        self.assertEqual((verdict["status"], verdict["n_ok"]), ("pass", 90))

    def test_swapped_responses_are_identity_errors_naming_both_conditions(self):
        """The TT/27 C and SS/125 C responses at 3.30 V and 270 Mbps,
        exchanged: each requested point stays in the grid as an error that
        names what it asked for and what came back, keeps its job id and
        log, and takes none of the other corner's measurements."""
        results, verdict = self.replay({self.TT: self.SS, self.SS: self.TT})
        tt = "process='tt', temperature_c=27.0, vdd_val=3.3, rate_val=270.0"
        ss = "process='ss', temperature_c=125.0, vdd_val=3.3, rate_val=270.0"
        swapped = {
            self.TT: f"identity mismatch: requested {tt}; report returned {ss}",
            self.SS: f"identity mismatch: requested {ss}; report returned {tt}",
        }
        self.assertEqual([r.point for r in results], self.points)
        for index, result in enumerate(results):
            key = self.key(result.point)
            with self.subTest(point=result.point.corner_id):
                self.assertEqual(result.job_id, f"job-{index:02d}")
                self.assertEqual(result.log, f"{result.point.corner_id}.log")
                if key not in swapped:
                    self.assertEqual((result.status, result.message), ("ok", ""))
                    continue
                self.assertEqual((result.status, result.message), ("error", swapped[key]))
                self.assertEqual((result.measurements, result.missing), ({}, []))
                self.assertEqual(result.engine_version, "47")
        self.assertEqual((verdict["status"], verdict["n_ok"]), ("error", 88))

    def test_a_receipt_without_identity_is_unverified_not_confirmed_coverage(self):
        """The supported receipt shape with its identity fields absent or
        null: the point cannot be verified, so it is an error -- never an
        ``ok`` point a grid could count -- that says which fields the
        receipt left out, and its measurements are not taken."""
        point = self.point(self.TT)
        requested = "process='tt', temperature_c=27.0"
        for case, absent, null in (
            ("both absent", ("process", "temperature_c"), ()),
            ("both null", (), ("process", "temperature_c")),
            ("process absent", ("process",), ()),
            ("temperature null", (), ("temperature_c",)),
        ):
            with self.subTest(case=case):
                entry = {k: v for k, v in self.entries[self.TT].items() if k not in absent}
                entry.update(dict.fromkeys(null))
                entry.pop("params")
                result = self.parse(point, entry)
                self.assertEqual(result.status, "error")
                self.assertEqual(
                    result.message,
                    f"identity unverified: report corner names no {', '.join(absent + null)} "
                    f"(requested {requested})",
                )
                self.assertEqual((result.measurements, result.missing), ({}, []))
                self.assertEqual((result.job_id, result.log), ("job-x", f"{point.corner_id}.log"))
                verdict = report_mod.evaluate_results(self.tb, [result], expected_points=1)
                self.assertEqual((verdict["status"], verdict["n_ok"]), ("error", 0))

    def test_supply_and_rate_are_checked_only_when_the_receipt_echoes_them(self):
        """A per-point request puts supply and rate in the SPICE body, so its
        receipt echoes neither and only process and temperature can be
        checked. A receipt that does echo them -- the ``params`` the
        whole-grid requests sweep -- is held to the point's own."""
        point = self.point(self.TT)
        for case, key, status in (
            ("another supply", ("tt", 27.0, 3.63, 270.0), "error"),
            ("another rate", ("tt", 27.0, 3.3, 742.5), "error"),
            ("the point's own", self.TT, "ok"),
        ):
            with self.subTest(case=case):
                entry = self.entries[key]
                result = self.parse(point, entry)
                self.assertEqual(result.status, status)
                if status == "error":
                    self.assertEqual(
                        result.message,
                        "identity mismatch: requested process='tt', temperature_c=27.0, "
                        "vdd_val=3.3, rate_val=270.0; report returned process='tt', "
                        f"temperature_c=27.0, vdd_val={key[2]!r}, rate_val={key[3]!r}",
                    )
                    self.assertEqual(result.measurements, {})
                # The same entry as a per-point receipt, which echoes neither
                # axis: process and temperature match, nothing else is known.
                bare = {k: v for k, v in entry.items() if k != "params"}
                self.assertEqual(self.parse(point, bare).status, "ok")

    def test_a_rateless_point_is_not_the_point_of_a_receipt_that_echoes_a_rate(self):
        point = make_point()
        result = self.parse(point, self.entries[self.TT])
        self.assertEqual(result.status, "error")
        self.assertEqual(
            result.message,
            "identity mismatch: requested process='tt', temperature_c=27.0, vdd_val=3.3, "
            "rate_val=None; report returned process='tt', temperature_c=27.0, vdd_val=3.3, "
            "rate_val=270.0",
        )

    def test_temperature_is_compared_as_a_number_of_degrees(self):
        """The structured field in its native unit: an integer echo of the
        requested value is that value, and no string or boolean is."""
        bare = {k: v for k, v in self.entries[self.TT].items() if k != "params"}
        for requested, echo, status in (
            (27.0, 27, "ok"),
            (27.0, 27.0, "ok"),
            (27.0, 27.000001, "error"),
            (27.0, "27.0", "error"),
            (1.0, True, "error"),
        ):
            with self.subTest(requested=requested, echo=echo):
                point = make_point(temp_c=requested, rate_mbps=270.0)
                result = self.parse(point, {**bare, "temperature_c": echo})
                self.assertEqual(result.status, status)
                if status == "error":
                    self.assertEqual(
                        result.message,
                        f"identity mismatch: requested process='tt', temperature_c={requested!r}; "
                        f"report returned process='tt', temperature_c={echo!r}",
                    )

    def test_an_identity_error_joins_the_corners_own_diagnosis_and_a_missing_job_id(self):
        """The returned corner's diagnosis leads, the identity error follows
        it and a missing job id follows both; the job id is kept whenever
        the receipt names one."""
        point = self.point(self.TT)
        mismatch = (
            "identity mismatch: requested process='tt', temperature_c=27.0, vdd_val=3.3, "
            "rate_val=270.0; report returned process='ss', temperature_c=125.0, vdd_val=3.3, "
            "rate_val=270.0"
        )
        errored = {
            **self.entries[self.SS], "status": "error",
            "diagnostics": [{"code": "E1", "message": "engine aborted"}],
        }
        for case, entry, job_id, message in (
            ("errored corner", errored, "job-x", f"engine aborted; {mismatch}"),
            ("no job id", self.entries[self.SS], None,
             f"{mismatch}; report names no batch job_id"),
        ):
            with self.subTest(case=case):
                result = self.parse(point, entry, job_id=job_id)
                self.assertEqual((result.status, result.message), ("error", message))
                self.assertEqual(result.job_id, job_id or "")
                self.assertEqual(result.measurements, {})


def batch_cli(klt: Path, scratch: Path, tb: tb_mod.Testbench, *extra: str) -> dict:
    """The real CLI on ``tb``'s own directory: ``--backend batch`` on the
    six-point ``--corners tt --temps 27`` grid (three supplies x two
    rates), submitted point by point by the real ``batch.run_grid`` to
    the stub ``klt``. The PDK lookup, the evidence preflight and store
    and the record writers are stubbed, and the run's work and staging
    directories sit inside ``scratch``. Returns the exit code, captured
    output, the ``engine_summary`` spy, the record handed to
    ``write_record`` (``None`` when none was), whether the evidence
    preflight, the evidence store and the netlist snapshot writer ran, and
    the log directory handed to the store (``None`` when nothing was
    stored)."""
    out, err = io.StringIO(), io.StringIO()
    with (
        mock.patch.object(cli_mod, "find_pdk", return_value=fake_pdk()),
        mock.patch.object(cli_mod, "WORK_DIR", scratch / "work"),
        mock.patch.object(evidence_store_mod, "STAGE_ROOT", scratch / "stage"),
        mock.patch.object(batch_mod, "KLT", str(klt)),
        mock.patch.object(
            batch_mod, "engine_summary", wraps=batch_mod.engine_summary
        ) as engines,
        mock.patch.object(evidence_store_mod, "preflight") as preflight,
        mock.patch.object(
            evidence_store_mod, "store_run", return_value={"manifest": "m"}
        ) as store,
        mock.patch.object(
            report_mod, "write_netlist_snapshot", return_value=Path("s")
        ) as snapshot,
        mock.patch.object(report_mod, "write_record", return_value=Path("r")) as write,
        contextlib.redirect_stdout(out),
        contextlib.redirect_stderr(err),
    ):
        code = cli_mod.main(
            [str(tb.directory), "--backend", "batch", "--corners", "tt", "--temps", "27"]
            + list(extra)
        )
    return {
        "code": code,
        "out": out.getvalue(),
        "err": err.getvalue(),
        "engines": engines,
        "record": write.call_args.args[0] if write.called else None,
        "preflighted": preflight.called,
        "stored": store.called,
        "snapshotted": snapshot.called,
        "stored_logs": store.call_args.args[2] if store.called else None,
    }


class BatchCliEngineSummaryTests(unittest.TestCase):
    """Issue #685: the corner CLI summarizes the batch workers' ngspice
    versions for its record only.

    Only the record's ``environment.ngspice`` reads that summary, so a
    ``--no-write`` batch run makes none and a recording run makes one, after
    the grid, from the versions the workers reported. The grid is real:
    ``batch.run_grid`` submits each point of a six-point grid to the stub
    ``klt``, whose reports state ``engine_version`` 46.
    """

    REASON = "six points to reach the record; not a full-matrix claim"

    def setUp(self):
        tmp = make_temp_dir(self)
        modes = tmp / "modes.json"
        modes.write_text("{}")
        self.klt = tmp / "klt-stub"
        self.klt.write_text(STUB.format(python=sys.executable, modes=str(modes), fault=BATCH_FAULT))
        self.klt.chmod(self.klt.stat().st_mode | stat.S_IEXEC)
        self.scratch = tmp / "scratch"

    def _cli(self, tb: tb_mod.Testbench, *extra: str) -> dict:
        return batch_cli(self.klt, self.scratch, tb, *extra)

    def test_a_no_write_run_summarizes_no_worker_engine_versions(self):
        run = self._cli(per_rate_testbench(self), "--no-write")
        self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
        self.assertEqual(run["engines"].call_count, 0)
        self.assertIn("summary (6/6 points ok", run["out"])
        self.assertIn("evidence  : not recorded (--no-write)", run["out"])
        self.assertIsNone(run["record"])
        self.assertFalse(run["preflighted"])
        self.assertFalse(run["stored"])

    def test_a_recording_run_summarizes_the_worker_versions_once_for_its_record(self):
        run = self._cli(per_rate_testbench(self), "--subset-reason", self.REASON)
        self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
        [call] = run["engines"].call_args_list
        self.assertEqual([r.engine_version for r in call.args[0]], ["46"] * 6)
        record = run["record"]
        self.assertEqual(record["grid"]["points"], 6)
        self.assertEqual(record["environment"]["backend"], "batch")
        self.assertEqual(record["environment"]["ngspice"], "ngspice-46")
        self.assertEqual(record["subset_reason"], self.REASON)
        self.assertTrue(run["preflighted"])
        self.assertTrue(run["stored"])


class CapacityResubmitTests(unittest.TestCase):
    """Issue #899: a point the fleet refuses for capacity is submitted again,
    up to ``batch.CAPACITY_RESUBMITS`` times, and a leg left with a refused
    point stops and records nothing.

    A capacity refusal is ``klt sim``'s exit-1 error envelope whose
    ``error.code`` is ``batch_no_capacity`` or ``batch_concurrency_cap``.
    The stub ``klt`` answers every submit at once and the harness waits
    for nothing between submits, so no case here waits either.
    """

    REFUSED = "jsoncode:batch_no_capacity"
    REASON = "six points to reach the record; not a full-matrix claim"

    def setUp(self):
        self.tmp = make_temp_dir(self)
        self.tb = tb_mod.load(SIM_DIR / "esd-clamp-cv")
        self.points = [make_point(temp_c=t) for t in (-40.0, 27.0, 125.0)]
        self.ids = [p.corner_id for p in self.points]
        self.modes = self.tmp / "modes.json"
        self.set_modes({})
        self.klt = self.tmp / "klt-stub"
        self.klt.write_text(STUB.format(python=sys.executable, modes=str(self.modes), fault=BATCH_FAULT))
        self.klt.chmod(self.klt.stat().st_mode | stat.S_IEXEC)

    def set_modes(self, modes):
        """Install ``modes`` and forget the submits counted so far."""
        self.modes.write_text(json.dumps(modes))
        for counter in self.tmp.glob("modes.json.*.submits"):
            counter.unlink()

    def submits(self, corner_id: str) -> int:
        """How many times the stub was asked to run ``corner_id``'s request."""
        counter = Path(f"{self.modes}.{corner_id}.submits")
        return len(counter.read_text()) if counter.exists() else 0

    def grid(self, jobs=1, on_result=None):
        return batch_mod.run_grid(
            self.tb, fake_pdk(), self.points, self.tmp / "work", jobs=jobs,
            klt=str(self.klt), log_dir=self.tmp / "logs", on_result=on_result,
        )

    def cli_grid(self, tb: tb_mod.Testbench) -> list[str]:
        """The corner ids of the six-point grid :func:`batch_cli` runs."""
        return [
            p.corner_id
            for p in corners_mod.build_grid(
                corners_mod.resolve_corners(["tt"]), [27.0],
                corners_mod.supply_points(tb.nominal_supply_v, tb.supply_tolerance),
                list(tb.rates_mbps),
            )
        ]

    def test_a_refused_point_is_resubmitted_and_measured_by_the_submit_that_launches(self):
        """Refused under each capacity code, then launched: the point is
        ``ok`` with the measurements and job id of the submit that ran, its
        log keeps both refusals, and every submit went to the fleet with
        the capacity wait."""
        a, b, c = self.ids
        self.set_modes({b: [self.REFUSED, "jsoncode:batch_concurrency_cap", "ok"]})
        with mock.patch("subprocess.run", wraps=subprocess.run) as run:
            results = self.grid(jobs=2)
        self.assertEqual([r.status for r in results], ["ok"] * 3)
        self.assertEqual([self.submits(cid) for cid in self.ids], [1, 3, 1])
        self.assertEqual(len(run.call_args_list), 5)
        for call in run.call_args_list:
            argv = call.args[0]
            self.assertEqual(argv[:2], [str(self.klt), "sim"])
            self.assertEqual(argv[argv.index("--backend") + 1], "batch")
            self.assertEqual(argv[argv.index("--wait-for-capacity") + 1], "600")
        measured = results[1]
        self.assertEqual(measured.job_id, f"job-{b}-submit3")
        self.assertEqual(set(measured.measurements), set(self.tb.measure))
        self.assertEqual((measured.message, measured.log), ("", f"{b}.log"))
        log = (self.tmp / "logs" / f"{b}.log").read_text()
        marks = [
            '"code": "batch_no_capacity"',
            "\n=== resubmit 1 of 3 after capacity refusal [batch_no_capacity] ===\n$ ",
            '"code": "batch_concurrency_cap"',
            "\n=== resubmit 2 of 3 after capacity refusal [batch_concurrency_cap] ===\n$ ",
            f'"job_id": "job-{b}-submit3"',
        ]
        found = [log.find(mark) for mark in marks]
        self.assertNotIn(-1, found, log)
        self.assertEqual(found, sorted(found))
        self.assertEqual(log.count("\nexit="), 3)
        # A point the fleet launched at once keeps the one-transcript log.
        self.assertNotIn("resubmit", (self.tmp / "logs" / f"{a}.log").read_text())

    def test_a_point_still_refused_after_its_resubmits_stops_the_leg(self):
        """The refused point stays an ``error`` with no measurements, the
        points after it are never submitted, and the grid raises instead of
        returning results a record could be built from."""
        a, b, c = self.ids
        self.set_modes({b: self.REFUSED})
        reported = []
        with self.assertRaises(batch_mod.CapacityRefused) as caught:
            self.grid(on_result=reported.append)
        self.assertEqual(batch_mod.CAPACITY_RESUBMITS, 3)
        self.assertEqual([self.submits(cid) for cid in self.ids], [1, 4, 0])
        # Only the submitted points are reported as progress.
        self.assertEqual(
            [(r.point.corner_id, r.status) for r in reported], [(a, "ok"), (b, "error")]
        )
        refused = reported[1]
        self.assertEqual(
            refused.message,
            f"klt sim exit 1, no JSON report: [batch_no_capacity] {BATCH_FAULT}; "
            "still refused after 3 resubmits",
        )
        self.assertEqual((refused.measurements, refused.job_id), ({}, ""))
        self.assertEqual(
            str(caught.exception),
            "batch leg stopped on a fleet capacity refusal: "
            f"{b} [batch_no_capacity] after 3 resubmits "
            "(limit 3, each submit waiting up to 600 s for capacity). "
            "1 of 3 points measured, 2 not measured "
            "(1 refused for capacity, 0 failed otherwise, 1 never submitted)",
        )
        log = (self.tmp / "logs" / f"{b}.log").read_text()
        self.assertEqual(log.count('"code": "batch_no_capacity"'), 4)
        self.assertIn("=== resubmit 3 of 3 after capacity refusal [batch_no_capacity] ===", log)
        self.assertFalse((self.tmp / "logs" / f"{c}.log").exists())

    def test_a_standalone_point_spends_the_one_named_count_and_stays_an_error(self):
        point = self.points[1]
        for count in (0, 1, 3):
            with self.subTest(count=count), mock.patch.object(
                batch_mod, "CAPACITY_RESUBMITS", count
            ):
                self.set_modes({point.corner_id: self.REFUSED})
                result = batch_mod.run_point(
                    self.tb, fake_pdk(), point, self.tmp / "work", klt=str(self.klt)
                )
                self.assertEqual(self.submits(point.corner_id), 1 + count)
                self.assertEqual(
                    (result.status, result.measurements, result.job_id), ("error", {}, "")
                )
                self.assertIn("[batch_no_capacity]", result.message)

    def test_no_other_failure_is_resubmitted(self):
        """A provisioning fault, an uncoded envelope, a run that printed no
        report (its bare stderr line naming capacity is not klt's coded
        refusal), an identity mismatch, a missing point and a missing
        measurement each end the point on its first submit, and the leg
        runs on to an ordinary result list."""
        b = self.ids[1]
        for mode, status, message in (
            ("diagnostic:batch_poll_timeout", "error", "no result from worker"),
            ("diagnostic:engine_failed", "error", "no result from worker"),
            ("jsoncode:batch_submit_failed", "error", "[batch_submit_failed]"),
            ("jsonerr", "error", f"no JSON report: {BATCH_FAULT}"),
            ("nojson", "error", "no JSON report: batch_no_capacity: fleet is full"),
            ("wrongcorner", "error", "identity mismatch"),
            ("missing", "error", "missing point"),
            ("failed", "error", "klt sim corner status 'error'"),
        ):
            with self.subTest(mode=mode):
                self.set_modes({b: mode})
                results = self.grid(jobs=2)
                self.assertEqual([self.submits(cid) for cid in self.ids], [1, 1, 1])
                self.assertEqual([r.status for r in results], ["ok", status, "ok"])
                self.assertIn(message, results[1].message)
                self.assertNotIn("resubmit", results[1].message)
        self.assertTrue(results[1].missing)

    def test_reclaimed_point_is_resumed_once_before_recording_the_leg(self):
        tb = per_rate_testbench(self)
        ids = self.cli_grid(tb)
        cid = ids[1]
        interrupted = "diagnostic:batch_job_interrupted"
        for answer, status, exit_code in (
            ("ok", "pass", cli_mod.EXIT_OK),
            (interrupted, "error", cli_mod.EXIT_SIM_ERROR),
        ):
            with self.subTest(answer=answer):
                self.set_modes({cid: [interrupted, answer]})
                run = batch_cli(self.klt, self.tmp / "scratch", tb, "--subset-reason", self.REASON)
                self.assertEqual([self.submits(i) for i in ids], [1, 2, 1, 1, 1, 1])
                self.assertEqual(run["code"], exit_code, run["err"])
                record = run["record"]
                self.assertEqual(record["status"], status)
                self.assertEqual(record["grid"]["points_ok"], 6 if answer == "ok" else 5)
                row = record["points"][1]
                self.assertEqual(row["batch_job_id"], f"job-{cid}-submit2")
                if answer == "ok":
                    self.assertEqual(row["measurements"], {"x": 1.0e-13})
                else:
                    self.assertIn("batch_job_interrupted", row["message"])
                    self.assertIn("no result from worker", row["message"])
                log = (run["stored_logs"] / row["log"]).read_text()
                first, second = [line for line in log.splitlines() if line.startswith("$ ")]
                self.assertNotIn("--resume", first)
                self.assertEqual(second, first + " --resume")
                self.assertIn(f'"job_id": "job-{cid}-submit1"', log)
                self.assertIn(f'"job_id": "job-{cid}-submit2"', log)

    def test_an_interruption_the_receipt_does_not_confirm_spends_no_resume(self):
        """The interruption report names another corner, or none: the resume
        is not spent on it, though a valid answer is waiting. The point keeps
        its first job id, its one-transcript log and the identity error."""
        tb = per_rate_testbench(self)
        ids = self.cli_grid(tb)
        cid = ids[1]
        requested = "process='tt', temperature_c=27.0"
        for echo, problem in (
            ("wrongcorner",
             f"identity mismatch: requested {requested}; "
             "report returned process='ss', temperature_c=125.0"),
            ("noidentity",
             "identity unverified: report corner names no process, temperature_c "
             f"(requested {requested})"),
        ):
            with self.subTest(echo=echo):
                self.set_modes({cid: [f"diagnostic:batch_job_interrupted:{echo}", "ok"]})
                run = batch_cli(self.klt, self.tmp / "scratch", tb, "--subset-reason", self.REASON)
                self.assertEqual([self.submits(i) for i in ids], [1] * 6)
                self.assertEqual(run["code"], cli_mod.EXIT_SIM_ERROR, run["err"])
                record = run["record"]
                self.assertEqual(record["status"], "error")
                self.assertEqual(record["grid"]["points_ok"], 5)
                row = record["points"][1]
                self.assertEqual(row["message"], f"no result from worker; {problem}")
                self.assertEqual(row["batch_job_id"], f"job-{cid}-submit1")
                self.assertEqual(row["measurements"], {})
                log = (run["stored_logs"] / row["log"]).read_text()
                [command] = [line for line in log.splitlines() if line.startswith("$ ")]
                self.assertNotIn("--resume", command)
                self.assertNotIn("=== resume", log)
                self.assertIn('"code": "batch_job_interrupted"', log)
                self.assertIn(f'"job_id": "job-{cid}-submit1"', log)

    def test_capacity_resubmits_and_interruption_resume_have_separate_bounds(self):
        cid = self.ids[1]
        interrupted = "diagnostic:batch_job_interrupted"
        self.set_modes({cid: [self.REFUSED, self.REFUSED, interrupted, self.REFUSED, interrupted]})
        results = self.grid()
        self.assertEqual([self.submits(i) for i in self.ids], [1, 5, 1])
        self.assertEqual([r.status for r in results], ["ok", "error", "ok"])
        self.assertIn("batch_job_interrupted", results[1].message)
        log = (self.tmp / "logs" / f"{cid}.log").read_text()
        commands = [line for line in log.splitlines() if line.startswith("$ ")]
        self.assertEqual(["--resume" in c for c in commands], [False, False, False, True, False])

    def test_a_stopped_leg_spends_no_further_submit_on_the_point_in_flight(self):
        """Two submits are in flight. The first point's resubmits run out
        while the second point's first submit is still waiting on the
        fleet; when that submit is refused too it is not resubmitted, and
        the third point is never submitted."""
        a, b, c = self.ids
        in_flight, stopped = threading.Event(), threading.Event()
        submits = {cid: 0 for cid in self.ids}
        envelope = {"schema_version": 1, "error": {
            "command": "sim", "message": BATCH_FAULT, "code": "batch_no_capacity"}}

        def fake_exec(request_path, out_dir, *, resume=False, klt=None):
            cid = Path(request_path).name[: -len(".request.json")]
            submits[cid] += 1
            if cid == a:
                # The first point gives up only once the second is in flight.
                self.assertTrue(in_flight.wait(timeout=10))
            if cid == b:
                in_flight.set()
                self.assertTrue(stopped.wait(timeout=10))
            return subprocess.CompletedProcess([], 1, "", json.dumps(envelope) + "\n"), ""

        def on_result(result):
            if result.point.corner_id == a:
                stopped.set()

        with mock.patch.object(batch_mod, "_exec_klt", side_effect=fake_exec):
            with self.assertRaises(batch_mod.CapacityRefused) as caught:
                self.grid(jobs=2, on_result=on_result)
        self.assertEqual(submits, {a: 4, b: 1, c: 0})
        self.assertIn(
            f"{a} [batch_no_capacity] after 3 resubmits; "
            f"{b} [batch_no_capacity] after 0 resubmits (limit 3, ",
            str(caught.exception),
        )
        self.assertIn(
            "0 of 3 points measured, 3 not measured "
            "(2 refused for capacity, 0 failed otherwise, 1 never submitted)",
            str(caught.exception),
        )

    def test_a_stopped_leg_exits_nonzero_and_writes_nothing(self):
        """The CLI on a leg whose second point is refused throughout: no
        record, netlist snapshot or artifact manifest, a non-zero exit, and
        a stderr message naming the refusal code and the point counts."""
        tb = per_rate_testbench(self)
        ids = self.cli_grid(tb)
        self.set_modes({ids[1]: self.REFUSED})
        run = batch_cli(
            self.klt, self.tmp / "scratch", tb, "-j", "1", "--subset-reason", self.REASON
        )
        self.assertEqual(run["code"], cli_mod.EXIT_SIM_ERROR, run["err"])
        self.assertIsNone(run["record"])
        self.assertFalse(run["snapshotted"])
        self.assertFalse(run["stored"])
        self.assertEqual([self.submits(cid) for cid in ids], [1, 4, 0, 0, 0, 0])
        self.assertIn(f"error: batch leg stopped on a fleet capacity refusal: {ids[1]} "
                      "[batch_no_capacity] after 3 resubmits", run["err"])
        self.assertIn(
            "1 of 6 points measured, 5 not measured "
            "(1 refused for capacity, 0 failed otherwise, 4 never submitted)",
            run["err"],
        )
        self.assertIn("nothing recorded", run["err"])
        self.assertNotIn("summary (", run["out"])
        self.assertNotIn("record    :", run["out"])
        # The refusal transcripts stay where the message says they are.
        [log] = (self.tmp / "scratch" / "stage").rglob(f"{ids[1]}.log")
        self.assertIn(str(log.parent), run["err"])
        self.assertEqual(log.read_text().count('"code": "batch_no_capacity"'), 4)

    def test_a_leg_that_recovers_records_every_point_and_stores_the_refusal(self):
        """The CLI on a leg whose second point is refused once: an ordinary
        record of six measured points, whose row cites the job that ran,
        and the log handed to the evidence store keeps the refused launch."""
        tb = per_rate_testbench(self)
        ids = self.cli_grid(tb)
        self.set_modes({ids[1]: [self.REFUSED, "ok"]})
        run = batch_cli(self.klt, self.tmp / "scratch", tb, "--subset-reason", self.REASON)
        self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
        self.assertEqual([self.submits(cid) for cid in ids], [1, 2, 1, 1, 1, 1])
        record = run["record"]
        self.assertEqual((record["grid"]["points"], record["grid"]["points_ok"]), (6, 6))
        row = record["points"][1]
        self.assertEqual(
            (row["corner_id"], row["status"], row["batch_job_id"]),
            (ids[1], "ok", f"job-{ids[1]}-submit2"),
        )
        self.assertTrue(run["snapshotted"])
        log = (run["stored_logs"] / row["log"]).read_text()
        self.assertIn('"code": "batch_no_capacity"', log)
        self.assertIn("=== resubmit 1 of 3 after capacity refusal [batch_no_capacity] ===", log)
        self.assertIn(f'"job_id": "job-{ids[1]}-submit2"', log)


class PerRateAnalysisSelectionTests(unittest.TestCase):
    """Issue #405: the batch request picks the analysis for the point's own
    rate through the same ``analyses_for_rate`` the local backend's deck
    uses -- a per-rate ``.tran`` window reaches both backends at once, and a
    rateless point stays on the default ``analyses``.
    """

    def setUp(self):
        self.tb = per_rate_testbench(self)

    def test_request_analysis_follows_the_point_rate(self):
        fast = batch_mod.build_request(
            self.tb, fake_pdk(), make_point(rate_mbps=742.5), "b.spice"
        )
        self.assertEqual(fast["analysis"], {"kind": "tran", "args": "2e-12 5e-9"})
        slow = batch_mod.build_request(
            self.tb, fake_pdk(), make_point(rate_mbps=270.0), "b.spice"
        )
        self.assertEqual(slow["analysis"], {"kind": "tran", "args": "2e-12 20e-9"})

    def test_rateless_point_runs_the_default_analysis(self):
        request = batch_mod.build_request(self.tb, fake_pdk(), make_point(), "b.spice")
        self.assertEqual(request["analysis"], {"kind": "tran", "args": "2e-12 20e-9"})

    def test_preflight_accepts_per_rate_windows_across_the_grid(self):
        # One analysis per request still holds when different rates map to
        # different windows, as long as every line agrees on its kind.
        prepared = batch_mod._preflight(
            self.tb, [make_point(rate_mbps=742.5), make_point(rate_mbps=270.0)]
        )
        self.assertEqual(
            dict(prepared.analyses),
            {742.5: ("tran", "2e-12 5e-9"), 270.0: ("tran", "2e-12 20e-9")},
        )


class DryRunPreflightTests(unittest.TestCase):
    """Issue #504: the ``--dry-run`` preview runs the submission's grid
    preflight.

    A bench whose default ``analyses`` lists two lines while its selected
    rate maps to one per-rate window used to preview cleanly -- the point
    builder reads only the selected rate's line -- and then fail on
    submission, whose preflight also reads the default list. Both modes now
    reject it before any request is printed or submitted, and a valid
    two-rate preview still prints each rate's own window.
    """

    def _cli(self, tb: tb_mod.Testbench, *extra: str):
        """The real CLI on ``tb``'s own directory: the PDK lookup stubbed and
        the per-point submitter replaced by a mock, so a grid that slipped
        past the preflight would show up as a submit call. Returns
        ``(code, stdout, stderr, submit_mock)``."""
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(
            cli_mod, "find_pdk", return_value=fake_pdk()
        ), mock.patch.object(batch_mod, "run_point") as submit, contextlib.redirect_stdout(
            out
        ), contextlib.redirect_stderr(err):
            code = cli_mod.main(
                [str(tb.directory), "--backend", "batch", "--no-write", "--quiet", *extra]
            )
        return code, out.getvalue(), err.getvalue(), submit

    def test_preview_rejects_a_two_analysis_default_before_printing_requests(self):
        tb = per_rate_testbench(self, analyses=[DEFAULT_TRAN_LINE, "op"])
        code, out, err, submit = self._cli(tb, "--dry-run", "--rates", "742.5")
        self.assertEqual(code, cli_mod.EXIT_ENVIRONMENT)
        self.assertIn("exactly one analysis", err)
        self.assertNotIn("# point ", out)
        submit.assert_not_called()

    def test_submission_rejects_the_same_grid_before_submitting(self):
        tb = per_rate_testbench(self, analyses=[DEFAULT_TRAN_LINE, "op"])
        code, out, err, submit = self._cli(tb, "--rates", "742.5")
        self.assertEqual(code, cli_mod.EXIT_SIM_ERROR)
        self.assertIn("exactly one analysis", err)
        self.assertNotIn("# point ", out)
        submit.assert_not_called()

    def test_valid_two_rate_preview_emits_each_rate_window(self):
        tb = per_rate_testbench(self)
        code, out, _, submit = self._cli(tb, "--dry-run", "--corners", "tt", "--temps", "27")
        self.assertEqual(code, cli_mod.EXIT_OK)
        grid = corners_mod.build_grid(
            [corners_mod.CORNERS["tt"]],
            [27.0],
            corners_mod.supply_points(tb.nominal_supply_v, tb.supply_tolerance),
            list(tb.rates_mbps),
        )
        # The preflight changed nothing about what a valid preview prints.
        self.assertEqual(out, batch_mod.dry_run_text(tb, fake_pdk(), grid))
        chunks = out.split("# point ")[1:]
        self.assertEqual(len(chunks), len(grid))
        seen_rates = set()
        for point, chunk in zip(grid, chunks):
            request = json.loads(chunk.split("\n", 1)[1])
            line = SHORT_TRAN_LINE if point.rate_mbps == 742.5 else DEFAULT_TRAN_LINE
            kind, args = line.split(None, 1)
            self.assertEqual(request["analysis"], {"kind": kind, "args": args})
            seen_rates.add(point.rate_mbps)
        self.assertEqual(seen_rates, {742.5, 270.0})
        submit.assert_not_called()


class SolverMethodGridTests(unittest.TestCase):
    """Issue #796: ``--solver-method`` reaches every point's batch body
    through the grid's one ``_prepare_options``; the ``klt sim`` request
    carries no method, because it rides in the body."""

    TRANSIENT = {
        "rates_mbps": [742.5],
        "transient": {"tstep_s": 2e-12, "tstop_s": 5e-9},
        "analyses": [SHORT_TRAN_LINE],
    }

    def _bench(self, solver_method: str | None = None) -> tb_mod.Testbench:
        plain = dut_testbench(self, **self.TRANSIENT)[0]
        if solver_method is None:
            return plain
        return tb_mod.load(plain.directory, solver_method=solver_method)

    def _grid(self, tb: tb_mod.Testbench, workdir: Path) -> tuple[list, list[dict]]:
        points = [make_point(temp_c=t, rate_mbps=742.5) for t in (-40.0, 125.0)]
        with stubbed_submit() as requests:
            results = batch_mod.run_grid(tb, fake_pdk(), points, workdir, jobs=2)
        return results, requests

    def test_every_point_body_carries_the_method_once_and_no_request_does(self):
        tb = self._bench("gear")
        workdir = make_temp_dir(self)
        results, requests = self._grid(tb, workdir)
        self.assertEqual([r.status for r in results], ["ok", "ok"])
        for result in results:
            with self.subTest(corner=result.point.corner_id):
                body = (workdir / f"{result.point.corner_id}.body.spice").read_text()
                self.assertEqual(
                    [ln for ln in body.splitlines() if ln.startswith(".options method=")],
                    [".options method=gear"],
                )
                # The grid's bodies are what the standalone composer renders.
                self.assertEqual(
                    body, batch_mod.compose_body(tb, fake_pdk(), result.point)
                )
        self.assertEqual(len(requests), len(results))
        for request in requests:
            self.assertNotIn("method", json.dumps(request))

    def test_a_flag_free_grid_writes_no_method_line(self):
        workdir = make_temp_dir(self)
        results, _ = self._grid(self._bench(), workdir)
        for result in results:
            body = (workdir / f"{result.point.corner_id}.body.spice").read_text()
            self.assertNotIn(".options method=", body)
            self.assertIn(".options noinit", body)


class GridPreflightParseTests(unittest.TestCase):
    """Issue #584: the grid preflight parses the default analysis and each
    distinct rate's analysis once, not once per point.

    A point's analysis is selected by its rate alone (``analyses_for_rate``),
    so every temperature, process and supply point of one rate repeated the
    same parse. The validation set and its order stay the per-point
    preflight's: the rates come from the grid in first-seen order, rateless
    points included, and an override the grid does not select is never read.
    ``SLOW_TRAN_LINE`` is a second per-rate window, valid for 270.0 Mbps and
    distinct from the default line, so the parser's inputs tell the three
    rates apart.

    Issue #665 keeps what those parses produced. The preflight used to reduce
    them to a kind set and drop the arguments, and the point request builder
    parsed its rate's line again: 93 parses for the 90-point eye-mask grid,
    in each path. It now returns each rate's ``(kind, args)`` keyed by the
    rate that selects it, beside the shared measurements, and the grid paths
    hand every point its rate's entry. The default is still parsed once, for
    validation; only a rate's own parse is handed out, and a rateless
    point's rate ``None`` is the rate that selects the default line.

    Issue #718 keeps the default's parse for every rate that selects the
    default lines -- a rateless point, an unmapped rate, an override whose
    text is the default's own -- instead of handing the parser that same
    list again (two such fallbacks needed three calls). The comparison is by
    value, so identical text reuses the tuple the default validation already
    produced; a window with different text is still parsed once, and the
    default is still parsed first, for validation, whatever the grid holds.
    """

    SLOW_TRAN_LINE = "tran 2e-12 20e-9 0 40e-12"

    def parsed(
        self, tb: tb_mod.Testbench, points: list[corners_mod.PvtPoint]
    ) -> list[tuple[str, ...]]:
        """Run the preflight on ``points``; the analysis lists the parser
        was given, in call order."""
        with parsed_lists() as seen:
            batch_mod._preflight(tb, points)
        return seen

    def mixed_kind_tb(self) -> tb_mod.Testbench:
        """The per-rate fixture with 742.5 Mbps mapped to an ``op`` line.

        No manifest can declare it: ``validate_transient`` insists every
        per-rate window is a ``tran`` line. So it is derived in memory.
        """
        return dataclasses.replace(per_rate_testbench(self), analyses_by_rate={742.5: "op"})

    def test_each_distinct_rate_is_parsed_once_in_first_seen_order(self):
        tb = per_rate_testbench(
            self, analyses_by_rate={"742.5": SHORT_TRAN_LINE, "270.0": self.SLOW_TRAN_LINE}
        )
        grid = [
            make_point(temp_c=temp, rate_mbps=rate)
            for temp in (-40.0, 27.0, 125.0)
            for rate in (742.5, None, 270.0)
        ]
        # The rateless points select the default's own lines, so the default
        # is parsed once and only the two overrides add a parse.
        self.assertEqual(
            self.parsed(tb, grid), [tb.analyses, (SHORT_TRAN_LINE,), (self.SLOW_TRAN_LINE,)]
        )

    def test_each_rate_is_handed_the_analysis_its_own_line_parsed_to(self):
        tb = per_rate_testbench(
            self, analyses_by_rate={"742.5": SHORT_TRAN_LINE, "270.0": self.SLOW_TRAN_LINE}
        )
        grid = [
            make_point(temp_c=temp, rate_mbps=rate)
            for temp in (-40.0, 27.0)
            for rate in (742.5, None, 270.0, 742.5)
        ]
        prepared = batch_mod._preflight(tb, grid)
        # Keyed by the rate alone, in first-seen order; the rateless points
        # take the default line's parse.
        self.assertEqual(
            dict(prepared.analyses),
            {
                742.5: ("tran", "2e-12 5e-9"),
                None: ("tran", "2e-12 20e-9"),
                270.0: ("tran", "2e-12 20e-9 0 40e-12"),
            },
        )
        self.assertEqual(list(prepared.analyses), [742.5, None, 270.0])

    def test_committed_eye_mask_grid_parses_the_default_and_the_one_distinct_window(self):
        tb = tb_mod.load(SIM_DIR / "cml-driver-eye-mask")
        grid = _bench_grid(tb)
        rates = dict.fromkeys(p.rate_mbps for p in grid)
        self.assertEqual(list(rates), [742.5, 270.0])
        self.assertGreater(len(grid), len(rates))
        # The 270.0 Mbps window is an explicit override whose text is the
        # default's own, so it reuses the default's parse; only 742.5 Mbps,
        # whose window differs, adds one.
        self.assertEqual(tb.analyses_for_rate(270.0), tb.analyses)
        self.assertNotEqual(tb.analyses_for_rate(742.5), tb.analyses)
        self.assertEqual(self.parsed(tb, grid), [tb.analyses, tb.analyses_for_rate(742.5)])
        self.assertEqual(
            dict(batch_mod._preflight(tb, grid).analyses),
            {
                742.5: ("tran", "20e-12 205e-9 0 40e-12"),
                270.0: ("tran", "20e-12 560e-9 0 40e-12"),
            },
        )

    def test_override_with_the_default_text_takes_the_default_parse(self):
        # Compared by value: the committed eye-mask 270.0 Mbps window is an
        # explicit override equal to the default text, so its rate-keyed
        # entry is the very tuple the default validation parsed -- the same
        # object a rateless point's ``None`` rate is handed -- while the
        # 742.5 Mbps window, which differs, keeps a parse of its own.
        tb = tb_mod.load(SIM_DIR / "cml-driver-eye-mask")
        self.assertEqual(tb.analyses_for_rate(270.0), tb.analyses)
        self.assertEqual(
            self.parsed(
                tb,
                [
                    make_point(rate_mbps=742.5),
                    make_point(rate_mbps=270.0),
                    make_point(),
                ],
            ),
            [tb.analyses, tb.analyses_for_rate(742.5)],
        )
        prepared = batch_mod._preflight(
            tb, [make_point(rate_mbps=742.5), make_point(rate_mbps=270.0), make_point()]
        )
        self.assertEqual(
            dict(prepared.analyses),
            {
                742.5: ("tran", "20e-12 205e-9 0 40e-12"),
                270.0: ("tran", "20e-12 560e-9 0 40e-12"),
                None: ("tran", "20e-12 560e-9 0 40e-12"),
            },
        )
        self.assertIs(prepared.analyses[270.0], prepared.analyses[None])
        self.assertIsNot(prepared.analyses[742.5], prepared.analyses[None])

    def test_empty_grid_parses_the_default_once(self):
        tb = per_rate_testbench(self, measure={"x": "TRIG v(x) val=1 rise=1"})
        self.assertEqual(self.parsed(tb, []), [tb.analyses])
        prepared = batch_mod._preflight(tb, [])
        # No rate to hand an analysis to, but the rendering is still validated
        # for the default's kind.
        self.assertEqual(dict(prepared.analyses), {})
        self.assertEqual(
            prepared.measurements,
            ({"name": "x", "spice": ".meas tran x TRIG v(x) val=1 rise=1"},),
        )

    def test_selected_mixed_kind_override_is_refused_by_preview_and_submission(self):
        tb = self.mixed_kind_tb()
        grid = [make_point(rate_mbps=742.5), make_point(rate_mbps=270.0)]
        with self.assertRaises(batch_mod.BatchError) as caught:
            batch_mod.dry_run_text(tb, fake_pdk(), grid)
        self.assertIn("must run one analysis kind across all its points", str(caught.exception))
        self.assertIn("got ['op', 'tran']", str(caught.exception))
        with mock.patch.object(batch_mod, "run_point") as submit:
            self.assertRaises(
                batch_mod.BatchError, batch_mod.run_grid, tb, fake_pdk(), grid, make_temp_dir(self)
            )
        submit.assert_not_called()

    def test_override_outside_the_selected_grid_is_never_parsed(self):
        tb = self.mixed_kind_tb()
        grid = [make_point(temp_c=temp, rate_mbps=270.0) for temp in (-40.0, 27.0, 125.0)]
        grid.append(make_point())
        # One parse serves both default fallbacks -- the unmapped 270.0 and
        # the rateless point -- which took one each before.
        self.assertEqual(self.parsed(tb, grid), [tb.analyses])
        # The ``op`` override at 742.5 is never parsed, so it is not prepared.
        prepared = batch_mod._preflight(tb, grid)
        self.assertEqual(
            dict(prepared.analyses),
            {270.0: ("tran", "2e-12 20e-9"), None: ("tran", "2e-12 20e-9")},
        )
        self.assertIs(prepared.analyses[270.0], prepared.analyses[None])


class GridMeasurementReuseTests(unittest.TestCase):
    """Issue #610: a batch grid renders its measurements once, in the grid
    preflight, and every point request takes that rendering. Issue #665: the
    same for the analysis the preflight parsed -- every point request takes
    its rate's ``(kind, args)`` instead of parsing the line again. Issue #690:
    the preview and the submission render each point's request through one
    helper, which names the body file the submission writes.

    The preview and the submission each refuse a grid whose analyses
    disagree on their kind, so the one rendering the preflight validated
    serves every point, and each rate's parsed analysis is the one the
    preflight validated, while each request still carries its own rate's
    analysis arguments (a per-rate ``.tran`` window). The preflight used to
    discard both and every point derived them again: 91 renders and 93
    parses for the 90-point eye-mask grid, in each path. A standalone point
    request, handed no prepared input, still renders and parses its own.
    Issue #718 removes the last repeated parse: the eye-mask 270.0 Mbps
    override repeats the default text, so its rate takes the default's
    parse and the grid parses the default and one window (two, was three).
    """

    def setUp(self):
        self.tb = tb_mod.load(SIM_DIR / "cml-driver-eye-mask")
        self.grid = _bench_grid(self.tb)
        self.rates = list(dict.fromkeys(p.rate_mbps for p in self.grid))

    @contextlib.contextmanager
    def rendered_kinds(self):
        """Record the analysis kind of every measurement rendering made
        inside the block."""
        seen = []
        render = batch_mod._measurements

        def spy(tb, kind):
            seen.append(kind)
            return render(tb, kind)

        with mock.patch.object(batch_mod, "_measurements", spy):
            yield seen

    def standalone_requests(self) -> dict[str, str]:
        """Each point's request JSON as a standalone ``build_request`` renders
        it: the reference both grid paths must reproduce, byte for byte."""
        return {
            p.corner_id: json.dumps(
                batch_mod.build_request(
                    self.tb, fake_pdk(), p, f"{p.corner_id}.body.spice",
                    stage_model_inputs=True,
                ),
                indent=2,
            )
            for p in self.grid
        }

    def test_preview_prepares_once_and_prints_each_standalone_request(self):
        self.assertEqual(self.rates, [742.5, 270.0])
        expected = self.standalone_requests()
        with (
            self.rendered_kinds() as seen,
            parsed_lists() as parsed,
            mock.patch.object(batch_mod, "_prepare_options") as options,
            mock.patch.object(batch_mod, "compose_body") as compose,
            mock.patch.object(batch_mod, "write_point_files") as write,
        ):
            text = batch_mod.dry_run_text(
                self.tb, fake_pdk(), self.grid, stage_model_inputs=True
            )
        options.assert_not_called()
        compose.assert_not_called()
        write.assert_not_called()
        self.assertEqual(seen, ["tran"])
        # The preflight's default and the one window that differs from it
        # (the 270.0 Mbps override repeats the default text, issue #718); the
        # 90 points parse nothing themselves (93 before), and each still
        # prints its rate's window.
        self.assertEqual(parsed, [self.tb.analyses, self.tb.analyses_for_rate(742.5)])
        self.assertEqual(
            text, "".join(f"# point {cid}\n{body}\n" for cid, body in expected.items())
        )
        # Still a request per point under its own heading, each naming the
        # body file the submission writes -- composed by nobody here.
        self.assertEqual(text.count("# point "), len(self.grid))
        self.assertEqual(self.preview_sections(text), expected)
        self.assertEqual(self.preview_netlist_names(text), self.body_names())

    def body_names(self) -> dict[str, str]:
        """The body file basename each point's request names."""
        return {p.corner_id: batch_mod._body_name(p) for p in self.grid}

    def preview_sections(self, text: str) -> dict[str, str]:
        """Each preview section's request JSON, keyed by its point."""
        out = {}
        for chunk in text.split("# point ")[1:]:
            cid, _, body = chunk.partition("\n")
            out[cid] = body.removesuffix("\n")
        return out

    def preview_netlist_names(self, text: str) -> dict[str, str]:
        """Each preview section's ``netlist`` field, keyed by its point."""
        return {
            cid: json.loads(body)["netlist"] for cid, body in self.preview_sections(text).items()
        }

    def test_submission_prepares_once_and_writes_each_standalone_request(self):
        self.assertEqual(self.rates, [742.5, 270.0])
        expected = self.standalone_requests()
        workdir = make_temp_dir(self) / "work"
        with (
            stubbed_submit() as submitted,
            self.rendered_kinds() as seen,
            parsed_lists() as parsed,
        ):
            results = batch_mod.run_grid(
                self.tb, fake_pdk(), self.grid, workdir,
                jobs=2, klt="/fake/klt", stage_model_inputs=True,
            )
        self.assertEqual(seen, ["tran"])
        self.assertEqual(parsed, [self.tb.analyses, self.tb.analyses_for_rate(742.5)])
        self.assertEqual([r.status for r in results], ["ok"] * len(self.grid))
        self.assertEqual(len(submitted), len(self.grid))
        on_disk = {
            p.corner_id: (workdir / f"{p.corner_id}.request.json").read_text()
            for p in self.grid
        }
        self.assertEqual(on_disk, {cid: body + "\n" for cid, body in expected.items()})
        self.assert_each_request_names_its_own_body(workdir)

    def assert_each_request_names_its_own_body(self, workdir: Path) -> None:
        """Every written request's ``netlist`` is a bare basename that
        resolves, beside the request, to the body composed for its point."""
        names = self.body_names()
        for point in self.grid:
            request = json.loads((workdir / f"{point.corner_id}.request.json").read_text())
            netlist = request["netlist"]
            self.assertEqual(netlist, names[point.corner_id])
            self.assertEqual(Path(netlist).name, netlist)
            written = workdir / netlist
            self.assertTrue(written.is_file(), f"{netlist} missing beside its request")
            self.assertEqual(
                written.read_text(), batch_mod.compose_body(self.tb, fake_pdk(), point)
            )

    def test_preview_names_the_bodies_the_submission_writes(self):
        # The preview composes nothing, so its ``netlist`` names are a
        # promise; the submission keeps it, file for file, and each request
        # file holds exactly the preview's own section.
        text = batch_mod.dry_run_text(self.tb, fake_pdk(), self.grid, stage_model_inputs=True)
        workdir = make_temp_dir(self) / "work"
        with stubbed_submit():
            results = batch_mod.run_grid(
                self.tb, fake_pdk(), self.grid, workdir, jobs=2, klt="/fake/klt",
                stage_model_inputs=True,
            )
        self.assertEqual([r.status for r in results], ["ok"] * len(self.grid))
        self.assertEqual(self.preview_netlist_names(text), self.body_names())
        self.assert_each_request_names_its_own_body(workdir)
        for cid, body in self.preview_sections(text).items():
            self.assertEqual((workdir / f"{cid}.request.json").read_text(), body + "\n")

    def test_shared_inputs_leave_each_rate_its_own_analysis(self):
        tb = per_rate_testbench(self)
        fast, slow = make_point(rate_mbps=742.5), make_point(rate_mbps=270.0)
        prepared = batch_mod._preflight(tb, [fast, slow])
        requests = [
            batch_mod.build_request(
                tb, fake_pdk(), p, "b.spice",
                measurements=prepared.measurements, analysis=prepared.analyses[p.rate_mbps],
            )
            for p in (fast, slow)
        ]
        self.assertEqual(
            [r["analysis"]["args"] for r in requests], ["2e-12 5e-9", "2e-12 20e-9"]
        )
        self.assertEqual(
            dict(prepared.analyses),
            {742.5: ("tran", "2e-12 5e-9"), 270.0: ("tran", "2e-12 20e-9")},
        )
        self.assertEqual(prepared.measurements, tuple(batch_mod._measurements(tb, "tran")))
        self.assertEqual([r["measurements"] for r in requests], [list(prepared.measurements)] * 2)

    def test_rateless_and_unmapped_rates_take_the_default_through_the_grid(self):
        # A rate with no override and a rateless point both select the default
        # line; through the grid path that is still what their requests carry.
        tb = per_rate_testbench(self)
        rates = (742.5, None, 270.0, 135.0)
        grid = [
            make_point(temp_c=temp, rate_mbps=rate)
            for temp in (-40.0, 27.0)
            for rate in rates + rates[:1]
        ]
        with parsed_lists() as parsed:
            text = batch_mod.dry_run_text(tb, fake_pdk(), grid)
        # Only 742.5 Mbps, the one mapped rate, has a window of its own; the
        # default is parsed once for the points of the other three rates.
        self.assertEqual(parsed, [tb.analyses, tb.analyses_for_rate(742.5)])
        chunks = text.split("# point ")[1:]
        self.assertEqual(len(chunks), len(grid))
        for point, chunk in zip(grid, chunks):
            standalone = batch_mod.build_request(
                tb, fake_pdk(), point, f"{point.corner_id}.body.spice"
            )
            self.assertEqual(json.loads(chunk.split("\n", 1)[1]), standalone)

    def test_prepared_inputs_are_read_only_and_local_to_one_grid(self):
        preflight = batch_mod._preflight
        build_request = batch_mod.build_request
        prepared = before_workers = None
        requests = []
        handed = []

        def capture_preflight(tb, points):
            nonlocal prepared, before_workers
            prepared = preflight(tb, points)
            before_workers = (copy.deepcopy(prepared.measurements), dict(prepared.analyses))
            return prepared

        def capture_request(
            tb, pdk, point, netlist_name, *args, measurements, analysis, **kwargs
        ):
            self.assertIs(measurements, prepared.measurements)
            self.assertIs(analysis, prepared.analyses[point.rate_mbps])
            handed.append(analysis)
            request = build_request(
                tb, pdk, point, netlist_name, *args,
                measurements=measurements, analysis=analysis, **kwargs,
            )
            requests.append(request)
            return request

        with (
            stubbed_submit(),
            mock.patch.object(batch_mod, "_preflight", capture_preflight),
            mock.patch.object(batch_mod, "build_request", capture_request),
        ):
            batch_mod.run_grid(
                self.tb, fake_pdk(), self.grid, make_temp_dir(self) / "work", klt="/fake/klt"
            )
        self.assertEqual((prepared.measurements, dict(prepared.analyses)), before_workers)
        self.assertEqual(len(requests), len(self.grid))
        self.assertEqual(len({id(r["measurements"]) for r in requests}), len(requests))
        # Two rates, so two prepared analyses -- the preflight's own objects,
        # one per rate, not a parse per point.
        self.assertEqual(len({id(a) for a in handed}), len(self.rates))
        self.assertEqual(set(map(id, handed)), {id(a) for a in prepared.analyses.values()})
        # And nothing a worker could rebind: a frozen result, a tuple
        # rendering and a read-only rate map.
        with self.assertRaises(dataclasses.FrozenInstanceError):
            prepared.measurements = ()
        with self.assertRaises(TypeError):
            prepared.analyses[742.5] = ("op", "")
        # Built per grid, never cached: the next grid gets its own.
        other = batch_mod._preflight(self.tb, [make_point(rate_mbps=270.0)])
        self.assertIsNot(other, prepared)
        self.assertEqual(dict(other.analyses), {270.0: ("tran", "20e-12 560e-9 0 40e-12")})
        self.assertEqual((prepared.measurements, dict(prepared.analyses)), before_workers)

    def test_standalone_point_submission_renders_its_own_measurements(self):
        point = self.grid[1]
        workdir = make_temp_dir(self)
        with stubbed_submit() as _, self.rendered_kinds() as seen:
            result = batch_mod.run_point(
                self.tb, fake_pdk(), point, workdir, klt="/fake/klt", stage_model_inputs=True
            )
        self.assertEqual(seen, ["tran"])
        self.assertEqual(result.status, "ok")
        self.assertEqual(
            (workdir / f"{point.corner_id}.request.json").read_text(),
            self.standalone_requests()[point.corner_id] + "\n",
        )

    def test_standalone_point_request_still_parses_its_own_analysis(self):
        point = self.grid[1]
        line = self.tb.analyses_for_rate(point.rate_mbps)
        with stubbed_submit(), parsed_lists() as parsed:
            batch_mod.build_request(self.tb, fake_pdk(), point, "b.spice")
            result = batch_mod.run_point(
                self.tb, fake_pdk(), point, make_temp_dir(self), klt="/fake/klt"
            )
        self.assertEqual(result.status, "ok")
        self.assertEqual(parsed, [line, line])
        # Which still refuses a default of two lines, as the preflight does.
        two_lines = per_rate_testbench(self, analyses=[DEFAULT_TRAN_LINE, "op"])
        with parsed_lists() as parsed, self.assertRaisesRegex(
            batch_mod.BatchError, "exactly one analysis"
        ):
            batch_mod.build_request(two_lines, fake_pdk(), make_point(), "b.spice")
        self.assertEqual(parsed, [two_lines.analyses])

    def test_standalone_point_request_still_validates_its_measurements(self):
        tb = dataclasses.replace(per_rate_testbench(self), measure={"9bad": "v(x)"})
        with self.assertRaisesRegex(batch_mod.BatchError, "not a valid klt sim name"):
            batch_mod.build_request(tb, fake_pdk(), make_point(), "b.spice")

    def test_grid_paths_still_refuse_inexpressible_measurements(self):
        grid = [make_point(rate_mbps=742.5), make_point(rate_mbps=270.0)]
        for case, measure, message in (
            ("invalid name", {"9bad": "v(x)"}, "not a valid klt sim name"),
            ("multiline expression", {"x": "v(x)\n+v(y)"}, "must be one line"),
        ):
            with self.subTest(case=case):
                tb = dataclasses.replace(per_rate_testbench(self), measure=measure)
                with self.assertRaisesRegex(batch_mod.BatchError, message):
                    batch_mod.dry_run_text(tb, fake_pdk(), grid)
                with mock.patch.object(batch_mod, "run_point") as submit:
                    with self.assertRaisesRegex(batch_mod.BatchError, message):
                        batch_mod.run_grid(tb, fake_pdk(), grid, make_temp_dir(self))
                submit.assert_not_called()


EYE_DERIVED = frozenset({"dj_ui_c0", "dj_ui_c1", "dj_ui_c2", "dj_ui_cmis"})
"""The eye bench's derived measurements: formulas whose ``m_`` references
are all raw ``TRIG``/``TARG`` card results, so each is a ``.meas ... PARAM``
card rather than a control-block expression (which cannot read a card).

The UI-normalised ``trise_ui_*``/``tfall_ui_*`` were six more of these until
issue #827: they now read the level-relative transition time and the UI
between the same two edges' reference crossings, both expressions (a card's
``VAL=`` cannot take a measured level), so they are ``expr`` entries."""

#: The eye bench's row-5 ratios, each over two expression results.
EYE_ROW5 = {
    f"t{edge}_ui_{pad}": f"t{edge}_{pad}/ui_tr"
    for pad in ("c0", "c1", "c2")
    for edge in ("rise", "fall")
}

#: The eye bench's ``dj_ui_<pad>`` formula over the raw ``spa_*``/``spb_*``
#: card results, with its ``m_`` prefixes stripped as a ``PARAM`` card reads
#: them; ``{0}`` is the pad suffix (``c0``, ``c1``, ``c2``, ``cmis``).
DJ_FORMULA = (
    "(max(max(spa_{0}-spa_in,spb_{0}-spb_in),0)"
    "-min(min(spa_{0}-spa_in,spb_{0}-spb_in),0))/ui_ref"
)


def _card(entry: dict) -> tuple[str, str]:
    """``(name, text)`` of one measurement entry -- its card or expression
    -- without the ``limits`` tagged onto it."""
    return entry["name"], entry.get("spice") if "spice" in entry else entry["expr"]


def _forms(measurements: list[dict]) -> tuple[list[dict], list[dict], list[dict]]:
    """``(raw cards, PARAM cards, exprs)`` of a measurements list, in order."""
    spice = [m for m in measurements if "spice" in m]
    return (
        [m for m in spice if " PARAM='" not in m["spice"]],
        [m for m in spice if " PARAM='" in m["spice"]],
        [m for m in measurements if "expr" in m],
    )


class MeasurementTranslationTests(unittest.TestCase):
    """Issue #406: a per-point request's measurements come from the shared
    translator -- ``harness.klt_envelope.translate_measurements`` then
    ``tag_measurements`` -- so they take the three forms ``klt sim`` can
    evaluate (raw ``.meas`` cards, ``PARAM`` cards over raw-card results,
    dependency-ordered ``expr`` entries) and each carries the ``limits`` of
    its ``checks`` entry.

    ``batch._measurements`` used to emit every non-``TRIG`` entry as an
    ``expr``. A control-block expression cannot read a ``.meas`` card's
    result, so the eye bench's UI-normalised formulas over card results
    (``dj_ui_*``, ``EYE_DERIVED``; then also ``trise_ui_*``/``tfall_ui_*``)
    produced no value at any point (10 of 52 errors), and with no ``limits``
    a completed spec failure came back ungraded.
    """

    def setUp(self):
        self.eye = tb_mod.load(SIM_DIR / "cml-driver-eye")
        self.point = make_point(rate_mbps=742.5)

    def measurements(self, tb=None, point=None) -> list[dict]:
        return batch_mod.build_request(
            tb or self.eye, fake_pdk(), point or self.point, "b.spice"
        )["measurements"]

    def test_eye_request_carries_raw_then_param_then_expr_forms(self):
        measurements = self.measurements()
        raw, params, exprs = _forms(measurements)
        names = [m["name"] for m in measurements]
        self.assertCountEqual(names, list(self.eye.measure))
        self.assertEqual(len(names), len(set(names)), "no name renamed or duplicated")
        self.assertEqual(measurements, raw + params + exprs)
        self.assertEqual((len(raw), len(params), len(exprs)), (17, 4, 80))
        self.assertEqual(
            _card(raw[0]),
            ("ui_ref", ".meas tran ui_ref TRIG v(inref) VAL=0 FALL=1 TARG v(inref) VAL=0 RISE=1"),
        )
        self.assertNotIn("limits", raw[0])
        self.assertEqual({p["name"] for p in params}, set(EYE_DERIVED))
        self.assertEqual(
            sorted(_card(p) for p in params),
            sorted(
                (name, f".meas tran {name} PARAM='{formula}'")
                for name, formula in (
                    ("dj_ui_c0", DJ_FORMULA.format("c0")), ("dj_ui_c1", DJ_FORMULA.format("c1")),
                    ("dj_ui_c2", DJ_FORMULA.format("c2")), ("dj_ui_cmis", DJ_FORMULA.format("cmis")),
                )
            ),
        )
        self.assertEqual({e["name"] for e in exprs},
                         set(self.eye.measure) - {m["name"] for m in raw} - EYE_DERIVED)
        self.assertIn(
            ("swing_c0", "vecmax(v(outp_c0)*v(winc))-vecmin(v(outp_c0)+10*(1-v(winc)))"),
            [(_card(e)) for e in exprs],
        )
        position = {e["name"]: i for i, e in enumerate(exprs)}
        for name, formula in EYE_ROW5.items():
            self.assertIn((name, formula), [(_card(e)) for e in exprs])
            for operand in formula.split("/"):
                self.assertLess(position[operand], position[name], f"{name} before its input {operand}")
        for entry in measurements:
            text = entry.get("spice") or entry["expr"]
            self.assertIsNone(re.search(r"\bm_[A-Za-z_]", text), entry["name"])

    def test_eye_mask_expressions_reference_bare_names_after_dependencies(self):
        """The eye-mask chains ``one_min_*``/``zero_max_*`` -> ``height_*`` ->
        ``eyeh_max_*`` and ``one_min_*``/``zero_max_*`` -> ``eyemask_margin_*``
        are ``expr`` over ``expr``: bare names, every input emitted first. The
        margin reads the per-bin rails directly, never a per-bin height, so one
        window's box keeps a single vertical position across its whole width."""
        tb = tb_mod.load(SIM_DIR / "cml-driver-eye-mask")
        measurements = self.measurements(tb)
        self.assertCountEqual([m["name"] for m in measurements], list(tb.measure))
        position = {m["name"]: i for i, m in enumerate(measurements)}
        exprs = {m["name"]: m["expr"] for m in measurements if "expr" in m}
        self.assertEqual(_forms(measurements)[1], [], "no PARAM cards on this bench")
        self.assertEqual(len(exprs), 78)
        self.assertEqual({e["name"] for e in _forms(measurements)[0]}, {"ui_ref"})
        leaves = {n for n in exprs if n.startswith(("one_min_", "zero_max_"))}
        heights = {n for n in exprs if n.startswith("height_")}
        chains = {n for n in exprs if n.startswith(("eyeh_max_", "eyemask_margin_"))}
        self.assertEqual((len(leaves), len(heights), len(chains)), (48, 24, 6))
        name_ref = re.compile(r"\b(one_min|zero_max|height)_(c[0-2])_(\d)\b")
        for name, expr in exprs.items():
            self.assertIsNone(re.search(r"\bm_", expr), name)
            refs = set(name_ref.findall(expr))
            if name in leaves:
                self.assertEqual(refs, set(), name)
            elif name in heights:
                _, load, bin_ = name.split("_")
                self.assertEqual(refs, {("one_min", load, bin_), ("zero_max", load, bin_)}, name)
            elif name in chains:
                prefix = "height" if name.startswith("eyeh_max_") else "one_min"
                kinds = {prefix} if prefix == "height" else {"one_min", "zero_max"}
                self.assertEqual({kind for kind, _, _ in refs}, kinds, name)
                self.assertEqual(len(refs), 8 * len(kinds), name)
            else:
                self.fail(f"unexpected eye-mask expr {name}")
            for ref in refs:
                self.assertLess(position["_".join(ref)], position[name], f"{name} before its input {ref}")
        self.assertEqual(exprs["height_c0_3"], "one_min_c0_3-zero_max_c0_3")
        self.assertEqual(
            exprs["eyemask_margin_c0"],
            "max(max((min(min(min(min(min(one_min_c0_0,one_min_c0_1),one_min_c0_2),one_min_c0_3),one_min_c0_4),"
            "one_min_c0_5)-max(max(max(max(max(zero_max_c0_0,zero_max_c0_1),zero_max_c0_2),zero_max_c0_3),"
            "zero_max_c0_4),zero_max_c0_5)),(min(min(min(min(min(one_min_c0_1,one_min_c0_2),one_min_c0_3),"
            "one_min_c0_4),one_min_c0_5),one_min_c0_6)-max(max(max(max(max(zero_max_c0_1,zero_max_c0_2),"
            "zero_max_c0_3),zero_max_c0_4),zero_max_c0_5),zero_max_c0_6))),(min(min(min(min(min("
            "one_min_c0_2,one_min_c0_3),one_min_c0_4),one_min_c0_5),one_min_c0_6),one_min_c0_7)-"
            "max(max(max(max(max(zero_max_c0_2,zero_max_c0_3),zero_max_c0_4),zero_max_c0_5),"
            "zero_max_c0_6),zero_max_c0_7)))",
        )

    def test_limits_come_from_min_max_checks_only(self):
        measurements = self.measurements()
        by_name = {m["name"]: m for m in measurements}
        self.assertEqual(by_name["swing_c0"]["limits"], {"min": 0.4, "max": 0.6})
        self.assertEqual(by_name["dj_ui_c0"]["limits"], {"max": 0.15})
        self.assertEqual(by_name["trise_ui_c0"]["limits"], {"min": 0.0, "max": 0.2})
        self.assertEqual(by_name["xbrk_c0"]["limits"], {"min": 0.0, "max": 2.1e-11})
        self.assertEqual(by_name["lvspan_c0"]["limits"], {"max": 1e-3})
        self.assertEqual(by_name["itail_dc"]["limits"], {"min": 8e-3, "max": 12e-3})
        self.assertNotIn("limits", by_name["ui_ref"])
        self.assertNotIn("limits", by_name["vpp_c0"])
        limited = {n for n, m in by_name.items() if "limits" in m}
        self.assertEqual(
            limited,
            {n for n, c in self.eye.checks.items() if c.get("min") is not None or c.get("max") is not None},
        )
        self.assertEqual(len(limited), 30)
        self.assertEqual({n for n in self.eye.checks} - limited, {"ui_ref", "ui_tr"})
        for entry in measurements:
            self.assertTrue(set(entry) <= {"name", "spice", "expr", "limits"}, entry)
            self.assertNotIn("spec_row", entry)

    def test_measurements_delegate_to_the_shared_translator_and_tagger(self):
        expected = envelope_mod.translate_measurements(self.eye, kind="tran")
        with (
            mock.patch.object(
                envelope_mod, "translate_measurements", wraps=envelope_mod.translate_measurements
            ) as translate,
            mock.patch.object(
                envelope_mod, "tag_measurements", wraps=envelope_mod.tag_measurements
            ) as tag,
        ):
            measurements = batch_mod._measurements(self.eye, "tran")
        translate.assert_called_once_with(self.eye, kind="tran")
        tag.assert_called_once_with(expected, self.eye)
        self.assertEqual(measurements, envelope_mod.tag_measurements(expected, self.eye))

    def test_grid_prepares_the_translation_once_and_shares_it(self):
        """Once per grid path, and the same rendering the standalone request
        builds: the submission and the preview agree with it point for point."""
        grid = _bench_grid(self.eye)
        workdir = make_temp_dir(self) / "work"
        with (
            stubbed_submit() as submitted,
            mock.patch.object(
                envelope_mod, "translate_measurements", wraps=envelope_mod.translate_measurements
            ) as translate,
        ):
            results = batch_mod.run_grid(self.eye, fake_pdk(), grid, workdir, jobs=2, klt="/fake/klt")
            text = batch_mod.dry_run_text(self.eye, fake_pdk(), grid)
        self.assertEqual([r.status for r in results], ["ok"] * len(grid))
        self.assertEqual(translate.call_count, 2)
        self.assertEqual([c.kwargs for c in translate.call_args_list], [{"kind": "tran"}] * 2)
        standalone = self.measurements()
        self.assertEqual(len(standalone), len(self.eye.measure))
        for request in submitted:
            self.assertEqual(request["measurements"], standalone)
        for chunk in text.split("# point ")[1:]:
            self.assertEqual(json.loads(chunk.split("\n", 1)[1])["measurements"], standalone)

    def test_standalone_request_cards_use_the_selected_kind(self):
        """A standalone request renders for the kind its own point selected:
        the default's for a rateless point, the override's for a mapped rate
        -- here an ``op`` override, which a grid would refuse as mixed-kind
        (``GridPreflightParseTests``)."""
        tb = dataclasses.replace(
            per_rate_testbench(
                self, measure={"x": "TRIG v(x) val=1 rise=1", "y": "m_x*2"}, checks={"y": {"max": 5.0}}
            ),
            analyses_by_rate={742.5: "op"},
        )
        rateless, fast = make_point(), make_point(rate_mbps=742.5)
        self.assertEqual(
            batch_mod.build_request(tb, fake_pdk(), rateless, "b.spice")["measurements"],
            [
                {"name": "x", "spice": ".meas tran x TRIG v(x) val=1 rise=1"},
                {"name": "y", "spice": ".meas tran y PARAM='x*2'", "limits": {"max": 5.0}},
            ],
        )
        self.assertEqual(
            batch_mod.build_request(tb, fake_pdk(), fast, "b.spice")["measurements"],
            [
                {"name": "x", "spice": ".meas op x TRIG v(x) val=1 rise=1"},
                {"name": "y", "spice": ".meas op y PARAM='x*2'", "limits": {"max": 5.0}},
            ],
        )
        self.assertEqual(
            batch_mod.build_request(tb, fake_pdk(), fast, "b.spice")["analysis"],
            {"kind": "op", "args": ""},
        )

    def test_untranslatable_dependencies_fail_request_generation(self):
        """The translator's own refusals -- an unknown ``m_`` reference, a
        dependency cycle, an expression left in ``expr`` form that depends on
        a ``.meas`` card result, a check naming no measurement -- are
        ``BatchError``s here too: a standalone request, the preview and the
        submission all raise before anything is submitted."""
        grid = [make_point(rate_mbps=742.5), make_point(rate_mbps=270.0)]
        for case, measure, checks, message in (
            ("unknown reference", {"x": "v(x)", "y": "m_nothing*x"}, {}, "references unknown"),
            ("cycle", {"x": "m_y+1", "y": "m_x+1"}, {}, "cyclic measurement dependencies"),
            ("unreadable mixed", {"x": "TRIG v(x) val=1 rise=1", "h": "vecmin(v(x))", "bad": "m_x*m_h"}, {},
             "a control-block expression cannot read"),
            ("check names no measurement", {"x": "v(x)"}, {"nope": {"max": 1.0}}, "names no measurement"),
        ):
            with self.subTest(case=case):
                tb = dataclasses.replace(per_rate_testbench(self), measure=measure, checks=checks)
                with self.assertRaisesRegex(batch_mod.BatchError, message):
                    batch_mod.build_request(tb, fake_pdk(), grid[0], "b.spice")
                with self.assertRaisesRegex(batch_mod.BatchError, message):
                    batch_mod.dry_run_text(tb, fake_pdk(), grid)
                with (
                    mock.patch.object(batch_mod, "run_point") as submit,
                    self.assertRaisesRegex(batch_mod.BatchError, message),
                ):
                    batch_mod.run_grid(tb, fake_pdk(), grid, make_temp_dir(self))
                submit.assert_not_called()

    def test_batch_shape_guards_still_precede_translation(self):
        """The batch-only shape checks -- a valid ``klt sim`` name, a
        one-line expression, raw entries included -- run before the
        translator is consulted."""
        for measure, message in (
            ({"9bad": "v(x)"}, "not a valid klt sim name"),
            ({"x": "TRIG v(x) val=1 rise=1\nTARG v(x) val=0"}, "must be one line"),
            ({"x": "v(x)\n+v(y)"}, "must be one line"),
        ):
            with self.subTest(measure=measure):
                tb = dataclasses.replace(per_rate_testbench(self), measure=measure)
                with (
                    mock.patch.object(envelope_mod, "translate_measurements") as translate,
                    self.assertRaisesRegex(batch_mod.BatchError, message),
                ):
                    batch_mod._measurements(tb, "tran")
                translate.assert_not_called()

    def test_both_modules_import_in_either_order(self):
        """``klt_envelope`` imports from ``batch`` at module level and
        ``batch`` reaches the translator through ``_measurements``, so
        whichever a caller imports first must work."""
        for order in (
            "harness.batch, harness.klt_envelope",
            "harness.klt_envelope, harness.batch",
        ):
            with self.subTest(order=order):
                script = f"import sys; sys.path.insert(0, {str(SIM_DIR)!r}); import {order}"
                proc = subprocess.run(
                    [sys.executable, "-c", script],
                    capture_output=True, text=True, check=False,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)


class GridPdkVersionTests(unittest.TestCase):
    """Issue #675: a batch grid resolves the client PDK's version once, after
    its preflight and before any point's worker starts, and every body takes
    that string for its ``pdk=`` provenance annotation. The grid used to read
    the PDK's ``SOURCES`` file for every point it composed a body for, and
    twice per point when the file has no named ``open_pdks`` entry: 90 and
    180 reads for the 90-point eye-mask grid. Nothing caches the string
    beyond the grid, so a later grid over the same ``Pdk`` observes a changed
    installation. ``compose_body`` and ``run_point`` called standalone,
    handed no version, still read the current one themselves, and the
    preview -- request JSON only -- never looks.

    No PDK, no klt: ``SOURCES`` is a file in a temporary directory and the
    submit is the stubbed canned ``pass`` report; each body the grid wrote is
    compared with what standalone ``compose_body`` renders for the same
    point and ``Pdk``.
    """

    FORMATS = (
        ("named", NAMED_SOURCES, "9a8b7c6d", 1),
        ("legacy", LEGACY_SOURCES, "legacy-install-2024-08-11", 1),
        ("missing", None, "unknown", 0),
    )

    def setUp(self):
        # Both rates and a rateless point, so the bodies differ in their
        # rate note while sharing the one annotation.
        self.tb = per_rate_testbench(self)
        self.points = [
            make_point(temp_c=-40.0, rate_mbps=742.5),
            make_point(temp_c=27.0, rate_mbps=270.0),
            make_point(temp_c=125.0),
        ]

    def standalone_bodies(self, pdk) -> dict[str, str]:
        """Each point's body as standalone ``compose_body`` renders it for
        ``pdk``: the reference the grid's own bodies must reproduce, byte for
        byte."""
        return {p.corner_id: batch_mod.compose_body(self.tb, pdk, p) for p in self.points}

    def counted_grid_run(self, pdk, jobs: int) -> tuple[list, dict[str, str], list]:
        """Submit the ``setUp`` grid over ``pdk``; returns the results, the
        bodies written and the ``SOURCES`` reads made."""
        workdir = make_temp_dir(self) / "work"
        with stubbed_submit(), counted_sources_reads() as reads:
            results = batch_mod.run_grid(
                self.tb, pdk, self.points, workdir, jobs=jobs, klt="/fake/klt"
            )
        bodies = {
            p.corner_id: (workdir / f"{p.corner_id}.body.spice").read_text() for p in self.points
        }
        return results, bodies, reads

    def assert_grid_output(self, pdk, version: str, *, reads: int):
        """Serial and parallel workers alike: the grid makes ``reads``
        ``SOURCES`` reads, and every body it wrote is byte-identical to its
        standalone rendering and carries ``version``."""
        expected = self.standalone_bodies(pdk)
        for jobs in (1, 2):
            with self.subTest(jobs=jobs):
                results, bodies, seen = self.counted_grid_run(pdk, jobs)
                self.assertEqual(len(seen), reads)
                self.assertEqual([r.status for r in results], ["ok"] * len(self.points))
                self.assertEqual(bodies, expected)
                for body in bodies.values():
                    self.assertIn(f"  pdk=gf180mcuD@{version}", body)

    def test_grid_reads_once_and_each_body_matches_standalone_composition(self):
        for name, sources, version, reads in self.FORMATS:
            with self.subTest(sources=name):
                self.assert_grid_output(metadata_pdk(self, sources), version, reads=reads)

    def test_every_point_is_handed_the_grids_one_version_string(self):
        pdk = metadata_pdk(self, NAMED_SOURCES)
        handed = []
        run_point = batch_mod.run_point

        def spy(tb, pdk_arg, point, workdir, *args, pdk_version, **kwargs):
            handed.append(pdk_version)
            return run_point(tb, pdk_arg, point, workdir, *args, pdk_version=pdk_version, **kwargs)

        with stubbed_submit(), mock.patch.object(batch_mod, "run_point", side_effect=spy):
            results = batch_mod.run_grid(
                self.tb, pdk, self.points, make_temp_dir(self) / "work", jobs=2, klt="/fake/klt"
            )
        self.assertEqual([r.status for r in results], ["ok"] * len(self.points))
        self.assertEqual(handed, ["9a8b7c6d"] * len(self.points))
        for version in handed[1:]:
            self.assertIs(version, handed[0])

    def test_standalone_point_and_composer_read_the_current_version_themselves(self):
        pdk = metadata_pdk(self, NAMED_SOURCES)
        point = self.points[0]
        workdir = make_temp_dir(self)
        with stubbed_submit(), counted_sources_reads() as reads:
            result = batch_mod.run_point(self.tb, pdk, point, workdir, klt="/fake/klt")
            body = batch_mod.compose_body(self.tb, pdk, point)
        self.assertEqual(result.status, "ok")
        self.assertEqual(len(reads), 2)
        self.assertEqual((workdir / f"{point.corner_id}.body.spice").read_text(), body)
        self.assertIn("  pdk=gf180mcuD@9a8b7c6d", body)

    def test_preview_needs_no_version_lookup(self):
        pdk = metadata_pdk(self, NAMED_SOURCES)
        with counted_sources_reads() as reads:
            text = batch_mod.dry_run_text(self.tb, pdk, self.points)
        self.assertEqual(reads, [])
        self.assertEqual(text.count("# point "), len(self.points))

    def test_empty_grid_reads_no_metadata(self):
        pdk = metadata_pdk(self, NAMED_SOURCES)
        with counted_sources_reads() as reads:
            results = batch_mod.run_grid(
                self.tb, pdk, [], make_temp_dir(self) / "work", jobs=2, klt="/fake/klt"
            )
        self.assertEqual(results, [])
        self.assertEqual(reads, [])

    def test_later_grid_observes_a_changed_sources_file(self):
        pdk = metadata_pdk(self, NAMED_SOURCES)
        _, first, reads = self.counted_grid_run(pdk, jobs=2)
        self.assertEqual(len(reads), 1)
        (pdk.path / "SOURCES").write_text(LEGACY_SOURCES)
        _, second, reads = self.counted_grid_run(pdk, jobs=2)
        # Read again for the new grid, which now carries the changed version.
        self.assertEqual(len(reads), 1)
        self.assertEqual(second, self.standalone_bodies(pdk))
        for body in second.values():
            self.assertIn("  pdk=gf180mcuD@legacy-install-2024-08-11", body)
        self.assertNotEqual(second, first)
        (pdk.path / "SOURCES").unlink()
        _, third, reads = self.counted_grid_run(pdk, jobs=2)
        self.assertEqual(reads, [])
        for body in third.values():
            self.assertIn("  pdk=gf180mcuD@unknown", body)


class GridDutPreparationTests(unittest.TestCase):
    """Issue #710: a batch grid reads and hashes the DUT once, after its
    preflight and before any point's worker starts, and every body takes the
    provenance comment and include rendered from that read -- alongside the
    measurements rendering, parsed analyses, option lines and PDK version
    the grid already shares. The grid used to read and hash the same DUT
    file for every point it composed a body for: 90 reads of the post-layout
    extracted DUT for the 90-point eye grid. Nothing caches the preparation
    beyond the grid, so a later grid over the same ``Testbench`` observes an
    edited DUT. ``compose_body`` and ``run_point`` called standalone, handed
    no preparation, still read the current DUT themselves, and the preview
    -- request JSON only -- never looks.

    ``klt sim`` opens the included file by path on the fleet, so each result
    carries the digest its body cited (``PointResult.dut_sha256``) whatever
    the point's outcome, and the corner CLI refuses to record when the DUT
    no longer hashes to it (``test_cli.CliDutDriftTests``).

    No PDK, no klt: the DUT is a file in a temporary directory and the
    submit is the stubbed canned ``pass`` report; each body the grid wrote
    is compared with what standalone ``compose_body`` renders for the same
    point.
    """

    def setUp(self):
        self.tb, self.dut = dut_testbench(self)
        self.points = [make_point(temp_c=t) for t in (-40.0, 27.0, 125.0)]

    def standalone_bodies(self) -> dict[str, str]:
        """Each point's body as standalone ``compose_body`` renders it: the
        reference the grid's own bodies must reproduce, byte for byte."""
        return {p.corner_id: batch_mod.compose_body(self.tb, fake_pdk(), p) for p in self.points}

    def counted_grid_run(self, jobs: int) -> tuple[list, dict[str, str], list]:
        """Submit the ``setUp`` grid; returns the results, the bodies
        written and the DUT reads made."""
        workdir = make_temp_dir(self) / "work"
        with stubbed_submit(), counted_byte_reads(self.dut) as reads:
            results = batch_mod.run_grid(
                self.tb, fake_pdk(), self.points, workdir, jobs=jobs, klt="/fake/klt"
            )
        bodies = {
            p.corner_id: (workdir / f"{p.corner_id}.body.spice").read_text() for p in self.points
        }
        return results, bodies, reads

    def test_grid_reads_the_dut_once_and_each_body_matches_standalone_composition(self):
        expected = self.standalone_bodies()
        digest = hashlib.sha256(self.dut.read_bytes()).hexdigest()
        for jobs in (1, 2):
            with self.subTest(jobs=jobs):
                results, bodies, reads = self.counted_grid_run(jobs)
                self.assertEqual(len(reads), 1)
                self.assertEqual([r.status for r in results], ["ok"] * len(self.points))
                self.assertEqual(bodies, expected)
                self.assertEqual([r.dut_sha256 for r in results], [digest] * len(self.points))
                for body in bodies.values():
                    self.assertIn(f"* provenance: schematic  sha256 {digest}", body)
                    self.assertIn(f'.include "{self.dut}"', body)

    def test_every_result_carries_the_digest_its_body_cited_whatever_its_outcome(self):
        """A point klt could not launch, a point whose report is missing and
        a passing point all carry the digest the grid prepared."""
        digest = hashlib.sha256(self.dut.read_bytes()).hexdigest()
        workdir = make_temp_dir(self) / "work"
        no_klt = batch_mod.run_point(
            self.tb, fake_pdk(), self.points[0], workdir, klt="/nonexistent/bin/klt"
        )
        no_json = subprocess.CompletedProcess([], 4, stdout="", stderr="batch_no_capacity\n")
        with mock.patch.object(batch_mod, "_exec_klt", return_value=(no_json, "transcript")):
            silent = batch_mod.run_point(
                self.tb, fake_pdk(), self.points[1], workdir, klt="/fake/klt"
            )
        with stubbed_submit():
            passed = batch_mod.run_point(
                self.tb, fake_pdk(), self.points[2], workdir, klt="/fake/klt"
            )
        self.assertEqual(
            [r.status for r in (no_klt, silent, passed)], ["error", "error", "ok"]
        )
        self.assertEqual({r.dut_sha256 for r in (no_klt, silent, passed)}, {digest})
        for result in (no_klt, silent, passed):
            self.assertNotIn("dut_sha256", result.as_dict())

    def test_standalone_point_and_composer_read_the_current_dut_themselves(self):
        point = self.points[0]
        workdir = make_temp_dir(self)
        with stubbed_submit(), counted_byte_reads(self.dut) as reads:
            result = batch_mod.run_point(self.tb, fake_pdk(), point, workdir, klt="/fake/klt")
            body = batch_mod.compose_body(self.tb, fake_pdk(), point)
        self.assertEqual(result.status, "ok")
        self.assertEqual(len(reads), 2)
        self.assertEqual(result.dut_sha256, hashlib.sha256(self.dut.read_bytes()).hexdigest())
        self.assertEqual((workdir / f"{point.corner_id}.body.spice").read_text(), body)

    def test_preview_needs_no_dut_read(self):
        with counted_byte_reads(self.dut) as reads:
            text = batch_mod.dry_run_text(self.tb, fake_pdk(), self.points)
        self.assertEqual(reads, [])
        self.assertEqual(text.count("# point "), len(self.points))
        self.assertNotIn("provenance:", text)
        self.assertNotIn(str(self.dut), text)

    def test_a_testbench_without_a_dut_reads_nothing_and_cites_nothing(self):
        self.tb = per_rate_testbench(self)
        results, bodies, reads = self.counted_grid_run(jobs=2)
        self.assertEqual(reads, [])
        self.assertEqual([r.status for r in results], ["ok"] * len(self.points))
        self.assertEqual([r.dut_sha256 for r in results], [""] * len(self.points))
        self.assertEqual(bodies, self.standalone_bodies())
        for body in bodies.values():
            self.assertNotIn("provenance:", body)

    def test_empty_grid_reads_no_dut(self):
        with stubbed_submit(), counted_byte_reads(self.dut) as reads:
            results = batch_mod.run_grid(
                self.tb, fake_pdk(), [], make_temp_dir(self) / "work", jobs=2, klt="/fake/klt"
            )
        self.assertEqual(results, [])
        self.assertEqual(reads, [])

    def test_later_grid_observes_changed_dut_bytes(self):
        original = hashlib.sha256(self.dut.read_bytes()).hexdigest()
        _, first, reads = self.counted_grid_run(jobs=2)
        self.assertEqual(len(reads), 1)
        self.dut.write_text(".subckt dut_under_test\n* edited\n.ends\n")
        results, second, reads = self.counted_grid_run(jobs=2)
        # Read again for the new grid, which now cites the edited bytes.
        self.assertEqual(len(reads), 1)
        edited = hashlib.sha256(self.dut.read_bytes()).hexdigest()
        self.assertNotEqual(edited, original)
        self.assertEqual(second, self.standalone_bodies())
        for body in second.values():
            self.assertIn(f"* provenance: schematic  sha256 {edited}", body)
        self.assertEqual({r.dut_sha256 for r in results}, {edited})
        self.assertNotEqual(second, first)


def _deck_shared_lines(deck: str) -> list[str]:
    """The directives of a full local deck that the batch body must also carry.

    Drops exactly what ``batch.build_request`` turns into request fields
    instead of body text -- the ``.lib`` process sections, ``.temp``, and the
    whole ``.control``/``.endc``/``.end`` measurement block -- plus the deck's
    comments, section banners and blank lines. What is left is the shared
    circuit definition, which must match ``compose_body`` line for line.
    """
    out: list[str] = []
    in_control = False
    for line in deck.splitlines():
        if in_control:
            if line == ".end":
                in_control = False
            continue
        if line == ".control":
            in_control = True
            continue
        if not line.strip() or line.startswith("*"):
            continue
        if line.startswith(".lib ") or line.startswith(".temp"):
            continue
        out.append(line)
    return out


def _body_shared_lines(body: str) -> list[str]:
    """``compose_body``'s own output minus its header comment and blanks."""
    return [
        line
        for line in body.splitlines()
        if line.strip() and not line.startswith("*")
    ]


def _provenance_lines(text: str) -> list[str]:
    """The ``* provenance:`` comment lines of a composer's output.

    ``_deck_shared_lines`` and ``_body_shared_lines`` strip every comment, so
    the provenance line ``runner._prepare_dut`` renders above the DUT
    ``.include`` never reaches that comparison -- a wrong ``sha256`` or
    provenance class on either side would go unnoticed. This is its dedicated
    check: the two composers must emit the identical provenance list, one
    line for a bench with a DUT and none for a bench without one.
    """
    return [
        line for line in text.splitlines() if line.startswith("* provenance:")
    ]


class SharedCompositionTests(unittest.TestCase):
    """The two composers must never drift apart (issue #308).

    ``runner.compose_deck`` and ``batch.compose_body`` describe the same
    circuit through two backends. If one gains a directive the other does not,
    a batch record and a local record of the same bench stop describing the
    same circuit -- and nothing would announce it: both paths would still run,
    still measure, and still write a well-formed record. These tests are that
    alarm. Both composers now assemble the shared directives from one set of
    helpers in ``runner``, so a directive added in the right place reaches
    both; adding one to a single composer instead fails here. The DUT
    provenance comment is compared separately by ``_provenance_lines`` --
    the directive comparison strips comments, so it cannot see that line.
    """

    def _benches(self):
        for directory in tb_mod.discover(SIM_DIR):
            yield tb_mod.load(directory)

    def test_every_bench_and_point_agrees_on_shared_directives(self):
        pdk = fake_pdk()
        benches = list(self._benches())
        self.assertGreaterEqual(len(benches), 2, "expected several benches to check")
        checked = 0
        for tb in benches:
            for point in _bench_grid(tb):
                deck = runner_mod.compose_deck(tb, pdk, point)
                body = batch_mod.compose_body(tb, pdk, point)
                self.assertEqual(
                    _deck_shared_lines(deck),
                    _body_shared_lines(body),
                    f"{tb.name} @ {point.corner_id}: the local deck and the "
                    f"batch body disagree on the shared circuit definition",
                )
                deck_provenance = _provenance_lines(deck)
                body_provenance = _provenance_lines(body)
                self.assertEqual(
                    deck_provenance,
                    body_provenance,
                    f"{tb.name} @ {point.corner_id}: the local deck and the "
                    f"batch body disagree on the DUT provenance comment",
                )
                # A renamed prefix would empty both sides and let the
                # comparison above pass vacuously, so the count itself is
                # pinned: one line for a bench with a DUT, none without.
                expected_provenance = 1 if tb.dut is not None else 0
                self.assertEqual(
                    len(deck_provenance),
                    expected_provenance,
                    f"{tb.name} @ {point.corner_id}: expected "
                    f"{expected_provenance} provenance comment on the deck -- "
                    f"_provenance_lines no longer matches what _prepare_dut "
                    f"renders",
                )
                self.assertEqual(
                    len(body_provenance),
                    expected_provenance,
                    f"{tb.name} @ {point.corner_id}: expected "
                    f"{expected_provenance} provenance comment on the batch "
                    f"body -- _provenance_lines no longer matches what "
                    f"_prepare_dut renders",
                )
                checked += 1
        self.assertGreater(checked, 0)

    def test_coverage_spans_dut_and_rate_axis_variants(self):
        """The check above is only a guard if it sees every shape of bench."""
        shapes = {
            (tb.dut is not None, bool(tb.rates_mbps)) for tb in self._benches()
        }
        self.assertIn((True, True), shapes, "no bench with a DUT and a rate axis")
        self.assertIn((False, False), shapes, "no bench without a DUT or rate axis")

    def test_a_directive_added_to_only_one_composer_is_caught(self):
        """The guard fails when the two composers are made to disagree.

        Without this, a guard that silently stopped comparing anything would
        still pass. Injecting a divergence into one composer's shared helper
        must break the comparison.
        """
        tb = tb_mod.load(SIM_DIR / "esd-clamp-cv")
        point = _bench_grid(tb)[0]
        pdk = fake_pdk()
        real = runner_mod._param_lines

        with mock.patch.object(
            runner_mod, "_param_lines", lambda t, p: real(t, p) + [".param extra=1"]
        ):
            # compose_deck reads the patched helper; compose_body holds its own
            # reference to the real one, so the two now disagree.
            deck = runner_mod.compose_deck(tb, pdk, point)
            body = batch_mod.compose_body(tb, pdk, point)
        self.assertNotEqual(_deck_shared_lines(deck), _body_shared_lines(body))

    def test_a_provenance_divergence_is_caught(self):
        """The provenance check fails when the composers' DUT comments drift.

        Mirrors ``test_a_directive_added_to_only_one_composer_is_caught``:
        ``compose_deck`` is handed an explicit preparation whose provenance
        comment was tampered with, so the deck alone moves -- ``compose_body``,
        handed nothing, prepares its own from the current DUT. The bench must
        have a DUT or no provenance line exists to diverge. The bogus line is
        derived from production output (``prepared.lines[0]``), not a
        hard-coded literal, so a renamed provenance prefix leaves the
        tampered comment identical to the real one, empties both sides and
        the closing assertion fails too (issue #340). The divergence is
        confined to the comment (the ``.include`` stays shared), so the
        directive comparison stays green and only ``_provenance_lines`` can
        catch this.
        """
        tb = tb_mod.load(SIM_DIR / "cml-driver-eye")
        point = _bench_grid(tb)[0]
        pdk = fake_pdk()
        prepared = runner_mod._prepare_dut(tb)
        self.assertTrue(prepared.lines, "the bench must have a DUT to diverge")
        tampered = runner_mod.PreparedDut(
            (prepared.lines[0].replace("sha256 ", "sha256 bogus"), *prepared.lines[1:]),
            prepared.sha256,
        )

        deck = runner_mod.compose_deck(tb, pdk, point, dut=tampered)
        body = batch_mod.compose_body(tb, pdk, point)
        self.assertEqual(
            _deck_shared_lines(deck),
            _body_shared_lines(body),
            "the directive comparison strips comments, so it must stay "
            "green on a comment-only divergence",
        )
        self.assertNotEqual(_provenance_lines(deck), _provenance_lines(body))


class McRequestTests(unittest.TestCase):
    """``build_mc_request`` -- the Monte Carlo request the mismatch bench submits."""

    def test_monte_carlo_request_pins_sequential_seeds(self):
        request = _mc_request(n=30, seed=20260815)
        self.assertEqual(request["backend"], "batch")
        self.assertEqual(request["batch"]["capacity_wait_s"], 600)
        self.assertEqual(request["analysis"], {"kind": "op", "args": ""})
        self.assertEqual(
            request["monte_carlo"],
            {"n": 30, "seed": 20260815, "vary": "mismatch",
             "seed_mode": "sequential", "seed_scope": "point"},
        )
        self.assertEqual([c["name"] for c in request["corners"]["process"]], ["ff"])

    def test_ngspice_init_is_carried_into_options(self):
        self.assertNotIn("ngspice_init", _mc_request(n=3, seed=1)["options"])
        request = _mc_request(n=3, seed=1, ngspice_init=("set ngbehavior=hsa",))
        self.assertEqual(request["options"]["ngspice_init"], ["set ngbehavior=hsa"])

    def test_deterministic_request_has_no_monte_carlo(self):
        self.assertNotIn("monte_carlo", _mc_request(n=None))

    def test_local_single_unit_request_carries_no_batch_block(self):
        request = _mc_request(n=1, seed=7, backend="local")
        self.assertEqual(request["backend"], "local")
        self.assertNotIn("batch", request)

    def test_temperatures_c_sweeps_multiple_temperatures(self):
        request = batch_mod.build_mc_request(
            fake_pdk(),
            [corners_mod.CORNERS["tt"], corners_mod.CORNERS["ss"]],
            "b.spice",
            measurements=_MC_MEAS,
            temperatures_c=(-40, 27, 125),
        )
        self.assertEqual(request["corners"]["temperature_c"], [-40.0, 27.0, 125.0])
        self.assertTrue(all(isinstance(t, float) for t in request["corners"]["temperature_c"]))

    def test_temperature_argument_validation(self):
        zero_temp = batch_mod.build_mc_request(
            fake_pdk(), [corners_mod.CORNERS["tt"]], "b.spice",
            measurements=_MC_MEAS, temp_c=0.0,
        )
        self.assertEqual(zero_temp["corners"]["temperature_c"], [0.0])
        with self.assertRaises(ValueError):
            batch_mod.build_mc_request(
                fake_pdk(), [corners_mod.CORNERS["tt"]], "b.spice",
                measurements=_MC_MEAS,
            )
        with self.assertRaises(ValueError):
            batch_mod.build_mc_request(
                fake_pdk(), [corners_mod.CORNERS["tt"]], "b.spice",
                measurements=_MC_MEAS, temp_c=27.0, temperatures_c=(27.0,),
            )
        with self.assertRaises(ValueError):
            batch_mod.build_mc_request(
                fake_pdk(), [corners_mod.CORNERS["tt"]], "b.spice",
                measurements=_MC_MEAS, temperatures_c=(),
            )
        with self.assertRaises(TypeError):
            batch_mod.build_mc_request(
                fake_pdk(), [corners_mod.CORNERS["tt"]], "b.spice",
                measurements=_MC_MEAS, temperatures_c="27",
            )

    def test_param_file_extends_models_in_order(self):
        self.assertNotIn("param_file", _mc_request()["models"])
        rel_req = _mc_request(param_file="libs.tech/ngspice/design.ngspice")
        self.assertEqual(
            list(rel_req["models"]), ["pdk", "lib", "param_file"]
        )
        self.assertEqual(
            rel_req["models"]["param_file"], "libs.tech/ngspice/design.ngspice"
        )
        pdk = fake_pdk()
        abs_req = _mc_request(param_file=pdk.design_include)
        self.assertEqual(
            abs_req["models"]["param_file"], "libs.tech/ngspice/design.ngspice"
        )
        with self.assertRaises(ValueError):
            _mc_request(param_file="")

    def test_max_units_per_job_extends_batch_block_only(self):
        self.assertNotIn("max_units_per_job", _mc_request()["batch"])
        batch_req = _mc_request(max_units_per_job=11)
        self.assertEqual(
            list(batch_req["batch"]), ["capacity_wait_s", "max_units_per_job"]
        )
        self.assertEqual(
            batch_req["batch"], {"capacity_wait_s": 600, "max_units_per_job": 11}
        )
        local_req = _mc_request(backend="local", max_units_per_job=11)
        self.assertNotIn("batch", local_req)
        for bad in (0, -3, True):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                _mc_request(max_units_per_job=bad)

    def test_corner_values_skips_non_numeric(self):
        corner = {"measurements": [
            {"name": "a", "value": 1}, {"name": "b", "value": None}, {"name": "c", "value": True},
        ]}
        self.assertEqual(batch_mod.corner_values(corner), {"a": 1.0})

    def test_corner_coverage_decodes_through_corner_values(self):
        """The shared coverage rule (issue #782): the values are the one
        numeric decoder's, and the expected names it did not answer come
        back in the caller's order."""
        corner = {"measurements": [
            {"name": "a", "value": 1}, {"name": "b", "value": None}, {"name": "c", "value": True},
        ]}
        with mock.patch.object(batch_mod, "corner_values", wraps=batch_mod.corner_values) as decode:
            values, missing = batch_mod.corner_coverage(corner, ["c", "a", "d", "b"])
        self.assertEqual(decode.call_args_list, [mock.call(corner)])
        self.assertEqual(values, {"a": 1.0})
        self.assertEqual(missing, ["c", "d", "b"])
        self.assertEqual(batch_mod.corner_coverage({"measurements": None}, ["a"]), ({}, ["a"]))

    def test_diagnostic_summary_keeps_three_and_prefers_the_message(self):
        """The shared formatter (issue #782): at most three diagnostics, each
        its message or, when that is empty or absent, its code."""
        diagnostics = [
            {"code": "E1", "message": "first"},
            {"code": "E2"},
            {"code": "E3", "message": ""},
            {"code": "E4", "message": "fourth"},
        ]
        self.assertEqual(batch_mod.diagnostic_summary({"diagnostics": diagnostics}), "first; E2; E3")
        for corner in ({}, {"diagnostics": None}, {"diagnostics": []}):
            self.assertEqual(batch_mod.diagnostic_summary(corner), "")


class KltSubmitTests(unittest.TestCase):
    """``_exec_klt`` -- the one ``klt sim`` command line -- and
    ``_no_json_message``, the diagnosis ``run_point`` records for a submit
    that printed no JSON report. ``subprocess.run`` is stubbed; no klt, PDK
    or network is used.
    """

    REPORT = {"status": "pass", "corners": []}

    def setUp(self):
        tmp = make_temp_dir(self)
        self.klt = str(tmp / "klt-stub")
        self.request_path = tmp / "tt_27c_3.30v.request.json"
        self.request_path.write_text(json.dumps(self.REPORT))
        self.out_dir = tmp / "tt_27c_3.30v.out"
        self.cmd = [self.klt, "sim", str(self.request_path), "--backend", "batch",
                    "--wait-for-capacity", "600", "--format", "json", "-o", str(self.out_dir)]

    def diagnosis(self, code, stderr):
        """``_no_json_message`` for a run that exited ``code`` with empty
        stdout and ``stderr``."""
        proc = subprocess.CompletedProcess(self.cmd, code, stdout="", stderr=stderr)
        return batch_mod._no_json_message(proc)

    def test_submit_waits_for_capacity_and_returns_process_and_transcript(self):
        proc = subprocess.CompletedProcess(
            self.cmd, 0, stdout=json.dumps(self.REPORT), stderr="warn"
        )
        with mock.patch("subprocess.run", return_value=proc) as run:
            got, transcript = batch_mod._exec_klt(self.request_path, self.out_dir, klt=self.klt)
        self.assertIs(got, proc)
        run.assert_called_once_with(self.cmd, capture_output=True, text=True, check=False)
        self.assertEqual(
            transcript,
            f"$ {' '.join(self.cmd)}\nexit=0\n--- stdout ---\n{json.dumps(self.REPORT)}\n"
            "--- stderr ---\nwarn\n",
        )

    def test_no_json_report_names_the_last_stderr_line(self):
        # The diagnosis is the exit status plus the last stderr line -- the
        # line a ``batch_no_capacity`` refusal lands on -- or ``no output``
        # when klt said nothing at all.
        for stderr, expected in (
            ("noise\nbatch_no_capacity: fleet is full\n", "batch_no_capacity: fleet is full"),
            ("", "no output"),
        ):
            with self.subTest(stderr=stderr):
                self.assertEqual(
                    self.diagnosis(4, stderr), f"klt sim exit 4, no JSON report: {expected}"
                )

    def test_no_json_report_names_the_json_error_envelopes_message(self):
        envelope = {"schema_version": 1, "error": {"command": "sim", "message": BATCH_FAULT}}
        for prefix in ("", 'INFO submitting job\nINFO {"attempt": 1}\n'):
            with self.subTest(prefix=prefix):
                stderr = prefix + json.dumps(envelope, indent=2) + "\n"
                self.assertEqual(
                    self.diagnosis(1, stderr), f"klt sim exit 1, no JSON report: {BATCH_FAULT}"
                )

    def test_no_json_report_names_the_json_error_envelopes_code_and_message(self):
        # klt classifies a fault in ``error.code`` beside the prose, and the
        # record carries both: a capacity refusal and a provisioning failure
        # stay tellable apart by code alone (issue #807).
        for code, recorded in (
            ("batch_submit_failed", "batch_submit_failed"),
            ("batch_no_capacity", "batch_no_capacity"),
            ("  batch_submit_failed  ", "batch_submit_failed"),
        ):
            for prefix in ("", 'INFO submitting job\nINFO {"attempt": 1}\n'):
                with self.subTest(code=code, prefix=prefix):
                    error = {"command": "sim", "message": BATCH_FAULT, "code": code}
                    envelope = json.dumps({"schema_version": 1, "error": error}, indent=2)
                    self.assertEqual(
                        self.diagnosis(1, prefix + envelope + "\n"),
                        f"klt sim exit 1, no JSON report: [{recorded}] {BATCH_FAULT}",
                    )

    def test_a_blank_or_non_string_code_keeps_the_message_only_diagnosis(self):
        # Only a nonempty string ``error.code`` is a classification; anything
        # else records exactly what an envelope without a code records.
        for code in (..., "", "   ", 5, None):
            with self.subTest(code=code):
                error = {"command": "sim", "message": BATCH_FAULT}
                if code is not ...:
                    error["code"] = code
                envelope = json.dumps({"schema_version": 1, "error": error}, indent=2)
                self.assertEqual(
                    self.diagnosis(1, envelope + "\n"),
                    f"klt sim exit 1, no JSON report: {BATCH_FAULT}",
                )

    def test_stderr_json_without_an_error_message_keeps_the_last_line_diagnosis(self):
        for stderr, expected in (
            ('noise\n{"error": {"message": "cut off\n', '{"error": {"message": "cut off'),
            ('warn\n{"error": {"code": "E_BATCH"}}\n', '{"error": {"code": "E_BATCH"}}'),
            ('{"error": {"message": "  "}}\n', '{"error": {"message": "  "}}'),
            ('{"error": "batch backend failed"}\n', '{"error": "batch backend failed"}'),
        ):
            with self.subTest(stderr=stderr):
                self.assertEqual(
                    self.diagnosis(1, stderr), f"klt sim exit 1, no JSON report: {expected}"
                )

    def test_only_the_final_top_level_stderr_diagnostic_supplies_the_reason(self):
        retry = '{"error": {"message": "retrying subnet lookup"}}'
        capacity = "batch_no_capacity: fleet is full"
        malformed = '{"error": {"message": "cut off"'
        nested = json.dumps({"attempt": json.loads(retry)}, indent=2)
        terminal = json.dumps({"error": {"message": BATCH_FAULT}}, indent=2)
        for stderr, expected in (
            (f"{retry}\n{capacity}", capacity),
            (f"{retry}\n{terminal}", BATCH_FAULT),
            (f"{retry}\n{malformed}", malformed),
            (nested, "}"),
            (f'{{"attempt":\n{retry}', retry),
            (f"INFO last retry: {retry}", f"INFO last retry: {retry}"),
        ):
            with self.subTest(stderr=stderr):
                self.assertEqual(
                    self.diagnosis(1, stderr + "\n"), f"klt sim exit 1, no JSON report: {expected}"
                )


class EngineVersionTests(unittest.TestCase):
    """The record's engine line has one rendering rule (issue #381); the
    per-report field read is ``engine_version_from_report`` (issue #578)."""

    MIXED = ("ngspice-48", "47", "46", "47", "")

    @staticmethod
    def _results(versions):
        return [
            runner_mod.PointResult(point=make_point(), status="ok", engine_version=v)
            for v in versions
        ]

    def test_reads_a_reports_version(self):
        self.assertEqual(
            batch_mod.engine_version_from_report({"environment": {"engine_version": "47"}}), "47"
        )
        self.assertEqual(
            batch_mod.engine_version_from_report({"environment": {"engine_version": "ngspice-48"}}),
            "ngspice-48",
        )

    def test_absent_null_and_empty_fields_read_as_empty(self):
        reports = (
            {},
            {"environment": None},
            {"environment": {}},
            {"environment": {"engine_version": None}},
            {"environment": {"engine_version": ""}},
        )
        for report in reports:
            with self.subTest(report=report):
                self.assertEqual(batch_mod.engine_version_from_report(report), "")

    def test_mixed_versions_render_identically(self):
        expected = "ngspice-46, ngspice-47, ngspice-48"
        self.assertEqual(batch_mod.engine_summary(self._results(self.MIXED)), expected)
        self.assertEqual(batch_mod.engine_from_versions(self.MIXED), expected)

    def test_unreported_through_every_entry_point(self):
        self.assertEqual(
            batch_mod.engine_summary(self._results(("", ""))), "unreported (batch)"
        )
        self.assertEqual(batch_mod.engine_from_versions(("", "")), "unreported (batch)")
        self.assertEqual(batch_mod.engine_from_versions([]), "unreported (batch)")


class JobIdTests(unittest.TestCase):
    """The job id of a ``klt sim`` receipt is read through the one
    ``job_id_from_report`` reader (issue #660), so a receipt layout change
    is one edit."""

    def test_reads_the_receipts_job_id(self):
        self.assertEqual(
            batch_mod.job_id_from_report({"environment": {"remote": {"job_id": "job-a"}}}), "job-a"
        )

    def test_numeric_job_id_reads_as_a_string(self):
        self.assertEqual(
            batch_mod.job_id_from_report({"environment": {"remote": {"job_id": 20261214001}}}),
            "20261214001",
        )

    def test_absent_and_null_fields_read_as_empty(self):
        reports = (
            {},
            {"environment": None},
            {"environment": {}},
            {"environment": {"remote": None}},
            {"environment": {"remote": {}}},
            {"environment": {"remote": {"job_id": None}}},
            {"environment": {"remote": {"job_id": ""}}},
        )
        for report in reports:
            with self.subTest(report=report):
                self.assertEqual(batch_mod.job_id_from_report(report), "")


class BatchGridWorkerCollectionTests(unittest.TestCase):
    """Issue #538: ``batch.run_grid`` delegates ordered worker collection to
    ``runner._run_grid_points`` while keeping preflight, the ``MAX_IN_FLIGHT``
    worker cap, argument forwarding, and ``assemble`` coverage validation in
    the batch wrapper.
    """

    def setUp(self):
        self.tmp = make_temp_dir(self)
        self.tb = tb_mod.load(SIM_DIR / "esd-clamp-cv")
        self.points = [make_point(temp_c=t) for t in (-40.0, 27.0)]

    def test_parallel_results_keep_grid_order_while_callbacks_follow_completion(self):
        second_reported = threading.Event()
        callbacks = []
        seen_calls = []
        seen_measurements = []
        seen_analyses = []
        seen_versions = []
        seen_duts = []

        def on_result(result):
            callbacks.append(result)
            if result.point.corner_id == self.points[1].corner_id:
                second_reported.set()

        def fake_run_point(
            tb, pdk, point, workdir, timeout_s, log_dir, klt, *,
            stage_model_inputs=False, measurements=None, analysis=None, pdk_version=None,
            options=None, dut=None, leg=None,
        ):
            seen_calls.append((point.corner_id, timeout_s, log_dir, klt, stage_model_inputs))
            seen_measurements.append(measurements)
            seen_analyses.append(analysis)
            seen_versions.append(pdk_version)
            seen_duts.append(dut)
            if point.corner_id == self.points[0].corner_id:
                self.assertTrue(second_reported.wait(timeout=10))
                return runner_mod.PointResult(point=point, status="ok")
            return runner_mod.PointResult(point=point, status="error", message="failed")

        log_dir = self.tmp / "logs"
        with mock.patch.object(batch_mod, "run_point", side_effect=fake_run_point):
            results = batch_mod.run_grid(
                self.tb,
                fake_pdk(),
                self.points,
                self.tmp / "work",
                jobs=2,
                timeout_s=77,
                on_result=on_result,
                log_dir=log_dir,
                klt="/fake/klt",
                stage_model_inputs=True,
            )

        self.assertEqual(
            [r.point.corner_id for r in results], [p.corner_id for p in self.points]
        )
        self.assertEqual([r.status for r in results], ["ok", "error"])
        self.assertEqual(
            [r.point.corner_id for r in callbacks],
            [p.corner_id for p in reversed(self.points)],
        )
        self.assertCountEqual(
            seen_calls,
            [
                (self.points[0].corner_id, 77, log_dir, "/fake/klt", True),
                (self.points[1].corner_id, 77, log_dir, "/fake/klt", True),
            ],
        )
        prepared = batch_mod._preflight(self.tb, self.points)
        first, *rest = seen_measurements
        self.assertEqual(first, prepared.measurements)
        for measurements in rest:
            self.assertIs(measurements, first)
        # Both points are handed the one analysis parsed for their rate, not
        # a parse each.
        self.assertEqual(seen_analyses, [("ac", "lin 1 100meg 100meg")] * len(self.points))
        for analysis in seen_analyses[1:]:
            self.assertIs(analysis, seen_analyses[0])
        # Both points take the grid's one reading of the PDK version.
        self.assertEqual(seen_versions, ["unknown"] * len(self.points))
        # ... and the grid's one preparation of the DUT comment and include
        # (issue #710): the same frozen object, not a read per point.
        self.assertEqual(len(seen_duts), len(self.points))
        for dut in seen_duts[1:]:
            self.assertIs(dut, seen_duts[0])

    def test_worker_cap_and_serial_modes_preserve_batch_contract(self):
        seen_jobs = []
        real_loop = runner_mod._run_grid_points

        def spy_loop(points, run_one, *, jobs=1, on_result=None):
            seen_jobs.append(jobs)
            return real_loop(points, run_one, jobs=jobs, on_result=on_result)

        def fake_run_point(
            tb, pdk, point, workdir, timeout_s, log_dir, klt, *,
            stage_model_inputs=False, measurements=None, analysis=None, pdk_version=None,
            options=None, dut=None, leg=None,
        ):
            return runner_mod.PointResult(point=point, status="ok")

        with mock.patch.object(
            batch_mod, "_run_grid_points", side_effect=spy_loop
        ), mock.patch.object(batch_mod, "run_point", side_effect=fake_run_point):
            for requested in (0, 1, 2, 8):
                with self.subTest(requested=requested):
                    results = batch_mod.run_grid(
                        self.tb,
                        fake_pdk(),
                        self.points,
                        self.tmp / "work",
                        jobs=requested,
                    )
                    self.assertEqual(
                        [r.point.corner_id for r in results],
                        [p.corner_id for p in self.points],
                    )

        self.assertEqual(seen_jobs, [1, 1, batch_mod.MAX_IN_FLIGHT, batch_mod.MAX_IN_FLIGHT])

    def test_empty_grid_and_assemble_coverage_validation_remain_in_batch_wrapper(self):
        with (
            mock.patch.object(batch_mod, "run_point", side_effect=AssertionError("should not run")),
            mock.patch.object(batch_mod, "_prepare_options") as options,
        ):
            self.assertEqual(
                batch_mod.run_grid(self.tb, fake_pdk(), [], self.tmp / "work", jobs=2),
                [],
            )
            options.assert_not_called()

        bogus = make_point(temp_c=125.0)
        with mock.patch.object(
            batch_mod,
            "run_point",
            return_value=runner_mod.PointResult(point=bogus, status="ok"),
        ):
            with self.assertRaisesRegex(batch_mod.BatchError, "unexpected point"):
                batch_mod.run_grid(
                    self.tb, fake_pdk(), self.points[:1], self.tmp / "work", jobs=1
                )


if __name__ == "__main__":
    unittest.main()
