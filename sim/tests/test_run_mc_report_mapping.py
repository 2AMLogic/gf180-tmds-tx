"""``run_mc`` report -> ``Sample`` mapping tests (issue #359).

    python3 -m unittest sim.tests.test_run_mc_report_mapping -v

Report dicts are fed straight into ``run_mc._samples_from_report`` and
``run_mc.run_all`` (with ``_run`` stubbed to return a report), and through
the CLI built on them. The fixtures under ``sim/tests/fixtures/`` are
entries captured from real ``klt sim`` reports (see their ``_provenance``
key). No PDK, ngspice or network.
"""

from __future__ import annotations

import contextlib
import copy
import dataclasses
import gc
import hashlib
import io
import json
import re
import sys
import unittest
import weakref
from pathlib import Path
from unittest import mock

SIM_DIR = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures"
TESTS_DIR = Path(__file__).resolve().parent
for _dir in (SIM_DIR, TESTS_DIR, SIM_DIR / "cml-driver-mismatch"):
    if str(_dir) not in sys.path:
        sys.path.insert(0, str(_dir))

import campaign  # noqa: E402
from _harness_fixtures import fake_pdk, load_run_mc, make_temp_dir, run_cli  # noqa: E402
from harness import batch, evidence_store  # noqa: E402
from harness import evidence_lint  # noqa: E402
from harness.corners import CORNER_SETS, CORNERS  # noqa: E402

run_mc = load_run_mc("cml_driver_mismatch_run_mc_mapping")


def _fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _receipt(job_id: str | None = None, staged: bool | None = None) -> dict:
    """A worker receipt as klt attaches it: ``environment.remote``."""
    remote: dict = {}
    if job_id is not None:
        remote["job_id"] = job_id
    if staged is not None:
        remote["worker_environment"] = {"pdk": {"models_staged": staged}}
    return remote


def _map(report, corners, *, mc: bool, **kw):
    if mc:
        return run_mc._samples_from_report(
            report, corners, lambda i: f"mc{i + 1:03d}", run_mc.PAR_TAIL_NOMINAL, 1,
            lambda c, i: 20260815 + i, **kw,
        )
    return run_mc._samples_from_report(
        report, corners, lambda i: "nominal", run_mc.PAR_TAIL_NOMINAL, 0, lambda c, i: None, **kw
    )


class _Report(dict):
    """A `klt sim` report a test can hold a weak reference to (a plain dict
    supports none), so it can observe when ``run_all`` lets go of one."""


class McReportTests(unittest.TestCase):
    def setUp(self):
        self.report = _fixture("klt_report_mc_tt.json")
        self.samples = _map(self.report, [CORNERS["tt"]], mc=True)

    def test_n_entries_give_n_samples_in_order(self):
        self.assertEqual(len(self.samples), len(self.report["corners"]))
        self.assertEqual([s.label for s in self.samples], ["mc001", "mc002", "mc003"])

    def test_ids_match_the_evidence_lint_grammar(self):
        for s in self.samples:
            self.assertIsNone(evidence_lint.parse_corner_id(s.corner_id), s.corner_id)
        self.assertEqual(self.samples[0].corner_id, "tt_mc001_27c_3.30v")

    def test_ids_come_from_the_shared_corner_id_formatter(self):
        """The mapper hands ``format_corner_id`` its process field with the
        sample label already attached, so PVT and Monte Carlo ids share one
        rule for the temperature and supply fields."""
        formatter = run_mc.format_corner_id

        with mock.patch.object(run_mc, "format_corner_id", wraps=formatter) as formatted:
            samples = _map(self.report, [CORNERS["tt"]], mc=True)

        self.assertEqual(
            formatted.call_args_list,
            [mock.call(f"tt_mc{i:03d}", run_mc.TEMP_C, run_mc.VDD_V) for i in (1, 2, 3)],
        )
        self.assertEqual(
            [s.corner_id for s in samples],
            ["tt_mc001_27c_3.30v", "tt_mc002_27c_3.30v", "tt_mc003_27c_3.30v"],
        )

    def test_seeds_are_the_ones_the_report_states(self):
        stated = [e["monte_carlo"]["seed"] for e in self.report["corners"]]
        self.assertEqual([s.seed for s in self.samples], stated)

    def test_values_and_status_come_from_the_measurements(self):
        first = self.samples[0]
        self.assertEqual(first.status, "ok")
        self.assertEqual(first.swing_dc, 0.4697662)
        self.assertEqual(first.vcm_dc, 3.065116)

    def test_index_extraction_uses_the_trailing_mc_number(self):
        report = copy.deepcopy(self.report)
        report["corners"][0]["corner_id"] = "tt/novdd/27C/mc11"
        # the entry's monte_carlo.sample_index is authoritative (#358) ...
        self.assertEqual(_map(report, [CORNERS["tt"]], mc=True)[0].label, "mc001")
        # ... and the trailing mcN is the fallback when the report states none
        del report["corners"][0]["monte_carlo"]["sample_index"]
        self.assertEqual(_map(report, [CORNERS["tt"]], mc=True)[0].label, "mc012")


