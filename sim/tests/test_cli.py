"""Tests for the corner CLI, from manifest resolution to record publication."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

SIM_DIR = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
for _dir in (SIM_DIR, TESTS_DIR):
    if str(_dir) not in sys.path:
        sys.path.insert(0, str(_dir))

from _harness_fixtures import (  # noqa: E402
    FALLBACK_VOUT,
    LEGACY_SOURCES,
    NAMED_SOURCES,
    SELECTED_VOUT,
    SOLVER_METHOD_TRANSIENT,
    _experiment,
    _write_manifest,
    counted_sources_reads,
    dc_testbench,
    dut_testbench,
    fake_klt_fault,
    fake_ngspice,
    fake_pdk,
    frozen_clock,
    install_fake_klt,
    make_point,
    make_temp_dir,
    metadata_pdk,
    options_testbench,
    recorded_ngspice_launches,
    run_cli,
    shadowed_ngspice_engines,
    transient_testbench,
)
from harness import batch as batch_mod  # noqa: E402
from harness import cli as cli_mod  # noqa: E402
from harness import corners as corners_mod  # noqa: E402
from harness import evidence_lint  # noqa: E402
from harness import evidence_store as evidence_store_mod  # noqa: E402
from harness import pdk as pdk_mod  # noqa: E402
from harness import report as report_mod  # noqa: E402
from harness import runner as runner_mod  # noqa: E402
from harness import testbench as tb_mod  # noqa: E402


def run_stubbed_cli(argv: list[str], grid) -> dict:
    """The real CLI on ``argv`` with every backend stubbed: the PDK lookup,
    ngspice, both grid runners (``grid``) and the evidence preflight, store and
    writers. Returns the exit code and captured output, the record
    ``build_record`` returned (``None`` when none was built), whether the
    evidence preflight, store, netlist snapshot and record write were called,
    and the input capture the snapshot writer was handed (``None`` uncalled)."""
    seen = {"record": None}
    build_record = report_mod.build_record

    def build(*args, **kwargs):
        seen["record"] = build_record(*args, **kwargs)
        return seen["record"]

    out, err = io.StringIO(), io.StringIO()
    with (
        mock.patch.object(cli_mod, "find_pdk", return_value=fake_pdk()),
        mock.patch.object(runner_mod, "find_ngspice", return_value=fake_ngspice()),
        mock.patch.object(runner_mod, "run_grid", side_effect=grid),
        mock.patch.object(batch_mod, "run_swept", side_effect=grid),
        mock.patch.object(report_mod, "build_record", side_effect=build),
        mock.patch.object(evidence_store_mod, "preflight") as preflight,
        mock.patch.object(
            evidence_store_mod, "store_run", return_value={"manifest": "m", "entries": []}
        ) as store,
        mock.patch.object(
            report_mod, "write_netlist_snapshot", return_value=Path("s")
        ) as snapshot,
        mock.patch.object(report_mod, "write_record", return_value=Path("r")) as write,
        contextlib.redirect_stdout(out),
        contextlib.redirect_stderr(err),
    ):
        code = cli_mod.main(argv)
    return {
        "code": code,
        "out": out.getvalue(),
        "err": err.getvalue(),
        "record": seen["record"],
        "preflighted": preflight.called,
        "stored": store.called,
        "snapshotted": snapshot.called,
        "snapshot_inputs": snapshot.call_args.kwargs["inputs"] if snapshot.called else None,
        "written": write.called,
    }


class CliProgressTests(unittest.TestCase):
    def test_only_visible_runs_register_a_progress_callback(self):
        tb = options_testbench(self)

        def results(tb, pdk, points, workdir, **kwargs):
            return [
                runner_mod.PointResult(point=p, status="ok", measurements={"vout": 1.0})
                for p in points
            ]

        for backend in ("local", "batch"):
            for quiet in (False, True):
                with self.subTest(backend=backend, quiet=quiet):
                    grid = mock.Mock(side_effect=results)
                    args = [str(tb.directory), "--backend", backend, "--no-write"]
                    if quiet:
                        args.append("--quiet")
                    run = run_stubbed_cli(args, grid)
                    self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
                    grid.assert_called_once()
                    callback = grid.call_args.kwargs["on_result"]
                    if quiet:
                        self.assertIsNone(callback)
                    else:
                        self.assertTrue(callable(callback))


class CliCoverageCheckTests(unittest.TestCase):
    """The corner CLI checks matrix coverage once, before a recording run's
    grid runs, and that one result is the record's ``matrix`` field (issue
    #594); a ``--no-write`` debug run makes no coverage check (issue #685)."""

    REASON = "debugging one corner; not a full-matrix claim"

    def _cli(
        self, tb: tb_mod.Testbench, *extra: str, netlist_after_grid: bytes | None = None
    ) -> dict:
        """``run_stubbed_cli`` on ``tb``'s directory. Adds every
        ``matrix_conformance`` result in call order and whether the grid ran."""
        seen = {"conformance": [], "dispatched": False}
        conformance = report_mod.matrix_conformance

        def check(*args, **kwargs):
            seen["conformance"].append(conformance(*args, **kwargs))
            return seen["conformance"][-1]

        def grid(tb_, pdk_, points_, workdir_, **kwargs):
            seen["dispatched"] = True
            if netlist_after_grid is not None:
                tb_.netlist.write_bytes(netlist_after_grid)
            return [
                runner_mod.PointResult(point=p, status="ok", measurements={"vout": 1.0})
                for p in points_
            ]

        with mock.patch.object(report_mod, "matrix_conformance", side_effect=check):
            run = run_stubbed_cli([str(tb.directory), "--quiet", *extra], grid)
        return {**run, **seen}

    def test_a_full_matrix_run_checks_coverage_once_and_records_that_result(self):
        tb = transient_testbench(self)
        run = self._cli(tb)
        self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
        self.assertEqual(run["conformance"], [{"full": True, "missing": []}])
        self.assertEqual(run["record"]["grid"]["points"], 90)
        self.assertIs(run["record"]["matrix"], run["conformance"][0])
        self.assertEqual(run["record"]["subset_reason"], "")
        self.assertTrue(run["dispatched"])
        self.assertTrue(run["stored"])

    def test_custom_rate_in_the_record_matches_the_log_token(self):
        tb = options_testbench(
            self,
            rates_mbps=[1e-5, 2e-5],
            transient={"tstep_s": 2e-12, "tstop_s": 20e-9, "tstop_s_by_rate": {"1e-5": 5e-9}},
            analyses=["tran 2e-12 20e-9"],
            analyses_by_rate={"1e-5": "tran 2e-12 5e-9"},
        )
        run = self._cli(
            tb, "--corners", "tt", "--temps", "-0.00001", "--supply-tol", "0",
            "--rates", "0.00001", "--subset-reason", self.REASON,
        )
        self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
        record = run["record"]
        [point] = record["points"]
        self.assertEqual(point["corner_id"], "tt_-0.00001c_3.30v_0p00001mbps")
        reason, token = evidence_lint._parse_corner_id(point["corner_id"])
        self.assertEqual((reason, token), (None, "0p00001mbps"))
        text = report_mod.render_record(record, tb.experiment)
        self.assertIn("Temperature: -0.00001 °C", text)
        self.assertIn("Rate: 0.00001 Mbps/lane", text)
        self.assertIn("rate: missing 0.00002 Mbps/lane", text)
        self.assertIn("**Operating point**: 0.00001 Mbps/lane (custom)", text)
        self.assertIn("s@0.00001 Mbps", text)
        fields, _ = evidence_lint.parse_fields(text)
        self.assertEqual(evidence_lint._check_operating_point("record", fields, {token}), [])

    def test_a_justified_subset_checks_coverage_once_and_keeps_its_reason(self):
        tb = transient_testbench(self)
        run = self._cli(tb, "--corners", "tt", "--temps", "27", "--subset-reason", self.REASON)
        self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
        [conformance] = run["conformance"]
        self.assertEqual(
            conformance["missing"],
            [
                "temperature: missing -40 C, 125 C",
                "process: missing MOS corners ff, ss, fs, sf",
            ],
        )
        self.assertIs(run["record"]["matrix"], conformance)
        self.assertEqual(run["record"]["subset_reason"], self.REASON)
        self.assertEqual(run["record"]["grid"]["points"], 6)
        self.assertTrue(run["dispatched"])
        self.assertTrue(run["stored"])

    def test_a_finite_single_rail_needs_a_reason_when_the_reference_range_overflows(self):
        tb = options_testbench(self, nominal_supply_v=1.7e308, supply_tolerance=0)
        gap = "supply: missing ±10% range (reference rail overflows at 1.7e+308 V nominal)"
        for backend in ("local", "batch"):
            with self.subTest(backend=backend):
                args = ("--backend", backend, "--supply", "3.3")
                refused = self._cli(tb, *args)
                self.assertEqual(refused["code"], cli_mod.EXIT_ENVIRONMENT)
                self.assertIn(gap, refused["err"])
                self.assertFalse(refused["preflighted"])
                self.assertFalse(refused["dispatched"])

                run = self._cli(tb, *args, "--subset-reason", "single-rail check")
                self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
                self.assertTrue(run["written"])
                record = run["record"]
                self.assertEqual(record["grid"]["supplies_v"], [3.3])
                self.assertEqual(record["subset_reason"], "single-rail check")
                self.assertEqual(record["matrix"], {"full": False, "missing": [gap]})

    def test_a_selection_short_of_the_mos_corners_is_refused_without_a_reason(self):
        """Issue #832: three distinct corner names are not the full matrix.
        Every temperature, supply and declared rate is kept, so the process
        axis is the only gap."""
        tb = transient_testbench(self)
        for corners, gap in (
            (("tt", "ff", "ss"), "process: missing MOS corners fs, sf"),
            (("tt", "res_ff", "res_ss"), "process: missing MOS corners ff, ss, fs, sf"),
        ):
            with self.subTest(corners=corners):
                run = self._cli(tb, "--corners", *corners)
                self.assertEqual(run["code"], cli_mod.EXIT_ENVIRONMENT)
                self.assertIn(
                    "this run is a subset of the PVT matrix CLAUDE.md mandates:\n  - " + gap,
                    run["err"],
                )
                self.assertIn("--subset-reason", run["err"])
                self.assertEqual(run["conformance"], [{"full": False, "missing": [gap]}])
                self.assertFalse(run["dispatched"])
                self.assertFalse(run["preflighted"])
                self.assertFalse(run["stored"])
                self.assertIsNone(run["record"])

    def test_a_justified_process_subset_records_its_missing_mos_corners(self):
        tb = transient_testbench(self)
        gap = "process: missing MOS corners fs, sf"
        run = self._cli(tb, "--corners", "tt", "ff", "ss", "--subset-reason", self.REASON)
        self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
        [conformance] = run["conformance"]
        self.assertEqual(conformance, {"full": False, "missing": [gap]})
        record = run["record"]
        self.assertIs(record["matrix"], conformance)
        self.assertEqual(record["subset_reason"], self.REASON)
        self.assertEqual(record["grid"]["points"], 54)
        lines = report_mod._corner_matrix_lines(record)
        self.assertIn("  - Process: tt, ff, ss", lines)
        self.assertIn(f"  - **Subset of the mandated PVT matrix.** Gaps: {gap}.", lines)
        self.assertIn("  - Justification: " + self.REASON, lines)
        self.assertFalse([line for line in lines if "Full PVT matrix" in line])
        self.assertTrue(run["dispatched"])
        self.assertTrue(run["stored"])

    def test_the_mos_set_with_passive_skews_records_as_the_full_matrix(self):
        tb = transient_testbench(self)
        run = self._cli(tb, "--corner-set", "full")
        self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
        self.assertEqual(run["conformance"], [{"full": True, "missing": []}])
        record = run["record"]
        self.assertEqual(record["subset_reason"], "")
        self.assertEqual(record["grid"]["points"], 162)
        lines = report_mod._corner_matrix_lines(record)
        self.assertTrue([line for line in lines if "Full PVT matrix" in line])
        self.assertFalse([line for line in lines if "Subset of the mandated" in line])

    def test_an_unjustified_subset_is_refused_before_the_grid_runs(self):
        tb = transient_testbench(self)
        run = self._cli(tb, "--corners", "tt", "--temps", "27")
        self.assertEqual(run["code"], cli_mod.EXIT_ENVIRONMENT)
        self.assertIn("this run is a subset of the PVT matrix CLAUDE.md mandates", run["err"])
        self.assertIn("temperature: missing -40 C, 125 C", run["err"])
        self.assertIn("--subset-reason", run["err"])
        self.assertEqual(len(run["conformance"]), 1)
        self.assertFalse(run["dispatched"])
        self.assertFalse(run["preflighted"])
        self.assertIsNone(run["record"])

    def test_a_subset_needs_nonblank_text_before_evidence_preflight(self):
        for manifest_reason, extra in (
            ("", ("--subset-reason", "   ")),
            (" \t\n", ()),
            (True, ()),
            (self.REASON, ("--subset-reason", "   ")),
        ):
            tb = options_testbench(self, subset_reason=manifest_reason)
            for backend in ("local", "batch"):
                with self.subTest(backend=backend, manifest=manifest_reason, extra=extra):
                    run = self._cli(tb, "--backend", backend, "--corners", "tt", *extra)
                    self.assertEqual(run["code"], cli_mod.EXIT_ENVIRONMENT)
                    self.assertIn("process: missing MOS corners ff, ss, fs, sf", run["err"])
                    self.assertIn("--subset-reason", run["err"])
                    self.assertIsNone(run["record"])
                    for step in ("preflighted", "dispatched", "stored", "snapshotted", "written"):
                        self.assertFalse(run[step], step)

    def test_a_subset_records_the_selected_reason_verbatim(self):
        padded = "  checking the typical corner  "
        for manifest_reason, extra in (
            (padded, ()),
            (self.REASON, ("--subset-reason", padded)),
            (True, ("--subset-reason", padded)),
        ):
            tb = options_testbench(self, subset_reason=manifest_reason)
            for backend in ("local", "batch"):
                with self.subTest(backend=backend, manifest=manifest_reason, extra=extra):
                    run = self._cli(tb, "--backend", backend, "--corners", "tt", *extra)
                    self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
                    self.assertTrue(run["written"])
                    lines = report_mod._corner_matrix_lines(run["record"])
                    self.assertIn("  - Justification: " + padded, lines)

    def test_a_no_write_subset_runs_without_a_reason_and_stores_nothing(self):
        tb = transient_testbench(self)
        run = self._cli(tb, "--corners", "tt", "--temps", "27", "--no-write")
        self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
        self.assertEqual(run["conformance"], [])
        self.assertIsNone(run["record"])
        self.assertTrue(run["dispatched"])
        self.assertFalse(run["preflighted"])
        self.assertFalse(run["stored"])
        self.assertIn("summary (6/6 points ok", run["out"])
        self.assertIn("evidence  : not recorded (--no-write)", run["out"])

    def test_no_write_summarizes_a_run_after_the_netlist_changes_to_non_utf8(self):
        tb = transient_testbench(self)
        replacement = b"* regenerated with a Latin-1 comment: \xb5\n"
        run = self._cli(
            tb,
            "--corners",
            "tt",
            "--temps",
            "27",
            "--no-write",
            netlist_after_grid=replacement,
        )
        self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
        self.assertEqual(tb.netlist.read_bytes(), replacement)
        self.assertIn("summary (6/6 points ok", run["out"])
        self.assertIsNone(run["record"])
        self.assertFalse(run["stored"])

    def test_a_batch_preview_prints_its_requests_without_checking_coverage(self):
        tb = transient_testbench(self)
        run = self._cli(tb, "--backend", "batch", "--dry-run", "--corners", "tt", "--temps", "27")
        self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
        self.assertEqual(run["conformance"], [])
        grid = corners_mod.resolve_grid(tb, corners=["tt"], temperatures_c=[27.0])
        self.assertEqual(
            run["out"],
            batch_mod.dry_run_swept_text(
                tb, fake_pdk(), list(grid.points), max_concurrent_jobs=batch_mod.MAX_IN_FLIGHT
            )[0],
        )
        self.assertIn("# 1 request(s) over 6 point(s); nothing submitted", run["err"])
        self.assertFalse(run["dispatched"])
        self.assertIsNone(run["record"])


