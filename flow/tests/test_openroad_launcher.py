#!/usr/bin/env python3
"""Tests for the shared OpenROAD launcher and its three callers (issue #644).

Stdlib ``unittest``, no PDK, no ``klt``, no ``openroad`` -- run by
``python3 -m unittest discover -s flow/tests`` locally and by CI's PDK-free
``test`` job.

``pnr.run_openroad`` has OpenROAD's stdout and stderr in memory when it
writes the evidence log, and since #103/#112 the P&R, SDF-extraction and STA
drivers all launch through it. Each used to reopen the log it had just
written to scan or parse it -- ten reads across the five corners and two
targets of one STA run. The launcher now returns ``(exit code, log text)``,
the same bytes it wrote, and the three callers parse that.

``LauncherTest`` drives it with a stubbed OpenROAD process that emits both
streams and exits non-zero, and replays every tracked OpenROAD log through it
to pin that a parser's input is byte-identical to the saved file.
``DriverTest`` runs each driver's ``main()`` against a stub launcher that
writes no log, under a ``Path.read_text`` guard that refuses anything under
the run's reports directory: a driver that reopens its log fails here instead
of quietly working, and each verdict must come from the returned text.
"""

from __future__ import annotations

import contextlib
import io
import subprocess
import sys
import tempfile
import unittest
from itertools import product
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _fixtures import RID, tcl_path, touch  # noqa: E402
from flow import pnr_tmds_encoder as pnr  # noqa: E402
from flow import sdf_tmds_encoder as sdf  # noqa: E402
from flow import sta_tmds_encoder as sta  # noqa: E402
from flow import synth_tmds_encoder as synth  # noqa: E402

REPORTS_DIR = REPO_ROOT / "flow" / "tmds_encoder" / "reports"

#: Saved logs of real runs, replayed as the stub process's output.
PNR_LOG = REPORTS_DIR / "20260817-105608-049c240.pnr.log"
SDF_LOG = REPORTS_DIR / "20260817-105709-049c240.sta.log"
STA_ID = "20260817-110611-37e197a"

STDOUT = "OpenROAD v0.0\n[INFO] placed 12 objects\n"
STDERR = "[ERROR] no object found\n"

#: ``driver -> (module, argv, the log its first launch writes)``.
DRIVERS = {
    "pnr": (pnr, ["pnr_tmds_encoder.py", "--no-record", "--skip-gds"], f"{RID}.pnr.log"),
    "sdf": (sdf, ["sdf_tmds_encoder.py", "--no-record"], f"{RID}.sta.log"),
    "sta": (sta, ["sta_tmds_encoder.py", "--no-record"], f"{RID}.sta_tt_025C_3v30_720p60.log"),
}

#: The log text each driver refuses even at exit zero. Only the P&R driver
#: does not look for OpenROAD's bracketed ``[ERROR`` form.
REFUSED_TEXT = {
    "pnr": ("Error: cannot read\n",),
    "sdf": ("Error: cannot read\n", "[ERROR ORD-0037] cannot read\n"),
    "sta": ("Error: cannot read\n", "[ERROR STA-0123] cannot read\n"),
}


def tracked_openroad_logs() -> list[Path]:
    """Every saved P&R, SDF-extraction and STA log under ``reports/``."""
    logs: set[Path] = set()
    for pattern in ("*.pnr.log", "*.sta.log", "*.sta_*_*.log"):
        logs.update(REPORTS_DIR.glob(pattern))
    return sorted(logs)


def stub_pdk(root: Path) -> SimpleNamespace:
    """A PDK skeleton holding the LEFs and liberty files the drivers read, so
    their lookups run for real. No cell GDS: only a full P&R run reads it."""
    lib = pnr.STD_CELL_LIB
    base = root / "libs.ref" / lib
    for rel in (
        f"techlef/{lib}__nom.tlef",
        f"lef/{lib}.lef",
        *(f"lib/{lib}__{corner}.lib" for corner in sta.CORNERS),
    ):
        touch(base / rel)
    return SimpleNamespace(path=root, variant="stubvariant", version="test", source="the stub PDK")