class NominalReportTests(unittest.TestCase):
    def setUp(self):
        self.report = _fixture("klt_report_nominal.json")
        self.corners = [CORNERS[n] for n in ("tt", "ss", "ff")]
        self.samples = _map(self.report, self.corners, mc=False)

    def test_one_nominal_sample_per_corner_without_seed(self):
        self.assertEqual([s.corner.name for s in self.samples], ["tt", "ss", "ff"])
        for s in self.samples:
            self.assertEqual(s.label, "nominal")
            self.assertIsNone(s.seed)
            self.assertEqual(s.status, "ok")
            self.assertIsNone(evidence_lint.parse_corner_id(s.corner_id), s.corner_id)
        self.assertEqual(self.samples[1].corner_id, "ss_nominal_27c_3.30v")


class ErrorEntryTests(unittest.TestCase):
    def setUp(self):
        self.report = _fixture("klt_report_mc_tt.json")

    def _graded(self, mutate):
        report = copy.deepcopy(self.report)
        mutate(report["corners"][1])
        samples = _map(report, [CORNERS["tt"]], mc=True)
        self.assertEqual(len(samples), len(self.report["corners"]))  # still counted in N
        return samples

    def test_status_error_is_an_error_sample(self):
        samples = self._graded(lambda e: e.update(status="error"))
        self.assertEqual([s.status for s in samples], ["ok", "error", "ok"])

    def test_status_inconclusive_is_an_error_sample(self):
        samples = self._graded(lambda e: e.update(status="inconclusive"))
        self.assertEqual(samples[1].status, "error")

    def test_missing_vcm_dc_is_an_error_sample(self):
        samples = self._graded(
            lambda e: e.update(measurements=[m for m in e["measurements"] if m["name"] != "vcm_dc"])
        )
        self.assertEqual(samples[1].status, "error")
        self.assertIsNone(samples[1].vcm_dc)

    def test_missing_swing_dc_is_an_error_sample(self):
        samples = self._graded(lambda e: e.update(measurements=[]))
        self.assertEqual(samples[1].status, "error")
        self.assertIsNone(samples[1].swing_dc)