class CliLogCollisionTests(unittest.TestCase):
    """Issue #1959: every point writes ``<corner-id>.log``, and the id prints
    each axis at a fixed precision. A grid whose points spell one log name
    twice would have the later point's log overwrite the earlier one's, so
    the CLI refuses it before a preview, a launch, a deck or a record -- on
    both backends, and for a ``--no-write`` debug run too, whose scratch
    decks collide the same way."""

    LOG = "tt_27c_3.30v_270mbps.log"

    #: ``--corners tt`` on one supply rail, so each axis collides on its own.
    COLLISIONS = (
        ("supply", ("--temps", "27", "--rates", "270", "--supply-tol", ".001")),
        ("temperature", ("--supply-tol", "0", "--rates", "270", "--temps", "27", "27.00001")),
        ("bit rate", ("--supply-tol", "0", "--temps", "27", "--rates", "270", "270.00001")),
        ("exact repeat", ("--supply-tol", "0", "--temps", "27", "27", "--rates", "270")),
    )

    def _cli(self, tb: tb_mod.Testbench, *extra: str) -> dict:
        """``run_stubbed_cli`` with the grid and the batch preview both
        armed to fail if reached; reports whether either was."""
        grid = mock.Mock(side_effect=AssertionError("the grid must not run"))
        with mock.patch.object(
            batch_mod, "dry_run_swept_text", side_effect=AssertionError("no preview")
        ) as preview:
            run = run_stubbed_cli([str(tb.directory), *extra], grid)
        return {**run, "dispatched": grid.called, "previewed": preview.called}

    def assert_refused_before_anything_ran(self, run: dict, log: str = LOG):
        self.assertEqual(run["code"], cli_mod.EXIT_ENVIRONMENT, run["err"])
        self.assertIn(f"would write one log, {log}", run["err"])
        self.assertFalse(run["dispatched"])
        self.assertFalse(run["previewed"])
        self.assertFalse(run["preflighted"])
        self.assertFalse(run["stored"])
        self.assertFalse(run["snapshotted"])
        self.assertFalse(run["written"])
        self.assertIsNone(run["record"])

    def test_every_axis_collision_is_refused_before_the_grid_runs(self):
        tb = transient_testbench(self)
        for axis, args in self.COLLISIONS:
            for backend, mode in (
                ("local", ("--no-write",)),
                ("batch", ("--no-write",)),
                ("batch", ("--dry-run",)),
            ):
                with self.subTest(axis=axis, backend=backend, mode=mode):
                    run = self._cli(tb, "--backend", backend, "--corners", "tt", *args, *mode)
                    self.assert_refused_before_anything_ran(run)

    def test_overlong_rate_is_refused_before_batch_preview(self):
        run = self._cli(
            transient_testbench(self), "--backend", "batch", "--dry-run", "--rates", "1e-300"
        )
        self.assertEqual(run["code"], cli_mod.EXIT_ENVIRONMENT, run["err"])
        self.assertIn("1e-300mbps", run["err"])
        self.assertIn("255", run["err"])
        self.assertFalse(run["previewed"])

    def test_the_refusal_names_the_points_that_share_the_log(self):
        """The values are shown as asked, so the user sees where they differ."""
        tb = transient_testbench(self)
        run = self._cli(
            tb, "--corners", "tt", "--temps", "27", "--rates", "270", "--supply-tol", ".001", "--no-write"
        )
        self.assertIn(
            "3 grid points would write one log, tt_27c_3.30v_270mbps.log: "
            "tt 27.0c 3.2967v 270.0mbps, tt 27.0c 3.3v 270.0mbps, tt 27.0c 3.3033v 270.0mbps",
            run["err"],
        )

    def test_a_full_matrix_with_a_near_duplicate_value_is_refused_before_it_runs(self):
        """The mandated matrix plus 27.00001 C is still a full matrix, so
        nothing else stops a recording run of it: 120 points would write 90
        logs and the record would pass on them."""
        tb = transient_testbench(self)
        run = self._cli(tb, "--temps", "-40", "27", "27.00001", "125")
        self.assert_refused_before_anything_ran(run, "tt_27c_2.97v_742p5mbps.log")
        self.assertNotIn("subset of the PVT matrix", run["err"])


