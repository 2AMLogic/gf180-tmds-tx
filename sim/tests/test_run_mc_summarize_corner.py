"""``run_mc.summarize_corner`` corner-grading tests (issue #571).

    python3 -m unittest sim.tests.test_run_mc_summarize_corner -v

``summarize_corner`` takes ``Sample`` objects directly: no report, PDK,
ngspice or network. Every case asserts the DR-0002 verdict and the reported
``CornerStats`` extrema together, because the record table and the
``--no-write`` line print those extrema beside the verdict graded on them.
"""

from __future__ import annotations

import math
import sys
import unittest
from pathlib import Path
from unittest import mock

SIM_DIR = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
for _dir in (SIM_DIR, TESTS_DIR):
    if str(_dir) not in sys.path:
        sys.path.insert(0, str(_dir))

from _harness_fixtures import fake_pdk, load_run_mc, run_cli  # noqa: E402

run_mc = load_run_mc("cml_driver_mismatch_run_mc_summary")

NOMINAL = (0.5, 3.0)
MIXED = {
    "tt": ([0.30, 0.55], [3.00, 3.20]),
    "ss": ([0.45, 0.55], [2.70, 3.20]),
}
PASSING = ([0.45, 0.55], [3.00, 3.20])


def _mc(corner, index, swing, vcm, status="ok"):
    return run_mc.Sample(
        corner_id=f"{corner.name}_mc{index:03d}_{run_mc.TEMP_C:g}c_{run_mc.VDD_V:.2f}v",
        corner=corner, label=f"mc{index:03d}", seed=1000 + index, sw_stat_mismatch=1,
        par_pair=run_mc.PAR_PAIR_NOMINAL, par_tail=run_mc.PAR_TAIL_NOMINAL,
        par_mirror=run_mc.PAR_MIRROR_NOMINAL, status=status, swing_dc=swing, vcm_dc=vcm,
    )


def _nominal(corner, swing=NOMINAL[0], vcm=NOMINAL[1]):
    return run_mc.Sample(
        corner_id=f"{corner.name}_nominal_{run_mc.TEMP_C:g}c_{run_mc.VDD_V:.2f}v",
        corner=corner, label="nominal", seed=None, sw_stat_mismatch=0,
        par_pair=run_mc.PAR_PAIR_NOMINAL, par_tail=run_mc.PAR_TAIL_NOMINAL,
        par_mirror=run_mc.PAR_MIRROR_NOMINAL, status="ok", swing_dc=swing, vcm_dc=vcm,
    )


def _neg_control():
    return run_mc.Sample(
        corner_id=f"tt_mcneg_{run_mc.TEMP_C:g}c_{run_mc.VDD_V:.2f}v",
        corner=run_mc.CORNERS["tt"], label="mcneg", seed=20260814, sw_stat_mismatch=1,
        par_pair=run_mc.PAR_PAIR_NOMINAL, par_tail=run_mc.NEG_CTRL_PAR_TAIL,
        par_mirror=run_mc.PAR_MIRROR_NOMINAL, status="ok", swing_dc=0.1, vcm_dc=2.0,
    )


def _summarize(swings, vcms, *, failed=(), corner_name="tt", nominal=NOMINAL):
    corner = run_mc.CORNERS[corner_name]
    samples = [_mc(corner, i + 1, swing, vcm) for i, (swing, vcm) in enumerate(zip(swings, vcms))]
    samples += [
        _mc(corner, i + 1, swing, vcm, status="error") for i, (swing, vcm) in enumerate(failed)
    ]
    return run_mc.summarize_corner(corner_name, samples, _nominal(corner, *nominal))


def _mixed_stats():
    return [
        _summarize(*MIXED.get(name, PASSING), corner_name=name)
        for name in run_mc.CORNER_SETS["mos"]
    ]


def _mixed_samples():
    samples = []
    for name in run_mc.CORNER_SETS["mos"]:
        corner = run_mc.CORNERS[name]
        for i, (swing, vcm) in enumerate(zip(*MIXED.get(name, PASSING))):
            samples.append(_mc(corner, i + 1, swing, vcm))
        samples.append(_nominal(corner))
    return samples + [_neg_control()]