class SampleLogTests(unittest.TestCase):
    """``format_logs`` (issue #598): a successful unit's entry is formatted
    into ``Sample.log`` for a caller that stores it; a failed unit's entry,
    the only diagnostics its sample carries, is formatted either way."""

    def setUp(self):
        self.report = copy.deepcopy(_fixture("klt_report_mc_tt.json"))
        self.report["corners"][1]["status"] = "error"  # mc002 fails

    def _samples(self, **kw):
        return _map(self.report, [CORNERS["tt"]], mc=True, **kw)

    def test_the_default_formats_every_samples_log(self):
        samples = self._samples()
        self.assertEqual(len(samples), 3)
        for s, entry in zip(samples, self.report["corners"]):
            self.assertEqual(s.log, json.dumps(entry, indent=2, sort_keys=True) + "\n")

    def test_format_logs_false_keeps_the_failed_samples_log_only(self):
        complete, skipped = self._samples(), self._samples(format_logs=False)
        self.assertEqual([s.status for s in skipped], ["ok", "error", "ok"])
        self.assertEqual([s.log for s in skipped], ["", complete[1].log, ""])
        self.assertEqual(
            complete[1].log, json.dumps(self.report["corners"][1], indent=2, sort_keys=True) + "\n"
        )
        for a, b in zip(complete, skipped):
            self.assertEqual(dataclasses.replace(a, log=""), dataclasses.replace(b, log=""))


class _StubbedSweep:
    """``run_all``'s sweep with ``_run`` stubbed to return canned reports:
    ``N`` Monte Carlo samples per process corner (the tt fixture, re-keyed),
    the nominal reference and the negative control."""

    N = 3
    BASE_SEED = 20260814  # first tt sample seed = base + 1 = the fixture's 20260815

    def setUp(self):
        self.mc = _fixture("klt_report_mc_tt.json")
        nominal = _fixture("klt_report_nominal.json")
        # The fixture holds tt/ss/ff; fs/sf units are the tt entry re-keyed.
        for name in ("fs", "sf"):
            entry = copy.deepcopy(nominal["corners"][0])
            entry["corner_id"] = f"{name}/novdd/27C"
            entry["process"] = name
            nominal["corners"].append(entry)
        self.nominal = nominal
        self.neg = {"corners": [copy.deepcopy(self.mc["corners"][0])]}
        self.neg["corners"][0]["corner_id"] = "tt/novdd/27C"
        self._orig = run_mc._run
        self.addCleanup(setattr, run_mc, "_run", self._orig)

    def _stub(self, *, mc=None, nominal=None, neg=None, receipts=None, engines=None):
        """``engines`` maps a request name to the ``environment.engine_version``
        its report states. Every report is a fresh object nobody else holds,
        weakly tracked in ``report_refs`` so a test can see when ``run_all``
        lets go of it; ``alive_at_control`` is which were still alive when
        the local negative control was submitted. ``served`` keeps a copy of
        each report's corner entries and ``run_calls`` each submit's name,
        corners and keywords."""
        reports = {
            "nominal": nominal or self.nominal,
            "mcneg": neg or self.neg,
        }

        self.run_seeds = {}
        self.run_calls = []
        self.served = {}
        self.report_refs: list[tuple[str, weakref.ref]] = []
        self.alive_at_control: list[str] | None = None

        def fake_run(pdk, workdir, name, corners, **kw):
            self.run_seeds[name] = kw.get("seed")
            self.run_calls.append((name, [c.name for c in corners], kw))
            if name == "mcneg":
                gc.collect()
                self.alive_at_control = [n for n, ref in self.report_refs if ref() is not None]
            if name.startswith("mc_"):
                report = copy.deepcopy(_Report(mc or self.mc))  # tt entries re-keyed to this corner
                for entry in report["corners"]:
                    entry["corner_id"] = entry["corner_id"].replace("tt/", f"{corners[0].name}/", 1)
            else:
                report = copy.deepcopy(_Report(reports[name]))
            if receipts and name in receipts:
                report["environment"] = {"remote": receipts[name]}
            if engines and name in engines:
                report.setdefault("environment", {})["engine_version"] = engines[name]
            self.report_refs.append((name, weakref.ref(report)))
            self.served[name] = copy.deepcopy(report["corners"])
            return report, ""

        run_mc._run = fake_run

    def _run_all(self, **kw):
        return run_mc.run_all(None, Path("."), self.N, self.BASE_SEED, **kw)