class CliInputDriftTests(unittest.TestCase):
    """Issues #710 and #1940: a recording run refuses to publish when a SPICE
    input is no longer the one its grid ran.

    Both grids compose every deck and body from one read of the DUT, but
    ngspice and ``klt sim`` open the included file by path to simulate, so
    an edit landing between that read and a point's run is simulated under
    bytes no deck names. The CLI compares the digest each result carries
    (``PointResult.dut_sha256``) with the capture its record and snapshot
    are written from and stops before anything is stored. The testbench
    fragment is included by path too, and the same capture is held to the
    text the loader validated (``Testbench.netlist_text``). The real CLI runs
    on the bench's directory with every backend stubbed
    (``run_stubbed_cli``). The stubbed grid stamps its results the way the real one does,
    with the DUT's digest as the grid read it, and may edit either input
    afterwards, the way a mid-run edit would land.
    """

    REASON = "one point exercises the publication path; not a full-matrix claim"
    EDITED = ".subckt dut_under_test\n* edited while the grid ran\n.ends\n"
    FRAGMENT = b"* fragment\nV1 out 0 DC 1e-13\n"
    FRAGMENT_EDITED = b"* fragment\nV1 out 0 DC 2\n"

    def _cli(
        self, tb, dut, *extra, edit_after_grid=None, cites=None, netlist_after_grid=None
    ) -> dict:
        """Run the CLI on ``tb``'s one-point grid. ``edit_after_grid``
        rewrites the DUT once the stubbed grid returns and
        ``netlist_after_grid`` the fragment; ``cites`` overrides
        the digest the stubbed results carry (default: the DUT's digest as
        it stands when the grid runs). Returns ``run_stubbed_cli``'s result."""

        def grid(tb_, pdk_, points_, workdir_, **kwargs):
            cited = tb_.dut_sha256 if cites is None else cites
            results = [
                runner_mod.PointResult(
                    point=p, status="ok", measurements={"vout": 1.0}, dut_sha256=cited
                )
                for p in points_
            ]
            if edit_after_grid is not None:
                dut.write_text(edit_after_grid)
            if netlist_after_grid is not None:
                tb_.netlist.write_bytes(netlist_after_grid)
            return results

        return run_stubbed_cli(
            [
                str(tb.directory), "--quiet", "--corners", "tt", "--temps", "27",
                "--supply-tol", "0", "--subset-reason", self.REASON, *extra,
            ],
            grid,
        )

    def assert_nothing_published(self, run: dict) -> None:
        self.assertEqual(run["code"], cli_mod.EXIT_ENVIRONMENT, run["err"])
        self.assertIsNone(run["record"])
        self.assertTrue(run["preflighted"], "the coverage check and preflight ran first")
        self.assertFalse(run["stored"])
        self.assertFalse(run["snapshotted"])
        self.assertFalse(run["written"])

    def test_a_dut_edited_while_the_grid_ran_stops_publication_on_both_backends(self):
        tb, dut = dut_testbench(self)
        cited = hashlib.sha256(dut.read_bytes()).hexdigest()
        for backend in ("local", "batch"):
            with self.subTest(backend=backend):
                dut.write_text(".subckt dut_under_test\n* as prepared\n.ends\n")
                extra = ("--backend", "batch") if backend == "batch" else ()
                run = self._cli(tb, dut, *extra, edit_after_grid=self.EDITED)
                self.assert_nothing_published(run)
                self.assertIn(f"the DUT netlist {tb.dut_path} changed during the run", run["err"])
                self.assertIn(f"1 of 1 points cite sha256 {cited}", run["err"])
                self.assertIn("nothing recorded", run["err"])
                self.assertNotIn("record    :", run["out"])
        self.assertEqual(dut.read_text(), self.EDITED, "the edit is left in place")

    def test_an_unchanged_dut_is_recorded_with_the_digest_its_deck_cited(self):
        tb, dut = dut_testbench(self)
        cited = hashlib.sha256(dut.read_bytes()).hexdigest()
        for backend in ("local", "batch"):
            with self.subTest(backend=backend):
                extra = ("--backend", "batch") if backend == "batch" else ()
                run = self._cli(tb, dut, *extra)
                self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
                self.assertEqual(run["record"]["testbench"]["dut_sha256"], cited)
                self.assertEqual(run["record"]["grid"]["points_ok"], 1)
                self.assertTrue(run["stored"])
                self.assertTrue(run["snapshotted"])
                self.assertTrue(run["written"])
                self.assertIn("record    : r", run["out"])

    def test_a_result_citing_no_digest_on_a_dut_bench_is_refused(self):
        """Nothing vouches for the bytes such a point's simulator read, so
        it counts as a mismatch rather than being waved through."""
        tb, dut = dut_testbench(self)
        run = self._cli(tb, dut, cites="")
        self.assert_nothing_published(run)
        self.assertIn("changed during the run", run["err"])
        self.assertIn("cite sha256 <none>", run["err"])

    def test_a_no_write_run_summarizes_without_consulting_the_dut(self):
        """A debugging run publishes nothing, so a mid-run edit has no
        record to misdescribe and the summary still prints."""
        tb, dut = dut_testbench(self)
        run = self._cli(tb, dut, "--no-write", edit_after_grid=self.EDITED)
        self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
        self.assertIn("summary (1/1 points ok", run["out"])
        self.assertIn("evidence  : not recorded (--no-write)", run["out"])
        self.assertIsNone(run["record"])
        self.assertFalse(run["preflighted"])
        self.assertFalse(run["stored"])

    def _bench(self, fragment: bytes, *, with_dut: bool):
        """A bench loaded with ``fragment`` as its testbench netlist, with or
        without a DUT, and the DUT's path (``None`` without one)."""
        tb, dut = dut_testbench(self) if with_dut else (options_testbench(self), None)
        tb.netlist.write_bytes(fragment)
        return tb_mod.load(tb.directory), dut

    def test_a_fragment_edited_after_the_grid_stops_publication_on_both_backends(self):
        """Issue #1940: the readings came from one stimulus and the capture
        would cite and freeze another. An empty fragment is a loaded text
        like any other, so an edit to or from one is refused too."""
        cases = (
            ("edited", self.FRAGMENT, self.FRAGMENT_EDITED),
            ("filled", b"", self.FRAGMENT_EDITED),
            ("emptied", self.FRAGMENT, b""),
        )
        for with_dut in (False, True):
            for backend in ("local", "batch"):
                for name, loaded, replacement in cases:
                    with self.subTest(dut=with_dut, backend=backend, fragment=name):
                        tb, dut = self._bench(loaded, with_dut=with_dut)
                        extra = ("--backend", "batch") if backend == "batch" else ()
                        run = self._cli(tb, dut, *extra, netlist_after_grid=replacement)
                        self.assert_nothing_published(run)
                        self.assertIn(
                            f"the testbench netlist {tb.netlist} changed during the run",
                            run["err"],
                        )
                        self.assertIn("nothing recorded", run["err"])
                        self.assertNotIn("DUT netlist", run["err"])
                        self.assertNotIn("record    :", run["out"])
                        self.assertEqual(
                            tb.netlist.read_bytes(), replacement, "the edit is left in place"
                        )

    def test_an_unchanged_fragment_is_recorded_with_its_digest(self):
        for with_dut in (False, True):
            for backend in ("local", "batch"):
                for loaded in (self.FRAGMENT, b""):
                    with self.subTest(dut=with_dut, backend=backend, fragment=loaded):
                        tb, dut = self._bench(loaded, with_dut=with_dut)
                        extra = ("--backend", "batch") if backend == "batch" else ()
                        run = self._cli(tb, dut, *extra)
                        self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
                        self.assertEqual(
                            run["record"]["testbench"]["netlist_sha256"],
                            hashlib.sha256(loaded).hexdigest(),
                        )
                        self.assertTrue(run["stored"])
                        self.assertTrue(run["snapshotted"])
                        self.assertTrue(run["written"])

    def test_both_backends_cite_the_selected_fragment_when_basenames_match(self):
        bench = make_temp_dir(self) / "sim" / "exp" / "testbench"
        (bench / "trial").mkdir(parents=True)
        _write_manifest(
            bench,
            {"netlist": "trial/frag.spice", "dut": "dut.spice", "measure": {"vout": "v(out)"}},
            "* other fragment\nV1 out 0 DC 2\n",
        )
        (bench / "trial" / "frag.spice").write_bytes(self.FRAGMENT)
        (bench / "dut.spice").write_text(".subckt dut\n.ends\n")
        tb = tb_mod.load(bench)
        source = "sim/exp/testbench/trial/frag.spice"
        digest = hashlib.sha256(self.FRAGMENT).hexdigest()
        for backend in ("local", "batch"):
            with self.subTest(backend=backend):
                run = self._cli(tb, tb.dut, "--backend", backend)
                self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
                text = report_mod.render_record(run["record"], tb.experiment)
                self.assertIn(f"driven by `{source}`", text)
                self.assertIn(f"  - Testbench: `{source}`, `sim/exp/testbench/tb.json`", text)
                self.assertIn(f"- Testbench netlist sha256: `{digest}`", text)

    def test_a_fragment_rewritten_with_other_line_endings_is_still_recorded(self):
        """The comparison is of decoded text, as the loader kept it. The
        record cites the digest of the bytes captured, CRLF included."""
        tb, dut = self._bench(self.FRAGMENT, with_dut=False)
        crlf = self.FRAGMENT.replace(b"\n", b"\r\n")
        run = self._cli(tb, dut, netlist_after_grid=crlf)
        self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
        self.assertEqual(
            run["record"]["testbench"]["netlist_sha256"], hashlib.sha256(crlf).hexdigest()
        )

    def test_a_dut_and_fragment_both_edited_are_refused_naming_the_dut(self):
        tb, dut = self._bench(self.FRAGMENT, with_dut=True)
        run = self._cli(
            tb, dut, edit_after_grid=self.EDITED, netlist_after_grid=self.FRAGMENT_EDITED
        )
        self.assert_nothing_published(run)
        self.assertIn(f"the DUT netlist {tb.dut_path} changed during the run", run["err"])

    def test_a_no_write_run_summarizes_without_consulting_the_fragment(self):
        tb, dut = self._bench(self.FRAGMENT, with_dut=True)
        run = self._cli(tb, dut, "--no-write", netlist_after_grid=self.FRAGMENT_EDITED)
        self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
        self.assertIn("summary (1/1 points ok", run["out"])
        self.assertIn("evidence  : not recorded (--no-write)", run["out"])
        self.assertIsNone(run["record"])
        self.assertFalse(run["stored"])

    def test_one_capture_is_checked_cited_and_frozen(self):
        """The writers get the capture the check passed, so each input is
        read once between the grid and the record."""
        tb, dut = self._bench(self.FRAGMENT, with_dut=True)
        captures = []
        capture_inputs = report_mod.capture_inputs

        def capture(tb_):
            captures.append(capture_inputs(tb_))
            return captures[-1]

        with mock.patch.object(report_mod, "capture_inputs", side_effect=capture):
            run = self._cli(tb, dut)
        self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
        [captured] = captures
        self.assertIs(run["snapshot_inputs"], captured)
        self.assertEqual(captured.netlist.text, tb.netlist_text)
        testbench = run["record"]["testbench"]
        self.assertEqual(testbench["netlist_sha256"], captured.netlist.sha256)
        self.assertEqual(testbench["dut_sha256"], captured.dut.sha256)

    def test_drift_reports_the_stale_results_in_grid_order_and_nothing_else(self):
        """``report.dut_digest_drift`` keeps grid order, passes the results
        that cite the capture and, for a testbench with no DUT, passes the
        results that cite nothing."""
        tb, dut = dut_testbench(self)
        stale = "f" * 64
        points = [make_point(temp_c=t) for t in (-40.0, 27.0, 125.0)]
        current = hashlib.sha256(dut.read_bytes()).hexdigest()
        results = [
            runner_mod.PointResult(point=points[0], status="ok", dut_sha256=stale),
            runner_mod.PointResult(point=points[1], status="ok", dut_sha256=current),
            runner_mod.PointResult(point=points[2], status="error", dut_sha256=""),
        ]
        drift = report_mod.dut_digest_drift(results, report_mod.capture_inputs(tb))
        self.assertEqual([r.point for r in drift], [points[0], points[2]])
        self.assertEqual(
            report_mod.dut_digest_drift(
                [runner_mod.PointResult(point=points[0], status="ok", dut_sha256="")],
                report_mod.capture_inputs(options_testbench(self)),
            ),
            [],
        )


class CliPdkRevisionTests(unittest.TestCase):
    """Issue #1129: a local run samples the client PDK revision once, and its
    startup line, decks and record all cite that sample, even when the
    install changes while the grid runs. The next run samples afresh. The
    real CLI and ``run_grid`` run with ngspice and the evidence writers
    stubbed."""

    def _cli(self, tb, pdk, *extra) -> dict:
        real_run_grid = runner_mod.run_grid
        work = make_temp_dir(self)
        simulated = subprocess.CompletedProcess([], 0, stdout="m_vout = 1.0\n", stderr="")

        def grid(*args, **kwargs):
            (pdk.path / "SOURCES").write_text(LEGACY_SOURCES)
            with mock.patch.object(runner_mod.subprocess, "run", return_value=simulated):
                return real_run_grid(*args, **kwargs)

        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(cli_mod, "find_pdk", return_value=pdk),
            mock.patch.object(cli_mod, "WORK_DIR", work),
            mock.patch.object(evidence_store_mod, "STAGE_ROOT", work / "stage"),
            mock.patch.object(runner_mod, "find_ngspice", return_value=fake_ngspice()),
            mock.patch.object(runner_mod, "run_grid", side_effect=grid),
            mock.patch.object(evidence_store_mod, "preflight"),
            mock.patch.object(evidence_store_mod, "store_run", return_value={"manifest": "m"}),
            mock.patch.object(report_mod, "write_netlist_snapshot", return_value=Path("s")),
            mock.patch.object(report_mod, "write_record", return_value=Path("r")) as write,
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
            counted_sources_reads() as reads,
        ):
            code = cli_mod.main(
                [
                    str(tb.directory), "--corners", "tt", "--temps", "27", "--supply-tol", "0",
                    "--subset-reason", "not a full-matrix claim", *extra,
                ]
            )
        self.assertEqual(code, cli_mod.EXIT_OK, err.getvalue())
        return {
            "out": out.getvalue(),
            "reads": len(reads),
            "decks": [deck.read_text() for deck in work.rglob("*.spice")],
            "record": write.call_args.args[0] if write.called else None,
        }

    def assert_cites(self, run: dict, revision: str):
        self.assertEqual(run["reads"], 1)
        self.assertTrue(run["decks"])
        for deck in run["decks"]:
            self.assertIn(f"pdk=gf180mcuD@{revision}", deck)

    def test_startup_decks_and_record_cite_one_sample_per_run(self):
        tb = options_testbench(self)
        pdk = metadata_pdk(self, NAMED_SOURCES)
        for revision in ("9a8b7c6d", "legacy-install-2024-08-11"):
            with self.subTest(revision=revision):
                run = self._cli(tb, pdk)
                self.assert_cites(run, revision)
                self.assertIn(f"pdk       : gf180mcuD @ {revision}", run["out"])
                self.assertEqual(
                    run["record"]["environment"]["pdk"]["open_pdks_version"], revision
                )

    def test_quiet_no_write_run_reads_once(self):
        run = self._cli(
            options_testbench(self), metadata_pdk(self, NAMED_SOURCES), "--quiet", "--no-write"
        )
        self.assert_cites(run, "9a8b7c6d")
        self.assertIsNone(run["record"])


