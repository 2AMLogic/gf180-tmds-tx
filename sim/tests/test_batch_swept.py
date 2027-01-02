"""A batch record leg -- one swept ``klt sim`` request per analysis the grid
runs -- against a stubbed ``klt`` that expands requests.

    python3 -m unittest sim.tests.test_batch_swept -v

No PDK, ngspice, AWS or network is used (issue #910). The stub is a tiny
Python script standing in for ``klt``: it reads the swept request ``klt sim``
is given, expands ``corners.process`` x ``temperature_c`` x ``corners.params``
the way ``klt sim`` does, splits the units into shard jobs of at most 11 (the
fleet ceiling against a 300 s unit timeout), keeps each job's unit artifacts
under ``<outdir>/<job id>/`` as a ``keep_artifacts`` run does, writes the
shard map while the run is incomplete, and answers with one ``klt sim`` JSON
report whose corners echo the process, temperature and ``params`` they ran
and name their artifacts. Its mode -- one answer for every submit, or a list
with one answer per submit -- comes from the ``modes.json`` beside the stub,
keyed by request stem, and its submits are counted there too.
"""

from __future__ import annotations

import contextlib
import dataclasses
import io
import itertools
import json
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
import weakref
from pathlib import Path
from unittest import mock

SIM_DIR = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
for _dir in (SIM_DIR, TESTS_DIR):
    if str(_dir) not in sys.path:
        sys.path.insert(0, str(_dir))

from _harness_fixtures import (  # noqa: E402
    LEGACY_SOURCES,
    NAMED_SOURCES,
    PASTE_DIRECTORIES,
    PASTE_SHELLS,
    REPEATED_STATUSES,
    counted_byte_reads,
    counted_sources_reads,
    dc_testbench,
    dut_testbench,
    fake_pdk,
    frozen_clock,
    grid_of,
    init_git_repo,
    install_fake_klt,
    logged_commands,
    make_point,
    make_temp_dir,
    metadata_pdk,
    pasted_argv,
    per_rate_testbench,
    recorded_closure,
    request_units,
    run_cli,
    transient_testbench,
)
from compare_records import Record, compare, parse_results  # noqa: E402
from harness import batch as batch_mod  # noqa: E402
from harness import cli as cli_mod  # noqa: E402
from harness import evidence_store as evidence_store_mod  # noqa: E402
from harness import klt_envelope as klt_envelope_mod  # noqa: E402
from harness import report as report_mod  # noqa: E402
from harness import runner as runner_mod  # noqa: E402
from harness import testbench as tb_mod  # noqa: E402

REFUSED = "refused"
LOST = "lost"
LOST_FOREVER = "lostforever"
INTERRUPTED = "interrupted"

STUB = '''import json, math, os, sys
argv = sys.argv[1:]
assert argv[0] == "sim" and argv[argv.index("--backend") + 1] == "batch"
assert argv[argv.index("--wait-for-capacity") + 1] == "600"
request_path = argv[1]
resume = "--resume" in argv
out_dir = argv[argv.index("-o") + 1]
stem = os.path.basename(request_path)[: -len(".request.json")]
modes_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "modes.json")
counter_path = modes_path + "." + stem + ".submits"
with open(counter_path, "a") as fh:
    fh.write("x")
submit = len(open(counter_path).read())
mode = json.load(open(modes_path)).get(stem, "ok")
if isinstance(mode, list):
    mode = mode[min(submit, len(mode)) - 1]
if mode == "refused":
    error = {"command": "sim", "message": "batch backend failed: no capacity in any pool", "code": "batch_no_capacity"}
    sys.stderr.write("klt sim: waiting for capacity\\n")
    sys.stderr.write(json.dumps({"schema_version": 1, "error": error}, indent=2) + "\\n")
    sys.exit(1)
if mode == "jsonerr":
    error = {"command": "sim", "message": "batch backend failed: launch template missing"}
    sys.stderr.write(json.dumps({"schema_version": 1, "error": error}, indent=2) + "\\n")
    sys.exit(1)
request = json.load(open(request_path))
corners = request["corners"]
names = [m["name"] for m in request["measurements"]]
params = corners.get("params") or {}
rows = [dict(zip(params, row)) for row in zip(*params.values())] if params else [{}]
units = [(proc["name"], temp, {**row, "temp_c": temp})
         for proc in corners["process"] for temp in corners["temperature_c"] for row in rows]
if mode in ("swap-all", "swap-first"):
    # Exchange all or just the first corner between the two rate windows.
    for _, _, row in (units if mode == "swap-all" else units[:1]):
        row["rate_val"] = {742.5: 270.0, 270.0: 742.5}[row["rate_val"]]
if mode == "undeclared":
    # The last row says it also ran under a parameter the request never swept.
    units[-1][2]["duty_pct"] = 44.375
per_job = max(1, math.ceil(len(units) / math.ceil(len(units) / 11)))
njobs = math.ceil(len(units) / per_job)

def klt_id(name, temp, p):
    return name + "/novdd/" + str(temp) + "C/params:" + ",".join(k + "=" + str(v) for k, v in p.items())

def entry(name, temp, p, status="pass", drop=(), diagnostics=()):
    return {"corner_id": klt_id(name, temp, p), "process": name, "temperature_c": temp, "params": p,
            "status": status, "runtime_s": 1.5, "diagnostics": list(diagnostics),
            "measurements": [{"name": n, "value": 1.0e-13, "status": status} for n in names if n not in drop]}

entries = [entry(*unit) for unit in units]
lost_now = mode in ("lostforever", "lost-unmapped", "lost-overlong") or (mode in ("lost", "interrupted") and not resume)
if lost_now:
    code = "batch_job_interrupted" if mode == "interrupted" else "lost_shard"
    for i in range(len(entries) - per_job, len(entries)):
        entries[i] = entry(*units[i], status="error", drop=names,
                           diagnostics=[{"code": code, "message": "shard never returned"}])
if mode == "lost-unmapped":
    entries[-per_job].update(corner_id="tt/unit-0", temperature_c=1e999)
    entries[-1]["corner_id"] = "../unit-2"
    entries[-1]["params"]["vdd_val"] = 10**400
if mode == "lost-overlong":
    entries[-per_job]["temperature_c"] = 1e-300
if mode == "fail":
    entries[0] = entry(*units[0], status="fail", diagnostics=[{"code": "limit_failed", "message": "vswing below min"}])
if mode == "error" or mode.startswith("error:"):
    message = mode.partition(":")[2] or "unknown subcircuit"
    entries[0] = entry(*units[0], status="error", drop=names, diagnostics=[{"code": "ngspice_error", "message": message}])
if mode == "missing":
    entries[0] = entry(*units[0], drop=names[:1])
if mode == "extra":
    entries.append(entry("tt", 27.0, {"vdd_val": 1.0, "temp_c": 27.0}))
if mode == "extra-overlong":
    entries.append(entry("tt", 1e-300, {"vdd_val": 3.3, "rate_val": 270.0, "temp_c": 1e-300}))
if mode == "drop":
    entries.pop(0)
if mode == "dup":
    entries.append(entries[0])
if mode == "noidentity":
    entries[0].pop("process")
    entries[0].pop("temperature_c")
if mode == "wrongidentity":
    entries[0]["process"] = "ss"
staged_mode = mode.startswith("staged:") and mode.split(":", 1)[1]
fleet = []
for j in range(njobs):
    if lost_now and j == njobs - 1:
        fleet.append(None)
        continue
    job = {"job_id": "job-" + stem + "-" + str(j), "state": "done"}
    if staged_mode:
        job["worker_environment"] = {"pdk": {"models_staged": (j % 2 == 0) if staged_mode == "mixed" else staged_mode == "true"}}
    if mode == "nojob":
        job.pop("job_id")
    fleet.append(job)
if mode == "flat":
    remote = {"job_id": "job-" + stem}
else:
    remote = {"fleet": fleet, "job_ids": [f["job_id"] for f in fleet if f and "job_id" in f]}
if lost_now:
    remote.update(resumable=True, unrun_units=per_job, shard_map=os.path.join(out_dir, "batch-shards.json"))
if mode == "nojob":
    remote.pop("job_ids")
if mode != "nomap":
    # Like klt with keep_artifacts, each job's units keep their log and deck
    # under <outdir>/<job id>/<unit>/; "deck-only" names no log beside the deck.
    for j in range(njobs):
        if lost_now and j == njobs - 1:
            continue
        for e in entries[j * per_job:(j + 1) * per_job]:
            unit = "".join(c if c.isalnum() or c in "-." else "_" for c in e["corner_id"])
            unit_dir = os.path.join(out_dir, "job-" + stem + "-" + str(j), unit)
            e["artifacts"] = {"log": None if mode == "deck-only" else os.path.join(unit_dir, "ngspice.log"),
                              "deck": os.path.join(unit_dir, "corner.cir")}
statuses = {e["status"] for e in entries}
status = "pass" if statuses == {"pass"} else ("error" if "error" in statuses else "fail")
sys.stderr.write("klt sim: batch job job-" + stem + "-0: submitted\\n")
os.makedirs(out_dir, exist_ok=True)
# klt keeps the shard map while the run is incomplete and replaces it with a
# completion record once every shard has returned.
shards = [{"job_id": "job-" + stem + "-" + str(j), "state": "submitted" if (lost_now and j == njobs - 1) else "collected",
           "units": [e["corner_id"] for e in entries[j * per_job:(j + 1) * per_job]]} for j in range(njobs)]
if lost_now:
    with open(os.path.join(out_dir, "batch-shards.json"), "w") as fh:
        json.dump({"schema_version": 1, "shards": shards}, fh)
else:
    with open(os.path.join(out_dir, "batch-complete.json"), "w") as fh:
        json.dump({"schema_version": 1, "corners": [e["corner_id"] for e in entries]}, fh)
report = {"status": status, "corners": entries, "environment": {"engine_version": "46", "remote": remote}}
if mode == "lost-unmapped":
    # Even a closure error must leave the lost-shard diagnosis and logs intact.
    report["environment"]["netlist_closure_error"] = "incomplete run"
print(json.dumps(report))
sys.exit(0 if status == "pass" else (3 if status == "fail" else 4))
'''


class SweptAxesTests(unittest.TestCase):
    """The emitted requests cover each resolved point exactly once (#910,
    #2241), including the model sections behind each process name."""

    def setUp(self):
        self.tmp = make_temp_dir(self)

    def check_cover(self, tb, points, expected_count) -> list[dict]:
        prepared = batch_mod._preflight(tb, points)
        requests = [
            request for *_, request in batch_mod._swept_requests(
                tb, fake_pdk(), points, prepared, timeout_s=runner_mod.DEFAULT_TIMEOUT_S,
                stage_model_inputs=False, max_concurrent_jobs=None,
            )
        ]
        self.assertEqual(len(requests), expected_count)
        expanded = [
            point
            for request in requests
            for point in request_units(request, rated=bool(tb.rates_mbps))
        ]
        self.assertCountEqual(expanded, points)
        self.assertEqual(len(expanded), len({p.corner_id for p in expanded}))
        return requests

    def test_a_rate_bench_is_one_request_over_the_whole_grid(self):
        tb = transient_testbench(self)
        self.check_cover(tb, grid_of(tb), 1)

    def test_a_per_rate_bench_is_one_request_per_rate_window(self):
        tb = per_rate_testbench(self)
        requests = self.check_cover(tb, grid_of(tb), 2)
        self.assertEqual(
            [request["analysis"] for request in requests],
            [{"kind": "tran", "args": "2e-12 5e-9"}, {"kind": "tran", "args": "2e-12 20e-9"}],
        )
        self.assertEqual(
            [set(request["corners"]["params"]["rate_val"]) for request in requests],
            [{742.5}, {270.0}],
        )

    def test_rates_declaring_the_same_window_share_one_request(self):
        tb = per_rate_testbench(
            self, analyses_by_rate={"742.5": "tran 2e-12 20e-9"},
            transient={"tstep_s": 2e-12, "tstop_s": 20e-9},
        )
        self.check_cover(tb, grid_of(tb), 1)

    def test_a_bench_without_a_dut_and_without_a_rate_axis_is_one_request(self):
        tb = tb_mod.load(SIM_DIR / "esd-clamp-cv")
        self.assertIsNone(tb.dut)
        points = grid_of(tb)
        self.check_cover(tb, points, 1)
        body = batch_mod.compose_swept_body(tb, fake_pdk(), points)
        self.assertNotIn("* provenance:", body)
        self.assertEqual(sum(line.startswith(".include ") for line in body.splitlines()), 2)
        self.assertNotIn(".param rate_val", body)
        self.assertEqual({rate for _, rate in batch_mod.swept_axes(points).pairs}, {None})

    def test_request_expansion_rejects_missing_and_unexpected_rates(self):
        tb = dc_testbench(self)
        [request] = self.check_cover(tb, grid_of(tb, corners=["tt"]), 1)
        with self.assertRaisesRegex(AssertionError, r"swept\.body\.spice.*missing 'rate_val'"):
            request_units(request)
        params = request["corners"]["params"]
        params["rate_val"] = [270.0] * len(params["vdd_val"])
        with self.assertRaisesRegex(AssertionError, r"swept\.body\.spice.*unexpected 'rate_val'"):
            request_units(request, rated=False)

    def test_a_corner_subset_that_is_a_product_is_covered_exactly_once(self):
        tb = transient_testbench(self)
        points = grid_of(tb, corners=["res_ff", "res_ss"])
        self.assertEqual(len(points), 36)
        self.check_cover(tb, points, 1)
        self.assertEqual(
            [c.name for c in batch_mod.swept_axes(points).corners], ["res_ff", "res_ss"]
        )

    def test_every_cli_subset_override_stays_a_product(self):
        tb = per_rate_testbench(self)
        for overrides, requests in (
            ({"corners": ["tt"], "temperatures_c": [27.0]}, 2),
            ({"supply_tolerance": 0}, 2),
            ({"rates_mbps": [270.0], "corner_set": "full"}, 1),
            ({"nominal_supply_v": 3.0, "supply_tolerance": 0.2, "corners": ["fs", "sf"]}, 2),
        ):
            with self.subTest(overrides=overrides):
                self.check_cover(tb, grid_of(tb, **overrides), requests)

    def test_a_swept_request_needs_at_least_one_point(self):
        with self.assertRaisesRegex(batch_mod.BatchError, "at least one point"):
            batch_mod.swept_axes([])

    def test_a_grid_that_is_not_a_product_is_refused(self):
        points = grid_of(transient_testbench(self), corners=["tt"], temperatures_c=[27.0])
        with self.assertRaisesRegex(batch_mod.BatchError, "full process x temperature"):
            batch_mod.swept_axes(points[:5] + points[6:])
        with self.assertRaisesRegex(batch_mod.BatchError, "full process x temperature"):
            batch_mod.swept_axes(points + points[:1])
        with self.assertRaisesRegex(batch_mod.BatchError, "full process x temperature"):
            batch_mod.swept_axes(points[:-1] + points[:1])  # right total, one repeated
        with self.assertRaisesRegex(batch_mod.BatchError, "mixes rateless and rated"):
            batch_mod.swept_axes(points[:1] + [make_point(temp_c=125.0)])

    def test_the_preview_refuses_what_the_submission_refuses(self):
        tb = transient_testbench(self)
        points = grid_of(tb, corners=["tt"], temperatures_c=[27.0])[:3]
        with self.assertRaisesRegex(batch_mod.BatchError, "full process x temperature"):
            batch_mod.dry_run_swept_text(tb, fake_pdk(), points)
        with mock.patch.object(batch_mod, "_exec_klt", side_effect=AssertionError("should not run")):
            with self.assertRaisesRegex(batch_mod.BatchError, "full process x temperature"):
                batch_mod.run_swept(tb, fake_pdk(), points, self.tmp / "work", klt="/fake/klt")