def archived_sta_log(log_path: Path) -> str:
    """The archived run's log for the corner and target ``log_path`` names."""
    return (REPORTS_DIR / (STA_ID + log_path.name[len(RID) :])).read_text()


def sta_verdict_line(
    corner: str, target: str, freq_mhz: float, log_text: str, log_path: Path
) -> str:
    """The per-run line ``sta.main()`` prints once ``Result`` has parsed it."""
    r = sta.Result(corner, target, freq_mhz, log_text, log_path)
    return (
        f"  setup {'PASS' if r.setup_pass else 'FAIL'} "
        f"(worst {r.setup_slack:+.4f} ns, {r.setup_violators} violating "
        f"endpoints), hold {'PASS' if r.hold_pass else 'FAIL'} "
        f"(worst {r.hold_slack:+.4f} ns, {r.hold_violators} violating "
        f"endpoints), Fmax {r.fmax_mhz:.2f} MHz"
    )


class StubLauncher:
    """Stands in for ``run_openroad``: records every ``(script, log path)``
    it is given, creates the artifacts a successful run leaves behind (the
    DEF and the files named by the Tcl commands in ``artifacts``), and answers with
    ``reply(script, log_path)``. It writes no log."""

    def __init__(self, reply, artifacts=()):
        self.reply = reply
        self.artifacts = list(artifacts)
        self.calls: list[tuple[str, Path]] = []

    @property
    def log_paths(self) -> list[Path]:
        return [log_path for _script, log_path in self.calls]

    def __call__(self, script: str, log_path: Path) -> tuple[int, str]:
        self.calls.append((script, log_path))
        if "\nwrite_def " in script:
            tcl_path(script, "write_def").write_text("new routed DEF")
        for command in self.artifacts:
            tcl_path(script, command).write_text(f"output from {command}")
        return self.reply(script, log_path)