class CliEngineSelectionTests(unittest.TestCase):
    """Issue #2064: a local run looks ngspice up once, and the executable it
    reports the version of is the one that runs every deck.

    The probe kept the banner and dropped the path. Each point then launched
    the bare name from the grid's scratch directory, where a ``PATH`` entry
    relative to the invoking directory no longer resolves, so the next
    install on ``PATH`` ran the grid under the first one's version. The real
    CLI, ``run_grid`` and launches run here against two stub engines
    (``shadowed_ngspice_engines``). The PDK lookup and the evidence writers
    are the only stubs.
    """

    def _cli(self, *extra: str) -> dict:
        tb = options_testbench(self)
        work = make_temp_dir(self)
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(cli_mod, "find_pdk", return_value=fake_pdk()),
            mock.patch.object(cli_mod, "WORK_DIR", work),
            mock.patch.object(evidence_store_mod, "STAGE_ROOT", work / "stage"),
            mock.patch.object(evidence_store_mod, "preflight"),
            mock.patch.object(
                evidence_store_mod, "store_run", return_value={"manifest": "m", "entries": []}
            ),
            mock.patch.object(report_mod, "write_netlist_snapshot", return_value=Path("s")),
            mock.patch.object(report_mod, "write_record", return_value=Path("r")) as write,
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
            recorded_ngspice_launches() as (lookups, launches),
        ):
            code = cli_mod.main([str(tb.directory), "-j", "2", *extra])
        record = write.call_args.args[0] if write.called else None
        return {
            "code": code,
            "out": out.getvalue(),
            "err": err.getvalue(),
            "lookups": lookups,
            "launches": launches,
            "logs": [log.read_text() for log in sorted(work.rglob("*.log"))],
            "record": record,
            "rendered": report_mod.render_record(record, tb.experiment) if record else "",
        }

    def test_every_parallel_point_runs_the_engine_the_record_names(self):
        engine = shadowed_ngspice_engines(self)
        run = self._cli()
        self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
        points = run["record"]["points"]
        self.assertEqual(len(points), 45)

        # One lookup, and one executable for the version probe and every deck.
        self.assertEqual(run["lookups"], ["ngspice"])
        self.assertEqual(run["launches"], [engine.executable] * (1 + len(points)))
        self.assertTrue(Path(engine.executable).is_absolute())

        # Every reading and every log is the selected engine's.
        self.assertEqual({p["measurements"]["vout"] for p in points}, {SELECTED_VOUT})
        self.assertNotEqual(SELECTED_VOUT, FALLBACK_VOUT)
        self.assertEqual(len(run["logs"]), len(points))
        for log in run["logs"]:
            self.assertIn("* simulated by ngspice-47\n", log)

        # The startup line and the record name that engine by its banner alone.
        self.assertIn(f"ngspice   : {engine.version}\n", run["out"])
        self.assertEqual(run["record"]["environment"]["ngspice"], engine.version)
        self.assertIn(f"- ngspice: {engine.version}\n", run["rendered"])
        self.assertNotIn(engine.executable, run["rendered"])

    def test_a_no_write_run_launches_the_engine_its_startup_line_names(self):
        engine = shadowed_ngspice_engines(self)
        run = self._cli("--no-write", "--corners", "tt", "ss")
        self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
        self.assertEqual(run["lookups"], ["ngspice"])
        self.assertEqual(run["launches"], [engine.executable] * (1 + 18))
        self.assertIn(f"ngspice   : {engine.version}\n", run["out"])
        self.assertEqual(run["out"].count(f"vout={SELECTED_VOUT:g}"), 18, run["out"])
        self.assertNotIn(f"vout={FALLBACK_VOUT:g}", run["out"])

    def test_check_env_reports_the_banner_of_the_engine_a_run_would_launch(self):
        engine = shadowed_ngspice_engines(self)
        with (
            mock.patch.object(cli_mod, "find_pdk", return_value=fake_pdk()),
            recorded_ngspice_launches() as (lookups, launches),
        ):
            code, out = run_cli(cli_mod.main, ["--check-env"])
        self.assertEqual(code, cli_mod.EXIT_OK, out)
        self.assertIn(f"ngspice : OK   {engine.version}\n", out)
        self.assertEqual((lookups, launches), (["ngspice"], [engine.executable]))

    def test_a_batch_run_makes_no_local_lookup(self):
        """The batch worker reports its own version; nothing local is probed."""
        tb = options_testbench(self)

        def results(tb_, pdk_, points, workdir, **kwargs):
            self.assertNotIn("ngspice", kwargs)
            return [
                runner_mod.PointResult(point=p, status="ok", measurements={"vout": 1.0})
                for p in points
            ]

        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(cli_mod, "find_pdk", return_value=fake_pdk()),
            mock.patch.object(runner_mod, "find_ngspice") as probe,
            mock.patch.object(batch_mod, "run_swept", side_effect=results) as grid,
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = cli_mod.main([str(tb.directory), "--backend", "batch", "--no-write"])
        self.assertEqual(code, cli_mod.EXIT_OK, err.getvalue())
        grid.assert_called_once()
        probe.assert_not_called()

    def test_a_run_with_no_ngspice_on_path_exits_with_the_environment_code(self):
        tb = options_testbench(self)
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(cli_mod, "find_pdk", return_value=fake_pdk()),
            mock.patch.object(runner_mod.shutil, "which", return_value=None),
            mock.patch.object(runner_mod, "run_grid") as grid,
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = cli_mod.main([str(tb.directory), "--no-write"])
        self.assertEqual(code, cli_mod.EXIT_ENVIRONMENT, err.getvalue())
        self.assertTrue(err.getvalue().startswith("error: ngspice not found on PATH."))
        grid.assert_not_called()


class CliStoredManifestTests(unittest.TestCase):
    """Issue #2054: ``klt artifact put`` exits 0 with a manifest the
    committed-manifest check rejects. The run must exit 3 with nothing
    published. The real CLI, ``run_grid``, store and record writers run
    against the fake ``klt``; only ngspice and the PDK lookup are stubbed."""

    def setUp(self):
        self.tb = dc_testbench(self)
        self.root = self.tb.experiment_dir.parent
        self.klt = install_fake_klt(self, self.root / "bin")
        self.engine = shadowed_ngspice_engines(self)

        patches = contextlib.ExitStack()
        self.addCleanup(patches.close)
        for patcher in (
            frozen_clock(),
            mock.patch.object(cli_mod, "find_pdk", return_value=fake_pdk()),
            mock.patch.object(cli_mod, "REPO_ROOT", self.root),
            mock.patch.object(cli_mod, "WORK_DIR", self.root / "work"),
            mock.patch.object(evidence_store_mod, "STAGE_ROOT", self.root / "stage"),
            mock.patch.object(evidence_store_mod, "preflight"),
        ):
            patches.enter_context(patcher)

    def cli(self) -> tuple[int, str, str]:
        """One recording run of a single corner: exit code, stdout, stderr."""
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code, out = run_cli(
                cli_mod.main,
                [
                    str(self.tb.directory), "--corners", "tt", "--temps", "27",
                    "--supply-tol", "0", "--subset-reason", "manifest check", "--quiet",
                ],
            )
        return code, out, err.getvalue()

    def published(self) -> list[str]:
        """Every file under the manifest and evidence trees, relative to the root."""
        trees = [self.root / "manifests"] + [
            self.tb.experiment_dir / kind
            for kind in (report_mod.RECORDS_DIR, report_mod.SNAPSHOT_DIR, report_mod.CORNERS_DIR)
        ]
        return sorted(
            path.relative_to(self.root).as_posix()
            for tree in trees
            for path in tree.rglob("*")
            if path.is_file()
        )

    def test_a_malformed_put_success_exits_3_and_publishes_nothing(self):
        for fault, value, problem in (
            (
                "bad-entry",
                json.dumps({"uri": "artifact:evidence/o__r/" + "0" * 64}),
                "entries[0]: uri key does not end in the entry's sha256",
            ),
            ("bad-entry", json.dumps({"size": None}), "entries[0]: missing size"),
            # Issue #2118: a well-formed entry that is not about the staged log.
            ("bad-entry", json.dumps({"size": 1}), "reports size 1 and sha256"),
            (
                "bad-entry",
                json.dumps(
                    {"sha256": "0" * 64, "uri": "artifact:evidence/o__r/" + "0" * 64}
                ),
                "and sha256 000000000000... but the staged log",
            ),
            # Issue #2138: the key ends in the right digest and names the broker.
            (
                "uri-prefix",
                "artifact:https://broker.example.invalid/objects/",
                "names a storage location (s3://, http(s):// or arn:aws:)",
            ),
            # Issue #2165: a second ``name`` ahead of the entry's own. ``json``
            # kept the last, so the run was recorded as a PASS under a
            # manifest in which a first-member reader finds another log name.
            (
                "repeat-key",
                '"name": "sim/exp/corners/elsewhere/tt_27c_3.30v.log"',
                "checks reject: object repeats key 'name'",
            ),
        ):
            with self.subTest(problem=problem):
                fake_klt_fault(self.klt, fault, value)
                code, out, err = self.cli()
                fake_klt_fault(self.klt, fault, None)
                self.assertEqual(code, cli_mod.EXIT_ENVIRONMENT, out + err)
                self.assertIn("error: evidence not recorded: ", err)
                self.assertIn(problem, err)
                self.assertNotIn("status    :", out)
                self.assertEqual(self.published(), [])
                staged = [log.name for log in (self.root / "stage").rglob("*.log")]
                self.assertEqual(staged, ["tt_27c_3.30v.log"])
        # A refusal leaves nothing in the next run's way.
        code, out, err = self.cli()
        self.assertEqual(code, cli_mod.EXIT_OK, out + err)
        self.assertEqual(len(self.published()), 3)

    def test_a_well_formed_put_publishes_the_manifest_snapshot_and_record(self):
        code, out, err = self.cli()
        self.assertEqual(code, cli_mod.EXIT_OK, out + err)
        self.assertIn("status    : PASS", out)
        snapshot, record, manifest = self.published()
        exp = self.tb.experiment
        record_id = Path(record).stem
        self.assertEqual(manifest, f"manifests/artifacts/{exp}-{record_id}.manifest.json")
        self.assertEqual(record, f"{exp}/records/{record_id}.md")
        self.assertEqual(snapshot, f"{exp}/netlist-snapshots/{record_id}.spice")
        body = (self.root / record).read_text()
        self.assertIn(f"- ngspice: {self.engine.version}\n", body)
        self.assertNotIn(self.engine.executable, body)
        self.assertIn(f"| `tt_27c_3.30v` | {SELECTED_VOUT:g} | PASS |", body)
        (entry,) = json.loads((self.root / manifest).read_text())["entries"]
        self.assertIn(
            f"| `{entry['name']}` | {entry['size']} | `{entry['sha256']}` |",
            body,
        )