class RunAllGuardTests(_StubbedSweep, unittest.TestCase):
    """``run_all`` with ``_run`` stubbed to return canned reports."""

    def test_the_default_keeps_every_samples_log(self):
        """The default is complete logs: each Sample carries the entry its
        report served as indented, sorted JSON, byte for byte (#598)."""
        self._stub()
        samples, *_ = self._run_all()
        served = [entry for entries in self.served.values() for entry in entries]
        self.assertEqual(
            [s.log for s in samples],
            [json.dumps(entry, indent=2, sort_keys=True) + "\n" for entry in served],
        )

    def test_format_logs_false_skips_only_a_successful_samples_log(self):
        """``format_logs=False`` changes nothing a debug run reads or
        returns: a failed sample keeps the entry ``main`` prints, every other
        field of every Sample, each request and the fleet metadata are the
        default's (#598)."""
        failed = copy.deepcopy(self.mc)
        failed["corners"][1]["status"] = "error"  # mc002 fails at each process corner
        self._stub(mc=failed)
        complete, jobs, engine, staging = self._run_all()
        requests = self.run_calls.copy()
        self.run_calls.clear()
        skipped, *rest = self._run_all(format_logs=False)
        self.assertEqual([s.status for s in skipped].count("error"), 5)
        self.assertEqual(len(skipped), len(complete))
        for a, b in zip(complete, skipped):
            self.assertEqual(b.log, a.log if a.status == "error" else "")
            self.assertEqual(dataclasses.replace(a, log=""), dataclasses.replace(b, log=""))
        self.assertEqual(rest, [jobs, engine, staging])
        self.assertEqual(self.run_calls, requests)

    def test_complete_reports_map_every_unit(self):
        self._stub()
        samples, jobs, _engine, staging = self._run_all()
        n_corners = len(CORNER_SETS["mos"])
        self.assertEqual(len(samples), n_corners * self.N + n_corners + 1)
        self.assertEqual([s.status for s in samples].count("ok"), len(samples))
        self.assertEqual(len(staging), n_corners + 1)
        self.assertEqual(jobs, [job for _name, job, _staged in staging if job])
        self.assertEqual(jobs, [])

    def test_fleet_outputs_come_from_the_staging_rows(self):
        """``job_ids`` is the nonempty staging-row ids, in request order.

        A duplicate id is kept, a fleet row whose receipt omits the id stays
        in ``fleet_staging`` (and out of ``job_ids``), and the local negative
        control -- given a job id of its own -- is in neither fleet output.
        """
        self._stub(receipts={
            "mc_tt": _receipt("job-a", True),
            "mc_ff": _receipt("job-a", False),
            "mc_ss": _receipt(None, True),
            "mc_fs": _receipt("job-c", False),
            "mc_sf": _receipt("job-d", True),
            "nominal": _receipt("job-e", True),
            "mcneg": _receipt("job-local", True),
        })
        _samples, job_ids, _engine, staging = self._run_all()
        self.assertEqual(job_ids, ["job-a", "job-a", "job-c", "job-d", "job-e"])
        self.assertEqual(
            staging,
            [
                ("mc_tt", "job-a", True),
                ("mc_ff", "job-a", False),
                ("mc_ss", "", True),
                ("mc_fs", "job-c", False),
                ("mc_sf", "job-d", True),
                ("nominal", "job-e", True),
            ],
        )
        self.assertEqual(job_ids, [job for _name, job, _staged in staging if job])
        self.assertNotIn("job-local", job_ids)
        self.assertNotIn("job-local", [job for _name, job, _staged in staging])

    def test_run_all_supplies_ids_and_seeds(self):
        """Pin the ids `run_all` supplies and the per-corner seed block it requests.

        Sample seeds come from the report (#358), so the k*1000 block is
        observable only as the ``seed`` kwarg `run_all` passes to `_run`.
        """
        self._stub()
        samples, _jobs, _engine, _staging = self._run_all()
        # Spelled out, not read from CORNER_SETS: the record's "k: 0=tt, 1=ff, ..."
        # prose is the contract, so a reorder of the tuple must fail here.
        names = ("tt", "ff", "ss", "fs", "sf")
        self.assertEqual(
            {n: self.run_seeds[f"mc_{n}"] for n in names},
            {n: self.BASE_SEED + k * 1000 + 1 for k, n in enumerate(names)},
        )
        self.assertEqual(self.run_seeds["mcneg"], self.BASE_SEED)
        # Nominal is a deterministic point: no seed requested, none recorded.
        self.assertIsNone(self.run_seeds["nominal"])
        nominal = [s for s in samples if s.label == "nominal"]
        self.assertEqual(len(nominal), len(names))
        self.assertTrue(all(s.seed is None for s in nominal))
        expected = {f"{n}_mc{i:03d}_27c_3.30v" for n in names for i in range(1, self.N + 1)}
        expected |= {f"{n}_nominal_27c_3.30v" for n in names}
        expected.add("tt_mcneg_27c_3.30v")
        self.assertEqual({s.corner_id for s in samples}, expected)
        self.assertEqual(len(samples), len(expected))  # no duplicate ids collapsed

    def test_run_all_numbers_seeds_through_the_campaign_schedule(self):
        """Each corner's first seed is the schedule ``run_yield.py`` numbers
        its nominal draws from too (``campaign.first_sample_seed``), taken
        at ``run_all``'s own ``base_seed`` argument; the local negative
        control runs at that base seed itself."""
        self.assertIs(run_mc.first_sample_seed, campaign.first_sample_seed)
        self._stub()
        self.BASE_SEED = 4242

        def schedule(base_seed, corner_index):
            return base_seed + 7 * corner_index + 1

        with mock.patch.object(run_mc, "first_sample_seed", schedule):
            self._run_all()
        names = ("tt", "ff", "ss", "fs", "sf")
        self.assertEqual(
            {n: self.run_seeds[f"mc_{n}"] for n in names},
            {n: 4242 + 7 * k + 1 for k, n in enumerate(names)},
        )
        self.assertEqual(self.run_seeds["mcneg"], 4242)
        self.assertIsNone(self.run_seeds["nominal"])

    def test_engine_summary_includes_the_local_control_version(self):
        """``ngspice`` is rendered from every report's ``environment.engine_version``
        through ``batch``'s one rule (#381): raw strings deduplicated and sorted
        before the ``ngspice-`` prefix, a null field dropped. The fleet requests
        and the local negative control all count."""
        self._stub(engines={
            "mc_tt": "47", "mc_ff": "47", "mc_ss": "46", "mc_fs": "ngspice-48",
            "mc_sf": None,  # null field: unreported
            "nominal": "47",
            "mcneg": "45",  # stated only by the local negative control
        })
        _samples, _jobs, engine, _staging = self._run_all()
        self.assertEqual(engine, "ngspice-45, ngspice-46, ngspice-47, ngspice-48")

    def test_engine_summary_is_unreported_without_any_version(self):
        self._stub()  # the fixtures carry no environment
        _samples, _jobs, engine, _staging = self._run_all()
        self.assertEqual(engine, "unreported (batch)")

    def test_completed_reports_are_released_while_their_sample_logs_remain(self):
        """``run_all`` does not retain the parsed reports for the engine
        summary: by the local control submission every Monte Carlo report is
        gone, none outlives the return, and each Sample keeps its log."""
        self._stub()
        samples, _jobs, _engine, _staging = self._run_all()
        names = [f"mc_{n}" for n in ("tt", "ff", "ss", "fs", "sf")]
        self.assertEqual([n for n, _ref in self.report_refs], [*names, "nominal", "mcneg"])
        # Only the request just consumed (still ``run_all``'s ``report`` local)
        # may be alive at the control submission.
        self.assertEqual([n for n in self.alive_at_control if n.startswith("mc_")], [])
        gc.collect()
        self.assertEqual([n for n, ref in self.report_refs if ref() is not None], [])
        n_corners = len(names)
        self.assertEqual(len(samples), n_corners * self.N + n_corners + 1)
        for s in samples:
            entry = json.loads(s.log)  # the report entry, serialized before release
            self.assertEqual(entry["status"], "pass")
            self.assertEqual({m["name"] for m in entry["measurements"]}, {"swing_dc", "vcm_dc"})

    def test_short_mc_report_raises(self):
        short = copy.deepcopy(self.mc)
        short["corners"].pop()
        self._stub(mc=short)
        with self.assertRaisesRegex(batch.BatchError, r"report has 2 units, expected 3"):
            self._run_all()

    def test_short_nominal_report_raises(self):
        short = copy.deepcopy(self.nominal)
        short["corners"].pop()
        self._stub(nominal=short)
        with self.assertRaisesRegex(batch.BatchError, r"nominal: report has 4 units, expected 5"):
            self._run_all()

    def test_short_negative_control_report_raises(self):
        self._stub(neg={"corners": []})
        with self.assertRaisesRegex(
            batch.BatchError, r"negative control: report has 0 units, expected 1"
        ):
            self._run_all()