class SummarizeCornerTests(unittest.TestCase):
    def test_inclusive_limits_pass(self):
        cs = _summarize([0.6, 0.4, 0.55], [3.3, 2.8, 3.0])
        self.assertEqual((cs.swing_pass, cs.vcm_pass), (True, True))
        self.assertEqual((cs.swing_min, cs.swing_max), (0.4, 0.6))
        self.assertEqual((cs.vcm_min, cs.vcm_max), (2.8, 3.3))

    def test_swing_min_below_the_window_fails_swing_only(self):
        cs = _summarize([0.55, 0.399], [3.1, 3.0])
        self.assertEqual((cs.swing_pass, cs.vcm_pass), (False, True))
        self.assertEqual((cs.swing_min, cs.swing_max), (0.399, 0.55))
        self.assertEqual((cs.vcm_min, cs.vcm_max), (3.0, 3.1))

    def test_swing_max_above_the_window_fails_swing_only(self):
        cs = _summarize([0.5, 0.601], [3.1, 3.0])
        self.assertEqual((cs.swing_pass, cs.vcm_pass), (False, True))
        self.assertEqual((cs.swing_min, cs.swing_max), (0.5, 0.601))
        self.assertEqual((cs.vcm_min, cs.vcm_max), (3.0, 3.1))

    def test_vcm_min_below_the_window_fails_vcm_only(self):
        cs = _summarize([0.5, 0.45], [2.799, 3.1])
        self.assertEqual((cs.swing_pass, cs.vcm_pass), (True, False))
        self.assertEqual((cs.swing_min, cs.swing_max), (0.45, 0.5))
        self.assertEqual((cs.vcm_min, cs.vcm_max), (2.799, 3.1))

    def test_vcm_max_above_the_window_fails_vcm_only(self):
        cs = _summarize([0.5, 0.45], [3.0, 3.301])
        self.assertEqual((cs.swing_pass, cs.vcm_pass), (True, False))
        self.assertEqual((cs.swing_min, cs.swing_max), (0.45, 0.5))
        self.assertEqual((cs.vcm_min, cs.vcm_max), (3.0, 3.301))

    def test_mixed_verdict_fails_only_the_measurement_outside_the_window(self):
        cases = (
            ([0.47, 0.52, 0.31, 0.50], [3.02, 3.08, 2.95, 3.10], (False, True),
             (0.31, 0.52), (2.95, 3.10)),
            ([0.47, 0.52, 0.45, 0.50], [3.02, 3.08, 2.95, 3.34], (True, False),
             (0.45, 0.52), (2.95, 3.34)),
        )
        for swings, vcms, verdict, swing_extrema, vcm_extrema in cases:
            with self.subTest(swings=swings, vcms=vcms):
                cs = _summarize(swings, vcms)
                self.assertEqual((cs.swing_pass, cs.vcm_pass), verdict)
                self.assertEqual((cs.swing_min, cs.swing_max), swing_extrema)
                self.assertEqual((cs.vcm_min, cs.vcm_max), vcm_extrema)

    def test_failed_samples_are_excluded_from_the_verdict_and_every_field(self):
        cs = _summarize(
            [0.48, 0.52], [3.10, 3.00],
            failed=[(0.1, 2.0), (None, None)], nominal=(0.55, 3.15),
        )
        self.assertEqual(cs.n, 2)
        self.assertEqual((cs.swing_pass, cs.vcm_pass), (True, True))
        self.assertEqual((cs.swing_min, cs.swing_max), (0.48, 0.52))
        self.assertEqual((cs.vcm_min, cs.vcm_max), (3.0, 3.1))

    def test_mean_sigma_and_nominal_reference_describe_the_successful_samples(self):
        cs = _summarize([0.48, 0.52, 0.50], [3.00, 3.10, 2.90], nominal=(0.55, 3.15))
        self.assertEqual(cs.n, 3)
        self.assertAlmostEqual(cs.swing_mean, 0.5, places=12)
        self.assertAlmostEqual(cs.swing_sigma, math.sqrt(0.0008 / 3), places=15)
        self.assertAlmostEqual(cs.vcm_mean, 3.0, places=12)
        self.assertAlmostEqual(cs.vcm_sigma, math.sqrt(0.02 / 3), places=15)
        self.assertEqual((cs.nominal_swing, cs.nominal_vcm), (0.55, 3.15))

    def test_a_single_sample_has_zero_sigma(self):
        cs = _summarize([0.5], [3.0])
        self.assertEqual((cs.n, cs.swing_mean, cs.swing_sigma), (1, 0.5, 0.0))
        self.assertEqual((cs.vcm_mean, cs.vcm_sigma), (3.0, 0.0))
        self.assertEqual((cs.swing_pass, cs.vcm_pass), (True, True))

    def test_no_successful_sample_raises(self):
        for swings, vcms, failed in (([], [], []), ([], [], [(0.5, 3.0)])):
            with self.subTest(failed=failed):
                with self.assertRaises(ValueError):
                    _summarize(swings, vcms, failed=failed)