class PdkConfigRefusalTests(unittest.TestCase):
    """Issue #745: a PDK config file that cannot be read or is not JSON is
    the harness's environment refusal on every ``find_pdk`` path outside
    the Spot campaign, never a traceback.

    The resolver names that failure ``PdkConfigError`` (#738) and the Spot
    campaign maps it to exit 3, but the corner CLI caught ``PdkNotFound``
    alone -- so a typo in the hand-edited,
    git-ignored ``sim/pdk.local.json`` escaped ``main()`` as exit 1 and a
    traceback. The resolver's ``SIM_DIR`` is pointed at a temporary ``sim``
    directory holding a malformed ``pdk.local.json``; ngspice is stubbed
    healthy, so the config error alone must produce exit 3, name the file
    and the parser error, and nothing else."""

    def setUp(self):
        self.sim_dir = make_temp_dir(self) / "sim"
        self.sim_dir.mkdir()
        self.bad_config = self.sim_dir / pdk_mod.LOCAL_CONFIG
        self.bad_config.write_text("{")
        sim_dir = mock.patch.object(pdk_mod, "SIM_DIR", self.sim_dir)
        sim_dir.start()
        self.addCleanup(sim_dir.stop)
        #: What the resolver says: the file, then the parser's message.
        self.diagnostic = f"{self.bad_config} is not valid JSON: "

    def _main(self, argv: list[str]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli_mod.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_print_env_refuses_a_malformed_local_config_by_name(self):
        code, out, err = self._main(["--print-env"])
        self.assertEqual(code, cli_mod.EXIT_ENVIRONMENT, err)
        self.assertTrue(err.startswith(f"# gf180mcu PDK not found\n# {self.diagnostic}"), err)
        self.assertEqual(err.count("\n"), 2, err)
        self.assertEqual(out, "")

    def test_check_env_refuses_a_malformed_local_config_by_name(self):
        with mock.patch.object(runner_mod, "find_ngspice", return_value=fake_ngspice()):
            code, out, err = self._main(["--check-env"])
        self.assertEqual(code, cli_mod.EXIT_ENVIRONMENT, out)
        self.assertIn(f"PDK     : MISSING\n{self.diagnostic}", out)
        self.assertEqual(err, "")

    def test_run_refuses_a_malformed_local_config_by_name(self):
        """The lookup comes first: no ngspice probe, no grid, on either backend."""
        exp, _bench, _manifest = _experiment(self, name="exp")
        with (
            mock.patch.object(runner_mod, "find_ngspice") as ngspice,
            mock.patch.object(runner_mod, "run_grid") as grid,
            mock.patch.object(batch_mod, "run_swept") as batch_grid,
        ):
            code, out, err = self._main([str(exp)])
        self.assertEqual(code, cli_mod.EXIT_ENVIRONMENT, err)
        self.assertTrue(err.startswith(f"error: {self.diagnostic}"), err)
        self.assertEqual(err.count("\n"), 1, err)
        self.assertEqual(out, "")
        ngspice.assert_not_called()
        grid.assert_not_called()
        batch_grid.assert_not_called()

    def test_print_env_run_as_a_script_emits_no_traceback(self):
        """The way ``sim/run_corners.py`` runs it -- ``raise SystemExit(main())``
        -- with the resolver's config directory redirected, the one hook a
        real invocation has no flag for."""
        script = (
            "import sys\n"
            "from pathlib import Path\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "from harness import cli, pdk\n"
            "pdk.SIM_DIR = Path(sys.argv[2])\n"
            "sys.exit(cli.main(sys.argv[3:]))\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", script, str(SIM_DIR), str(self.sim_dir), "--print-env"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, cli_mod.EXIT_ENVIRONMENT, proc.stderr)
        self.assertIn(f"# {self.diagnostic}", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertEqual(proc.stdout, "")


class SolverMethodCliTests(unittest.TestCase):
    """Issue #796: the corner CLI threads ``--solver-method`` into the
    loaded testbench, names the effective method in its startup report and
    the record, and refuses a conflicting flag before any grid point runs."""

    def _bench(self, **extra) -> tb_mod.Testbench:
        return dut_testbench(self, **{**SOLVER_METHOD_TRANSIENT, **extra})[0]

    def _cli(self, tb: tb_mod.Testbench, *extra: str) -> dict:
        """``run_stubbed_cli`` on ``tb``'s directory. Adds whether the grid
        was dispatched."""
        seen = {"dispatched": False}

        def grid(tb_, pdk_, points_, workdir_, **kwargs):
            seen["dispatched"] = True
            return [
                runner_mod.PointResult(
                    point=p, status="ok", measurements={"vout": 1.0}, dut_sha256=tb_.dut_sha256
                )
                for p in points_
            ]

        return {**run_stubbed_cli([str(tb.directory), *extra], grid), **seen}

    @staticmethod
    def _settings_line(record: dict) -> str:
        lines = report_mod._operating_point_lines(record)
        return [ln for ln in lines if ln.startswith("- **Transient settings**")][0]

    def test_the_startup_report_and_the_record_name_the_selected_method(self):
        run = self._cli(self._bench(), "--solver-method", "gear")
        self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
        self.assertTrue(run["dispatched"])
        self.assertIn("solver    : method=gear  (--solver-method, every point)", run["out"])
        self.assertEqual(run["record"]["testbench"]["solver_method"], "gear")
        self.assertIn("method=gear", self._settings_line(run["record"]))

    def test_rateless_transient_method_survives_markdown_rendering(self):
        tb = options_testbench(self, analyses=["tran 1n 4n"])
        for args in (("--solver-method", "gear"), ()):
            with self.subTest(args=args):
                run = self._cli(tb, *args)
                self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
                markdown = report_mod.render_record(run["record"], tb.experiment)
                self.assertNotIn("**Operating point**", markdown)
                if args:
                    self.assertIn("- **Transient settings**: method=gear\n", markdown)
                else:
                    self.assertNotIn("**Transient settings**", markdown)

    def test_a_manifest_named_method_is_reported_as_such(self):
        run = self._cli(self._bench(options=["method=gear"]))
        self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
        self.assertIn("solver    : method=gear  (manifest options)", run["out"])
        self.assertEqual(run["record"]["testbench"]["solver_method"], "gear")
        self.assertIn("method=gear (manifest options)", self._settings_line(run["record"]))

    def test_a_flag_free_run_reports_and_records_no_method(self):
        run = self._cli(self._bench())
        self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
        self.assertNotIn("solver    :", run["out"])
        self.assertNotIn("solver_method", run["record"]["testbench"])
        self.assertNotIn("method=", self._settings_line(run["record"]))

    def test_a_conflicting_flag_is_refused_before_the_grid_runs(self):
        run = self._cli(self._bench(options=["method=trap"]), "--solver-method", "gear")
        self.assertEqual(run["code"], cli_mod.EXIT_ENVIRONMENT)
        self.assertIn("--solver-method 'gear'", run["err"])
        self.assertIn("'method=trap'", run["err"])
        self.assertFalse(run["dispatched"])
        self.assertIsNone(run["record"])

    def test_a_flag_on_an_op_bench_is_refused_before_the_grid_runs(self):
        run = self._cli(options_testbench(self), "--solver-method", "gear")
        self.assertEqual(run["code"], cli_mod.EXIT_ENVIRONMENT)
        self.assertIn("no 'tran' analysis", run["err"])
        self.assertFalse(run["dispatched"])

    def test_a_dry_run_names_the_method_on_stderr_and_prints_the_same_requests(self):
        # The method rides in each point's circuit body, which a preview does
        # not compose; the request JSON is the flag's neither way.
        plain = self._bench()
        geared = tb_mod.load(plain.directory, solver_method="gear")
        run = self._cli(geared, "--backend", "batch", "--dry-run", "--solver-method", "gear")
        self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
        self.assertIn("method=gear", run["err"])
        self.assertIn(".options method=", run["err"])
        points = list(corners_mod.resolve_grid(plain).points)
        self.assertEqual(
            run["out"],
            batch_mod.dry_run_swept_text(
                plain, fake_pdk(), points, max_concurrent_jobs=batch_mod.MAX_IN_FLIGHT
            )[0],
        )
        self.assertNotIn("method=", run["out"])


class RatelessBenchRateOverrideTests(unittest.TestCase):
    """Issue #1984: ``--rates`` overrides a rate axis a manifest declares and
    cannot add one. A bench with no ``rates_mbps`` runs the same analysis
    whatever rate a point is labelled with -- the 45-point pad capacitance
    sweep became 90 points of one 100 MHz AC analysis, recorded as both
    operating points -- so the corner CLI refuses the flag there before it
    previews, dispatches or records anything."""

    #: The committed benches with no rate axis: three single-frequency AC
    #: benches and one operating-point bench.
    BENCHES = ("esd-clamp-cv", "esd-diode-clamp-cv", "pad-cap-budget", "pad-clamp-sink-powered")
    MODES = {
        "local": (),
        "no-write": ("--no-write",),
        "batch": ("--backend", "batch"),
        "batch preview": ("--backend", "batch", "--dry-run"),
    }

    def _cli(self, bench: str, *extra: str) -> dict:
        """``run_stubbed_cli`` on the committed ``bench`` with the batch
        preview stubbed too. Adds the points either grid runner or the
        preview was handed (``None`` when neither was reached)."""
        seen = {"points": None}

        def grid(tb_, pdk_, points_, workdir_, **kwargs):
            seen["points"] = list(points_)
            return [runner_mod.PointResult(point=p, status="ok") for p in points_]

        def preview(tb_, pdk_, points_, *args, **kwargs):
            seen["points"] = list(points_)
            return "", 1

        with mock.patch.object(batch_mod, "dry_run_swept_text", side_effect=preview):
            run = run_stubbed_cli([str(SIM_DIR / bench), *extra], grid)
        return {**run, **seen}

    def test_a_rate_override_is_refused_before_any_preview_dispatch_or_record(self):
        for bench in self.BENCHES:
            for mode, flags in self.MODES.items():
                with self.subTest(bench=bench, mode=mode):
                    run = self._cli(bench, *flags, "--rates", "270", "742.5")
                    self.assertEqual(run["code"], cli_mod.EXIT_ENVIRONMENT, run["err"])
                    self.assertIn(f"error: {bench}: --rates", run["err"])
                    self.assertIn("declares none", run["err"])
                    # Not the startup report, not a preview: nothing at all.
                    self.assertEqual(run["out"], "")
                    self.assertIsNone(run["points"])
                    self.assertIsNone(run["record"])
                    for step in ("preflighted", "stored", "snapshotted", "written"):
                        self.assertFalse(run[step], step)

    def test_without_the_flag_each_bench_previews_one_point_per_pvt_corner(self):
        for bench in self.BENCHES:
            with self.subTest(bench=bench):
                run = self._cli(bench, "--backend", "batch", "--dry-run")
                self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
                points = run["points"]
                self.assertTrue(points)
                self.assertTrue(all(p.rate_mbps is None for p in points))
                pvt = {(p.corner.name, p.temp_c, p.vdd) for p in points}
                self.assertEqual(len(pvt), len(points))

    def test_a_declared_rate_axis_still_takes_the_override(self):
        run = self._cli(
            "cml-driver-eye", "--backend", "batch", "--dry-run", "--rates", "270", "540"
        )
        self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
        self.assertEqual(
            list(dict.fromkeys(p.rate_mbps for p in run["points"])), [270.0, 540.0]
        )


class CliManifestResolutionTests(unittest.TestCase):
    """The CLI picks its candidate through the shared locator (issue #549)."""

    def test_cli_passes_the_first_candidate_the_locator_accepts(self):
        exp, _, _ = _experiment(self)
        self.assertEqual(cli_mod._resolve_tb_path(str(exp)), Path(str(exp)))
        self.assertEqual(
            cli_mod._resolve_tb_path(str(exp / tb_mod.TESTBENCH_DIRNAME)),
            Path(str(exp / tb_mod.TESTBENCH_DIRNAME)),
        )

    def test_cli_falls_back_to_the_sim_directory_for_a_bare_slug(self):
        elsewhere = make_temp_dir(self)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(elsewhere)
        self.assertEqual(cli_mod._resolve_tb_path("esd-clamp-cv"), cli_mod.SIM_DIR / "esd-clamp-cv")

    def test_cli_prefers_the_working_directory_over_the_sim_directory(self):
        cwd_exp, _, _ = _experiment(self, name="esd-clamp-cv")
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(cwd_exp.parent)
        self.assertEqual(cli_mod._resolve_tb_path("esd-clamp-cv"), Path("esd-clamp-cv"))

    def test_cli_lists_available_benches_when_no_candidate_matches(self):
        with self.assertRaises(FileNotFoundError) as caught:
            cli_mod._resolve_tb_path("no-such-experiment")
        text = str(caught.exception)
        self.assertIn(
            "no experiment 'no-such-experiment'; tried: no-such-experiment, "
            f"{cli_mod.SIM_DIR / 'no-such-experiment'}.",
            text,
        )
        self.assertIn("Available: ", text)
        for directory in tb_mod.discover(cli_mod.SIM_DIR):
            self.assertIn(directory.name, text)

    def test_cli_has_no_private_manifest_predicate(self):
        self.assertFalse(hasattr(cli_mod, "_has_manifest"))

    def test_list_marks_a_stimulus_include_for_ci(self):
        exp, bench, _ = _experiment(self)
        (bench / "frag.spice").write_text('* stimulus\n.incl "pad-load.spice"\n')
        out = io.StringIO()
        with mock.patch.object(cli_mod, "SIM_DIR", exp.parent), contextlib.redirect_stdout(out):
            self.assertEqual(cli_mod.main(["--list"]), cli_mod.EXIT_OK)
        self.assertIn("!!", out.getvalue())
        self.assertIn('line 2: .incl "pad-load.spice"', out.getvalue())

    def test_duplicate_window_blocks_execution_and_preview_and_marks_the_listing(self):
        exp, bench, _ = _experiment(self)
        manifest = _write_manifest(
            bench,
            {
                "netlist": "frag.spice",
                "measure": {"x": "v(x)"},
                "rates_mbps": [270],
                "analyses": ["tran 2p 20n"],
                "analyses_by_rate": {"270": "tran 2p 20n", "270.0": "tran 2p 5n"},
                "transient": {
                    "tstep_s": 2e-12, "tstop_s": 20e-9,
                    "tstop_s_by_rate": {"270": 20e-9, "270.0": 5e-9},
                },
            },
        )
        error = f"{manifest}: 'analyses_by_rate' has duplicate rate 270 Mbps"
        for flags in (["--no-write"], ["--backend", "batch", "--dry-run"]):
            with self.subTest(flags=flags):
                grid = mock.Mock()
                run = run_stubbed_cli([str(exp), *flags], grid)
                self.assertEqual(run["code"], cli_mod.EXIT_ENVIRONMENT)
                self.assertIn(error, run["err"])
                self.assertEqual(run["out"], "")
                grid.assert_not_called()
        with mock.patch.object(cli_mod, "SIM_DIR", exp.parent):
            code, out = run_cli(cli_mod.main, ["--list"])
        self.assertEqual(code, cli_mod.EXIT_OK)
        self.assertIn(f"!! {error}", out)

    def _dry_run(self, argument: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(cli_mod, "find_pdk", return_value=fake_pdk()),
            mock.patch("subprocess.run") as run,
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = cli_mod.main([argument, "--backend", "batch", "--dry-run"])
        run.assert_not_called()
        return code, out.getvalue(), err.getvalue()

    def test_cli_dry_run_output_is_identical_for_every_accepted_input_form(self):
        slug = "esd-clamp-cv"
        exp = cli_mod.SIM_DIR / slug
        bench = exp / tb_mod.TESTBENCH_DIRNAME
        tmp = make_temp_dir(self)
        linked_dir = tmp / "linked-exp"
        linked_dir.symlink_to(exp, target_is_directory=True)
        link_home = tmp / "link-home"
        link_home.mkdir()
        (link_home / tb_mod.MANIFEST_NAME).symlink_to(bench / tb_mod.MANIFEST_NAME)
        forms = {
            "slug": slug,
            "experiment dir": str(exp),
            "testbench dir": str(bench),
            "explicit tb.json": str(bench / tb_mod.MANIFEST_NAME),
            "linked directory": str(linked_dir),
            "symlink named tb.json": str(link_home / tb_mod.MANIFEST_NAME),
        }
        outputs = {}
        for label, form in forms.items():
            with self.subTest(form=label):
                code, out, err = self._dry_run(form)
                self.assertEqual(code, cli_mod.EXIT_OK, err)
                self.assertIn("# request swept: ", out)
                self.assertIn("nothing submitted", err)
                outputs[label] = (out, err)
        self.assertEqual(len(set(outputs.values())), 1, "dry-run output differs across input forms")

    def test_cli_dry_run_resolves_manifest_symlink_with_an_inaccessible_sibling(self):
        exp, _, nested = _experiment(self)
        direct = _write_manifest(
            exp, {"netlist": "gone.spice", "measure": {"vout": "v(out)"}}
        )
        links = exp.parent / "links"
        links.mkdir()
        linked_manifest = links / tb_mod.MANIFEST_NAME
        linked_manifest.symlink_to(direct)
        denied_probe = links / tb_mod.TESTBENCH_DIRNAME / tb_mod.MANIFEST_NAME
        is_file = Path.is_file

        def deny_sibling_probe(path: Path) -> bool:
            if path == denied_probe:
                raise PermissionError(f"cannot access {path}")
            return is_file(path)

        with mock.patch.object(Path, "is_file", deny_sibling_probe):
            result = self._dry_run(str(linked_manifest))

        self.assertEqual(result[0], cli_mod.EXIT_OK, result[2])
        self.assertEqual(result, self._dry_run(str(nested)))

    def test_cli_dry_run_surfaces_a_selected_manifest_missing_its_netlist(self):
        exp, bench, _ = _experiment(self, name="broken-exp")
        _write_manifest(bench, {"netlist": "gone.spice", "measure": {"vout": "v(out)"}})
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(cli_mod, "find_pdk", return_value=fake_pdk()),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = cli_mod.main([str(exp), "--backend", "batch", "--dry-run"])
        self.assertEqual(code, cli_mod.EXIT_ENVIRONMENT)
        self.assertEqual(
            err.getvalue(),
            "error: "
            + f"{(bench / tb_mod.MANIFEST_NAME).resolve()}: netlist "
            f"{(bench / 'gone.spice').resolve()} does not exist\n",
        )
        self.assertEqual(out.getvalue(), "")


class CliListCheckKeyTests(unittest.TestCase):
    """``--list`` is the PR gate on manifests: CI fails on any ``!!`` row
    (``.github/workflows/ci.yml``, "Testbench manifests load")."""

    def test_a_misspelled_limit_key_is_listed_as_a_load_failure(self):
        """A check's limits are read by key, so a misspelled one would load
        as a field nothing grades and the measurement would pass with that
        limit gone (issue #1980). Each bench holds a valid minimum beside
        its second bound; only the spelling of that bound differs."""
        root = make_temp_dir(self)
        second_bound = {"point-typo": "max ", "spread-typo": "min_spread_pc", "valid": "max"}
        for slug, key in second_bound.items():
            bench = root / slug / tb_mod.TESTBENCH_DIRNAME
            bench.mkdir(parents=True)
            _write_manifest(
                bench,
                {
                    "netlist": "frag.spice",
                    "description": f"the {slug} bench",
                    "measure": {"vout": "v(out)"},
                    "checks": {"vout": {"min": 0, key: 2, "description": "output level"}},
                },
            )
        with mock.patch.object(cli_mod, "SIM_DIR", root):
            code, out = run_cli(cli_mod.main, ["--list"])

        self.assertEqual(code, cli_mod.EXIT_OK)
        rows = {
            slug: next(line for line in out.splitlines() if line.startswith(f"  {slug} "))
            for slug in second_bound
        }
        for slug in ("point-typo", "spread-typo"):
            manifest = root / slug / tb_mod.TESTBENCH_DIRNAME / tb_mod.MANIFEST_NAME
            self.assertTrue(
                rows[slug].startswith(
                    f"  {slug:<20} !! {manifest}: check 'vout' has unknown key(s) "
                    f"{second_bound[slug]!r} -- "
                ),
                rows[slug],
            )
        self.assertEqual(rows["valid"], f"  {'valid':<20} the valid bench")
        self.assertEqual(out.count("!!"), 2)

    def test_a_limit_that_is_not_a_number_is_listed_as_a_load_failure(self):
        """Issue #2038: the key is spelled correctly and the manifest is
        well-formed JSON, so nothing but the loader's number rule stands
        between ``"min_spread_pct": false`` and a flat sweep that passes.
        Each bench holds a valid minimum beside the limit under test."""
        root = make_temp_dir(self)
        second_bound = {
            "boolean-point": ("max", True, "the boolean true"),
            "boolean-spread": ("min_spread_pct", False, "the boolean false"),
            "quoted-number": ("max_spread_pct", "50.0", "a string"),
            "out-of-range": ("max", float("inf"), "inf"),
            "zero": ("min_spread_pct", 0, None),
            "unset": ("max", None, None),
            "valid": ("max", 2, None),
        }
        for slug, (key, value, _) in second_bound.items():
            bench = root / slug / tb_mod.TESTBENCH_DIRNAME
            bench.mkdir(parents=True)
            _write_manifest(
                bench,
                {
                    "netlist": "frag.spice",
                    "description": f"the {slug} bench",
                    "measure": {"vout": "v(out)"},
                    "checks": {"vout": {"min": 0, key: value, "description": "output level"}},
                },
            )
        with mock.patch.object(cli_mod, "SIM_DIR", root):
            code, out = run_cli(cli_mod.main, ["--list"])

        self.assertEqual(code, cli_mod.EXIT_OK)
        refused = 0
        for slug, (key, _, read_as) in second_bound.items():
            row = next(line for line in out.splitlines() if line.startswith(f"  {slug} "))
            if read_as is None:
                self.assertEqual(row, f"  {slug:<20} the {slug} bench")
                continue
            refused += 1
            manifest = root / slug / tb_mod.TESTBENCH_DIRNAME / tb_mod.MANIFEST_NAME
            self.assertEqual(
                row,
                f"  {slug:<20} !! {manifest}: check 'vout' limit {key!r} must be a "
                f"finite number, or null to leave it unset, not {read_as}",
            )
        self.assertEqual(refused, 4)
        self.assertEqual(out.count("!!"), refused)
        # The listing is not cut short by a refused bench.
        self.assertIn("\nCorner sets:\n", out)

    def test_a_run_and_a_batch_preview_exit_3_before_any_point_runs(self):
        """A run would otherwise simulate the whole grid and grade it
        against the boolean; a preview would publish it as a request limit."""
        commands = (["--no-write", "-j", "2"], ["--backend", "batch", "--dry-run"])
        for key, value, read_as in (
            ("min_spread_pct", False, "the boolean false"),
            ("max", True, "the boolean true"),
        ):
            exp, bench, _ = _experiment(self, name="bad-limit")
            manifest = _write_manifest(
                bench,
                {
                    "netlist": "frag.spice",
                    "measure": {"vout": "v(out)"},
                    "checks": {"vout": {"min": 0, key: value}},
                },
            )
            for extra in commands:
                with self.subTest(key=key, command=" ".join(extra)):
                    grid = mock.Mock()
                    run = run_stubbed_cli([str(exp), *extra], grid)
                    self.assertEqual(run["code"], cli_mod.EXIT_ENVIRONMENT)
                    self.assertEqual(
                        run["err"],
                        f"error: {manifest}: check 'vout' limit {key!r} must be a finite "
                        f"number, or null to leave it unset, not {read_as}\n",
                    )
                    self.assertEqual(run["out"], "")
                    grid.assert_not_called()


class CliSupplyTests(unittest.TestCase):
    """Issue #2145: a boolean nominal voltage changed every point of a
    full-size grid, and even finite inputs can overflow a computed rail."""

    PREVIEW = ("--backend", "batch", "--dry-run")

    def test_invalid_supply_marks_the_listing_and_blocks_even_an_overridden_preview(self):
        exp, bench, manifest = _experiment(self)
        for key, value in (
            ("nominal_supply_v", True), ("supply_tolerance", False),
            ("nominal_supply_v", 1.7e308), ("supply_tolerance", "1e308"),
        ):
            with self.subTest(key=key, value=value):
                _write_manifest(
                    bench, {"netlist": "frag.spice", "measure": {"x": "v(x)"}, key: value}
                )
                with mock.patch.object(cli_mod, "SIM_DIR", exp.parent):
                    code, listing = run_cli(cli_mod.main, ["--list"])
                self.assertEqual(code, cli_mod.EXIT_OK)
                self.assertIn(f"!! {manifest}:", listing)
                run = run_stubbed_cli(
                    [str(exp), *self.PREVIEW, "--supply", "3.3", "--supply-tol", "0"],
                    AssertionError("unexpected dispatch"),
                )
                self.assertEqual(run["code"], cli_mod.EXIT_ENVIRONMENT)
                self.assertIn(f"error: {manifest}:", run["err"])
                self.assertIn(key, run["err"])
                self.assertIn("finite", run["err"])
                self.assertEqual(run["out"], "")

    def test_nonfinite_flags_fail_at_argument_parsing(self):
        parser = cli_mod.build_parser()
        for flag in ("--supply", "--supply-tol"):
            for value in ("nan", "inf", "-inf", "1e999", "-1e999"):
                arg = f"{flag}={value}"
                with self.subTest(arg=arg), contextlib.redirect_stderr(io.StringIO()) as err:
                    with self.assertRaises(SystemExit) as refused:
                        parser.parse_args(["final-mux-stdcell", arg])
                    self.assertEqual(refused.exception.code, 2)
                    self.assertIn(flag, err.getvalue())
                    self.assertIn("finite", err.getvalue())

    def test_overflow_after_applying_an_override_stops_before_pdk_lookup(self):
        exp, _, _ = _experiment(self)
        for flags in ((), ("--no-write",), ("--backend", "batch"), self.PREVIEW):
            with (
                self.subTest(flags=flags),
                mock.patch.object(cli_mod, "find_pdk", side_effect=AssertionError("PDK lookup")),
                contextlib.redirect_stderr(io.StringIO()) as err,
            ):
                code, out = run_cli(
                    cli_mod.main, [str(exp), *flags, "--supply-tol=1e308"]
                )
                self.assertEqual(code, cli_mod.EXIT_ENVIRONMENT)
                self.assertIn("finite", err.getvalue())
                self.assertEqual(out, "")


class CliMalformedTemperatureTests(unittest.TestCase):
    """Issue #1993: a manifest whose ``temperatures_c`` is not a nonempty list
    of distinct finite numbers is refused by name before a grid is resolved.
    ``--list`` marks the bench ``!!`` for CI, and a run or a batch preview
    exits 3 with nothing run, previewed or graded."""

    MALFORMED = {
        "an empty list": [],
        "a string": "125",
        "null": None,
        "a boolean": [True],
        "a repeat": [27, 27.0],
        "an infinity": [27, float("inf")],
    }

    def _bench(self, temperatures: object) -> tuple[Path, str]:
        """An experiment declaring ``temperatures``, and the refusal naming
        its manifest."""
        exp, bench, _ = _experiment(self, name="bad-temps")
        manifest = _write_manifest(
            bench,
            {
                "netlist": "frag.spice",
                "measure": {"vout": "v(out)"},
                "temperatures_c": temperatures,
            },
        )
        return exp, (
            f"{manifest}: 'temperatures_c' sweep needs a nonempty list of distinct "
            "finite numeric values"
        )

    def test_a_run_and_a_batch_preview_exit_3_naming_the_manifest_and_field(self):
        commands = (["--no-write", "-j", "3"], ["--backend", "batch", "--dry-run"])
        for label, temperatures in self.MALFORMED.items():
            exp, refusal = self._bench(temperatures)
            for extra in commands:
                with self.subTest(temperatures_c=label, command=" ".join(extra)):
                    grid = mock.Mock()
                    run = run_stubbed_cli([str(exp), *extra], grid)
                    self.assertEqual(run["code"], cli_mod.EXIT_ENVIRONMENT)
                    self.assertEqual(run["err"], f"error: {refusal}\n")
                    self.assertEqual(run["out"], "")
                    grid.assert_not_called()

    def test_a_valid_list_runs_its_own_temperatures(self):
        exp, _ = self._bench([125, -40, 4.5])
        seen = []

        def grid(tb, pdk, points, workdir, **kwargs):
            seen.extend(points)
            return [
                runner_mod.PointResult(point=p, status="ok", measurements={"vout": 1.0})
                for p in points
            ]

        run = run_stubbed_cli([str(exp), "--corners", "tt", "--supply-tol", "0", "--no-write"], grid)
        self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
        self.assertEqual([p.temp_c for p in seen], [125.0, -40.0, 4.5])
        self.assertIn("summary (3/3 points ok", run["out"])

    def test_list_marks_the_bench_and_keeps_listing(self):
        for label, temperatures in self.MALFORMED.items():
            with self.subTest(temperatures_c=label):
                exp, refusal = self._bench(temperatures)
                out = io.StringIO()
                with (
                    mock.patch.object(cli_mod, "SIM_DIR", exp.parent),
                    contextlib.redirect_stdout(out),
                ):
                    code = cli_mod.main(["--list"])
                self.assertEqual(code, cli_mod.EXIT_OK)
                self.assertIn(f"  {'bad-temps':<20} !! {refusal}\n", out.getvalue())
                self.assertIn("\nCorner sets:\n", out.getvalue())


class CliHiddenMeasureCommandTests(unittest.TestCase):
    """Issue #2111: a command behind a line break in a ``measure`` entry ran
    after the declared analysis. With a 40 ps maximum step declared, a
    second ``tran`` at 20 ps turned a 535-row run that failed its 700-row
    minimum into a 1,033-row run that passed, under a record showing 40 ps.
    Such an entry is refused by manifest, ``measure`` and entry before a
    grid is resolved: ``--list`` marks the bench ``!!`` for CI, and a run
    or a batch preview exits 3 with nothing run."""

    TRIG = "TRIG v(out) VAL=0.5 RISE=1"
    TARG = "TARG v(out) VAL=0.5 FALL=1"
    FINER = "tran 10e-12 20e-9 0 20e-12"
    RULE = (
        "A measurement is one command: write an expression on one line, and "
        "continue a raw 'TRIG' card only with a line feed followed by '+'"
    )
    #: Each ``first`` that ran the second transient, and why it is refused.
    FALSE_PASSES = {
        "an expression": (
            f"0\n  {FINER}\n  let m_first = 0",
            "is an expression holding a line break, and ngspice would read the text "
            "after it as a separate command or, behind a '+', as a continuation that "
            "drops the '+'",
        ),
        "a continued raw card": (
            f"{TRIG}\n+ {TARG}\n  {FINER}",
            f"is a raw 'TRIG' card whose line 3 {'  ' + FINER!r} does not start with "
            "'+' and so is not part of the card: ngspice would run a command there "
            "separately",
        ),
    }
    #: The same two entries without the hidden command.
    CONTROLS = {"an expression": "0", "a continued raw card": f"{TRIG}\n+ {TARG}"}
    ONE_POINT = ["--corners", "tt", "--temps", "27", "--supply", "3.3", "--supply-tol", "0"]

    def _bench(self, first: str) -> tuple[Path, Path]:
        """The issue's bench with ``first`` ahead of the graded row count.
        Returns the experiment and its manifest."""
        exp, bench, _ = _experiment(self, name="rc-check")
        manifest = _write_manifest(
            bench,
            {
                "netlist": "frag.spice",
                "rates_mbps": [742.5],
                "transient": {"tstep_s": 10e-12, "tstop_s": 20e-9, "tmax_s": 40e-12},
                "analyses": ["tran 10e-12 20e-9 0 40e-12"],
                "measure": {"first": first, "npts": "length(time)"},
                "checks": {"npts": {"min": 700}},
            },
        )
        return exp, manifest

    def _refusal(self, manifest: Path, problem: str) -> str:
        return f"{manifest}: 'measure' entry 'first' {problem}. {self.RULE}"

    def test_both_false_passes_exit_3_before_a_point_starts(self):
        commands = (
            [*self.ONE_POINT, "--no-write", "--quiet"],
            [*self.ONE_POINT, "--backend", "batch", "--dry-run"],
        )
        for label, (first, problem) in self.FALSE_PASSES.items():
            exp, manifest = self._bench(first)
            for extra in commands:
                with self.subTest(first=label, command=" ".join(extra)):
                    grid = mock.Mock()
                    run = run_stubbed_cli([str(exp), *extra], grid)
                    self.assertEqual(run["code"], cli_mod.EXIT_ENVIRONMENT)
                    # One line, whatever the entry holds.
                    self.assertEqual(
                        run["err"].splitlines(), [f"error: {self._refusal(manifest, problem)}"]
                    )
                    self.assertEqual(run["out"], "")
                    grid.assert_not_called()

    def test_list_marks_the_bench_and_keeps_listing(self):
        for label, (first, problem) in self.FALSE_PASSES.items():
            with self.subTest(first=label):
                exp, manifest = self._bench(first)
                with mock.patch.object(cli_mod, "SIM_DIR", exp.parent):
                    code, out = run_cli(cli_mod.main, ["--list"])
                self.assertEqual(code, cli_mod.EXIT_OK)
                row = f"  {'rc-check':<20} !! {self._refusal(manifest, problem)}"
                self.assertIn(row, out.splitlines())
                self.assertEqual(out.count("!!"), 1)
                self.assertIn("\nCorner sets:\n", out)

    def test_the_controls_still_run_and_fail_the_declared_threshold(self):
        """Without the hidden command each entry loads as written, the
        declared run is the one graded, and its 535 rows fail the minimum."""
        for label, first in self.CONTROLS.items():
            with self.subTest(first=label):
                exp, _ = self._bench(first)
                seen = []

                def grid(tb, pdk, points, workdir, **kwargs):
                    seen.append(dict(tb.measure))
                    return [
                        runner_mod.PointResult(
                            point=p, status="ok", measurements={"first": 0.0, "npts": 535.0}
                        )
                        for p in points
                    ]

                run = run_stubbed_cli([str(exp), *self.ONE_POINT, "--no-write", "--quiet"], grid)
                self.assertEqual(run["code"], cli_mod.EXIT_CHECK_FAILED, run["err"])
                self.assertEqual(seen, [{"first": first, "npts": "length(time)"}])
                self.assertIn("CHECK FAIL npts min=700 got 535", run["out"])
                with mock.patch.object(cli_mod, "SIM_DIR", exp.parent):
                    _, listing = run_cli(cli_mod.main, ["--list"])
                self.assertNotIn("!!", listing)

    def test_a_batch_preview_keeps_its_own_stricter_rule(self):
        """The continued card loads, and the batch leg still takes no line
        break in any entry: its refusal is its own, naming the bench."""
        exp, _ = self._bench(self.CONTROLS["a continued raw card"])
        grid = mock.Mock()
        run = run_stubbed_cli([str(exp), *self.ONE_POINT, "--backend", "batch", "--dry-run"], grid)
        self.assertEqual(run["code"], cli_mod.EXIT_ENVIRONMENT)
        self.assertEqual(
            run["err"], "error: rc-check: measurement 'first': expression must be one line\n"
        )
        grid.assert_not_called()
        exp, _ = self._bench(self.CONTROLS["an expression"])
        run = run_stubbed_cli([str(exp), *self.ONE_POINT, "--backend", "batch", "--dry-run"], grid)
        self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])


class CliDuplicateKeyTests(unittest.TestCase):
    """Issue #2031: a manifest repeating a key in one object is refused
    while it is decoded. ``--list`` marks the bench ``!!`` for CI, and a run
    or a batch preview exits 3 with nothing run, previewed or graded."""

    def _bench(self, member: str, key: str) -> tuple[Path, str]:
        """An experiment whose one check carries ``member`` -- two floors in
        one object -- and the refusal naming its manifest and the key."""
        exp, bench, _ = _experiment(self, name="dup-key")
        manifest = _write_manifest(
            bench,
            '{"netlist": "frag.spice", "measure": {"vout": "v(out)"}, '
            '"checks": {"vout": {%s}}}' % member,
        )
        return exp, f"{manifest}: object repeats key {key!r} -- combine the entries into one"

    def test_a_run_and_a_batch_preview_exit_3_naming_the_manifest_and_key(self):
        commands = (["--no-write", "-j", "3"], ["--backend", "batch", "--dry-run"])
        for label, member in (
            ("the lower floor last", '"min": 0.9, "min": 0.2'),
            ("the higher floor last", '"min": 0.2, "min": 0.9'),
            ("an escaped spelling", '"min": 0.2, "\\u006din": 0.9'),
        ):
            exp, refusal = self._bench(member, "min")
            for extra in commands:
                with self.subTest(check=label, command=" ".join(extra)):
                    grid = mock.Mock()
                    run = run_stubbed_cli([str(exp), *extra], grid)
                    self.assertEqual(run["code"], cli_mod.EXIT_ENVIRONMENT)
                    self.assertEqual(run["err"], f"error: {refusal}\n")
                    self.assertEqual(run["out"], "")
                    grid.assert_not_called()
                    self.assertIsNone(run["record"])
                    self.assertEqual(
                        (run["preflighted"], run["stored"], run["snapshotted"], run["written"]),
                        (False, False, False, False),
                    )

    def test_list_marks_the_bench_and_keeps_listing(self):
        exp, refusal = self._bench('"min": 0.2, "min": 0.9', "min")
        out = io.StringIO()
        with (
            mock.patch.object(cli_mod, "SIM_DIR", exp.parent),
            contextlib.redirect_stdout(out),
        ):
            code = cli_mod.main(["--list"])
        self.assertEqual(code, cli_mod.EXIT_OK)
        self.assertEqual(out.getvalue().count("!!"), 1)
        self.assertIn(f"  {'dup-key':<20} !! {refusal}\n", out.getvalue())
        self.assertIn("\nCorner sets:\n", out.getvalue())


class CliMalformedRateTests(unittest.TestCase):
    """Issue #2042: a manifest whose ``rates_mbps`` writes a rate twice, or is
    not a list of finite numbers, is refused by name before a grid is
    resolved. ``--list`` marks the bench ``!!`` for CI, and a run or a batch
    preview exits 3 with nothing run, previewed or graded."""

    MALFORMED = {
        "a repeat": [742.5, 270.0, 742.5],
        "a repeat across int and float": [270, 270.0],
        "a repeat after float conversion": [2**53, 2**53 + 1],
        "a string": "270",
        "a quoted number": [742.5, "270"],
        "null": None,
        "a boolean": [True],
        "an infinity": [742.5, float("inf")],
    }

    def _bench(self, rates: object) -> tuple[Path, str]:
        """A transient experiment declaring ``rates``, and the refusal naming
        its manifest."""
        exp, bench, _ = _experiment(self, name="rate-bench")
        manifest = _write_manifest(
            bench,
            {
                "netlist": "frag.spice",
                "description": "the rate bench",
                "measure": {"vout": "v(out)"},
                "rates_mbps": rates,
                "transient": {"tstep_s": 2e-12, "tstop_s": 5e-9},
                "analyses": ["tran 2e-12 5e-9"],
            },
        )
        return exp, (
            f"{manifest}: 'rates_mbps' sweep needs a list of distinct finite numeric values"
        )

    def test_a_run_and_a_batch_preview_exit_3_naming_the_manifest_and_field(self):
        commands = (["--no-write", "-j", "3"], ["--backend", "batch", "--dry-run"])
        for label, rates in self.MALFORMED.items():
            exp, refusal = self._bench(rates)
            for extra in commands:
                with self.subTest(rates_mbps=label, command=" ".join(extra)):
                    grid = mock.Mock()
                    run = run_stubbed_cli([str(exp), *extra], grid)
                    self.assertEqual(run["code"], cli_mod.EXIT_ENVIRONMENT)
                    self.assertEqual(run["err"], f"error: {refusal}\n")
                    self.assertEqual(run["out"], "")
                    grid.assert_not_called()
                    self.assertIsNone(run["record"])
                    for step in ("preflighted", "stored", "snapshotted", "written"):
                        self.assertFalse(run[step], step)

    def test_a_valid_list_runs_each_rate_once_in_the_order_written(self):
        exp, _ = self._bench([270, 742.5])
        seen = []

        def grid(tb, pdk, points, workdir, **kwargs):
            seen.extend(points)
            return [
                runner_mod.PointResult(point=p, status="ok", measurements={"vout": 1.0})
                for p in points
            ]

        subset = ["--corners", "tt", "--temps", "27", "--supply-tol", "0", "--no-write"]
        run = run_stubbed_cli([str(exp), *subset], grid)
        self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
        self.assertEqual([p.rate_mbps for p in seen], [270.0, 742.5])
        self.assertIn("summary (2/2 points ok", run["out"])
        # --rates still replaces the declared axis for one run.
        seen.clear()
        run = run_stubbed_cli([str(exp), *subset, "--rates", "742.5", "540", "270"], grid)
        self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
        self.assertEqual([p.rate_mbps for p in seen], [742.5, 540.0, 270.0])

    def test_list_marks_the_bench_and_keeps_listing(self):
        for label, rates in self.MALFORMED.items():
            with self.subTest(rates_mbps=label):
                exp, refusal = self._bench(rates)
                with mock.patch.object(cli_mod, "SIM_DIR", exp.parent):
                    code, out = run_cli(cli_mod.main, ["--list"])
                self.assertEqual(code, cli_mod.EXIT_OK)
                self.assertIn(f"  {'rate-bench':<20} !! {refusal}\n", out)
                self.assertIn("\nCorner sets:\n", out)
        exp, _ = self._bench([270, 742.5])
        with mock.patch.object(cli_mod, "SIM_DIR", exp.parent):
            code, out = run_cli(cli_mod.main, ["--list"])
        self.assertEqual(code, cli_mod.EXIT_OK)
        self.assertIn(
            f"  {'rate-bench':<20} the rate bench  [rates: 270, 742.5 Mbps/lane]\n", out
        )
        self.assertNotIn("!!", out)


class CliMultilineAnalysisTests(unittest.TestCase):
    """Issue #2051: an analysis entry holding a line break is refused by
    manifest and entry before a grid is resolved. ``--list`` marks the bench
    ``!!`` for CI, and a run or a batch preview exits 3 with nothing run."""

    DECLARED = "tran 2e-12 5e-9 0 20e-12"
    FINER = "tran 2e-12 5e-9 0 5e-12"

    def _bench(self, **fields: object) -> tuple[Path, Path]:
        """A one-rate transient experiment declaring a 20 ps maximum step,
        with ``fields`` laid over its manifest. Returns it and the manifest."""
        exp, bench, _ = _experiment(self, name="two-trans")
        transient = {**SOLVER_METHOD_TRANSIENT["transient"], "tmax_s": 20e-12}
        manifest = _write_manifest(
            bench,
            {
                "netlist": "frag.spice",
                "measure": {"vout": "v(out)"},
                **SOLVER_METHOD_TRANSIENT,
                "transient": transient,
                "analyses": [self.DECLARED],
                **fields,
            },
        )
        return exp, manifest

    def _cases(self):
        for label, brk in (("LF", "\n"), ("CR", "\r"), ("CRLF", "\r\n")):
            entry = self.DECLARED + brk + self.FINER
            yield f"default {label}", {"analyses": [entry]}, "analyses[0]", entry
            yield (
                f"per-rate {label}",
                {"analyses_by_rate": {"742.5": entry}},
                "analyses_by_rate[742.5]",
                entry,
            )

    def _refusal(self, manifest: Path, where: str, entry: str) -> str:
        return (
            f"{manifest}: {where!r} entry {entry!r} holds a line break -- the checks "
            "read an entry as one command line, so text after the break would reach "
            "ngspice unchecked. Give each command its own 'analyses' entry; an "
            "'analyses_by_rate' entry takes one command"
        )

    def test_a_run_and_a_batch_preview_exit_3_naming_the_manifest_and_entry(self):
        commands = (["--no-write", "-j", "3"], ["--backend", "batch", "--dry-run"])
        for label, fields, where, entry in self._cases():
            exp, manifest = self._bench(**fields)
            for extra in commands:
                with self.subTest(case=label, command=" ".join(extra)):
                    grid = mock.Mock()
                    run = run_stubbed_cli([str(exp), *extra], grid)
                    self.assertEqual(run["code"], cli_mod.EXIT_ENVIRONMENT)
                    self.assertEqual(
                        run["err"], f"error: {self._refusal(manifest, where, entry)}\n"
                    )
                    self.assertEqual(run["out"], "")
                    grid.assert_not_called()

    def test_the_second_command_as_its_own_entry_is_held_to_the_declared_times(self):
        exp, manifest = self._bench(analyses=[self.DECLARED, self.FINER])
        grid = mock.Mock()
        run = run_stubbed_cli([str(exp), "--no-write"], grid)
        self.assertEqual(run["code"], cli_mod.EXIT_ENVIRONMENT)
        self.assertIn(f"error: {manifest}: 'transient.tmax_s'=2e-11 does not match", run["err"])
        grid.assert_not_called()

    def test_one_command_per_entry_runs(self):
        exp, _ = self._bench()

        def grid(tb, pdk, points, workdir, **kwargs):
            return [
                runner_mod.PointResult(point=p, status="ok", measurements={"vout": 1.0})
                for p in points
            ]

        run = run_stubbed_cli(
            [str(exp), "--corners", "tt", "--temps", "27", "--supply-tol", "0", "--no-write"],
            grid,
        )
        self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
        self.assertIn("summary (1/1 points ok", run["out"])

    def test_list_marks_the_bench_and_keeps_listing(self):
        for label, fields, where, entry in self._cases():
            with self.subTest(case=label):
                exp, manifest = self._bench(**fields)
                with mock.patch.object(cli_mod, "SIM_DIR", exp.parent):
                    code, out = run_cli(cli_mod.main, ["--list"])
                self.assertEqual(code, cli_mod.EXIT_OK)
                row = f"  {'two-trans':<20} !! {self._refusal(manifest, where, entry)}\n"
                self.assertIn(row, out)
                self.assertEqual(out.count("!!"), 1)
                self.assertIn("\nCorner sets:\n", out)


if __name__ == "__main__":
    unittest.main()