class LauncherTest(unittest.TestCase):
    """``run_openroad`` against a stubbed OpenROAD process."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.log_path = Path(tmp.name) / "run" / "record.log"
        self.process = subprocess.CompletedProcess(
            ["openroad"], 3, stdout=STDOUT, stderr=STDERR
        )

    def launch(self, process: subprocess.CompletedProcess | None = None):
        """One launch as a new run: an earlier one's script would refuse it."""
        self.log_path.with_suffix(".tcl").unlink(missing_ok=True)
        with mock.patch("subprocess.run", return_value=process or self.process) as run:
            return pnr.run_openroad("exit\n", self.log_path), run

    def test_returns_the_exit_code_and_both_streams_in_order(self):
        (returncode, log_text), _ = self.launch()
        self.assertEqual((returncode, log_text), (3, STDOUT + STDERR))

    def test_saved_log_holds_the_returned_text(self):
        (_, log_text), _ = self.launch()
        self.assertEqual(self.log_path.read_text(), log_text)

    def test_saves_the_tcl_beside_the_log_and_runs_it(self):
        _, run = self.launch()
        tcl_path = self.log_path.with_suffix(".tcl")
        self.assertEqual(tcl_path.read_text(), "exit\n")
        run.assert_called_once_with(
            ["openroad", "-no_init", "-exit", str(tcl_path)],
            cwd=pnr.REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_refuses_another_runs_script_and_keeps_its_files(self):
        self.launch()
        script_path = self.log_path.with_suffix(".tcl")
        with (
            mock.patch("subprocess.run") as run,
            self.assertRaisesRegex(pnr.PnrError, f"{script_path} already exists"),
        ):
            pnr.run_openroad("puts other\n", self.log_path)
        run.assert_not_called()
        self.assertEqual(script_path.read_text(), "exit\n")
        self.assertEqual(self.log_path.read_text(), STDOUT + STDERR)

    def test_creates_the_log_directory(self):
        self.launch()
        self.assertTrue(self.log_path.parent.is_dir())

    def test_empty_stream_contributes_no_text(self):
        for returncode, stdout, stderr in (
            (0, None, None),
            (0, "", ""),
            (1, "", STDERR),
            (1, STDOUT, None),
        ):
            with self.subTest(returncode=returncode, stdout=stdout, stderr=stderr):
                process = subprocess.CompletedProcess([], returncode, stdout=stdout, stderr=stderr)
                self.assertEqual(
                    self.launch(process)[0], (returncode, (stdout or "") + (stderr or ""))
                )

    def test_failed_log_write_stops_the_caller(self):
        write_text = Path.write_text

        def refuse_log(path, text, *args, **kwargs):
            if path == self.log_path:
                raise OSError("disk full")
            return write_text(path, text, *args, **kwargs)

        with (
            mock.patch("subprocess.run", return_value=self.process),
            mock.patch.object(Path, "write_text", refuse_log),
        ):
            with self.assertRaises(OSError):
                pnr.run_openroad("exit\n", self.log_path)

    def test_tracked_logs_round_trip_byte_for_byte(self):
        logs = tracked_openroad_logs()
        self.assertTrue(logs)
        mismatched = []
        for log in logs:
            text = log.read_text()
            for stdout, stderr in ((text, ""), ("", text)):
                process = subprocess.CompletedProcess([], 0, stdout=stdout, stderr=stderr)
                returned = self.launch(process)[0]
                if (returned, self.log_path.read_text()) != ((0, text), text):
                    mismatched.append(log.name)
        self.assertEqual(mismatched, [])


class DriverTest(unittest.TestCase):
    """Each driver's ``main()``, launched through ``StubLauncher``.

    Everything else ``main()`` touches is pointed at a temporary directory:
    the PDK skeleton, the upstream artifacts an earlier stage leaves behind,
    the output trees, and the canonical SDC -- which the STA driver rewrites
    in place and so must never be the committed one here.
    """

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        pdk = stub_pdk(root / "pdk")
        self.netlist = touch(root / "upstream" / "relocated.v")
        final_def = touch(root / "pnr" / "tmds_encoder.def")
        self.reports = root / "reports"

        self.replace(
            pnr,
            BUILD_DIR=root / "build",
            REPORTS_DIR=self.reports,
            FINAL_DEF=final_def,
            find_pdk=lambda: pdk,
        )
        self.replace(
            sdf,
            REPORTS_DIR=self.reports,
            STA_DIR=root / "sdf_sta",
            SDF_PATH=root / "sdf_sta" / "tmds_encoder.sdf",
            SPEF_PATH=touch(root / "upstream" / "relocated.spef"),
            find_pdk=lambda: pdk,
        )
        self.replace(
            sta,
            REPORTS_DIR=self.reports,
            STA_DIR=root / "sta",
            SDC=root / "sta" / "tmds_encoder.sdc",
            find_pdk=lambda: pdk,
            assert_def_matches_netlist=mock.Mock(return_value=(7, 3, 2, [])),
        )
        self.replace(
            synth, NETLIST_PATH=self.netlist, RECORDS_DIR=root / "records", record_id=lambda when: RID
        )

    def replace(self, module, **attrs):
        for name, value in attrs.items():
            patcher = mock.patch.object(module, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def drive(self, driver, reply, artifacts=(), *, record=False):
        """One run of ``driver`` (default ``--no-record``), every launch answered by
        ``reply``. Returns ``(exit code, stdout, stderr, launcher)``."""
        launcher = StubLauncher(reply, artifacts)
        self.replace(pnr, run_openroad=launcher)
        read_text = Path.read_text

        def refuse_reread(path, *args, **kwargs):
            if path.is_relative_to(self.reports):
                raise AssertionError(f"{path} was reopened after the launch")
            return read_text(path, *args, **kwargs)

        module, argv, _log_name = DRIVERS[driver]
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(Path, "read_text", refuse_reread),
            mock.patch.object(sys, "argv", argv[:1] if record else argv),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = module.main()
        return code, out.getvalue(), err.getvalue(), launcher

    def test_pnr_driver_parses_the_returned_text(self):
        netlist_text = "module tmds_encoder;\n  wire signed [1:0] sample;\nendmodule\n"
        self.netlist.write_text(netlist_text)
        text = PNR_LOG.read_text()
        code, out, err, launcher = self.drive("pnr", lambda script, log_path: (0, text))
        log_path = self.reports / f"{RID}.pnr.log"
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(launcher.log_paths, [log_path])
        scratch = pnr.BUILD_DIR / "tmds_encoder.pnr_input.v"
        self.assertIn(f"read_verilog {scratch}", launcher.calls[0][0].splitlines())
        self.assertEqual(scratch.read_text(), netlist_text.replace("wire signed", "wire"))
        self.assertEqual(self.netlist.read_text(), netlist_text)
        self.assertFalse(log_path.exists())
        self.assertIn(
            f"OK: routed DEF written to {pnr.FINAL_DEF} ({pnr.parse_utilization(text)})", out
        )

    def test_pnr_driver_ignores_bracketed_error_at_exit_zero(self):
        text = PNR_LOG.read_text() + STDERR
        code, _out, err, _launcher = self.drive("pnr", lambda script, log_path: (0, text))
        self.assertEqual((code, err), (0, ""))

    def test_sdf_driver_parses_the_returned_text(self):
        text = SDF_LOG.read_text()
        code, out, err, launcher = self.drive(
            "sdf", lambda script, log_path: (0, text), artifacts=["write_sdf", "write_spef"]
        )
        log_path = self.reports / f"{RID}.sta.log"
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(launcher.log_paths, [log_path])
        run_def = tcl_path(launcher.calls[0][0], "read_def")
        self.assertNotEqual(run_def, pnr.FINAL_DEF)
        self.assertEqual(run_def.read_bytes(), pnr.FINAL_DEF.read_bytes())
        self.assertFalse(log_path.exists())
        self.assertIn(
            f"OK: SDF written to {sdf.SDF_PATH}, SPEF written to {sdf.SPEF_PATH} "
            f"(worst unconstrained input-to-register delay: "
            f"{sdf.parse_worst_unconstrained_delay(text)} ns; {sdf.parse_net_counts(text)})",
            out,
        )

    def assert_sdf_output_missing(self, missing, artifacts=()):
        sdf.STA_DIR.mkdir()
        sdf.SDF_PATH.write_text("old SDF")
        sdf.SPEF_PATH.write_text("old SPEF")
        code, _out, err, launcher = self.drive(
            "sdf", lambda script, log_path: (0, SDF_LOG.read_text()), artifacts, record=True
        )
        self.assertEqual(len(launcher.calls), 1)
        self.assertEqual(code, 1)
        self.assertIn(f"{missing} was not written", err)
        self.assertEqual(sdf.SDF_PATH.read_text(), "old SDF")
        self.assertEqual(sdf.SPEF_PATH.read_text(), "old SPEF")
        self.assertEqual(list(synth.RECORDS_DIR.glob("*.md")), [])

    def test_sdf_driver_refuses_old_outputs_when_openroad_writes_nothing(self):
        self.assert_sdf_output_missing(sdf.SDF_PATH)

    def test_sdf_driver_refuses_old_spef_when_only_sdf_is_written(self):
        self.assert_sdf_output_missing(sdf.SPEF_PATH, artifacts=["write_sdf"])

    def test_sdf_driver_refuses_when_the_spef_was_not_written(self):
        sdf.SPEF_PATH.unlink()
        code, _out, err, _launcher = self.drive(
            "sdf",
            lambda script, log_path: (0, SDF_LOG.read_text()),
            artifacts=["write_sdf"],
        )
        self.assertEqual(code, 1)
        self.assertIn(f"{sdf.SPEF_PATH} was not written", err)

    def test_sta_driver_parses_the_returned_text_at_every_corner_and_target(self):
        inputs = (self.netlist, pnr.FINAL_DEF, sdf.SPEF_PATH)
        for path in inputs:
            path.write_text(f"contents of {path.name}")
        with (
            mock.patch.object(pnr, "openroad_version") as version,
            mock.patch.object(sta, "build_sdc", wraps=sta.build_sdc) as render,
        ):
            code, out, err, launcher = self.drive(
                "sta", lambda script, log_path: (0, archived_sta_log(log_path))
            )
        # The check and every pass read one private copy of each input.
        sta.assert_def_matches_netlist.assert_called_once()
        run_netlist, run_def = sta.assert_def_matches_netlist.call_args.args
        run_spef = tcl_path(launcher.calls[0][0], "read_spef")
        for copy, shared in zip((run_netlist, run_def, run_spef), inputs):
            self.assertTrue(copy.is_relative_to(pnr.BUILD_DIR), copy)
            self.assertEqual(copy.read_text(), f"contents of {shared.name}")
        self.assertEqual(version.call_count, 0, "--no-record only needs timing results")
        runs = [
            (corner, target, freq_mhz, self.reports / f"{RID}.sta_{corner}_{target}.log")
            for (target, freq_mhz), corner in product(sta.TARGETS, sta.CORNERS)
        ]
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(launcher.log_paths, [log_path for _c, _t, _f, log_path in runs])
        for script, _log_path in launcher.calls:
            self.assertIn(f"read_def {run_def}", script.splitlines())
            self.assertIn(f"read_spef {run_spef}", script.splitlines())
        self.assertEqual(
            [line for line in out.splitlines() if line.startswith("  setup ")],
            [
                sta_verdict_line(corner, target, freq_mhz, archived_sta_log(log_path), log_path)
                for corner, target, freq_mhz, log_path in runs
            ],
        )
        self.assertFalse(list(self.reports.glob("*.log")))
        # One render per target; the canonical SDC reuses the first one's text.
        self.assertEqual(
            render.call_args_list, [mock.call(freq, target) for target, freq in sta.TARGETS]
        )
        first_copy = self.reports / f"{RID}.sta_{sta.TARGETS[0][0]}.sdc"
        self.assertEqual(sta.SDC.read_bytes(), first_copy.read_bytes())

    def test_sta_requires_the_synthesis_output_before_launch(self):
        self.netlist.unlink()
        code, _out, err, launcher = self.drive("sta", lambda script, log_path: (0, ""))
        self.assertEqual(code, 1)
        self.assertIn(f"required input not found at {self.netlist}", err)
        sta.assert_def_matches_netlist.assert_not_called()
        self.assertEqual(launcher.calls, [])

    def test_sta_requires_the_extracted_spef_before_launch(self):
        sdf.SPEF_PATH.unlink()
        code, _out, err, launcher = self.drive("sta", lambda script, log_path: (0, ""))
        self.assertEqual(code, 1)
        self.assertIn(f"required input not found at {sdf.SPEF_PATH}", err)
        self.assertEqual(launcher.calls, [])

    def test_another_runs_script_stops_each_driver(self):
        for driver in DRIVERS:
            with self.subTest(driver=driver):
                refuse = mock.Mock(side_effect=pnr.PnrError("script already exists"))
                code, _out, err, launcher = self.drive(driver, refuse)
                self.assertEqual((code, err), (1, "ERROR: script already exists\n"))
                self.assertEqual(len(launcher.calls), 1)

    def test_nonzero_exit_stops_each_driver(self):
        for driver in DRIVERS:
            with self.subTest(driver=driver):
                code, _out, err, launcher = self.drive(
                    driver, lambda script, log_path: (3, STDOUT + STDERR)
                )
                log_path = self.reports / DRIVERS[driver][2]
                self.assertEqual((code, err), (1, f"ERROR: openroad exited 3 -- see {log_path}\n"))
                self.assertEqual(launcher.log_paths, [log_path])

    def test_error_text_stops_each_driver_at_exit_zero(self):
        for driver, needles in REFUSED_TEXT.items():
            for needle in needles:
                with self.subTest(driver=driver, needle=needle):
                    code, _out, err, launcher = self.drive(
                        driver, lambda script, log_path: (0, needle)
                    )
                    log_path = self.reports / DRIVERS[driver][2]
                    self.assertEqual(
                        (code, err), (1, f"ERROR: openroad exited 0 -- see {log_path}\n")
                    )
                    self.assertEqual(launcher.log_paths, [log_path])

    def test_sta_driver_stops_on_a_log_without_the_end_marker(self):
        code, _out, err, launcher = self.drive("sta", lambda script, log_path: (0, "=== TNS ===\n"))
        log_path = self.reports / DRIVERS["sta"][2]
        self.assertEqual(
            (code, err),
            (1, f"ERROR: OpenSTA run did not reach the end marker -- see {log_path}\n"),
        )
        self.assertEqual(launcher.log_paths, [log_path])


if __name__ == "__main__":
    unittest.main()