class VerdictDisplayTests(unittest.TestCase):
    """The record table and the ``--no-write`` line each print a corner's
    min/max beside the verdict graded on them (issue #571)."""

    def test_record_table_prints_each_extreme_beside_its_verdict(self):
        body = run_mc.render_record(
            record_id="20260101-000000-abcdef1", job_ids=[], n_samples=2,
            base_seed=20260814, stats=_mixed_stats(), neg_ctrl=_neg_control(),
            pdk=fake_pdk(), ngspice_v="ngspice-47",
            git={"commit": "c" * 40, "short": "ccccccc", "branch": "main", "dirty": False},
            wall_seconds=1.0, dut_sha256="0" * 64, fragment_sha256="0" * 64,
            stored={"manifest": "manifests/artifacts/x.manifest.json", "entries": []},
            overall_pass=False,
        )
        self.assertIn(
            "  | `tt` | 2 | 0.425000 | 0.125000 | 0.300000 | 0.550000 | FAIL | "
            "3.100000 | 0.100000 | 3.000000 | 3.200000 | PASS | 0.500000 | 3.000000 |",
            body,
        )
        self.assertIn(
            "  | `ss` | 2 | 0.500000 | 0.050000 | 0.450000 | 0.550000 | PASS | "
            "2.950000 | 0.250000 | 2.700000 | 3.200000 | FAIL | 0.500000 | 3.000000 |",
            body,
        )
        self.assertIn(
            "Measured: swing_dc=0.100000 V (window 0.4-0.6 V, FAILS), "
            "vcm_dc=2.000000 V (window 2.8-3.3 V, FAILS)",
            body,
        )
        self.assertIn(
            "Negative control (`tt_mcneg_27c_3.30v`, excluded above): swing_dc=0.100000 V, "
            "vcm_dc=2.000000 V -- FAIL (expected -- proves the check fires).",
            body,
        )
        self.assertIn("- **Overall (real-design samples only): FAIL**", body)

    def test_no_write_line_prints_each_extreme_beside_its_verdict(self):
        run_all = mock.Mock(return_value=(_mixed_samples(), [], "ngspice-47", []))
        with mock.patch.multiple(
            run_mc, run_all=run_all, find_pdk=lambda: fake_pdk(), git_provenance=lambda root: {}
        ):
            code, out = run_cli(run_mc.main, ["--n-samples", "2", "--no-write"])
        self.assertEqual(code, 0)
        self.assertIn("tt: swing 0.3000-0.5500 V (FAIL), vcm 3.0000-3.2000 V (PASS)", out)
        self.assertIn("ss: swing 0.4500-0.5500 V (PASS), vcm 2.7000-3.2000 V (FAIL)", out)
        self.assertIn("ff: swing 0.4500-0.5500 V (PASS), vcm 3.0000-3.2000 V (PASS)", out)
        self.assertIn("negative control: swing=0.1000 V, vcm=2.0000 V", out)
        run_all.assert_called_once()