class SweptRequestTests(unittest.TestCase):
    """The one request a leg submits: ``build_mc_request``'s layout with the
    envelope's swept axis on top, against the client's PDK."""

    def setUp(self):
        self.tmp = make_temp_dir(self)
        self.tb = transient_testbench(self)
        self.points = grid_of(self.tb, corners=["tt", "ff"], temperatures_c=[-40.0, 27.0])
        self.prepared = batch_mod._preflight(self.tb, self.points)
        [(self.analysis, self.group)] = batch_mod._analysis_groups(self.points, self.prepared.analyses)

    def request(self, **kw) -> dict:
        return batch_mod.build_swept_request(
            self.tb, fake_pdk(), self.group, "swept.body.spice",
            measurements=self.prepared.measurements, analysis=self.analysis, **kw,
        )

    def test_the_request_sweeps_the_grids_axes_over_one_body(self):
        request = self.request()
        self.assertEqual(request["netlist"], "swept.body.spice")
        self.assertEqual(request["backend"], "batch")
        self.assertEqual(request["engine"], "ngspice")
        self.assertEqual(request["models"], {"pdk": "gf180mcuD", "lib": "libs.tech/ngspice/sm141064.ngspice"})
        self.assertEqual([c["name"] for c in request["corners"]["process"]], ["tt", "ff"])
        self.assertEqual(request["corners"]["temperature_c"], [-40.0, 27.0])
        self.assertEqual(
            request["corners"]["params"],
            {"vdd_val": [2.97, 2.97, 3.3, 3.3, 3.63, 3.63], "rate_val": [742.5, 270.0] * 3},
        )
        self.assertEqual(request["corners"]["temperature_param"], "temp_c")
        self.assertEqual(request["analysis"], {"kind": "tran", "args": "2e-12 20e-9"})
        self.assertEqual([m["name"] for m in request["measurements"]], list(self.tb.measure))
        self.assertEqual(request["options"]["ngspice_init"], list(batch_mod.GF180_NGSPICE_INIT))
        self.assertEqual(request["options"]["timeout_s"], runner_mod.DEFAULT_TIMEOUT_S)
        self.assertTrue(request["options"]["keep_artifacts"])
        self.assertNotIn("monte_carlo", request)
        self.assertNotIn("netlist_source", request)
        self.assertNotIn("param_file", request["models"])

    def test_the_batch_block_splits_under_the_ceiling_and_bounds_jobs_in_flight(self):
        request = self.request(max_concurrent_jobs=2)
        self.assertEqual(
            request["batch"],
            {"capacity_wait_s": 600, "job_ceiling_check": "split", "max_concurrent_jobs": 2},
        )
        self.assertNotIn("max_concurrent_jobs", self.request()["batch"])
        self.assertEqual(self.request(max_concurrent_jobs=0)["batch"]["max_concurrent_jobs"], 1)

    def test_the_request_options_pass_through(self):
        request = self.request(timeout_s=77, stage_model_inputs=True)
        self.assertEqual(request["options"]["timeout_s"], 77)
        self.assertIs(request["options"]["stage_model_inputs"], True)
        self.assertNotIn("stage_model_inputs", self.request()["options"])
        # The per-finger model-bin init rides along whatever the staging.
        self.assertEqual(request["options"]["ngspice_init"], list(batch_mod.GF180_NGSPICE_INIT))
        self.assertEqual(
            self.request()["options"]["ngspice_init"], list(batch_mod.GF180_NGSPICE_INIT)
        )

    def test_a_rateless_grid_sweeps_no_rate(self):
        tb = tb_mod.load(SIM_DIR / "esd-clamp-cv")
        points = grid_of(tb, corners=["tt"], temperatures_c=[27.0])
        prepared = batch_mod._preflight(tb, points)
        [(analysis, group)] = batch_mod._analysis_groups(points, prepared.analyses)
        request = batch_mod.build_swept_request(
            tb, fake_pdk(), group, "b.spice", measurements=prepared.measurements, analysis=analysis
        )
        self.assertEqual(request["corners"]["params"], {"vdd_val": [2.97, 3.3, 3.63]})
        self.assertEqual(request["analysis"], {"kind": "ac", "args": "lin 1 100meg 100meg"})

    def test_even_a_rateless_preview_reserves_rate_before_temperature(self):
        tb = tb_mod.load(SIM_DIR / "esd-clamp-cv")
        tb.params.update({"temp_c": 85, " RATE_VAL ": 270})
        with self.assertRaisesRegex(
            batch_mod.BatchError, "already defines the swept parameter 'rate_val'"
        ):
            batch_mod.dry_run_swept_text(tb, fake_pdk(), grid_of(tb))

    def test_body_defaults_prefer_nominal_supply_when_present(self):
        pdk = fake_pdk()
        body = batch_mod.compose_swept_body(self.tb, pdk, self.group)
        at_a_point = batch_mod.compose_swept_body(self.tb, pdk, [self.group[0]])
        shared = lambda text: [line for line in text.splitlines() if line.strip() and not line.startswith("*")]  # noqa: E731
        self.assertEqual(
            [(a, b) for a, b in zip(shared(body), shared(at_a_point)) if a != b],
            [(".param vdd_val=3.3", ".param vdd_val=2.97")],
        )
        self.assertEqual(len(shared(body)), len(shared(at_a_point)))
        self.assertIn(".param temp_c=-40.0\n", body)
        self.assertIn(".param rate_val=742.5\n", body)
        self.assertIn(f"* {self.tb.name} -- swept over 24 corners -- GENERATED by sim/harness (batch), do not edit\n", body)
        self.assertIn("the .param lines below are the defaults each corner overrides with alterparam.", body)
        self.assertNotIn(".control", body)
        self.assertNotIn(".temp ", body)
        self.assertNotIn(".end\n", body)

    def test_the_solver_method_rides_in_the_body_once_and_not_in_the_request(self):
        tb = tb_mod.load(SIM_DIR / "tmds-final-mux-eye", solver_method="gear")
        points = grid_of(tb, corners=["tt"], temperatures_c=[27.0])
        [(analysis, group)] = batch_mod._analysis_groups(points, batch_mod._preflight(tb, points).analyses)
        body = batch_mod.compose_swept_body(tb, fake_pdk(), group)
        self.assertEqual(body.count(".options method=gear"), 1)
        request = batch_mod.build_swept_request(tb, fake_pdk(), group, "b.spice", analysis=analysis)
        self.assertNotIn("method", json.dumps(request))

    def test_a_dut_is_cited_in_the_body(self):
        tb, dut_path = dut_testbench(self, rates_mbps=[742.5], transient={"tstep_s": 1e-12, "tstop_s": 5e-9}, analyses=["tran 1e-12 5e-9"])
        points = grid_of(tb, temperatures_c=[27.0])
        [(analysis, group)] = batch_mod._analysis_groups(points, batch_mod._preflight(tb, points).analyses)
        body = batch_mod.compose_swept_body(tb, fake_pdk(), group)
        self.assertIn(f'* provenance: schematic  sha256 {tb.dut_sha256}\n', body)
        self.assertIn(f'.include "{dut_path}"\n', body)

    def test_the_preview_prints_the_submission_request_under_a_heading(self):
        text = batch_mod.dry_run_swept_text(self.tb, fake_pdk(), self.points, max_concurrent_jobs=2)[0]
        heading, _, document = text.partition("\n")
        self.assertEqual(heading, "# request swept: 24 unit(s), analysis tran 2e-12 20e-9")
        self.assertEqual(json.loads(document), self.request(max_concurrent_jobs=2))
        self.assertTrue(text.endswith("\n"))

    def test_the_preview_prints_one_request_per_rate_window(self):
        tb = per_rate_testbench(self)
        points = grid_of(tb, corners=["tt"], temperatures_c=[27.0])
        text, count = batch_mod.dry_run_swept_text(tb, fake_pdk(), points)
        self.assertEqual(
            [line for line in text.splitlines() if line.startswith("# request ")],
            ["# request swept-1: 3 unit(s), analysis tran 2e-12 5e-9",
             "# request swept-2: 3 unit(s), analysis tran 2e-12 20e-9"],
        )
        self.assertEqual(count, 2)


class StubKlt:
    """The stub ``klt`` in a case's own ``self.tmp``, with its modes and its
    submit counters beside it: the stub finds them from its own path, so two
    cases alive in one process each answer from their own (issue #1872)."""

    def install_stub(self):
        self.modes = self.tmp / "modes.json"
        self.set_modes({})
        self.klt = self.tmp / "klt-stub"
        self.klt.write_text(f"#!{sys.executable}\n" + STUB)
        self.klt.chmod(self.klt.stat().st_mode | stat.S_IEXEC)

    def set_modes(self, modes):
        self.modes.write_text(json.dumps(modes))

    def submits(self, stem="swept"):
        counter = Path(f"{self.modes}.{stem}.submits")
        return len(counter.read_text()) if counter.exists() else 0

    @contextlib.contextmanager
    def recorded_submits(self):
        """Every submit made while open, in order, as the ``(process,
        transcript)`` the launcher returned: ``process.args`` is the
        argument list the stub was started with."""
        launch, seen = batch_mod._exec_klt, []

        def record(*args, **kwargs):
            seen.append(launch(*args, **kwargs))
            return seen[-1]

        with mock.patch.object(batch_mod, "_exec_klt", side_effect=record):
            yield seen

    @contextlib.contextmanager
    def live_decoded_reports(self):
        """Every report decoded while open is a ``dict`` subclass the caller
        can weakly reference, however the leg stores it: ``decoded`` holds the
        weak references and ``alive`` the count still alive before each
        launch, in launch order (issue #2201)."""
        decoded, alive = [], []

        class Report(dict):
            pass

        decode = batch_mod.decode_json

        def track_report(text):
            report = decode(text)
            if isinstance(report, dict):
                report = Report(report)
                decoded.append(weakref.ref(report))
            return report

        launch = batch_mod._exec_klt

        def count_then_launch(*args, **kwargs):
            alive.append(sum(ref() is not None for ref in decoded))
            return launch(*args, **kwargs)

        with (
            mock.patch.object(batch_mod, "decode_json", track_report),
            mock.patch.object(batch_mod, "_exec_klt", count_then_launch),
        ):
            yield decoded, alive


