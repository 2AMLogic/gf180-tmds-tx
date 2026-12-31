#!/usr/bin/env python3
"""Tests for the DR-0022 pad diagnostic using synthetic traces and a stubbed launch."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_PATH = Path(__file__).resolve().parents[1] / "serializer-output-phase" / "diagnose.py"
_SPEC = importlib.util.spec_from_file_location("serializer_output_phase_diagnose", _PATH)
diagnose = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = diagnose
_SPEC.loader.exec_module(diagnose)


def _square_trace(n_bits: float) -> str:
    """An ideal square trace of the pattern ending after `n_bits`."""
    lines = []
    for i in range(int(n_bits * 20) + 1):
        k = min(i // 20, len(diagnose.PATTERN) - 1)
        level = 0.4 if diagnose.PATTERN[k] == "1" else -0.4
        lines.append(f"{i * diagnose.TBIT_S / 20:.9e} {level}\n")
    return "".join(lines)


def _analyse(n_bits: float) -> "diagnose.PadResult":
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "pad.dat"
        path.write_text(_square_trace(n_bits))
        return diagnose.analyse_pad(path)


class IncompleteTraceTests(unittest.TestCase):
    def test_full_trace_is_analysed(self):
        result = _analyse(len(diagnose.PATTERN) + 1)
        self.assertEqual(result.crossings, result.ideal_crossings)

    def test_interrupted_trace_is_refused(self):
        with self.assertRaisesRegex(RuntimeError, "incomplete trace"):
            _analyse(len(diagnose.PATTERN) - 1)


class CommandLineTests(unittest.TestCase):
    def test_default_cases_share_the_absolute_preflight_executable(self):
        startup_at_launch = []

        def launch(argv, *, cwd, **kwargs):
            startup_at_launch.append((cwd / ".spiceinit").read_bytes())
            trace = cwd / "pad.dat"
            self.assertFalse(trace.exists())
            trace.write_text(_square_trace(len(diagnose.PATTERN) + 1))
            return subprocess.CompletedProcess(argv, 0)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root / "cases"
            pdk = diagnose.Pdk(root, "gf180mcuD", "test")
            with (
                mock.patch.object(diagnose, "REPO_ROOT", root),
                mock.patch.object(diagnose, "WORK_ROOT", work),
                mock.patch.object(diagnose, "find_pdk", return_value=pdk),
                mock.patch.object(sys, "argv", ["diagnose.py"]),
                mock.patch("sim.harness.runner.shutil.which", return_value="tools/ngspice") as which,
                mock.patch.object(subprocess, "run", side_effect=launch) as run,
                contextlib.redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(diagnose.main(), 0)
                self.assertEqual(diagnose.main(), 0)  # a rerun over the same directories

        self.assertEqual(which.call_args_list, [mock.call("ngspice")] * 2)
        self.assertEqual(startup_at_launch, [b"set wnflag=1\nset num_threads=1\n"] * 12)
        command = [str(Path.cwd() / "tools" / "ngspice"), "-b", "deck.spice"]
        self.assertEqual(
            [(call.args[0], call.kwargs["cwd"]) for call in run.call_args_list],
            [
                (command, work / f"{style}-{levels}")
                for levels in ("bench", "cmos")
                for style in ("bench-stagger", "same-edge", "rtl-stagger")
            ]
            * 2,
        )

    def test_missing_ngspice_exits_before_launch(self):
        err = io.StringIO()
        with (
            mock.patch.object(sys, "argv", ["diagnose.py"]),
            mock.patch.object(diagnose, "find_pdk"),
            mock.patch("sim.harness.runner.shutil.which", return_value=None),
            mock.patch.object(subprocess, "run") as run,
            contextlib.redirect_stderr(err),
        ):
            self.assertEqual(diagnose.main(), 3)
        self.assertIn("ngspice not found on PATH", err.getvalue())
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
