#!/usr/bin/env python3
"""Tests for the DR-0022 pad diagnostic using synthetic traces and a stubbed launch."""

from __future__ import annotations

import contextlib
import io
import math
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from _harness_fixtures import (  # noqa: E402
    NAMED_SOURCES,
    SIM_DIR,
    counted_sources_reads,
    load_script,
    metadata_pdk,
)

diagnose = load_script(
    SIM_DIR / "serializer-output-phase" / "diagnose.py", "serializer_output_phase_diagnose"
)


def _square_trace(n_bits: float) -> str:
    """An ideal square trace of the pattern ending after `n_bits`."""
    lines = []
    for i in range(int(n_bits * 20) + 1):
        k = min(i // 20, len(diagnose.PATTERN) - 1)
        level = 0.4 if diagnose.PATTERN[k] == "1" else -0.4
        lines.append(f"{i * diagnose.TBIT_S / 20:.9e} {level}\n")
    return "".join(lines)


def _analyse(trace: str) -> "diagnose.PadResult":
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "pad.dat"
        path.write_text(trace)
        return diagnose.analyse_pad(path)


def _as_ngspice_writes(trace: str) -> str:
    """`trace` with the deck's three stimulus vectors after the pad's, each behind its own time."""
    return "".join(
        f" {t}  {v}  {t}  1.5  {t}  2.5  {t}  0.9 \n"
        for t, v in (row.split() for row in trace.splitlines())
    )


def _with_field(trace: str, number: int, column: int, token: str) -> str:
    """`trace` with field `column` of line `number` (from 1) replaced by `token`."""
    rows = trace.splitlines()
    fields = rows[number - 1].split()
    fields[column] = token
    rows[number - 1] = " ".join(fields)
    return "".join(row + "\n" for row in rows)


#: What `float` reads without complaint and no comparison orders.
NOT_FINITE = ("nan", "inf", "-inf", "1e999")


class PadAnalysisTests(unittest.TestCase):
    def test_full_trace_is_analysed(self):
        result = _analyse(_square_trace(len(diagnose.PATTERN) + 1))
        self.assertEqual(result.crossings, result.ideal_crossings)

    def test_interrupted_trace_is_refused(self):
        with self.assertRaisesRegex(RuntimeError, "incomplete trace"):
            _analyse(_square_trace(len(diagnose.PATTERN) - 1))

    def test_crossings_use_the_intervals_straddling_the_level_window(self):
        # Only [5, 32) sets the midpoint (2 V before inversion). The touch
        # at 6.5 UI must count once from either side.
        samples = [
            (4, 5), (5, 1), (6.5, 2), (7, 1), (9, 3), (31, 3), (32, -1), (33, 3)
        ]
        for polarity in (1, -1):
            with self.subTest(polarity=polarity):
                trace = "".join(f"{t * diagnose.TBIT_S} {polarity * v}\n" for t, v in samples)
                result = _analyse(trace)
                self.assertEqual(result.crossings, 4)  # 4.75, 6.5, 8 and 31.25 UI
                self.assertAlmostEqual(result.shortest_pulse_ui, 1.5)
                self.assertAlmostEqual(result.displacement_ui, 0.25)

    def test_both_polarities_count_arrival_at_the_midpoint_once(self):
        # Cross at 7 and 9 UI. Sampling the first crossing or holding the
        # midpoint until 7.5 UI must leave the start of the pulse at 7 UI.
        for start in (1, -1):
            for mid in ([], [(7, 0)], [(7, 0), (7.5, 0)]):
                with self.subTest(start=start, mid=mid):
                    samples = [(0, start), (6, start), *mid, (8, -start), (10, start), (33, start)]
                    result = _analyse("".join(f"{t * diagnose.TBIT_S} {v}\n" for t, v in samples))
                    self.assertEqual(result.crossings, 2)
                    self.assertAlmostEqual(result.shortest_pulse_ui, 2.0)

    def test_fewer_than_two_crossings_have_no_pulse_width(self):
        for level, crossings in ((-1, 0), (1, 1)):
            with self.subTest(crossings=crossings):
                result = _analyse(f"0 -1\n2e-8 -1\n3e-8 {level}\n2e-7 {level}\n")
                self.assertEqual(result.crossings, crossings)
                self.assertTrue(math.isnan(result.shortest_pulse_ui))

    def test_a_nan_pad_voltage_is_refused_not_counted_as_two_crossings(self):
        # Issue #2091. 20.5 UI sits inside a run of zeros: both neighbours
        # are below the threshold and a NaN is below nothing, so each
        # interval beside it read as a crossing -- 14 for the pattern's 12,
        # with the displacement and the shortest pulse unmoved.
        trace = _square_trace(len(diagnose.PATTERN) + 1)
        self.assertEqual(_analyse(trace).crossings, 12)
        with self.assertRaisesRegex(RuntimeError, r"pad\.dat:411: .*not finite"):
            _analyse(_with_field(trace, 411, 1, "nan"))

    def test_a_nan_final_time_does_not_pass_for_a_complete_trace(self):
        # A NaN final time is not before the end of the window either, so
        # the span check let a trace cut at 25 UI through.
        trace = _square_trace(25)
        with self.assertRaisesRegex(RuntimeError, "incomplete trace"):
            _analyse(trace)
        last = len(trace.splitlines())
        with self.assertRaisesRegex(RuntimeError, rf"pad\.dat:{last}: .*not finite"):
            _analyse(_with_field(trace, last, 0, "nan"))

    def test_a_time_or_pad_voltage_that_is_not_finite_is_refused_wherever_it_sits(self):
        plain = _square_trace(len(diagnose.PATTERN) + 1)
        last = len(plain.splitlines())
        for layout, trace in (("two-column", plain), ("ngspice", _as_ngspice_writes(plain))):
            for number in (1, 411, last):
                for column in (0, 1):
                    for token in NOT_FINITE:
                        with self.subTest(layout=layout, row=number, column=column, token=token):
                            with self.assertRaisesRegex(
                                RuntimeError, rf"pad\.dat:{number}: .*not finite"
                            ):
                                _analyse(_with_field(trace, number, column, token))

    def test_a_time_or_pad_voltage_that_is_not_a_number_is_refused_with_its_line(self):
        trace = _as_ngspice_writes(_square_trace(len(diagnose.PATTERN) + 1))
        for column in (0, 1):
            with self.subTest(column=column):
                with self.assertRaisesRegex(RuntimeError, r"pad\.dat:411: .*not a number"):
                    _analyse(_with_field(trace, 411, column, "bad"))

    def test_the_stimulus_vectors_and_a_short_row_are_not_read(self):
        # Only the time and the pad differential are measured. What follows
        # them on a row is never converted, and a row without both is passed
        # over (issue #1790) but still counted as a line.
        trace = _square_trace(len(diagnose.PATTERN) + 1)
        wide = "1.0\n" + "".join(
            row + " nan bad inf -inf nan bad\n" for row in trace.splitlines()
        )
        self.assertEqual(_analyse(wide), _analyse(trace))
        self.assertEqual(_analyse(_as_ngspice_writes(trace)), _analyse(trace))
        with self.assertRaisesRegex(RuntimeError, r"pad\.dat:412: .*not finite"):
            _analyse(_with_field(wide, 412, 1, "nan"))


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
                # The diagnostic owns its case directories: the rerun replaces
                # what is left there (issue #2181).
                left = sorted(work.glob("*/.spiceinit"))
                self.assertEqual(len(left), 6)
                for startup in left:
                    startup.write_bytes(b"set num_threads=4\n")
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

    def test_each_invocation_samples_the_pdk_revision_once(self):
        pdk = metadata_pdk(self, NAMED_SOURCES)
        decks = []

        def launch(argv, *, cwd, **kwargs):
            decks.append((cwd / "deck.spice").read_text())
            (pdk.path / "SOURCES").write_text("open_pdks 5e4d3c2b\n")
            (cwd / "pad.dat").write_text(_square_trace(len(diagnose.PATTERN) + 1))
            return subprocess.CompletedProcess(argv, 0)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for revision in ("9a8b7c6d", "5e4d3c2b"):
                decks.clear()
                out = io.StringIO()
                with (
                    mock.patch.object(diagnose, "REPO_ROOT", root),
                    mock.patch.object(diagnose, "WORK_ROOT", root / "cases with spaces"),
                    mock.patch.object(diagnose, "find_pdk", return_value=pdk),
                    mock.patch.object(sys, "argv", ["diagnose.py"]),
                    mock.patch("sim.harness.runner.shutil.which", return_value="ngspice"),
                    mock.patch.object(subprocess, "run", side_effect=launch),
                    counted_sources_reads() as reads,
                    contextlib.redirect_stdout(out),
                ):
                    self.assertEqual(diagnose.main(), 0)

                self.assertEqual(len(reads), 1)
                self.assertEqual(len(decks), 6)
                for deck in decks:
                    self.assertIn(revision, deck)
                    self.assertIn("wrdata pad.dat v(vd) v(clkp) v(d0p) v(d1p)", deck.splitlines())
                    self.assertIn(
                        f'\n.include "{pdk.design_include}"\n.lib "{pdk.model_lib}" ss\n', deck
                    )
                self.assertIn(f"(open_pdks {revision})", out.getvalue())

    def test_a_trace_holding_a_value_that_is_not_finite_is_exit_1_with_no_table(self):
        # The engine exits 0 and the trace spans the window, so nothing but
        # the reader stands between one bad sample and a printed table.
        full = _as_ngspice_writes(_square_trace(len(diagnose.PATTERN) + 1))
        last = len(full.splitlines())
        for number in (1, 411, last):
            for column in (0, 1):
                for token in NOT_FINITE:
                    with self.subTest(row=number, column=column, token=token):
                        trace = _with_field(full, number, column, token)

                        def launch(argv, *, cwd, **kwargs):
                            (cwd / "pad.dat").write_text(trace)
                            return subprocess.CompletedProcess(argv, 0)

                        out, err = io.StringIO(), io.StringIO()
                        with tempfile.TemporaryDirectory() as tmp:
                            root = Path(tmp)
                            work = root / "cases"
                            pdk = diagnose.Pdk(root, "gf180mcuD", "test")
                            with (
                                mock.patch.object(diagnose, "REPO_ROOT", root),
                                mock.patch.object(diagnose, "WORK_ROOT", work),
                                mock.patch.object(diagnose, "find_pdk", return_value=pdk),
                                mock.patch.object(sys, "argv", ["diagnose.py"]),
                                mock.patch(
                                    "sim.harness.runner.shutil.which", return_value="ngspice"
                                ),
                                mock.patch.object(subprocess, "run", side_effect=launch) as run,
                                contextlib.redirect_stdout(out),
                                contextlib.redirect_stderr(err),
                            ):
                                self.assertEqual(diagnose.main(), 1)
                            trace_path = work / "bench-stagger-bench" / "pad.dat"
                        # The first case is refused and no later one is launched.
                        self.assertEqual(run.call_count, 1)
                        self.assertEqual(out.getvalue(), "")
                        self.assertRegex(
                            err.getvalue(),
                            rf"\AERROR: {re.escape(str(trace_path))}:{number}: .*not finite",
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