class SweptLegTests(StubKlt, unittest.TestCase):
    """``run_swept`` against the stub: what comes back is a record's points."""

    def setUp(self):
        self.tmp = make_temp_dir(self)
        self.tb = transient_testbench(self)
        self.points = grid_of(self.tb, corners=["tt", "ff"], temperatures_c=[-40.0, 27.0])
        self.install_stub()

    def run_leg(self, points=None, tb=None, **kw):
        kw.setdefault("klt", str(self.klt))
        points = self.points if points is None else points
        return batch_mod.run_swept(tb or self.tb, fake_pdk(), points, self.tmp / "work", **kw)

    def record(self, results, tb=None, points=None):
        record = report_mod.build_record(
            tb=tb or self.tb, points=points or self.points, results=results,
            env=report_mod.environment(
                mock.MagicMock(provenance=lambda: {}), batch_mod.engine_summary(results),
                self.tmp, {"commit": "x", "branch": "feature/x", "dirty": False},
            ),
            record_id="r", started_utc="t", wall_seconds=1.0, backend="batch",
        )
        record["stored_evidence"] = {"manifest": "m", "entries": []}
        return record

    def test_every_point_comes_back_ok_in_grid_order_with_its_shards_job(self):
        self.set_modes({"swept": "staged:true"})
        seen = []
        results = self.run_leg(on_result=seen.append, log_dir=self.tmp / "logs")
        self.assertEqual([r.point.corner_id for r in results], [p.corner_id for p in self.points])
        self.assertEqual([r.status for r in results], ["ok"] * 24)
        self.assertEqual([r.point for r in seen], [p for p in self.points])
        # klt balances 24 units under the 11-unit ceiling into three jobs of
        # eight; the artifacts path says which ran which corner.
        self.assertEqual([r.job_id for r in results], ["job-swept-0"] * 8 + ["job-swept-1"] * 8 + ["job-swept-2"] * 8)
        self.assertTrue(all(r.models_staged is True for r in results))
        self.assertTrue(all(r.engine_version == "46" for r in results))
        self.assertEqual({r.dut_sha256 for r in results}, {""})
        self.assertEqual({r.backend for r in results}, {"batch"})
        record = self.record(results)
        self.assertEqual(record["status"], "pass")
        self.assertEqual(record["environment"]["ngspice"], "ngspice-46")
        self.assertEqual(record["environment"]["models_staged"], True)
        self.assertEqual([p["batch_job_id"] for p in record["points"]], [r.job_id for r in results])
        self.assertEqual(self.submits(), 1)
        self.assertFalse((self.tmp / "logs" / "swept.no-report.log").exists())

    def test_one_log_per_corner_holds_the_transcript_and_that_corners_entry(self):
        self.run_leg(log_dir=self.tmp / "logs")
        logs = sorted(p.name for p in (self.tmp / "logs").iterdir())
        self.assertEqual(logs, sorted(f"{p.corner_id}.log" for p in self.points))
        log = (self.tmp / "logs" / f"{self.points[0].corner_id}.log").read_text()
        self.assertIn(f"$ {shlex.quote(str(self.klt))} sim ", log)
        self.assertIn(" --wait-for-capacity 600 --format json -o ", log)
        self.assertNotIn("--resume", log)
        self.assertIn("exit=0\n--- stderr ---\nklt sim: batch job job-swept-0: submitted\n\n--- report corner ---\n", log)
        entry = json.loads(log.split("--- report corner ---\n", 1)[1].split("\n--- fleet ---", 1)[0])
        self.assertEqual(entry["process"], self.points[0].corner.name)
        self.assertEqual(entry["params"], {"vdd_val": 2.97, "rate_val": 742.5, "temp_c": -40.0})
        self.assertIn('--- fleet ---\n{\n  "job_ids": [\n    "job-swept-0",\n    "job-swept-1",\n    "job-swept-2"\n  ]\n}\n', log)
        # The whole report is not copied into every corner's log.
        self.assertEqual(log.count('"corner_id"'), 1)
        self.assertEqual((self.tmp / "logs" / f"{self.points[-1].corner_id}.log").read_text().count('"corner_id"'), 1)

    def test_staging_state_is_read_from_the_job_that_ran_the_corner(self):
        self.set_modes({"swept": "staged:mixed"})
        results = self.run_leg()
        self.assertEqual([r.models_staged for r in results[:8]], [True] * 8)
        self.assertEqual([r.models_staged for r in results[8:16]], [False] * 8)
        self.assertEqual([r.models_staged for r in results[16:]], [True] * 8)
        self.assertEqual(self.record(results)["environment"]["models_staged"], "mixed")

    def test_a_scratch_tree_under_a_job_named_directory_keeps_each_corners_own_job(self):
        """The scratch tree may sit anywhere, even under a directory that
        spells one of the leg's own job ids. A corner's job is the directory
        its unit is in, so moving the tree changes neither the job a corner
        cites nor what that job's worker reported (issue #2060)."""
        self.set_modes({"swept": "staged:mixed"})
        control = self.run_leg()
        jobs = ["job-swept-0", "job-swept-1", "job-swept-2"]
        self.assertEqual([r.job_id for r in control], [job for job in jobs for _ in range(8)])
        for parent in jobs:
            with self.subTest(parent=parent):
                moved = batch_mod.run_swept(
                    self.tb, fake_pdk(), self.points, self.tmp / parent / "work", klt=str(self.klt)
                )
                self.assertEqual([r.job_id for r in moved], [r.job_id for r in control])
                self.assertEqual([r.models_staged for r in moved], [True] * 8 + [False] * 8 + [True] * 8)
                record = self.record(moved)
                self.assertEqual(record["environment"]["models_staged"], "mixed")
                text = report_mod.render_record(record, self.tb.experiment)
                self.assertIn("- Model inputs: mixed worker reports", text)
                self.assertNotIn("staged from this client", text)
                self.assertNotIn("fleet image models", text)
                self.assertEqual(text.count(" -- model inputs: image models"), 8)

    def test_record_distinguishes_worker_staging_states(self):
        """The record notes what the *worker* reported, per leg and per
        point, rendered as a "Model inputs" line."""
        for mode, expected, note in (
            ("staged:true", True, "staged from this client"),
            ("staged:false", False, "fleet image models"),
        ):
            with self.subTest(mode=mode):
                self.set_modes({"swept": mode})
                results = self.run_leg()
                self.assertEqual({r.models_staged for r in results}, {expected})
                record = self.record(results)
                self.assertIs(record["environment"]["models_staged"], expected)
                self.assertEqual(record["points"][0]["models_staged"], expected)
                text = report_mod.render_record(record, self.tb.experiment)
                self.assertIn(f"- Model inputs: {note}", text)
                self.assertNotIn("mixed worker reports", text)

    def test_record_marks_staging_unknown_for_older_receipts(self):
        # The default stub receipt carries no worker_environment.pdk.models_staged.
        results = self.run_leg()
        self.assertEqual({r.models_staged for r in results}, {None})
        record = self.record(results)
        self.assertIsNone(record["environment"]["models_staged"])
        self.assertIsNone(record["points"][0]["models_staged"])
        text = report_mod.render_record(record, self.tb.experiment)
        self.assertIn("- Model inputs: unknown (the receipt omits the worker staging field)", text)

    def test_mixed_worker_staging_reports_are_called_out_per_point(self):
        """One leg whose jobs disagree: the record says ``mixed`` and lists
        each point's state beside its corner and the job that ran it."""
        self.set_modes({"swept": "staged:mixed"})
        record = self.record(self.run_leg())
        self.assertEqual(record["environment"]["models_staged"], "mixed")
        text = report_mod.render_record(record, self.tb.experiment)
        self.assertIn("mixed worker reports", text)
        pts = [p.corner_id for p in self.points]
        self.assertIn(f"`{pts[0]}` -- model inputs: staged", text)
        self.assertIn(f"`{pts[8]}` -- model inputs: image models", text)

    def test_a_corner_nothing_attributes_takes_the_receipts_jobs(self):
        # No artifacts path names its job.
        self.set_modes({"swept": "nomap"})
        results = self.run_leg()
        self.assertEqual({r.job_id for r in results}, {"job-swept-0, job-swept-1, job-swept-2"})
        self.assertEqual([r.status for r in results], ["ok"] * 24)

    def test_an_unsplit_run_attributes_every_corner_to_its_one_job(self):
        self.set_modes({"swept": "flat"})
        results = self.run_leg()
        self.assertEqual({r.job_id for r in results}, {"job-swept"})
        self.assertEqual([r.models_staged for r in results], [None] * 24)

    def test_the_job_is_read_from_the_completed_runs_artifacts_not_a_map(self):
        # A completed run leaves no shard map: klt replaced it. The corner's
        # artifacts path names the job, and the deck path does when the log
        # path does not -- here for every corner of the report the leg read.
        self.set_modes({"swept": "deck-only"})
        with mock.patch.object(batch_mod, "swept_results", wraps=batch_mod.swept_results) as read:
            results = self.run_leg()
        out = self.tmp / "work" / "swept.out"
        self.assertFalse((out / "batch-shards.json").exists())
        self.assertTrue((out / "batch-complete.json").exists())
        [call] = read.call_args_list
        report = call.args[0]
        self.assertEqual([entry["artifacts"]["log"] for entry in report["corners"]], [None] * 24)
        self.assertEqual([r.point.corner_id for r in results], [p.corner_id for p in self.points])
        self.assertEqual([r.job_id for r in results], ["job-swept-0"] * 8 + ["job-swept-1"] * 8 + ["job-swept-2"] * 8)
        job_ids = set(batch_mod.job_ids_from_report(report))
        entry = {"corner_id": "x", "artifacts": {"log": "/a/b/ngspice.log", "deck": None}}
        self.assertEqual(batch_mod._job_of_corner(entry, job_ids), "")
        self.assertEqual(batch_mod._job_of_corner({"corner_id": "x"}, job_ids), "")

    def fleet_report(
        self, jobs, *, receipt_ids=None, attributed=True, extra_receipts=(), outdir="/w/swept.out"
    ):
        """The shape of the first swept leg's report (record
        20261227-222348-5b5d448), abbreviated: a split run's receipt with
        ``fleet[]`` beside the ``job_ids`` roll-up, per-job worker
        environments and per-corner artifacts under the job's directory.

        Three jobs of eight corners each; only the middle worker reports its
        image models. ``receipt_ids`` names each job's ``fleet[]`` slot where
        it differs from the roll-up -- ``None`` is the null slot of a shard
        that never returned -- and ``attributed=False`` leaves every
        artifacts path null. ``outdir`` is the run's output directory, above
        every job's own."""
        tb = tb_mod.load(SIM_DIR / "tmds-final-mux-eye", dut="layout/sim/tmds_output_stage_dut.spice", solver_method="trap")
        points = grid_of(tb, corners=["ff", "fs"], temperatures_c=[-40.0, 27.0])
        corners = []
        for i, p in enumerate(points):
            job = jobs[i * 3 // len(points)]
            log = f"{outdir}/{job}/ff_novdd_n40C_params_c568/ngspice.log" if attributed else None
            corners.append({
                "corner_id": f"{p.corner.name}/novdd/{p.temp_c}C/params:rate_val={p.rate_mbps},temp_c={p.temp_c},vdd_val={p.vdd}",
                "process": p.corner.name, "supply_v": {}, "temperature_c": p.temp_c,
                "params": {"rate_val": p.rate_mbps, "temp_c": p.temp_c, "vdd_val": p.vdd},
                "status": "pass", "runtime_s": 72.6, "engine_exit_code": 0,
                "engine_killed_by_signal": None, "diagnostics": [], "monte_carlo": None,
                "artifacts": {"log": log, "raw": None, "waveform": None, "deck": None},
                "measurements": [{"name": name, "value": 1.0, "status": "pass"} for name in tb.measure],
            })
        fleet = [
            None if job is None else
            {"job_id": job, "state": "done", "resumed": False,
             "worker_environment": {"pdk": {"models_staged": j != 1}}}
            for j, job in enumerate(jobs if receipt_ids is None else receipt_ids)
        ]
        report = {
            "status": "pass", "corners": corners,
            "environment": {
                "engine_version": "47",
                "remote": {
                    "job_ids": jobs, "runner_compatibility": "match", "max_concurrent_jobs": 2,
                    "capacity_retry_passes": [0, 0, 0],
                    "fleet": [*fleet, *extra_receipts],
                },
            },
        }
        return tb, points, report

    def test_a_fleet_report_is_read_into_record_points(self):
        jobs = ["klt-sim-5ed5f3149f9d", "klt-sim-6b1d19f46b3b", "klt-sim-ef3ffd578c4e"]
        tb, points, report = self.fleet_report(jobs)
        results = batch_mod.swept_results(report, tb)
        self.assertEqual([r.point for r in results], points)
        self.assertEqual([r.status for r in results], ["ok"] * 24)
        self.assertEqual([r.job_id for r in results[:8]], [jobs[0]] * 8)
        self.assertEqual([r.job_id for r in results[8:16]], [jobs[1]] * 8)
        self.assertEqual([r.job_id for r in results[16:]], [jobs[2]] * 8)
        self.assertEqual([r.models_staged for r in results[:8]], [True] * 8)
        self.assertEqual([r.models_staged for r in results[8:16]], [False] * 8)
        self.assertEqual([r.models_staged for r in results[16:]], [True] * 8)
        self.assertTrue(all(r.engine_version == "47" and r.seconds == 72.6 for r in results))
        self.assertEqual(batch_mod.assemble(points, results), results)

    def test_standalone_replay_does_not_read_or_stamp_the_live_bench(self):
        tb, _, report = self.fleet_report(["a", "b", "c"])
        report["environment"]["netlist_closure"] = recorded_closure(tb.dut, tb.netlist)
        with mock.patch.object(Path, "open", side_effect=AssertionError("opened a file")):
            results = batch_mod.swept_results(report, tb)
        self.assertEqual({r.dut_sha256 for r in results}, {""})

    def test_a_job_named_above_the_output_directory_claims_no_corner(self):
        """Three workers of eight corners each, and the run's output sits
        under a directory named like one of them. Each corner keeps the job
        whose directory holds its unit, and that worker's staging report: no
        worker is credited with the whole grid (issue #2060)."""
        jobs = ["klt-sim-5ed5f3149f9d", "klt-sim-6b1d19f46b3b", "klt-sim-ef3ffd578c4e"]
        for parent in jobs:
            for outdir in (f"/w/{parent}/swept.out", f"/w/{parent}", f"C:\\w\\{parent}\\swept.out"):
                with self.subTest(outdir=outdir):
                    tb, points, report = self.fleet_report(jobs, outdir=outdir)
                    results = batch_mod.swept_results(report, tb)
                    self.assertEqual([r.job_id for r in results], [job for job in jobs for _ in range(8)])
                    self.assertEqual([r.models_staged for r in results], [True] * 8 + [False] * 8 + [True] * 8)
                    self.assertEqual(batch_mod.assemble(points, results), results)
                    record = self.record(results, tb=tb, points=points)
                    self.assertEqual(record["environment"]["models_staged"], "mixed")

    def test_a_numeric_job_id_keeps_its_own_workers_staging_state(self):
        """A job id is the same job whether the receipt spells it as a
        number or as text: the artifacts path, the roll-up and the ``fleet[]``
        slot all name it, so its corners keep what its worker reported and
        never the state the other two workers agree on (issue #1976)."""
        number, digits = 20261214001, "20261214001"
        for rollup_id, receipt_id in ((number, number), (number, digits), (digits, number)):
            with self.subTest(rollup_id=rollup_id, receipt_id=receipt_id):
                jobs = ["klt-sim-5ed5f3149f9d", rollup_id, "klt-sim-ef3ffd578c4e"]
                tb, points, report = self.fleet_report(jobs, receipt_ids=[jobs[0], receipt_id, jobs[2]])
                results = batch_mod.swept_results(report, tb)
                self.assertEqual([r.job_id for r in results], [jobs[0]] * 8 + [digits] * 8 + [jobs[2]] * 8)
                self.assertEqual([r.models_staged for r in results], [True] * 8 + [False] * 8 + [True] * 8)
                self.assertEqual(batch_mod.assemble(points, results), results)
                # The record then says so, rather than that every worker ran
                # the client's models.
                record = self.record(results, tb=tb, points=points)
                self.assertEqual(record["environment"]["models_staged"], "mixed")
                text = report_mod.render_record(record, tb.experiment)
                self.assertIn("mixed worker reports", text)
                self.assertNotIn("staged from this client", text)
                self.assertIn(
                    f"batch job `{digits}`: `{points[8].corner_id}` -- model inputs: image models", text
                )

    def test_an_identified_job_without_a_receipt_stays_unknown(self):
        """The corner's path names its job, and that job's worker said
        nothing: a null ``fleet[]`` slot, or a slot that names another job.
        Its staging state is unknown -- what the other workers ran says
        nothing about this one (issue #1976)."""
        jobs = ["klt-sim-5ed5f3149f9d", "klt-sim-6b1d19f46b3b", "klt-sim-ef3ffd578c4e"]
        for middle in (None, "klt-sim-another"):
            with self.subTest(middle=middle):
                tb, _, report = self.fleet_report(jobs, receipt_ids=[jobs[0], middle, jobs[2]])
                results = batch_mod.swept_results(report, tb)
                self.assertEqual([r.job_id for r in results], [jobs[0]] * 8 + [jobs[1]] * 8 + [jobs[2]] * 8)
                self.assertEqual([r.models_staged for r in results], [True] * 8 + [None] * 8 + [True] * 8)

    def test_an_unattributed_corner_takes_the_state_the_listed_jobs_agree_on(self):
        """No artifacts path names a job, so every corner takes the roll-up
        and the one state the jobs it lists agree on. A ``fleet[]`` receipt
        for a job the roll-up does not list has no vote (issue #1976)."""
        jobs = ["klt-sim-5ed5f3149f9d", "klt-sim-6b1d19f46b3b", "klt-sim-ef3ffd578c4e"]
        unlisted = {"job_id": "klt-sim-unlisted", "state": "done",
                    "worker_environment": {"pdk": {"models_staged": False}}}
        for name, receipt_ids, extra, expected in (
            ("the listed jobs disagree", jobs, (), None),
            ("the listed jobs that reported agree", [jobs[0], None, jobs[2]], (), True),
            ("an unlisted job disagrees", [jobs[0], None, jobs[2]], (unlisted,), True),
            ("only an unlisted job reported", [None, None, None], (unlisted,), None),
        ):
            with self.subTest(name):
                tb, _, report = self.fleet_report(
                    jobs, receipt_ids=receipt_ids, attributed=False, extra_receipts=extra
                )
                results = batch_mod.swept_results(report, tb)
                self.assertEqual({r.job_id for r in results}, {", ".join(jobs)})
                self.assertEqual({r.models_staged for r in results}, {expected})

    def test_missing_report_metadata_leaves_staging_unknown(self):
        corner = {
            "corner_id": "x", "process": "tt", "temperature_c": 27.0,
            "params": {"vdd_val": 3.3, "rate_val": 742.5, "temp_c": 27.0},
            "status": "pass", "measurements": [],
        }
        for metadata in ({}, {"environment": None}, {"environment": {}},
                         {"environment": {"remote": None}}, {"environment": {"remote": {}}}):
            with self.subTest(metadata=metadata):
                [result] = batch_mod.swept_results({"corners": [corner], **metadata}, self.tb)
                self.assertIsNone(result.models_staged)

    def test_a_receipt_naming_no_job_makes_every_point_an_error(self):
        self.set_modes({"swept": "nojob"})
        results = self.run_leg()
        self.assertEqual({r.status for r in results}, {"error"})
        self.assertEqual({r.message for r in results}, {"report names no batch job_id"})
        self.assertTrue(all(r.measurements == {} for r in results))
        self.assertEqual(self.record(results)["status"], "error")

    def test_a_completed_limit_failure_is_a_measured_point_and_a_fail_record(self):
        self.set_modes({"swept": "fail"})
        results = self.run_leg()
        self.assertEqual([r.status for r in results], ["ok"] * 24)
        self.assertTrue(all(r.measurements for r in results))
        record = self.record(results)
        self.assertEqual(record["status"], "pass")
        # The verdict is the harness's own: the stub's 1e-13 values are below
        # whatever the bench checks, so let a check say so.
        tb = dataclasses_replace_checks(self.tb, {"vout": {"min": 1.0}})
        results = self.run_leg(tb=tb, points=grid_of(tb, corners=["tt", "ff"], temperatures_c=[-40.0, 27.0]))
        record = self.record(results, tb=tb)
        self.assertEqual((record["status"], record["grid"]["points_ok"]), ("fail", 24))
        self.assertEqual(len(record["checks"]["failures"]), 24)

    def test_an_errored_corner_is_an_error_point_not_an_incomplete_leg(self):
        self.set_modes({"swept": "error"})
        results = self.run_leg()
        self.assertEqual(results[0].status, "error")
        self.assertEqual(results[0].message, "unknown subcircuit")
        self.assertEqual(results[0].missing, list(self.tb.measure))
        self.assertEqual([r.status for r in results[1:]], ["ok"] * 23)
        self.assertEqual(self.record(results)["status"], "error")

    def test_diagnostics_are_read_only_for_a_non_ok_corner(self):
        """The record path keeps its diagnostic parsing lazy: the shared
        formatter sees only the corner of a point that is not ``ok``, whose
        empty diagnostics fall back to the corner's status (issue #782)."""
        self.set_modes({"swept": "error"})
        with mock.patch.object(
            batch_mod, "diagnostic_summary", wraps=batch_mod.diagnostic_summary
        ) as summarize:
            results = self.run_leg()
        self.assertEqual([r.status for r in results], ["error"] + ["ok"] * 23)
        # Only the errored corner reaches the formatter -- the report's own
        # entry -- and its summary is the point's message.
        [call] = summarize.call_args_list
        self.assertEqual((call.args[0]["status"], call.args[0]["diagnostics"][0]["message"]), ("error", "unknown subcircuit"))
        self.assertEqual([r.message for r in results], ["unknown subcircuit"] + [""] * 23)
        # A non-ok corner that carries no diagnostic at all falls back to
        # quoting its status.
        bare = {
            "corner_id": "x", "process": "tt", "temperature_c": 27.0,
            "params": {"vdd_val": 3.3, "rate_val": 742.5, "temp_c": 27.0},
            "status": "inconclusive", "diagnostics": [], "measurements": [],
        }
        [result] = batch_mod.swept_results(
            {"status": "error", "corners": [bare], "environment": {"remote": {"job_id": "j"}}}, self.tb
        )
        self.assertEqual(
            (result.status, result.message, result.missing),
            ("error", "klt sim corner status 'inconclusive'", list(self.tb.measure)),
        )

    def test_a_corner_that_left_a_measurement_out_is_failed(self):
        self.set_modes({"swept": "missing"})
        results = self.run_leg()
        self.assertEqual(results[0].status, "failed")
        self.assertEqual(results[0].missing, list(self.tb.measure)[:1])
        self.assertEqual(self.record(results)["status"], "error")

    def test_a_report_that_does_not_map_onto_the_grid_exactly_once_records_nothing(self):
        for mode in ("extra", "drop", "noidentity", "wrongidentity"):
            with self.subTest(mode=mode):
                self.set_modes({"swept": mode})
                with self.assertRaises(batch_mod.BatchError) as caught:
                    self.run_leg()
                message = str(caught.exception)
                if mode == "noidentity":
                    self.assertIn("unknown process corner ''", message)
                else:
                    self.assertIn("batch grid not fully accounted for", message)

    def test_a_reply_log_keeps_its_point_name_up_to_the_filename_limit(self):
        fits, overlong = make_point(temp_c=1e-239), make_point(temp_c=1e-240)
        self.assertEqual([len(p.log_name) for p in (fits, overlong)], [255, 256])
        self.assertEqual(
            list(batch_mod._reply_log_names([fits, overlong, None], "swept")),
            [fits.log_name, "swept.unmapped-2.log", "swept.unmapped-3.log"],
        )

    def test_a_lost_shard_is_resumed_once_and_the_leg_records(self):
        self.set_modes({"swept": LOST})
        results = self.run_leg(log_dir=self.tmp / "logs")
        self.assertEqual(self.submits(), 2)
        self.assertEqual([r.status for r in results], ["ok"] * 24)
        self.assertEqual({r.job_id for r in results}, {"job-swept-0", "job-swept-1", "job-swept-2"})
        log = (self.tmp / "logs" / f"{self.points[-1].corner_id}.log").read_text()
        self.assertEqual(log.count("$ " + shlex.quote(str(self.klt)) + " sim "), 2)
        self.assertIn("=== resume after 8 corner(s) that never ran ===\n", log)
        self.assertIn("exit=4\n", log)
        self.assertIn(" --resume\nexit=0\n", log.split("=== resume", 1)[1])

    def test_a_reclaimed_shard_is_resumed_once_too(self):
        self.set_modes({"swept": INTERRUPTED})
        results = self.run_leg()
        self.assertEqual(self.submits(), 2)
        self.assertEqual([r.status for r in results], ["ok"] * 24)

    def test_a_decoded_report_is_released_before_the_next_launch(self):
        """Issue #2201: once nothing more is read from a decoded report it is
        dropped before the next ``klt sim`` starts -- the one the resume of a
        lost shard replaces, and a finished request's before the next
        request's submit -- so no report of an earlier submit is held through
        a capacity wait. Each report decoded is weakly referenced, and the
        ones still alive are counted before every launch."""
        per_rate = per_rate_testbench(self)
        for name, tb, points, modes in (
            ("one request", self.tb, self.points, {"swept": LOST}),
            ("two requests", per_rate, grid_of(per_rate, corners=["tt"], temperatures_c=[27.0]),
             {"swept-1": LOST, "swept-2": LOST}),
        ):
            with self.subTest(leg=name):
                self.set_modes(modes)
                with self.live_decoded_reports() as (decoded, alive):
                    results = self.run_leg(tb=tb, points=points, log_dir=self.tmp / "logs" / name)
                launches = 2 * len(modes)
                self.assertEqual([r.status for r in results], ["ok"] * len(points))
                self.assertEqual(len(decoded), launches)
                self.assertEqual(alive, [0] * launches)
                self.assertEqual(sum(ref() is not None for ref in decoded), 0)

    def test_a_shard_still_unrun_after_the_resume_stops_the_leg_with_its_logs_kept(self):
        self.set_modes({"swept": LOST_FOREVER})
        reported = []
        with self.assertRaises(batch_mod.LegIncomplete) as caught:
            self.run_leg(on_result=reported.append, log_dir=self.tmp / "logs")
        self.assertEqual(self.submits(), 2)
        self.assertEqual(reported, [])
        message = str(caught.exception)
        self.assertIn("batch leg incomplete: 8 of this request's 24 unit(s) never ran on the fleet", message)
        self.assertIn("lost_shard: 8 corner(s) (" + self.points[-8].corner_id, message)
        self.assertIn(f"resumed the request once and kept its shard map under {self.tmp / 'work' / 'swept.out'}", message)
        self.assertIn("nothing may be recorded", message)
        self.assertEqual(len(list((self.tmp / "logs").glob("*.log"))), 24)
        log = (self.tmp / "logs" / f"{self.points[-1].corner_id}.log").read_text()
        self.assertIn('"code": "lost_shard"', log)
        self.assertIn('"resumable": true', log)
        self.assertNotIsInstance(caught.exception, batch_mod.CapacityRefused)

    def test_unrun_summary_groups_the_codes_matched_for_each_report_corner(self):
        def corner(name, *codes):
            return {"corner_id": name, "diagnostics": [{"code": code} for code in codes]}

        corners = [
            corner("unit-8", "lost_shard", "batch_poll_timeout", "lost_shard"),
            corner("unit-3", "limit_failed"),
            corner("unit-6", "lost_shard", "batch_job_failed"),
            corner("unit-2", "limit_failed", "lost_shard"),
            corner("unit-1", "lost_shard"),
        ]
        unrun = batch_mod._unrun_corners({"corners": corners})
        self.assertEqual(len(unrun), 4)
        # Formatting uses the matches captured at submission time.
        corners[0]["diagnostics"].clear()
        self.assertEqual(
            batch_mod._unrun_summary(unrun),
            "batch_poll_timeout: 1 corner(s) (unit-8); "
            "lost_shard: 4 corner(s) (unit-8, unit-6, unit-2, ...); "
            "batch_job_failed: 1 corner(s) (unit-6)",
        )

    def test_a_coordinate_that_is_not_finite_names_no_point(self):
        """Issue #1937: a non-finite temperature, supply or rate is refused
        as a ``BatchError`` -- an oversized integer too, which used to
        overflow ``float()`` -- so the unrun summary still falls back to
        klt's own id for it. An absent or null rate stays a rateless point."""
        echo = {"corner_id": "tt/unit-0", "process": "tt", "temperature_c": 27, "params": {"vdd_val": 3.3}}
        self.assertEqual(batch_mod.swept_point(echo), make_point())
        nulled = {**echo, "params": {**echo["params"], "rate_val": None}}
        self.assertIsNone(batch_mod.swept_point(nulled).rate_mbps)
        for field in ("temperature_c", "vdd_val", "rate_val"):
            for bad in (float("inf"), float("-inf"), float("nan"), 10**400):
                with self.subTest(field=field, bad=repr(bad)[:8]):
                    corner = {**echo, "params": dict(echo["params"]), "diagnostics": [{"code": "lost_shard"}]}
                    (corner if field == "temperature_c" else corner["params"])[field] = bad
                    with self.assertRaisesRegex(batch_mod.BatchError, f"names no {field}$"):
                        batch_mod.swept_point(corner)
                    named = {**echo, "corner_id": "tt/unit-1", "diagnostics": [{"code": "lost_shard"}]}
                    unrun = batch_mod._unrun_corners({"corners": [corner, named]})
                    self.assertEqual(
                        batch_mod._unrun_summary(unrun),
                        f"lost_shard: 2 corner(s) (tt/unit-0, {make_point().corner_id})",
                    )

    def test_an_unrun_shard_klt_cannot_resume_is_not_resubmitted(self):
        self.set_modes({"swept": LOST})
        with mock.patch.object(batch_mod, "_resumable", return_value=False):
            with self.assertRaises(batch_mod.LegIncomplete) as caught:
                self.run_leg()
        self.assertEqual(self.submits(), 1)
        self.assertIn("klt sim kept its shard map under", str(caught.exception))

    def test_a_whole_request_refused_for_capacity_is_resubmitted_then_stops_the_leg(self):
        self.set_modes({"swept": REFUSED})
        with self.assertRaises(batch_mod.CapacityRefused) as caught:
            self.run_leg(log_dir=self.tmp / "logs")
        self.assertEqual(self.submits(), 4)
        message = str(caught.exception)
        self.assertIn("batch leg stopped on a fleet capacity refusal: the swept request was still refused after 3 resubmits [batch_no_capacity]", message)
        self.assertIn("0 of 24 points measured, 24 not measured (1 request refused for capacity)", message)
        self.assertEqual(sorted(p.name for p in (self.tmp / "logs").iterdir()), ["swept.no-report.log"])
        log = (self.tmp / "logs" / "swept.no-report.log").read_text()
        self.assertEqual(log.count('"code": "batch_no_capacity"'), 4)
        self.assertIn("=== resubmit 3 of 3 after capacity refusal [batch_no_capacity] ===\n", log)

    def test_a_later_refusal_counts_the_requested_points_earlier_requests_measured(self):
        tb = per_rate_testbench(self)
        points = grid_of(tb, corners=["tt"], temperatures_c=[27.0])
        for mode, measured in (
            ("ok", 3), ("fail", 3), ("missing", 2), ("error", 2), ("drop", 2), ("extra", 3), ("dup", 3),
            ("swap-all", 0), ("swap-first", 2),
        ):
            with self.subTest(first_request=mode):
                self.set_modes({"swept-1": mode, "swept-2": REFUSED})
                with self.assertRaises(batch_mod.CapacityRefused) as caught:
                    self.run_leg(tb=tb, points=points)
                self.assertIn(
                    f"{measured} of 6 points measured, {6 - measured} not measured "
                    "(1 request refused for capacity)",
                    str(caught.exception),
                )

    def test_a_request_refused_once_then_launched_records_normally(self):
        self.set_modes({"swept": [REFUSED, "ok"]})
        results = self.run_leg(log_dir=self.tmp / "logs")
        self.assertEqual(self.submits(), 2)
        self.assertEqual([r.status for r in results], ["ok"] * 24)
        log = (self.tmp / "logs" / f"{self.points[0].corner_id}.log").read_text()
        self.assertIn("=== resubmit 1 of 3 after capacity refusal [batch_no_capacity] ===\n", log)
        self.assertIn('"code": "batch_no_capacity"', log)
        self.assertNotIn("--resume", log)

    def test_reportless_resubmit_uses_the_final_attempts_diagnosis(self):
        self.set_modes({"swept": [REFUSED, "jsonerr"]})
        message = "klt sim exit 1, no JSON report: batch backend failed: launch template missing"
        with (
            mock.patch.object(batch_mod, "_stderr_error", wraps=batch_mod._stderr_error) as decode,
            self.assertRaisesRegex(batch_mod.BatchError, message) as caught,
        ):
            self.run_leg()
        self.assertNotIsInstance(caught.exception, batch_mod.CapacityRefused)
        self.assertEqual(self.submits(), 2)
        self.assertEqual(decode.call_count, 2)
        self.assertTrue((self.tmp / "work" / "swept.no-report.log").exists())

    def test_every_kept_command_line_reaches_a_shell_as_the_arguments_launched(self):
        """Issue #2101: the launcher's returned transcript, a corner's log
        and a request's no-report log show one ``$ `` line per submit, and
        each is copied into a shell -- the ``--resume`` line of a leg that
        lost a shard first of all. Joined with bare spaces, a directory
        named ``eye[1]`` was a pattern that named the request and the
        output directory of the leg in ``eye1`` beside it, and a space made
        one path two arguments. Every line is the launched argument list
        quoted, so either shell hands back what the stub was started with."""
        base = make_temp_dir(self)
        points = grid_of(self.tb, corners=["tt"], temperatures_c=[27.0])
        refusal = "=== resubmit {} of 3 after capacity refusal [batch_no_capacity] ===\n"
        for (name, neighbour), (mode, error, separators) in itertools.product(
            PASTE_DIRECTORIES,
            (
                (LOST, None, ["", "=== resume after 6 corner(s) that never ran ===\n"]),
                (REFUSED, batch_mod.CapacityRefused, [""] + [refusal.format(n) for n in (1, 2, 3)]),
            ),
        ):
            with self.subTest(directory=name, mode=mode):
                self.tmp = base / mode / name
                self.tmp.mkdir(parents=True)
                self.install_stub()
                self.set_modes({"swept": mode})
                with self.recorded_submits() as seen:
                    if error is None:
                        self.run_leg(points=points, log_dir=self.tmp / "logs")
                    else:
                        with self.assertRaises(error):
                            self.run_leg(points=points, log_dir=self.tmp / "logs")
                submit = [
                    str(self.klt), "sim", str(self.tmp / "work" / "swept.request.json"), "--backend", "batch",
                    "--wait-for-capacity", "600", "--format", "json", "-o", str(self.tmp / "work" / "swept.out"),
                ]
                launched = [list(proc.args) for proc, _ in seen]
                self.assertEqual(
                    launched, [submit, submit + ["--resume"]] if mode == LOST else [submit] * 4
                )
                if neighbour:
                    # What a leg beside this one leaves for the pattern to find.
                    shutil.copytree(self.tmp, self.tmp.with_name(neighbour))
                returned = [transcript for _, transcript in seen]
                for transcript in returned:
                    self.assertEqual(len(logged_commands(transcript)), 1)
                    self.assertIn("\n--- stdout ---\n", transcript)
                logs = {log.name: log.read_text() for log in (self.tmp / "logs").iterdir()}
                if mode == LOST:
                    self.assertEqual(sorted(logs), sorted(p.log_name for p in points))
                    self.assertFalse(any("--- stdout ---" in log for log in logs.values()))
                else:
                    # The reportless log is the returned transcripts, each
                    # behind the line saying why it was submitted again.
                    self.assertEqual(
                        logs, {"swept.no-report.log": "".join(map("".join, zip(separators, returned)))}
                    )
                # One line per submit in every log, the line the launcher returned.
                commands = [command for transcript in returned for command in logged_commands(transcript)]
                for log in logs.values():
                    self.assertEqual(logged_commands(log), commands)
                    for separator in separators:
                        self.assertIn(separator, log)
                for shell in PASTE_SHELLS:
                    self.assertEqual([pasted_argv(shell, command, base) for command in commands], launched, shell)

    def test_a_missing_klt_is_a_batch_error_and_never_a_local_run(self):
        with mock.patch("subprocess.run", wraps=subprocess.run) as run, self.assertRaisesRegex(
            batch_mod.BatchError, "no local fallback"
        ):
            self.run_leg(klt=str(self.tmp / "nope"))
        for call in run.call_args_list:
            self.assertNotIn("ngspice", str(call.args[0][0]))

    def test_separate_requests_cannot_share_a_corner_log(self):
        tb = per_rate_testbench(self)
        # Only 742.5 selects the short window, but both rates print as 742p5.
        points = [make_point(rate_mbps=rate) for rate in (742.5, 742.50001)]
        self.assertEqual(points[0].log_name, points[1].log_name)
        seen = []
        with self.assertRaisesRegex(batch_mod.BatchError, "duplicate point"):
            self.run_leg(tb=tb, points=points, on_result=seen.append)
        self.assertEqual(self.submits("swept-2"), 1)
        self.assertEqual(seen, [])

    def test_the_leg_writes_one_body_and_one_request_per_analysis(self):
        tb = per_rate_testbench(self)
        points = grid_of(tb, corners=["tt"], temperatures_c=[27.0])
        seen = []
        results = self.run_leg(tb=tb, points=points, on_result=seen.append)
        self.assertEqual([r.point for r in seen], points)
        work = self.tmp / "work"
        self.assertEqual(
            sorted(p.name for p in work.iterdir() if p.suffix in (".spice", ".json")),
            ["swept-1.body.spice", "swept-1.request.json", "swept-2.body.spice", "swept-2.request.json"],
        )
        first = json.loads((work / "swept-1.request.json").read_text())
        second = json.loads((work / "swept-2.request.json").read_text())
        self.assertEqual(first["analysis"]["args"], "2e-12 5e-9")
        self.assertEqual(second["analysis"]["args"], "2e-12 20e-9")
        self.assertEqual(first["corners"]["params"], {"vdd_val": [2.97, 3.3, 3.63], "rate_val": [742.5] * 3})
        self.assertEqual(second["corners"]["params"], {"vdd_val": [2.97, 3.3, 3.63], "rate_val": [270.0] * 3})
        self.assertIn(".param rate_val=742.5\n", (work / "swept-1.body.spice").read_text())
        self.assertIn(".param rate_val=270.0\n", (work / "swept-2.body.spice").read_text())
        self.assertEqual([r.status for r in results], ["ok"] * 6)
        self.assertEqual([r.job_id for r in results], ["job-swept-1-0", "job-swept-2-0"] * 3)
        self.assertEqual(self.submits("swept-1"), 1)
        self.assertEqual(self.submits("swept-2"), 1)

    def test_the_shared_grid_preparation_reaches_the_request_and_the_results(self):
        tb, dut_path = dut_testbench(self, rates_mbps=[742.5], transient={"tstep_s": 1e-12, "tstop_s": 5e-9}, analyses=["tran 1e-12 5e-9"])
        points = grid_of(tb, temperatures_c=[27.0])
        with counted_byte_reads(dut_path) as reads, mock.patch.object(
            batch_mod, "_prepare_options", wraps=batch_mod._prepare_options
        ) as options:
            results = self.run_leg(tb=tb, points=points, timeout_s=99, stage_model_inputs=True)
        self.assertEqual(len(reads), 1)
        self.assertEqual(options.call_count, 1)
        self.assertEqual({r.dut_sha256 for r in results}, {tb.dut_sha256})
        request = json.loads((self.tmp / "work" / "swept.request.json").read_text())
        self.assertEqual(request["options"]["timeout_s"], 99)
        self.assertIs(request["options"]["stage_model_inputs"], True)
        self.assertIn(".param rate_val=742.5", (self.tmp / "work" / "swept.body.spice").read_text())

    def test_both_requests_share_one_read_of_each_input_even_for_legacy_replies(self):
        tb = tb_mod.load(SIM_DIR / "cml-driver-eye-mask")
        points = grid_of(tb, corners=["tt"], temperatures_c=[27.0])
        with counted_byte_reads(tb.dut) as dut, counted_byte_reads(tb.netlist) as fragment:
            results = self.run_leg(tb=tb, points=points)
        self.assertEqual((self.submits("swept-1"), self.submits("swept-2")), (1, 1))
        self.assertEqual((len(dut), len(fragment)), (1, 1))
        self.assertEqual({r.dut_sha256 for r in results}, {tb.dut_sha256})

    def test_the_body_and_git_use_the_same_targets_for_linked_inputs(self):
        tb, dut = dut_testbench(self)
        targets = []
        for path in (dut, tb.netlist):
            target = path.rename(path.with_suffix(".original"))
            path.symlink_to(target)
            targets.append(target)

        with (
            mock.patch.object(tb_mod, "REPO_ROOT", tb.directory),
            mock.patch.object(batch_mod, "_git_ignored", return_value=False) as ignored,
        ):
            self.run_leg(tb=tb, points=grid_of(tb))
        self.assertEqual(ignored.call_args_list, [mock.call(path) for path in targets])
        body = (self.tmp / "work" / "swept.body.spice").read_text()
        for target in targets:
            self.assertIn(f'.include "{target}"', body)

    def test_jobs_bound_the_shard_jobs_in_flight(self):
        self.run_leg(jobs=5)
        request = json.loads((self.tmp / "work" / "swept.request.json").read_text())
        self.assertEqual(request["batch"]["max_concurrent_jobs"], 5)
        self.run_leg(jobs=0)
        request = json.loads((self.tmp / "work" / "swept.request.json").read_text())
        self.assertEqual(request["batch"]["max_concurrent_jobs"], 1)

    def test_an_empty_grid_submits_nothing(self):
        _, count = batch_mod.dry_run_swept_text(self.tb, fake_pdk(), [])
        self.assertEqual(count, 0)
        with mock.patch.object(batch_mod, "_exec_klt", side_effect=AssertionError("should not run")):
            self.assertEqual(self.run_leg(points=[]), [])

    def test_a_non_product_grid_is_refused_before_any_submit(self):
        points = self.points[:5]
        with mock.patch.object(batch_mod, "_exec_klt", side_effect=AssertionError("should not run")):
            with self.assertRaisesRegex(batch_mod.BatchError, "full process x temperature"):
                self.run_leg(points=points)


class JobOfCornerTests(unittest.TestCase):
    """``_job_of_corner``: the directory above a corner's unit names its job,
    and no other part of the path does (issue #2060)."""

    JOBS = ("klt-sim-5ed5f3149f9d", "klt-sim-6b1d19f46b3b", "20261214001")
    UNIT = "ff_novdd_n40C_params_c568"

    def job_of(self, log=None, deck=None):
        entry = {"corner_id": "x", "artifacts": {"log": log, "deck": deck, "raw": None}}
        return batch_mod._job_of_corner(entry, set(self.JOBS))

    def test_the_job_directory_names_the_job_under_either_separator(self):
        """Absolute, drive-rooted and relative to the output directory; a log,
        a deck or both; a text id or the digits of a numeric one."""
        roots = (("", "w", "swept.out"), ("C:", "w", "swept.out"), ("swept.out",), ())
        for job, sep, root in itertools.product(self.JOBS, "/\\", roots):
            log = sep.join((*root, job, self.UNIT, "ngspice.log"))
            deck = sep.join((*root, job, self.UNIT, "corner.cir"))
            for name, paths in (("log", (log, None)), ("deck", (None, deck)), ("both", (log, deck))):
                with self.subTest(job=job, sep=sep, root=root, paths=name):
                    self.assertEqual(self.job_of(*paths), job)

    def test_a_job_id_elsewhere_in_the_path_names_no_job(self):
        other, job = self.JOBS[0], self.JOBS[1]
        for path, expected in (
            # Above the job's own directory: the job's directory still wins.
            (f"/w/{other}/swept.out/{job}/{self.UNIT}/ngspice.log", job),
            (f"/w/{other}/{job}/{self.UNIT}/ngspice.log", job),
            (f"{other}\\{job}\\{self.UNIT}\\ngspice.log", job),
            # Above a flat (unsplit) layout, or a unit kept deeper or shallower.
            (f"/{other}/w/swept.out/{self.UNIT}/ngspice.log", ""),
            (f"/w/swept.out/{other}/{self.UNIT}/extra/ngspice.log", ""),
            (f"/w/swept.out/{other}/ngspice.log", ""),
            (f"/w/swept.out/{self.UNIT}/{other}", ""),
            (f"{other}/ngspice.log", ""),
            (other, ""),
            ("", ""),
        ):
            for name, paths in (("log", (path, None)), ("deck", (None, path)), ("both", (path, path))):
                with self.subTest(path=path, paths=name):
                    self.assertEqual(self.job_of(*paths), expected)

    def test_the_log_is_read_before_the_deck(self):
        first, second = self.JOBS[0], self.JOBS[1]
        under = "/w/swept.out/{}/" + self.UNIT + "/{}"
        self.assertEqual(
            self.job_of(under.format(first, "ngspice.log"), under.format(second, "corner.cir")), first
        )
        # A log that names no known job leaves the deck to say.
        for log in (under.format("klt-sim-unlisted", "ngspice.log"), f"/w/swept.out/{self.UNIT}/ngspice.log"):
            with self.subTest(log=log):
                self.assertEqual(self.job_of(log, under.format(second, "corner.cir")), second)

    def test_artifacts_that_name_no_path_name_no_job(self):
        known = set(self.JOBS)
        path = f"/w/swept.out/{self.JOBS[0]}/{self.UNIT}/ngspice.log"
        for artifacts in (None, {}, [path], path, {"log": None, "deck": None}, {"log": 7, "deck": [path]}):
            with self.subTest(artifacts=artifacts):
                self.assertEqual(batch_mod._job_of_corner({"corner_id": "x", "artifacts": artifacts}, known), "")
        self.assertEqual(batch_mod._job_of_corner({"corner_id": "x"}, known), "")
        self.assertEqual(batch_mod._job_of_corner({"artifacts": {"log": path}}, set()), "")


def dataclasses_replace_checks(tb, checks):
    """``tb`` with its ``checks`` replaced (a frozen dataclass)."""
    import dataclasses

    return dataclasses.replace(tb, checks=checks)


def run_closure(request_path, *, ships_pdk=True, ignored=False):
    """The ``environment.netlist_closure`` klt records for a submitted body:
    the body, the files it includes in order,
    then the files those include. An include left to the worker follows them
    all with no digest. klt 0.10.0, 0.10.14 and 0.10.19 agree on this order."""
    files = [request_path.with_name(json.loads(request_path.read_text())["netlist"])]
    left_to_worker = []
    for file in files:  # grows during the walk, which makes it breadth first
        for target in re.findall(r'^\.include "(.+)"$', file.read_text(), re.MULTILINE):
            path = file.parent / target
            if "libs.tech" in path.parts and not (ships_pdk and path.is_file()):
                left_to_worker.append(
                    {"target": target, "sha256": None, "unhashed_reason": "env_var"}
                )
            elif path not in files:
                files.append(path)
    entries = recorded_closure(*files)
    if ignored:
        for entry in entries:
            entry.update(path=None, scope="external")
    return entries + left_to_worker


class SweptCliTests(StubKlt, unittest.TestCase):
    """``run_corners.py --backend batch`` end to end against the stub: the
    batch backend's one record leg."""

    REASON = "debugging the swept leg, not evidence"

    def setUp(self):
        self.tmp = make_temp_dir(self)
        self.tb = per_rate_testbench(self)
        self.install_stub()

    def cli(self, *extra, tb=None, pdk=None, scratch=None):
        out, err = io.StringIO(), io.StringIO()
        scratch = scratch or self.tmp / "scratch"
        with (
            mock.patch.object(cli_mod, "find_pdk", return_value=pdk or fake_pdk()),
            mock.patch.object(cli_mod, "WORK_DIR", scratch / "work"),
            mock.patch.object(evidence_store_mod, "STAGE_ROOT", scratch / "stage"),
            mock.patch.object(batch_mod, "KLT", str(self.klt)),
            mock.patch.object(
                batch_mod, "engine_summary", wraps=batch_mod.engine_summary
            ) as engines,
            mock.patch.object(evidence_store_mod, "preflight") as preflight,
            mock.patch.object(
                evidence_store_mod, "store_run", return_value={"manifest": "m", "entries": []}
            ) as store,
            mock.patch.object(report_mod, "write_netlist_snapshot", return_value=Path("s")) as snapshot,
            mock.patch.object(report_mod, "write_record", return_value=Path("r")) as write,
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = cli_mod.main(
                [str((tb or self.tb).directory), "--backend", "batch", "--corners", "tt", "--temps", "27"]
                + list(extra)
            )
        return {
            "code": code,
            "out": out.getvalue(),
            "err": err.getvalue(),
            "record": write.call_args.args[0] if write.called else None,
            "engines": engines,
            "preflighted": preflight.called,
            "stored": store.called,
            "snapshotted": snapshot.called,
            "stored_logs": store.call_args.args[2] if store.called else None,
        }

    def test_the_preview_prints_the_swept_requests_and_submits_nothing(self):
        tb = transient_testbench(self)
        run = self.cli("--dry-run", tb=tb)
        self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
        points = grid_of(tb, corners=["tt"], temperatures_c=[27.0])
        self.assertEqual(
            run["out"],
            batch_mod.dry_run_swept_text(tb, fake_pdk(), points, max_concurrent_jobs=batch_mod.MAX_IN_FLIGHT)[0],
        )
        self.assertIn("# 1 request(s) over 6 point(s); nothing submitted", run["err"])
        self.assertIsNone(run["record"])
        self.assertFalse(run["stored"])
        self.assertEqual(self.submits(), 0)
        self.assertEqual(run["engines"].call_count, 0)

    def test_j_reaches_the_request_in_the_preview(self):
        tb = transient_testbench(self)
        run = self.cli("--dry-run", "-j", "4", tb=tb)
        points = grid_of(tb, corners=["tt"], temperatures_c=[27.0])
        self.assertEqual(run["out"], batch_mod.dry_run_swept_text(tb, fake_pdk(), points, max_concurrent_jobs=4)[0])

    def test_a_grid_that_spells_one_log_twice_is_refused_before_any_submit(self):
        """Issue #1959: the swept leg's results name ``<corner-id>.log`` per
        point, so a grid holding one name twice would file two readings under
        one log. Each axis collides on its own here; before the check the
        stub took one submission per collision and the leg exited 2 after
        it."""
        for axis, extra, log in (
            ("supply", ("--supply-tol", ".001"), "tt_27c_3.30v_742p5mbps.log"),
            ("temperature", ("--supply-tol", "0", "--temps", "27", "27.00001"), "tt_27c_3.30v_742p5mbps.log"),
            ("bit rate", ("--supply-tol", "0", "--rates", "270", "270.00001"), "tt_27c_3.30v_270mbps.log"),
        ):
            with self.subTest(axis=axis):
                run = self.cli(*extra, "--no-write")
                self.assertEqual(run["code"], cli_mod.EXIT_ENVIRONMENT, run["err"])
                self.assertIn(f"would write one log, {log}", run["err"])
                self.assertEqual(self.submits(), 0)
                self.assertIsNone(run["record"])
                self.assertFalse(run["stored"])
                self.assertFalse(run["preflighted"])

    def test_startup_bodies_and_record_cite_one_pdk_sample(self):
        """Issue #1129: the install changes between two submissions of a leg."""
        pdk = metadata_pdk(self, NAMED_SOURCES)
        submit = batch_mod._submit_swept

        def change_then_submit(*args, **kwargs):
            (pdk.path / "SOURCES").write_text(LEGACY_SOURCES)
            return submit(*args, **kwargs)

        with (
            mock.patch.object(batch_mod, "_submit_swept", side_effect=change_then_submit),
            counted_sources_reads() as reads,
        ):
            run = self.cli("--subset-reason", self.REASON, pdk=pdk)
        self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
        self.assertEqual(len(reads), 1)
        bodies = list(self.tmp.glob("scratch/work/**/*.body.spice"))
        self.assertEqual(len(bodies), 2)
        for body in bodies:
            self.assertIn("pdk=gf180mcuD@9a8b7c6d", body.read_text())
        self.assertIn("pdk       : gf180mcuD @ 9a8b7c6d", run["out"])
        self.assertEqual(run["record"]["environment"]["pdk"]["open_pdks_version"], "9a8b7c6d")

    def test_a_leg_records_every_point_with_its_job_and_one_log_per_corner(self):
        run = self.cli("--subset-reason", self.REASON)
        self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
        record = run["record"]
        self.assertEqual((record["grid"]["points"], record["grid"]["points_ok"]), (6, 6))
        self.assertEqual(record["status"], "pass")
        self.assertEqual(record["subset_reason"], self.REASON)
        self.assertEqual(record["environment"]["backend"], "batch")
        self.assertEqual(record["environment"]["ngspice"], "ngspice-46")
        self.assertEqual(record["environment"]["models_staged"], None)
        rows = record["points"]
        self.assertEqual([row["corner_id"] for row in rows], [p.corner_id for p in grid_of(self.tb, corners=["tt"], temperatures_c=[27.0])])
        engines = run["engines"]
        engines.assert_called_once()
        self.assertCountEqual(
            [(r.point.corner_id, r.engine_version) for r in engines.call_args.args[0]],
            [(row["corner_id"], "46") for row in rows],
        )
        self.assertEqual([row["batch_job_id"] for row in rows], ["job-swept-1-0", "job-swept-2-0"] * 3)
        self.assertEqual([row["log"] for row in rows], [f"{row['corner_id']}.log" for row in rows])
        text = report_mod.render_record(record, self.tb.experiment)
        self.assertEqual(
            [line for line in text.splitlines() if line.startswith("  - batch job ")],
            [f"  - batch job `{row['batch_job_id']}`: `{row['corner_id']}`" for row in rows],
        )
        staged = sorted(p.name for p in run["stored_logs"].iterdir())
        self.assertEqual(staged, sorted(f"{row['corner_id']}.log" for row in rows))
        self.assertTrue(run["preflighted"] and run["stored"] and run["snapshotted"])
        self.assertIn("backend   : batch (one klt sim request per analysis)\n", run["out"])
        self.assertIn("summary (6/6 points ok", run["out"])
        self.assertEqual(run["out"].count("ok   "), 6)
        request = json.loads(next(self.tmp.glob("**/swept-1.request.json")).read_text())
        self.assertEqual(request["batch"]["max_concurrent_jobs"], batch_mod.MAX_IN_FLIGHT)

    def _replay(self, tb, replies, *args, pdk=None):
        processes = [
            (subprocess.CompletedProcess(["klt", "sim"], 0, json.dumps(report), ""), "")
            for report in replies
        ]
        with mock.patch.object(batch_mod, "_exec_klt", side_effect=processes):
            return self.cli(*args, tb=tb, pdk=pdk)

    def _assert_input_refused(self, run, problem):
        self.assertEqual(run["code"], cli_mod.EXIT_SIM_ERROR, run["err"])
        self.assertIn(problem, run["err"])
        self.assertNotIn("ok   ", run["out"])
        self.assertNotIn("summary (", run["out"])
        self.assertFalse(run["stored"])
        self.assertFalse(run["snapshotted"])
        self.assertIsNone(run["record"])

    def test_schematic_eye_reply_cannot_stand_in_for_the_extracted_assembly(self):
        tb = tb_mod.load(SIM_DIR / "cml-driver-eye")
        archive = tb.experiment_dir / "envelopes" / "20261221-172854-912c5fd.json"
        reply = json.loads(archive.read_text())
        assembly = "layout/sim/gf180_tmds_pad_ring_assembly_dut.spice"
        grid = ("--stage-models", "--corners", "mos", "--temps", "-40", "27", "125")
        for args in ((), ("--no-write",)):
            with self.subTest(args=args):
                run = self._replay(tb, [reply], *grid, *args, "--dut", assembly)
                self._assert_input_refused(run, f"DUT {assembly}")
                control = self._replay(tb, [reply], *grid, *args)
                self.assertEqual(control["code"], cli_mod.EXIT_OK, control["err"])
                self.assertIn("summary (90/90 points ok", control["out"])
                self.assertEqual(control["stored"], not args)

    @unittest.skipUnless((SIM_DIR.parent / ".git").exists(), "needs a Git checkout")
    def test_a_git_ignored_dut_copy_is_matched_by_digest_unless_it_is_named(self):
        """klt 0.10.10 and later record a file Git ignores as ``external``
        with no path; 0.10.0 names it like any other checkout file."""
        tb = tb_mod.load(SIM_DIR / "cml-driver-eye")
        reply = json.loads((tb.experiment_dir / "envelopes" / "20261221-172854-912c5fd.json").read_text())
        body, tracked, fragment = reply["environment"]["netlist_closure"]
        scratch = SIM_DIR / ".work"
        scratch.mkdir(exist_ok=True)
        directory = tempfile.TemporaryDirectory(dir=scratch)
        self.addCleanup(directory.cleanup)
        copy = Path(directory.name) / "frozen.spice"
        shutil.copyfile(tb.dut, copy)
        path = copy.relative_to(SIM_DIR.parent).as_posix()

        named = {**tracked, "path": path}
        external = {"path": None, "scope": "external", "sha256": tracked["sha256"]}
        wrong = {"sha256": "0" * 64}
        grid = ("--corners", "mos", "--temps", "-40", "27", "125")
        frozen = ("--dut", path)
        cases = (
            ("external", frozen, [external, fragment], None),
            ("named", frozen, [named, fragment], None),
            ("external, wrong digest", frozen, [{**external, **wrong}, fragment], f"DUT {path}"),
            ("missing", frozen, [fragment], f"DUT {path}"),
            ("named, wrong digest", frozen, [external, {**named, **wrong}, fragment], f"DUT {path}"),
            ("named twice", frozen, [named, named, fragment], f"DUT {path}"),
            ("tracked DUT as external", (), [external, fragment], f"DUT {tracked['path']}"),
            (
                "tracked fragment as external", frozen,
                [external, {**external, "sha256": fragment["sha256"]}],
                f"testbench {fragment['path']}",
            ),
        )
        for (label, dut, entries, problem), mode in itertools.product(cases, ((), ("--no-write",))):
            altered = {
                **reply, "environment": {**reply["environment"], "netlist_closure": [body, *entries]}
            }
            with self.subTest(closure=label, mode=mode):
                run = self._replay(tb, [altered], *grid, *dut, *mode)
                if problem is None:
                    self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
                    self.assertIn("summary (90/90 points ok", run["out"])
                    self.assertEqual(run["stored"], not mode)
                else:
                    self._assert_input_refused(run, problem)

    def test_only_a_file_git_ignores_may_go_unnamed(self):
        root, git = init_git_repo(self)
        (root / ".gitignore").write_text("scratch/\n")
        (root / "scratch").mkdir()
        files = {
            "tracked.spice": False, "untracked.spice": False,
            "scratch/forced.spice": False, "scratch/frozen.spice": True,
        }
        for name in files:
            (root / name).write_text("* dut\n")
        git("add", "--force", "tracked.spice", "scratch/forced.spice")
        with mock.patch.object(batch_mod, "REPO_ROOT", root):
            self.assertEqual({name: batch_mod._git_ignored(root / name) for name in files}, files)
            # Without an answer from Git, the exact path is still required.
            with mock.patch.object(batch_mod, "_git", return_value=None):
                self.assertFalse(batch_mod._git_ignored(root / "scratch/frozen.spice"))

    def test_a_restored_edit_to_an_external_fragment_stops_a_leg_without_a_dut(self):
        tb = dc_testbench(self)
        original = tb.netlist.read_bytes()
        launch = batch_mod._exec_klt

        def submit(request_path, *args, **kwargs):
            try:
                tb.netlist.write_bytes(original + b"\nCextra out 0 2p\n")
                proc, transcript = launch(request_path, *args, **kwargs)
                report = json.loads(proc.stdout)
                report["environment"]["netlist_closure"] = run_closure(request_path)
                proc.stdout = json.dumps(report)
                return proc, transcript
            finally:
                tb.netlist.write_bytes(original)

        with mock.patch.object(batch_mod, "_exec_klt", side_effect=submit):
            run = self.cli("--subset-reason", self.REASON, tb=tb)
        self.assertEqual(tb.netlist.read_bytes(), original)
        self._assert_input_refused(run, f"testbench {tb.netlist}")

    def test_a_named_dut_must_be_included_directly_by_the_body(self):
        """A wrapper can change the circuit while still including the exact
        DUT selected for a different run. Only the wrapper's run can pass."""
        fixture, dut = dut_testbench(self)
        directory = tempfile.TemporaryDirectory(dir=SIM_DIR.parent)
        self.addCleanup(directory.cleanup)
        tb = tb_mod.load(shutil.copytree(fixture.directory, Path(directory.name) / "testbench"))
        wrapper = tb.directory / "wrapper.spice"
        wrapper.write_text(f'.include "{dut.name}"\n.param extra_load=0.01p\n')
        pdk = metadata_pdk(self)
        pdk.design_include.parent.mkdir(parents=True)
        pdk.design_include.write_text("* design\n")
        launch = batch_mod._exec_klt

        def submit(request_path, *args, **kwargs):
            proc, transcript = launch(request_path, *args, **kwargs)
            report = json.loads(proc.stdout)
            report["environment"]["netlist_closure"] = run_closure(request_path, ships_pdk=ships_pdk)
            replies.append(report)
            proc.stdout = json.dumps(report)
            return proc, transcript

        for ships_pdk, mode in itertools.product((True, False), ((), ("--no-write",))):
            with self.subTest(ships_pdk=ships_pdk, mode=mode):
                args = ("--subset-reason", self.REASON, *mode)
                replies = []
                with mock.patch.object(batch_mod, "_exec_klt", side_effect=submit):
                    control = self.cli(*args, "--dut", str(wrapper), tb=tb, pdk=pdk)
                self.assertEqual(control["code"], cli_mod.EXIT_OK, control["err"])
                self.assertEqual(control["stored"], not mode)
                run = self._replay(tb, replies, *args, pdk=pdk)
                self._assert_input_refused(run, f"DUT {tb.dut.relative_to(SIM_DIR.parent)}")
                self.assertIn(f"environment.netlist_closure[{2 if ships_pdk else 1}]", run["err"])

    def test_a_malformed_entry_cannot_shift_a_nested_fragment_into_place(self):
        tb, _ = dut_testbench(self)
        launch = batch_mod._exec_klt

        def submit(request_path, *args, **kwargs):
            proc, transcript = launch(request_path, *args, **kwargs)
            report = json.loads(proc.stdout)
            # Only the nested backup has the expected fragment's digest.
            entries = run_closure(request_path)
            entries.insert(2, malformed)
            report["environment"]["netlist_closure"] = entries
            proc.stdout = json.dumps(report)
            return proc, transcript

        for malformed, mode in itertools.product((None, "bad entry"), ((), ("--no-write",))):
            with (
                self.subTest(entry=malformed, mode=mode),
                mock.patch.object(batch_mod, "_exec_klt", side_effect=submit),
            ):
                run = self.cli("--subset-reason", self.REASON, *mode, tb=tb)
                self._assert_input_refused(run, "environment.netlist_closure[2]")

    @unittest.skipUnless((SIM_DIR.parent / ".git").exists(), "needs a Git checkout")
    def test_a_nested_backup_cannot_vouch_for_a_changed_unnamed_input(self):
        """The changed file includes a copy of the expected bytes, and is
        restored by copy before collection. The DUT's own nested include is
        not a problem, whether or not klt ships the PDK include."""
        with_dut, _ = dut_testbench(
            self, dut_body='.include "cell.spice"\n.subckt dut_under_test\n.ends\n'
        )
        (with_dut.directory / "cell.spice").write_text("* cell\n")
        pdk = metadata_pdk(self)
        pdk.design_include.parent.mkdir(parents=True)
        pdk.design_include.write_text("* design\n")
        ignored = SIM_DIR / ".work"
        ignored.mkdir(exist_ok=True)
        launch = batch_mod._exec_klt

        def submit(request_path, *args, **kwargs):
            original = path.read_bytes()
            if edited:
                path.with_name("backup.spice").write_bytes(original)
                path.write_text('.include "backup.spice"\n.param extra_load=0.01p\n')
            proc, transcript = launch(request_path, *args, **kwargs)
            report = json.loads(proc.stdout)
            report["environment"]["netlist_closure"] = run_closure(
                request_path, ships_pdk=ships_pdk, ignored=parent is not None
            )
            proc.stdout = json.dumps(report)
            path.write_bytes(original)
            return proc, transcript

        benches = ((with_dut, "DUT"), (with_dut, "testbench"), (dc_testbench(self), "testbench"))
        for (fixture, role), parent, ships_pdk, edited, mode in itertools.product(
            benches, (None, ignored), (True, False), (True, False), ((), ("--no-write",))
        ):
            with (
                self.subTest(
                    role=role, dut=fixture is with_dut, ignored=parent is not None,
                    ships_pdk=ships_pdk, edited=edited, mode=mode,
                ),
                tempfile.TemporaryDirectory(dir=parent) as directory,
                mock.patch.object(batch_mod, "_exec_klt", side_effect=submit),
            ):
                tb = tb_mod.load(
                    shutil.copytree(fixture.directory, Path(directory).resolve() / "testbench")
                )
                path = tb.dut if role == "DUT" else tb.netlist
                run = self.cli("--subset-reason", self.REASON, *mode, tb=tb, pdk=pdk)
                if edited:
                    self._assert_input_refused(run, f"{role} ")
                    self.assertIn("environment.netlist_closure[", run["err"])
                else:
                    self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
                    self.assertEqual(run["stored"], not mode)

    def test_a_symlink_at_collection_cannot_redirect_the_input_check(self):
        """A nested include can have the expected bytes while the file
        directly included by the submitted body has changed."""
        fixture, _ = dut_testbench(self)
        launch = batch_mod._exec_klt

        def submit(request_path, *args, **kwargs):
            if edited:
                path.write_text('.include "backup.spice"\nCextra out 0 2p\n')
            proc, transcript = launch(request_path, *args, **kwargs)
            report = json.loads(proc.stdout)
            report["environment"]["netlist_closure"] = run_closure(request_path)
            proc.stdout = json.dumps(report)
            # The original bytes are back before collection in both cases.
            path.unlink()
            path.symlink_to(backup)
            return proc, transcript

        for role, edited, mode in itertools.product(
            ("DUT", "testbench"), (True, False), ((), ("--no-write",))
        ):
            with (
                self.subTest(role=role, edited=edited, mode=mode),
                tempfile.TemporaryDirectory(dir=SIM_DIR.parent) as directory,
                mock.patch.object(batch_mod, "_exec_klt", side_effect=submit),
            ):
                tb = tb_mod.load(shutil.copytree(fixture.directory, Path(directory) / "testbench"))
                path = tb.dut if role == "DUT" else tb.netlist
                backup = path.with_name("backup.spice")
                shutil.copyfile(path, backup)
                run = self.cli("--subset-reason", self.REASON, *mode, tb=tb)
                if edited:
                    submitted = path.relative_to(SIM_DIR.parent).as_posix()
                    self._assert_input_refused(run, f"{role} {submitted}")
                else:
                    self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
                    self.assertEqual(run["stored"], not mode)

    def test_a_restored_edit_made_before_the_fragment_is_hashed_stops_the_leg(self):
        """The reply and the expected digest both describe the edited bytes,
        and publication would compare the restored file with the loaded text."""
        tb = dc_testbench(self)
        original = b"* fragment\nV1 out 0 1\nR1 out 0 1k\n"
        tb.netlist.write_bytes(original)
        prepare, launch = batch_mod._prepare_dut, batch_mod._exec_klt

        edits = {
            "added card": original + b"Cextra out 0 2p\n",
            # ngspice drops a lone CR and joins the cards on either side of it.
            "joined cards": original.replace(b"1\nR1", b"1\rR1"),
            "undecodable": original + b"* \xff\n",
        }

        def submit_then_restore(request_path, *args, **kwargs):
            proc, transcript = launch(request_path, *args, **kwargs)
            report = json.loads(proc.stdout)
            report["environment"]["netlist_closure"] = run_closure(request_path)
            proc.stdout = json.dumps(report)
            tb.netlist.write_bytes(original)
            return proc, transcript

        for (edit, edited), args in itertools.product(
            edits.items(), (("--subset-reason", self.REASON), ("--no-write",))
        ):
            def edit_then_prepare(bench, edited=edited):
                tb.netlist.write_bytes(edited)
                return prepare(bench)

            with (
                self.subTest(edit=edit, args=args),
                mock.patch.object(batch_mod, "_prepare_dut", side_effect=edit_then_prepare),
                mock.patch.object(batch_mod, "_exec_klt", side_effect=submit_then_restore) as submit,
            ):
                tb.netlist.write_bytes(original)
                run = self.cli(*args, tb=tb)
                self._assert_input_refused(run, f"the testbench netlist {tb.netlist} changed")
                submit.assert_not_called()

    def test_only_the_second_eye_mask_reply_has_bad_inputs(self):
        tb = tb_mod.load(SIM_DIR / "cml-driver-eye-mask")
        archives = tb.experiment_dir / "envelopes"
        first, second = [
            json.loads((archives / f"{record_id}.json").read_text())
            for record_id in ("20261221-165706-62f5951", "20261221-165707-62f5951")
        ]
        # Keep the tt, 27 C rows for each rate, with the captured files intact.
        for report in (first, second):
            report["corners"] = [
                row for row in report["corners"]
                if row["process"] == "tt" and row["temperature_c"] == 27
            ]

        env = dict(second["environment"])
        body, dut, fragment = env.pop("netlist_closure")
        error = {"netlist_closure_error": "include not found"}
        faults = [
            ({"netlist_closure": None}, "netlist_closure"),
            ({"netlist_closure": {}}, "netlist_closure"),
            ({"netlist_closure": [body, dut, body, fragment]}, fragment["path"]),
            ({"netlist_closure": [body, dut, fragment, None]}, "netlist_closure[3]"),
            (error, "netlist_closure_error"),
            ({**second["environment"], **error}, "netlist_closure_error"),
        ]
        for entry, other in ((dut, fragment), (fragment, dut)):
            for bad in (
                [], [entry, entry], [{**entry, "scope": "external"}], [{**entry, "sha256": "0" * 64}],
            ):
                faults.append(({"netlist_closure": [body, other, *bad]}, entry["path"]))
        for args in (("--subset-reason", self.REASON), ("--no-write",)):
            control = self._replay(tb, [first, second], *args)
            self.assertEqual(control["code"], cli_mod.EXIT_OK, control["err"])
            for fields, problem in faults:
                altered = {**second, "environment": {**env, **fields}}
                with (
                    self.subTest(args=args, fields=fields),
                    mock.patch.object(batch_mod, "PointResult", wraps=batch_mod.PointResult) as point,
                ):
                    run = self._replay(tb, [first, altered], *args)
                    self._assert_input_refused(run, problem)
                    self.assertIn("swept-2", run["err"])
                    self.assertEqual(point.call_count, len(first["corners"]))

    def test_multiline_diagnostic_stays_in_one_result_cell(self):
        tb = tb_mod.load(SIM_DIR / "cml-driver-eye")
        grid = ("--corners", "mos", "--temps", "-40", "27", "125")

        def results(record):
            text = report_mod.render_record(record, tb.experiment)
            return parse_results(Record(self.tmp / "eye.md", text))

        baseline = self.cli(*grid, tb=tb, scratch=self.tmp / "baseline")
        message = "unknown subcircuit | X1\ncheck include"
        self.set_modes({"swept": "error:" + message})
        run = self.cli(*grid, tb=tb)
        self.assertEqual(run["code"], cli_mod.EXIT_SIM_ERROR, run["err"])
        record = run["record"]
        self.assertEqual(record["grid"]["points_ok"], 89)
        candidate = results(record)
        names, rows, verdicts = candidate
        self.assertEqual(names, list(tb.measure))
        self.assertEqual(list(rows), [point["corner_id"] for point in record["points"]])
        first = record["points"][0]
        self.assertEqual(verdicts[first["corner_id"]], "ERROR — unknown subcircuit &#124; X1 check include")
        self.assertEqual(first["message"], message)
        self.assertIn(message, run["out"])
        self.assertIn(json.dumps(message), (run["stored_logs"] / first["log"]).read_text())

        deltas, unmatched, _ = compare(results(baseline["record"]), candidate)
        self.assertEqual(unmatched, [])
        self.assertEqual([(d["pairs"], d["shared"]) for d in deltas], [(89, 90)] * len(tb.measure))

    def test_repeated_status_stops_before_resume_or_publication_and_keeps_stdout(self):
        # Even a resumable lost shard and a capacity code cannot justify
        # another submit when the reply itself is ambiguous.
        for statuses in REPEATED_STATUSES:
            stdout = (
                '{"corners": [{' + statuses + ', "diagnostics": [{"code": "lost_shard"}]}],'
                ' "environment": {"remote": {"resumable": true}}}\n'
            )
            stderr = '{"error": {"code": "batch_no_capacity", "message": "full"}}\n'
            proc = subprocess.CompletedProcess(["klt", "sim"], 0, stdout, stderr)
            scratch = make_temp_dir(self)
            with (
                self.subTest(statuses=statuses),
                mock.patch.object(batch_mod, "_exec_klt", return_value=(proc, "")) as submit,
            ):
                run = self.cli("--subset-reason", self.REASON, scratch=scratch)
                submit.assert_called_once()
                self.assertEqual(run["code"], cli_mod.EXIT_SIM_ERROR)
                self.assertIn("stdout: object repeats key 'status'", run["err"])
                self.assertNotIn("summary (", run["out"])
                self.assertFalse(run["stored"])
                self.assertFalse(run["snapshotted"])
                self.assertIsNone(run["record"])
                [log] = scratch.rglob("*.log")
                self.assertEqual(log.name, "swept-1.no-report.log")
                self.assertIn(f"--- stdout ---\n{stdout}\n--- stderr ---\n{stderr}", log.read_text())

    def test_crossed_replies_stop_the_leg_before_progress_or_publication(self):
        # Together the two reports still cover every point exactly once.
        for mode, args in itertools.product(
            ("swap-all", "swap-first"), (("--subset-reason", self.REASON), ("--no-write",))
        ):
            with self.subTest(mode=mode, args=args):
                self.set_modes({"swept-1": mode, "swept-2": mode})
                run = self.cli(*args)
                self.assertEqual(run["code"], cli_mod.EXIT_SIM_ERROR, run["err"])
                self.assertIn("missing point tt_27c_2.97v_742p5mbps", run["err"])
                self.assertIn("unexpected point tt_27c_2.97v_270mbps", run["err"])
                self.assertNotIn("ok   ", run["out"])
                self.assertNotIn("summary (", run["out"])
                self.assertFalse(run["stored"])
                self.assertFalse(run["snapshotted"])
                self.assertIsNone(run["record"])

    def test_an_undeclared_parameter_in_one_reply_row_stops_the_leg_before_progress_or_publication(self):
        # Every point still comes back exactly once (issue #2113): only the
        # last row of the last reply names a parameter no request swept.
        last = "tt/novdd/27.0C/params:vdd_val=3.63,rate_val=270.0,temp_c=27.0,duty_pct=44.375"
        for args in (("--subset-reason", self.REASON), ("--no-write",)):
            with self.subTest(args=args):
                self.set_modes({"swept-2": "undeclared"})
                run = self.cli(*args)
                self.assertEqual(run["code"], cli_mod.EXIT_SIM_ERROR, run["out"])
                self.assertEqual(
                    run["err"], f"error: undeclared swept parameters at {last}: ['duty_pct']\n"
                )
                self.assertNotIn("ok   ", run["out"])
                self.assertNotIn("summary (", run["out"])
                self.assertFalse(run["stored"])
                self.assertFalse(run["snapshotted"])
                self.assertIsNone(run["record"])

    def test_a_scratch_tree_under_a_job_named_directory_records_each_corners_own_job(self):
        """End to end, with the scratch tree under a directory that spells one
        of the leg's own job ids: the record cites, for every corner, the job
        whose directory holds its unit, and says the workers disagreed rather
        than that all of them ran one set of models (issue #2060)."""
        tb = transient_testbench(self)
        grid = ("--corners", "tt", "ff", "--temps", "-40", "27", "--subset-reason", self.REASON)
        self.set_modes({"swept": "staged:mixed"})
        jobs = ["job-swept-0", "job-swept-1", "job-swept-2"]
        for parent in (None, *jobs):
            with self.subTest(parent=parent):
                run = self.cli(*grid, tb=tb, scratch=self.tmp / parent / "scratch" if parent else None)
                self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
                record = run["record"]
                self.assertEqual((record["grid"]["points"], record["grid"]["points_ok"]), (24, 24))
                rows = record["points"]
                self.assertEqual([row["batch_job_id"] for row in rows], [job for job in jobs for _ in range(8)])
                self.assertEqual([row["models_staged"] for row in rows], [True] * 8 + [False] * 8 + [True] * 8)
                self.assertEqual(record["environment"]["models_staged"], "mixed")
                text = report_mod.render_record(record, tb.experiment)
                self.assertIn("- Model inputs: mixed worker reports", text)
                self.assertNotIn("staged from this client", text)
                self.assertEqual(
                    [line for line in text.splitlines() if line.startswith("  - batch job ")],
                    [
                        f"  - batch job `{row['batch_job_id']}`: `{row['corner_id']}` -- model inputs: "
                        + ("image models" if row["batch_job_id"] == jobs[1] else "staged")
                        for row in rows
                    ],
                )

    def test_retry_rejects_leftover_logs_before_upload(self):
        """A failed leg leaves no Markdown to reserve its record ID (#1982)."""
        install_fake_klt(self, self.tmp / "bin")
        for mode, leftover in (("drop", "ff_27c_3.30v.log"), ("jsonerr", "swept.no-report.log")):
            tb = dc_testbench(self)
            root = tb.experiment_dir.parent
            args = [
                str(tb.directory), "--backend", "batch", "--temps", "27",
                "--supply-tol", "0", "--subset-reason", self.REASON, "--corners", "tt",
            ]
            err = io.StringIO()
            with (
                self.subTest(mode=mode),
                frozen_clock(),
                mock.patch.object(cli_mod, "find_pdk", return_value=fake_pdk()),
                mock.patch.object(cli_mod, "REPO_ROOT", root),
                mock.patch.object(cli_mod, "WORK_DIR", root / "work"),
                mock.patch.object(batch_mod, "KLT", str(self.klt)),
                mock.patch.object(evidence_store_mod, "STAGE_ROOT", root / "stage"),
                mock.patch.object(evidence_store_mod, "preflight"),
                mock.patch.object(evidence_store_mod, "subprocess", wraps=subprocess) as uploader,
                contextlib.redirect_stderr(err),
            ):
                self.set_modes({"swept": mode})
                code, _ = run_cli(cli_mod.main, [*args, "ff"])
                self.assertEqual(code, cli_mod.EXIT_SIM_ERROR, err.getvalue())
                [stale] = (root / "stage").rglob("*.log")
                self.assertEqual(stale.name, leftover)
                original = stale.read_bytes()

                self.set_modes({})
                code, out = run_cli(cli_mod.main, args)
                self.assertIn("summary (1/1 points ok", out)
                self.assertEqual(code, cli_mod.EXIT_ENVIRONMENT, err.getvalue())
                self.assertIn(str(stale.parent), err.getvalue())
                uploader.run.assert_not_called()
                self.assertEqual(stale.read_bytes(), original)
                self.assertTrue((stale.parent / "tt_27c_3.30v.log").is_file())
                self.assertFalse((root / "manifests").exists())
                self.assertFalse((tb.experiment_dir / report_mod.SNAPSHOT_DIR).exists())
                self.assertFalse((tb.experiment_dir / report_mod.RECORDS_DIR).exists())

                # With the leftover set aside, the same point stores once.
                stale.rename(root / leftover)
                code, _ = run_cli(cli_mod.main, args)
                self.assertEqual(code, cli_mod.EXIT_OK, err.getvalue())
                uploader.run.assert_called_once()
                [manifest] = (root / "manifests").rglob("*.manifest.json")
                [entry] = json.loads(manifest.read_text())["entries"]
                self.assertEqual(Path(entry["name"]).name, "tt_27c_3.30v.log")

    def test_an_incomplete_leg_exits_nonzero_and_writes_nothing(self):
        self._assert_incomplete_leg(("--subset-reason", self.REASON), "stage")

    def test_an_incomplete_no_write_leg_names_the_work_directory(self):
        self._assert_incomplete_leg(("--no-write",), "work")

    def _assert_incomplete_leg(self, argv, scratch_dir, mode=LOST_FOREVER):
        self.set_modes({"swept-2": mode})
        run = self.cli(*argv)
        self.assertEqual(run["code"], cli_mod.EXIT_SIM_ERROR, run["err"])
        self.assertEqual(self.submits("swept-2"), 2)
        self.assertIsNone(run["record"])
        self.assertFalse(run["snapshotted"])
        self.assertFalse(run["stored"])
        self.assertIn("error: batch leg incomplete: 3 of this request's 3 unit(s) never ran on the fleet (lost_shard: 3 corner(s)", run["err"])
        self.assertIn("nothing recorded", run["err"])
        self.assertNotIn("summary (", run["out"])
        [log_dir] = [p.parent for p in self.tmp.glob(f"**/{scratch_dir}/**/tt_27c_3.30v_270mbps.log")]
        self.assertIn(f"the klt transcripts are in {log_dir}\n", run["err"])
        self.assertEqual(len(list(log_dir.glob("*.log"))), 6)
        self.assertIn('"code": "lost_shard"', (log_dir / "tt_27c_3.30v_270mbps.log").read_text())
        return run["err"], log_dir

    def test_failed_resume_keeps_transcripts_when_coordinates_are_invalid(self):
        err, log_dir = self._assert_incomplete_leg(("--subset-reason", self.REASON), "stage", "lost-unmapped")
        self.assertIn("lost_shard: 3 corner(s) (tt/unit-0, tt_27c_3.30v_270mbps, ../unit-2)", err)
        [shard_map] = self.tmp.glob("scratch/work/**/swept-2.out/batch-shards.json")
        self.assertIn(f"resumed the request once and kept its shard map under {shard_map.parent}", err)
        # Only the middle corner still names a point. The other two report
        # IDs belong in the diagnostic and transcript, never in a path.
        for index, report_id in ((1, "tt/unit-0"), (3, "../unit-2")):
            log = (log_dir / f"swept-2.unmapped-{index}.log").read_text()
            self.assertEqual(log.count(f"$ {shlex.quote(str(self.klt))} sim "), 2)
            self.assertIn(" --resume\nexit=4\n", log)
            self.assertIn(f'"corner_id": "{report_id}"', log)
            self.assertIn('"code": "lost_shard"', log)
            self.assertIn(f'"shard_map": "{shard_map}"', log)

    def test_failed_resume_keeps_transcripts_when_a_reply_spells_an_overlong_log_name(self):
        err, log_dir = self._assert_incomplete_leg(
            ("--subset-reason", self.REASON), "stage", "lost-overlong"
        )
        [shard_map] = self.tmp.glob("scratch/work/**/swept-2.out/batch-shards.json")
        self.assertIn(f"kept its shard map under {shard_map.parent}", err)
        [unmapped] = log_dir.glob("*unmapped*")
        self.assertEqual(unmapped.name, "swept-2.unmapped-1.log")
        log = unmapped.read_text()
        self.assertIn('"temperature_c": 1e-300', log)
        self.assertIn('"code": "lost_shard"', log)

    def test_an_extra_reply_row_with_an_overlong_log_name_is_an_unexpected_point(self):
        for args, scratch_dir in (
            (("--subset-reason", self.REASON), "stage"), (("--no-write",), "work"),
        ):
            with self.subTest(args=args):
                self.set_modes({"swept-2": "extra-overlong"})
                scratch = self.tmp / f"scratch-{scratch_dir}"
                run = self.cli(*args, scratch=scratch)
                self.assertEqual(run["code"], cli_mod.EXIT_SIM_ERROR, run["err"])
                self.assertIn("batch grid not fully accounted for", run["err"])
                extra = make_point(temp_c=1e-300, rate_mbps=270.0)
                self.assertIn(f"unexpected point {extra.corner_id}", run["err"])
                # Both requests' three points and the extra row are all kept.
                logs = {p.name: p for p in (scratch / scratch_dir).rglob("*.log")}
                self.assertEqual(len(logs), 7)
                self.assertIn('"temperature_c": 1e-300', logs["swept-2.unmapped-4.log"].read_text())
                self.assertFalse(run["stored"])
                self.assertFalse(run["snapshotted"])
                self.assertIsNone(run["record"])

    def test_a_copied_resume_line_keeps_its_own_request_beside_a_matching_work_directory(self):
        """Issue #2101: two legs started at one instant share a record id,
        so with one's work directory under ``eye1`` and the other's beside
        it under ``eye[1]`` they keep requests of one name at the same
        depth. These are the two #900 legs
        (``sim/clamp-diode-charge-step/README.md``): SS at -40 C, then TT at
        27 C, which loses its shards and is resumed. Each ``--resume`` line
        the TT leg logged, copied into a shell unquoted, was a pattern: it
        named the -40 C request and that leg's output directory."""
        leg = ("--no-write", "--stage-models", "--supply-tol", "0", "--rates", "270", "742.5", "--timeout", "900")
        with frozen_clock():
            run = self.cli(*leg, "--corners", "ss", "--temps", "-40", "--supply", "2.97", scratch=self.tmp / "eye1")
            self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
            self.set_modes({"swept-1": LOST, "swept-2": LOST})
            with self.recorded_submits() as seen:
                run = self.cli(*leg, "--corners", "tt", "--temps", "27", "--supply", "3.30", scratch=self.tmp / "eye[1]")
            self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
        launched = [list(proc.args) for proc, _ in seen]
        self.assertEqual([argv[-1] == "--resume" for argv in launched], [False, True] * 2)
        [work] = (self.tmp / "eye[1]" / "work").glob("*/*")
        # The neighbour kept the same names at the same depth.
        self.assertTrue((self.tmp / "eye1" / work.relative_to(self.tmp / "eye[1]") / "swept-1.request.json").is_file())
        # One request per rate window, in the order ``--rates`` lists them.
        logs = {
            "tt_27c_3.30v_270mbps.log": ("swept-1", launched[:2]),
            "tt_27c_3.30v_742p5mbps.log": ("swept-2", launched[2:]),
        }
        self.assertEqual(sorted(p.name for p in work.glob("*.log")), sorted(logs))
        for name, (stem, submits) in logs.items():
            commands = logged_commands((work / name).read_text())
            for shell in PASTE_SHELLS:
                with self.subTest(log=name, shell=shell):
                    pasted = [pasted_argv(shell, command, self.tmp) for command in commands]
                    self.assertEqual(pasted, submits)
                    resume = pasted[-1]
                    self.assertEqual(
                        (resume[2], resume[resume.index("-o") + 1], resume[-1]),
                        (str(work / f"{stem}.request.json"), str(work / f"{stem}.out"), "--resume"),
                    )
                    corners = json.loads(Path(resume[2]).read_text())["corners"]
                    self.assertEqual(
                        ([process["name"] for process in corners["process"]], corners["temperature_c"]),
                        (["tt"], [27.0]),
                    )

    def test_a_refused_leg_exits_nonzero_and_writes_nothing(self):
        self.set_modes({"swept-1": REFUSED})
        run = self.cli("--subset-reason", self.REASON)
        self.assertEqual(run["code"], cli_mod.EXIT_SIM_ERROR, run["err"])
        self.assertIn("error: batch leg stopped on a fleet capacity refusal: the swept request was still refused after 3 resubmits [batch_no_capacity]", run["err"])
        self.assertIn("0 of 6 points measured, 6 not measured (1 request refused for capacity)", run["err"])
        self.assertIn("nothing recorded", run["err"])
        self.assertIsNone(run["record"])
        self.assertEqual(self.submits("swept-1"), 4)
        self.assertEqual(self.submits("swept-2"), 0)

    def test_a_leg_refused_at_a_later_request_reports_the_points_already_measured(self):
        self.set_modes({"swept-2": REFUSED})
        run = self.cli("--subset-reason", self.REASON)
        self.assertEqual(run["code"], cli_mod.EXIT_SIM_ERROR, run["err"])
        self.assertIn("error: batch leg stopped on a fleet capacity refusal: the swept request was still refused after 3 resubmits [batch_no_capacity]", run["err"])
        self.assertIn("3 of 6 points measured, 3 not measured (1 request refused for capacity)", run["err"])
        self.assertIn("nothing recorded", run["err"])
        self.assertIsNone(run["record"])
        self.assertFalse(run["snapshotted"])
        self.assertFalse(run["stored"])
        self.assertEqual(self.submits("swept-1"), 1)
        self.assertEqual(self.submits("swept-2"), 4)

    def test_a_limit_failure_records_a_fail_record(self):
        # The stub's ``fail`` verdicts complete every measurement at 1e-13,
        # which the bench's own check then grades: a measured, ``fail`` record.
        tb = per_rate_testbench(self, checks={"x": {"min": 1.0}})
        self.set_modes({"swept-1": "fail", "swept-2": "fail"})
        run = self.cli("--subset-reason", self.REASON, tb=tb)
        self.assertEqual(run["code"], cli_mod.EXIT_CHECK_FAILED, run["err"])
        self.assertEqual((run["record"]["status"], run["record"]["grid"]["points_ok"]), ("fail", 6))
        self.assertEqual(len(run["record"]["checks"]["failures"]), 6)

    def test_a_no_write_run_records_nothing(self):
        run = self.cli("--no-write")
        self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
        self.assertIsNone(run["record"])
        self.assertFalse(run["preflighted"] or run["stored"] or run["snapshotted"])
        self.assertIn("evidence  : not recorded (--no-write)", run["out"])
        # Only the record's environment.ngspice needs the worker versions (#685).
        run["engines"].assert_not_called()
        self.assertIn("summary (6/6 points ok", run["out"])


class CheckedCornersTests(unittest.TestCase):
    """``checked_corners`` -- the row rule both ``klt sim`` corner readers
    read under (issue #2113)."""

    ROW = {
        "corner_id": "tt/unit-0", "process": "tt", "temperature_c": 27,
        "params": {"vdd_val": 3.3, "rate_val": 270, "temp_c": 27},
    }

    def row(self, **params) -> dict:
        return {**self.ROW, "params": {**self.ROW["params"], **params}}

    def test_sound_rows_come_back_themselves_in_report_order(self):
        rows = [
            self.ROW,
            self.row(rate_val=None),
            {**self.ROW, "params": {"vdd_val": 3.3}},
            {**self.ROW, "params": {}},
        ]
        checked = list(batch_mod.checked_corners(rows))
        self.assertEqual(len(checked), len(rows))
        for got, want in zip(checked, rows):
            self.assertIs(got, want)
        self.assertEqual(list(batch_mod.checked_corners([])), [])

    def test_only_the_names_a_caller_declares_join_the_harness_own(self):
        self.assertEqual(
            set(self.ROW["params"]),
            {runner_mod.SUPPLY_PARAM, runner_mod.RATE_PARAM, runner_mod.TEMP_PARAM},
        )
        swept = self.row(duty_pct=44.375)
        with self.assertRaises(batch_mod.BatchError) as caught:
            list(batch_mod.checked_corners([self.ROW, swept]))
        self.assertEqual(
            str(caught.exception), "undeclared swept parameters at tt/unit-0: ['duty_pct']"
        )
        declared = {"duty_pct": (50, 44.375)}
        self.assertEqual(
            list(batch_mod.checked_corners([self.ROW, swept], declared=declared)), [self.ROW, swept]
        )
        # Declaring one name admits no other, and every stray name is listed.
        with self.assertRaisesRegex(batch_mod.BatchError, r": \['cload', 'rterm'\]$"):
            list(batch_mod.checked_corners([self.row(rterm=75, cload=1e-12, duty_pct=50)], declared=declared))

    def test_a_malformed_report_is_refused_as_the_callers_own_error(self):
        for corners, problem in (
            (42, "report corners must be an array"),
            ({"0": self.ROW}, "report corners must be an array"),
            ([None], "report corner must be an object"),
            ([{"corner_id": "tt/unit-0"}], "expected a params object at tt/unit-0"),
            ([{"corner_id": "tt/unit-0", "params": ["vdd_val"]}], "expected a params object at tt/unit-0"),
        ):
            for error in (batch_mod.BatchError, klt_envelope_mod.EnvelopeError):
                with self.subTest(corners=corners, error=error.__name__):
                    with self.assertRaises(batch_mod.BatchError) as caught:
                        list(batch_mod.checked_corners(corners, error=error))
                    self.assertIs(type(caught.exception), error)
                    self.assertEqual(str(caught.exception), problem)

    def test_rows_ahead_of_a_refused_one_are_yielded_first(self):
        # So a caller's own per-row checks keep their place in report order.
        rows = batch_mod.checked_corners([self.ROW, self.row(extra=1)])
        self.assertIs(next(rows), self.ROW)
        with self.assertRaisesRegex(batch_mod.BatchError, r"undeclared swept parameters .*\['extra'\]"):
            next(rows)

    def test_the_record_reader_admits_the_harness_names_and_no_other(self):
        tb = transient_testbench(self)
        row = {**self.ROW, "status": "pass", "measurements": [{"name": "vout", "value": 1.0}]}
        report = {"corners": [row], "environment": {"remote": {"job_id": "j"}}}
        with mock.patch.object(
            batch_mod, "checked_corners", wraps=batch_mod.checked_corners
        ) as checked:
            [result] = batch_mod.swept_results(report, tb)
        checked.assert_called_once_with(report["corners"])
        self.assertEqual((result.status, result.point), ("ok", make_point(rate_mbps=270.0)))
        for corners, problem in (
            (42, "report corners must be an array"),
            ([row, None], "report corner must be an object"),
            ([row, {**row, "params": None}], "expected a params object at tt/unit-0"),
            (
                [row, {**row, "params": {**row["params"], "rterm": 75}}],
                r"undeclared swept parameters at tt/unit-0: \['rterm'\]",
            ),
        ):
            with self.subTest(corners=corners):
                with self.assertRaisesRegex(batch_mod.BatchError, f"^{problem}$"):
                    batch_mod.swept_results({**report, "corners": corners}, tb)


class SweptEnvelopeReplayTests(unittest.TestCase):
    """A committed whole-grid report read by the record path's corner reader.

    The receipts are the 90 corner entries of the committed ``cml-driver-eye``
    signoff envelope (``20261124-052134-d358846``) -- a split run's report of
    the shape every swept request returns -- replayed through
    ``swept_results``, ``assemble`` and ``evaluate_results``. Nothing is
    submitted and the envelope is only read. The grid and the measurement
    contract come from that envelope's committed request, not from the live
    bench: the bench gains measurements and checks over time, and a recorded
    receipt does not. Nor do they come from the report, whose corners are
    held to the points the request asked for (issue #1840).

    A corner's identity is its echo (issue #819 carried into the swept form):
    the point a result is recorded under is the one the receipt names, so a
    report that names the grid back exactly once is the whole check -- and a
    corner whose echo cannot name a point is refused outright, never
    recorded under a guess.

    The pair is read once for the class and every test shares what was read.
    No test edits it: one that needs a different report builds its own
    (``with_own_first_corner``).
    """

    ENVELOPE = SIM_DIR / "cml-driver-eye" / "envelopes" / "20261124-052134-d358846.json"
    REQUEST = ENVELOPE.with_name(f"{ENVELOPE.stem}.request.json")

    @classmethod
    def setUpClass(cls):
        cls.report = json.loads(cls.ENVELOPE.read_text())
        # Released with the class rather than held for the rest of the run.
        cls.addClassCleanup(delattr, cls, "report")
        request = json.loads(cls.REQUEST.read_text())
        # The expected grid, decoded here from the request's own axes and not
        # by the reader under test: every process at every temperature at
        # every paired (supply, rate) row, in the order ``klt sim`` expands
        # them.
        axes = request["corners"]
        supplies, rates = axes["params"]["vdd_val"], axes["params"]["rate_val"]
        if len(supplies) != len(rates):
            raise AssertionError("the request pairs its supplies and rates row by row")
        pairs = zip(supplies, rates)
        cls.keys = [
            (process["name"], temp_c, vdd, rate)
            for process, temp_c, (vdd, rate) in itertools.product(axes["process"], axes["temperature_c"], pairs)
        ]
        cls.points = [make_point(*key) for key in cls.keys]
        # The readers replayed here take a bench's measurement names and its
        # checks and nothing else, so this one is built directly over the
        # archived body: the request's measurements, and no checks.
        cls.tb = tb_mod.Testbench(
            directory=cls.ENVELOPE.parent,
            name=cls.ENVELOPE.stem,
            netlist=cls.ENVELOPE.with_name(request["netlist"]),
            measure={m["name"]: m["name"] for m in request["measurements"]},
        )

    def with_own_first_corner(self) -> dict:
        """The archived report with a first corner the caller may edit.

        The report, its corner list and that corner are copies. Every value
        inside them is still the shared archive's, so an edit sets or removes
        the first corner's own fields and reaches no deeper.
        """
        first, *rest = self.report["corners"]
        return {**self.report, "corners": [dict(first), *rest]}

    def test_the_envelope_is_a_whole_grid_of_distinct_points(self):
        self.assertEqual(len(self.keys), 90)
        axes = [set(axis) for axis in zip(*self.keys)]
        self.assertEqual([len(axis) for axis in axes], [5, 3, 3, 2])
        self.assertEqual(len(self.report["environment"]["remote"]["job_ids"]), 2)

    def test_every_corner_maps_back_to_its_point_and_the_grid_is_whole(self):
        results = batch_mod.swept_results(self.report, self.tb)
        self.assertEqual([r.point for r in results], self.points)
        self.assertEqual([r.status for r in results], ["ok"] * 90)
        self.assertEqual([r.message for r in results], [""] * 90)
        for result in results:
            self.assertEqual(set(result.measurements), set(self.tb.measure))
        self.assertEqual(batch_mod.assemble(self.points, results), results)
        verdict = report_mod.evaluate_results(self.tb, results, expected_points=len(self.points))
        self.assertEqual((verdict["status"], verdict["n_ok"]), ("pass", 90))
        # Null artifact paths and no shard map: every corner takes the
        # receipt's roll-up of both fleet jobs, and the workers' image-PDK
        # staging report they agreed on.
        jobs = ", ".join(self.report["environment"]["remote"]["job_ids"])
        self.assertEqual({r.job_id for r in results}, {jobs})
        self.assertEqual({r.models_staged for r in results}, {False})
        self.assertEqual({r.engine_version for r in results}, {self.report["environment"]["engine_version"]})

    def test_a_corner_whose_echo_names_no_point_is_refused(self):
        """The supported receipt shape with its identity fields absent: the
        corner cannot name a point, so the reader refuses the report rather
        than record any of it under a guess."""
        for absent, message in (
            (("process",), "unknown process corner ''"),
            (("temperature_c",), "names no temperature_c"),
        ):
            with self.subTest(absent=absent):
                report = self.with_own_first_corner()
                for key in absent:
                    report["corners"][0].pop(key)
                with self.assertRaisesRegex(batch_mod.BatchError, message):
                    batch_mod.swept_results(report, self.tb)

    def test_logs_pair_each_result_with_its_own_entry_without_decoding_again(self):
        first, second = self.report["corners"][:2]
        duplicate = {**first, "diagnostics": [{"code": "c", "message": "the later duplicate"}]}
        attempts = [
            ("", subprocess.CompletedProcess(["klt", "sim"], 4, "", "first\n")),
            ("=== resume ===\n", subprocess.CompletedProcess(["klt", "sim", "--resume"], 0, "", "second\n")),
        ]
        head = (
            "$ klt sim\nexit=4\n--- stderr ---\nfirst\n\n"
            "=== resume ===\n$ klt sim --resume\nexit=0\n--- stderr ---\nsecond\n\n"
        )
        fleet = {"job_ids": ["j"], "resumable": False}
        for name, corners in (
            ("reversed", [second, first]),
            ("duplicate", [first, second, duplicate]),
            ("empty", []),
        ):
            with self.subTest(name):
                report = {"corners": corners, "environment": {"remote": fleet}}
                results = batch_mod.swept_results(report, self.tb)
                log_dir = make_temp_dir(self) / name
                with mock.patch.object(batch_mod, "swept_point", side_effect=AssertionError("decoded twice")):
                    names = batch_mod._reply_log_names((r.point for r in results), "swept")
                    batch_mod._write_swept_logs(names, attempts, report, log_dir)
                self.assertEqual(len(results), len(corners))
                # A later entry under the same identity overwrites the earlier one.
                expected = {
                    result.log: f"{head}--- report corner ---\n{json.dumps(entry, indent=2)}\n"
                    f"--- fleet ---\n{json.dumps(fleet, indent=2)}\n"
                    for result, entry in zip(results, corners)
                }
                self.assertEqual({p.name: p.read_text() for p in log_dir.iterdir()}, expected)
                self.assertEqual(len(expected), min(len(corners), 2))

    def test_the_no_report_log_keeps_both_streams_of_every_attempt(self):
        attempts = [
            ("", subprocess.CompletedProcess(["klt", "sim"], 4, "out one\n", "first\n")),
            ("=== resume ===\n", subprocess.CompletedProcess(["klt", "sim", "--resume"], 1, "", "")),
        ]
        log_dir = make_temp_dir(self) / "logs"
        batch_mod._write_no_report_log(attempts, log_dir, "swept")
        self.assertEqual(
            (log_dir / "swept.no-report.log").read_text(),
            "$ klt sim\nexit=4\n--- stdout ---\nout one\n\n--- stderr ---\nfirst\n\n"
            "=== resume ===\n$ klt sim --resume\nexit=1\n--- stdout ---\n\n--- stderr ---\n\n",
        )

    def test_a_report_that_names_the_grid_back_otherwise_records_nothing(self):
        """One corner returned under another's identity: the report names one
        point twice and another not at all, so the grid is not accounted for
        exactly once and no record may be built from it."""
        report = self.with_own_first_corner()
        report["corners"][0].update(process="ss", temperature_c=125.0)
        results = batch_mod.swept_results(report, self.tb)
        self.assertEqual(len(results), 90)
        with self.assertRaisesRegex(batch_mod.BatchError, "batch grid not fully accounted for"):
            batch_mod.assemble(self.points, results)


class UndeclaredSweepReplayTests(unittest.TestCase):
    """The committed four-duty ``cml-driver-duty-eye`` envelope read as the
    reply to an ordinary batch request (issue #2113).

    An ordinary request sweeps supply, rate and temperature and leaves the
    clock duty at the deck default. Each duty slice of the envelope names
    every one of those 45 points exactly once, so coverage cannot tell a
    slice from the ordinary reply: only a row's own ``duty_pct`` echo can.
    The reader used to drop that echo while building the point.

    As in ``SweptEnvelopeReplayTests``, the grid and the measurement names
    come from the envelope's committed request, the archive is only read,
    and every row a test changes is a copy.
    """

    ENVELOPE = SIM_DIR / "cml-driver-duty-eye" / "envelopes" / "20261221-161307-63b4402.json"
    REQUEST = ENVELOPE.with_name(f"{ENVELOPE.stem}.request.json")
    SWEEP = "duty_pct"
    DEFAULT = 50

    @classmethod
    def setUpClass(cls):
        report = json.loads(cls.ENVELOPE.read_text())
        request = json.loads(cls.REQUEST.read_text())
        axes = request["corners"]
        params = axes["params"]
        # The ordinary grid: the request's own axes without the duty.
        pairs = list(dict.fromkeys(zip(params["vdd_val"], params["rate_val"])))
        cls.points = [
            make_point(process["name"], temp_c, vdd, rate)
            for process, temp_c, (vdd, rate) in itertools.product(axes["process"], axes["temperature_c"], pairs)
        ]
        cls.slices = {
            duty: [row for row in report["corners"] if row["params"][cls.SWEEP] == duty]
            for duty in dict.fromkeys(params[cls.SWEEP])
        }
        cls.metadata = {key: value for key, value in report.items() if key != "corners"}
        cls.tb = tb_mod.Testbench(
            directory=cls.ENVELOPE.parent,
            name=cls.ENVELOPE.stem,
            netlist=cls.ENVELOPE.with_name(request["netlist"]),
            measure={m["name"]: m["name"] for m in request["measurements"]},
        )
        for name in ("points", "slices", "metadata", "tb"):
            cls.addClassCleanup(delattr, cls, name)

    def reply(self, rows: list[dict]) -> dict:
        return {**self.metadata, "corners": rows}

    def without_the_echo(self, row: dict) -> dict:
        """``row`` as the old reader saw it, and as an ordinary request's
        reply echoes it: a copy whose ``params`` names no duty."""
        return {**row, "params": {k: v for k, v in row["params"].items() if k != self.SWEEP}}

    def refusal_of(self, rows: list[dict]) -> str:
        with self.assertRaises(batch_mod.BatchError) as caught:
            batch_mod.swept_results(self.reply(rows), self.tb)
        return str(caught.exception)

    def test_coverage_alone_cannot_tell_the_duty_slices_apart(self):
        self.assertEqual(len(self.points), 45)
        self.assertEqual(list(self.slices), [self.DEFAULT, 45, 55, 44.375])
        for duty, rows in self.slices.items():
            with self.subTest(duty=duty):
                results = batch_mod.swept_results(
                    self.reply([self.without_the_echo(row) for row in rows]), self.tb
                )
                ordered = batch_mod.assemble(self.points, results)
                self.assertEqual([r.point for r in ordered], self.points)
                self.assertEqual({r.status for r in ordered}, {"ok"})

    def test_a_slice_that_echoes_its_duty_is_not_the_ordinary_reply(self):
        # The default's own slice too: an ordinary request never swept it.
        for duty, rows in self.slices.items():
            with self.subTest(duty=duty):
                self.assertEqual(
                    self.refusal_of(rows),
                    f"undeclared swept parameters at {rows[0]['corner_id']}: ['{self.SWEEP}']",
                )

    def test_one_row_of_another_duty_cannot_fill_a_point_of_the_ordinary_run(self):
        ordinary = [self.without_the_echo(row) for row in self.slices[self.DEFAULT]]
        substitutions = 0
        for duty, rows in self.slices.items():
            if duty == self.DEFAULT:
                continue
            for index, row in enumerate(rows):
                # The same operating point, measured under another duty.
                self.assertEqual(batch_mod.swept_point(row), self.points[index])
                self.assertEqual(
                    self.refusal_of([*ordinary[:index], row, *ordinary[index + 1:]]),
                    f"undeclared swept parameters at {row['corner_id']}: ['{self.SWEEP}']",
                    (duty, index),
                )
                substitutions += 1
        self.assertEqual(substitutions, 135)


if __name__ == "__main__":
    unittest.main()
