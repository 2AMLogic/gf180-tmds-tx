#!/usr/bin/env python3
"""Tests that the DR-0022 pad diagnostic refuses an incomplete transient.

Stdlib ``unittest`` on synthetic traces, no PDK, no ``ngspice``.
"""

from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

_PATH = Path(__file__).resolve().parents[1] / "serializer-output-phase" / "diagnose.py"
_SPEC = importlib.util.spec_from_file_location("serializer_output_phase_diagnose", _PATH)
diagnose = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = diagnose
_SPEC.loader.exec_module(diagnose)


def _analyse(n_bits: float) -> "diagnose.PadResult":
    """Analyse an ideal square trace of the pattern ending after `n_bits`."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "pad.dat"
        lines = []
        for i in range(int(n_bits * 20) + 1):
            k = min(i // 20, len(diagnose.PATTERN) - 1)
            level = 0.4 if diagnose.PATTERN[k] == "1" else -0.4
            lines.append(f"{i * diagnose.TBIT_S / 20:.9e} {level}\n")
        path.write_text("".join(lines))
        return diagnose.analyse_pad(path)


class IncompleteTraceTests(unittest.TestCase):
    def test_full_trace_is_analysed(self):
        result = _analyse(len(diagnose.PATTERN) + 1)
        self.assertEqual(result.crossings, result.ideal_crossings)

    def test_interrupted_trace_is_refused(self):
        with self.assertRaisesRegex(RuntimeError, "incomplete trace"):
            _analyse(len(diagnose.PATTERN) - 1)


if __name__ == "__main__":
    unittest.main()
