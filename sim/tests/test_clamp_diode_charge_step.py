#!/usr/bin/env python3
"""Tests for the clamp-diode charge-continuity diagnostic (issue #900).

Stdlib ``unittest`` on synthetic sweeps, no PDK, no ``ngspice``.
"""

from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

_PATH = Path(__file__).resolve().parents[1] / "clamp-diode-charge-step" / "diagnose.py"
_SPEC = importlib.util.spec_from_file_location("clamp_diode_charge_step_diagnose", _PATH)
diagnose = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = diagnose
_SPEC.loader.exec_module(diagnose)

# A graded junction: C(v) = C0 * (1 - v/PB)^-MJ and the charge it integrates to.
C0 = 2.7e-15
PB = 0.77
MJ = 0.33


def _cap(v: float) -> float:
    return C0 * (1 - v / PB) ** -MJ


def _charge(v: float) -> float:
    return PB * C0 * (1 - (1 - v / PB) ** (1 - MJ)) / (1 - MJ)


def _sweep(offset_above: float | None = None, offset_c: float = 0.0):
    """The diagnostic's own bias grid over the junction above, with
    ``offset_c`` added to the charge at every bias above ``offset_above``."""
    count = round((diagnose.V_STOP - diagnose.V_START) / diagnose.V_STEP) + 1
    bias = [diagnose.V_START + i * diagnose.V_STEP for i in range(count)]
    charge = [
        _charge(v) + (offset_c if offset_above is not None and v > offset_above else 0.0)
        for v in bias
    ]
    return bias, charge, [_cap(v) for v in bias]


class LargestExcessTests(unittest.TestCase):
    def test_a_charge_that_follows_its_capacitance_is_continuous(self):
        step = diagnose.largest_excess(*_sweep())
        self.assertFalse(step.is_step)
        self.assertLess(step.ratio, 1e-3)

    def test_an_offset_above_one_bias_is_a_step_of_that_size_there(self):
        # The ngspice-47 shape: the capacitance is unchanged and the charge
        # carries a constant offset once the bias passes a boundary.
        step = diagnose.largest_excess(*_sweep(offset_above=0.2502, offset_c=1.5e-16))
        self.assertTrue(step.is_step)
        self.assertAlmostEqual(step.bias_v, 0.2505, places=4)
        self.assertAlmostEqual(step.excess_c, 1.5e-16, delta=1e-19)

    def test_a_downward_offset_is_a_step_too(self):
        step = diagnose.largest_excess(*_sweep(offset_above=0.4002, offset_c=-1.5e-16))
        self.assertTrue(step.is_step)
        self.assertLess(step.excess_c, 0.0)

    def test_columns_of_different_length_are_refused(self):
        bias, charge, cap = _sweep()
        with self.assertRaises(RuntimeError):
            diagnose.largest_excess(bias, charge[:-1], cap)


class ReadSweepTests(unittest.TestCase):
    def _write(self, rows) -> Path:
        handle = tempfile.NamedTemporaryFile("w", suffix=".dat", delete=False)
        self.addCleanup(Path(handle.name).unlink)
        with handle:
            handle.writelines(rows)
        return Path(handle.name)

    def test_a_full_sweep_round_trips(self):
        bias, charge, cap = _sweep()
        path = self._write(f" {v:.9e}  {v:.9e}  {v:.9e}  {q:.12e}  {v:.9e}  {c:.12e} \n" for v, q, c in zip(bias, charge, cap))
        read_bias, read_charge, read_cap = diagnose.read_sweep(path)
        self.assertEqual(len(read_bias), len(bias))
        self.assertAlmostEqual(read_charge[-1], charge[-1], delta=1e-24)
        self.assertAlmostEqual(read_cap[0], cap[0], delta=1e-24)

    def test_an_interrupted_sweep_is_refused(self):
        bias, charge, cap = _sweep()
        rows = [f"{v:.9e} {v:.9e} {v:.9e} {q:.12e} {v:.9e} {c:.12e}\n" for v, q, c in zip(bias, charge, cap)]
        with self.assertRaisesRegex(RuntimeError, "sweep points"):
            diagnose.read_sweep(self._write(rows[: len(rows) // 2]))

    def test_a_row_missing_a_column_is_refused(self):
        with self.assertRaisesRegex(RuntimeError, "6 columns"):
            diagnose.read_sweep(self._write(["0.0 0.0 0.0 1e-16 0.0\n"]))

    def test_the_junction_voltage_is_the_abscissa(self):
        # Forced bias 0..0.7 V, junction voltage compressed to three quarters
        # of it by a series drop: the charge follows the junction.
        bias, _, _ = _sweep()
        rows = [
            f"{v:.9e} {0.75 * v:.12e} {v:.9e} {_charge(0.75 * v):.15e} {v:.9e} {_cap(0.75 * v):.15e}\n"
            for v in bias
        ]
        read_bias, read_charge, read_cap = diagnose.read_sweep(self._write(rows))
        self.assertAlmostEqual(read_bias[-1], 0.75 * bias[-1], places=12)
        self.assertFalse(diagnose.largest_excess(read_bias, read_charge, read_cap).is_step)


class ComposeDeckTests(unittest.TestCase):
    def test_every_field_is_filled_for_each_clamp_model(self):
        pdk = SimpleNamespace(design_include="/pdk/design.ngspice", model_lib="/pdk/models.ngspice")
        for model in diagnose.MODELS:
            deck = diagnose.compose_deck(pdk, model, -40.0, "qv.dat")
            self.assertNotIn("@@", deck)
            self.assertIn(f"d1 a 0 {model} area={diagnose.AREA} pj={diagnose.PJ}", deck)
            self.assertIn(".temp -40", deck)
            self.assertIn('.lib "/pdk/models.ngspice" diode_typical', deck)
            self.assertIn("wrdata qv.dat @d1[vd] @d1[charge] @d1[cd]", deck)

    def test_the_sweep_reaches_the_eye_benchs_worst_forward_bias(self):
        # avcc +10 % on a pad against the core rail -10 % on the VDD ring.
        self.assertGreaterEqual(diagnose.V_STOP, 3.63 - 2.97)


if __name__ == "__main__":
    unittest.main()