class CliLogFormattingTests(_StubbedSweep, unittest.TestCase):
    """``--no-write`` prints the statistics and a failed sample's entry and
    stores nothing, so ``main`` asks ``run_all`` for no successful sample's
    log: a debug run formats only what it reads, and prints what the same
    sweep prints with every log formatted (issue #598)."""

    CORNERS = ("tt", "ff", "ss", "fs", "sf")
    DEBUG = ("--n-samples", "3", "--no-write")

    def setUp(self):
        super().setUp()
        for patcher in (
            mock.patch.object(run_mc, "find_pdk", fake_pdk),
            mock.patch.object(run_mc, "git_provenance", lambda root: {}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _cli(self, argv):
        """``(exit status, stdout, stderr, serialized logs)`` of one ``main`` run."""
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(run_mc.json, "dumps", wraps=run_mc.json.dumps) as dumps,
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = run_mc.main(argv)
        return code, out.getvalue(), err.getvalue(), dumps.call_count

    def _with_complete_logs(self, argv):
        """``_cli`` with ``run_all`` asked for every sample's log."""
        real = run_mc.run_all

        def run_all(*args, **kwargs):
            kwargs["format_logs"] = True
            return real(*args, **kwargs)

        with mock.patch.object(run_mc, "run_all", run_all):
            return self._cli(argv)

    def _assert_debug_output_matches_the_complete_logs_run(self, argv, run):
        complete = self._with_complete_logs(argv)
        self.assertEqual(run[:3], complete[:3])
        self.assertEqual(complete[3], 21)  # one log per sample of the sweep

    def test_a_successful_debug_run_formats_no_log(self):
        self._stub()
        run = self._cli(self.DEBUG)
        self.assertEqual((run[0], run[2], run[3]), (0, "", 0))
        self.assertEqual(len(run[1].splitlines()), 1 + len(self.CORNERS))
        self.assertIn("negative control: swing=0.4698 V, vcm=3.0651 V\n", run[1])
        self._assert_debug_output_matches_the_complete_logs_run(self.DEBUG, run)

    def test_a_debug_run_formats_the_failed_samples_logs_only(self):
        failed = copy.deepcopy(self.mc)
        failed["corners"][1].update(status="error", runtime_s="unavailable")
        self._stub(mc=failed)
        run = self._cli(self.DEBUG)
        self.assertEqual((run[0], run[1], run[3]), (2, "", 5))
        expected = ""
        for corner in self.CORNERS:
            entry = json.dumps(self.served[f"mc_{corner}"][1], indent=2, sort_keys=True) + "\n"
            expected += (
                f"ERROR: {corner}_mc002_27c_3.30v did not produce measurements\n"
                f"{entry[-2000:]}\n"
            )
        self.assertEqual(run[2], expected)
        self._assert_debug_output_matches_the_complete_logs_run(self.DEBUG, run)


#: A negative-control report outside the DR-0002 window: ``render_record``
#: refuses to write a record around a control point that did not fail.
FAILING_CONTROL = {
    "corners": [
        {
            "corner_id": "tt/novdd/27C/mc0",
            "status": "pass",
            "runtime_s": 1.0,
            "measurements": [
                {"name": "swing_dc", "value": 0.1},
                {"name": "vcm_dc", "value": 2.0},
            ],
            "monte_carlo": {"sample_index": 0, "seed": 20260814},
        }
    ]
}


class CliSnapshotDigestTests(_StubbedSweep, unittest.TestCase):
    """The record-writing CLI hashes the testbench fragment before the logs
    are stored and freezes the snapshot after, so an edit landing in between
    must not leave the record citing one version of the file while the
    snapshot archives another (issue #651): the digest the record publishes
    is the SHA-256 of the snapshot's bytes."""

    #: Mixed line endings and a byte no text decode round-trips: what the
    #: verbatim snapshot has to keep.
    FRAGMENT = b"* fragment\r\nV1 in 0 DC 1\nM0 d g s b nm w=1u l=0.28u\r\n\xff\n"
    EDITED = b"* fragment, edited while the logs were being stored\n"

    def setUp(self):
        super().setUp()
        self.root = make_temp_dir(self)
        self.fragment = self.root / "cml_driver_mismatch.spice"
        self.fragment.write_bytes(self.FRAGMENT)
        dut = self.root / "cml_driver_dut_mismatch.spice"
        dut.write_bytes(b"* dut\n")
        bench = self.root / "sim" / "cml-driver-mismatch"
        self.records = bench / "records"
        self.snapshots = bench / "netlist-snapshots"
        git = {"commit": "c" * 40, "short": "abc1234", "branch": "main", "dirty": False}
        self._patch(
            run_mc,
            REPO_ROOT=self.root,
            SIM_DIR=self.root / "sim",
            DUT_PATH=dut,
            FRAGMENT_PATH=self.fragment,
            SNAPSHOT_DIR=self.snapshots,
            RECORDS_DIR=self.records,
            find_pdk=fake_pdk,
            git_provenance=lambda root: git,
        )
        self._patch(
            evidence_store,
            STAGE_ROOT=self.root / "sim" / ".work" / ".stage",
            preflight=lambda root: None,
            store_run=self._store_run,
        )

    def _patch(self, obj, **attrs):
        for name, value in attrs.items():
            patcher = mock.patch.object(obj, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _store_run(self, bench, record_id, log_dir, repo_root):
        """The artifact store, with an edit to the fragment landing inside
        it: after ``main`` hashed the file, before it freezes the snapshot."""
        self.fragment.write_bytes(self.EDITED)
        return {
            "manifest": f"manifests/artifacts/{bench}-{record_id}.manifest.json",
            "entries": [],
        }

    def test_the_published_digest_is_the_sha256_of_the_snapshot(self):
        self._stub(neg=copy.deepcopy(FAILING_CONTROL))
        rc, _out = run_cli(run_mc.main, ["--n-samples", str(self.N)])
        self.assertEqual(rc, 0)
        self.assertEqual(self.fragment.read_bytes(), self.EDITED)
        [record] = self.records.glob("*.md")
        snapshot = self.snapshots / f"{record.stem}.spice"
        published = re.search(
            r"^- Testbench fragment sha256: `([0-9a-f]{64})`$",
            record.read_text(encoding="utf-8"),
            re.MULTILINE,
        ).group(1)
        self.assertEqual(published, hashlib.sha256(snapshot.read_bytes()).hexdigest())
        self.assertEqual(snapshot.read_bytes(), self.FRAGMENT)


if __name__ == "__main__":
    unittest.main()
