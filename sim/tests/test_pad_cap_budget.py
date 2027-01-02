"""``sim/pad-cap-budget`` tests -- no PDK, no ngspice, no fleet (issue #834).

    python3 -m unittest sim.tests.test_pad_cap_budget -v

The bench grades each output pad's total capacitance (both ESD clamp legs
plus the pad net's extracted metal) against DR-0013 row 10's 2 pF. Three
things must hold for that number to mean the drawn pad:

- the metal and clamp geometry in ``tb.json`` are the committed extraction's,
  and that extraction is of the committed GDS;
- a pad over the limit, a missing corner and a dead or missing junction
  probe each fail the grid check;
- the committed envelope is of this bench, covers all 45 points, and its
  junction readings are the ones ``sim/esd-diode-clamp-cv`` recorded. "Of
  this bench" includes the bytes its run read: the report's include closure
  must record the bench's own DUT and fragment (issue #2100).
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import sys
import unittest
from collections import defaultdict
from dataclasses import replace
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SIM_DIR = REPO / "sim"
for _dir in (SIM_DIR, SIM_DIR / "tests"):
    if str(_dir) not in sys.path:
        sys.path.insert(0, str(_dir))

from _harness_fixtures import assert_envelope_regenerates, clamp_cv_readings  # noqa: E402
from harness import klt_envelope as klt  # noqa: E402
from harness.batch import include_problems  # noqa: E402
from harness.testbench import load  # noqa: E402

EXPERIMENT = SIM_DIR / "pad-cap-budget"
#: The envelope design/esd-capacitance-budget.md section 10.5d quotes.
ENVELOPE_ID = "20261223-085436-b183dbc"
LAYOUT_REPORT = REPO / "layout/drc_reports/gf180_tmds_pad_ring_assembly.parasitics.json"

LIMIT_F = 2e-12
PADS = ("outp", "outn")
#: Pad voltage: the block's own supply, and the receiver rail's nominal.
BIASES = ("padopv", "padnom")
#: Clamp leg -> (extracted device class, terminal on the pad net).
LEGS = {"nd2ps": ("diode_nd2ps_06v0", "c"), "pd2nw": ("diode_pd2nw_06v0", "a")}
BINDING = "ss_125c_2.97v"


def layout_problems(params: dict, report: dict, gds_sha256: str) -> list[str]:
    """Every way the bench's layout-derived params disagree with the
    extraction, or the extraction with the GDS it claims to describe."""
    out = []
    if report["provenance"]["input"]["content_hash"] != f"sha256:{gds_sha256}":
        out.append("extraction is not of the committed GDS")
    metal_ff = {n["net"].lower(): n["capacitance_ff"] for n in report["parasitics"]["nets"]}
    area_um2: dict = defaultdict(float)
    perimeter_um: dict = defaultdict(float)
    for device in report["devices"]:
        for leg, (cls, terminal) in LEGS.items():
            if device["class"] == cls:
                key = (device["nets"][terminal].lower(), leg)
                area_um2[key] += device["params"]["area_um2"]
                perimeter_um[key] += device["params"]["perimeter_um"]
    expected = {}
    for pad in PADS:
        expected[f"cmetal_{pad}"] = metal_ff[pad] * 1e-15
        for leg in LEGS:
            expected[f"area_{pad}_{leg}"] = area_um2[pad, leg] * 1e-12
            expected[f"pj_{pad}_{leg}"] = perimeter_um[pad, leg] * 1e-6
    for name, value in expected.items():
        if not math.isclose(float(params[name]), value, rel_tol=1e-9):
            out.append(f"{name}: tb.json {params[name]!r}, extraction {value!r}")
    return out


def readings_of(report: dict, tb) -> dict[str, dict[str, float]]:
    return {r.point.corner_id: r.measurements for r in klt.report_points(report["corners"], tb)}


class LayoutBindingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.params = load(EXPERIMENT).params
        cls.report = json.loads(LAYOUT_REPORT.read_text())
        cls.gds_sha256 = hashlib.sha256(
            (REPO / cls.report["file"]["path"]).read_bytes()
        ).hexdigest()

    def test_params_match_the_committed_extraction_of_the_committed_gds(self):
        self.assertEqual(layout_problems(self.params, self.report, self.gds_sha256), [])

    def test_each_layout_param_is_bound(self):
        names = [n for n in self.params if n != "avcc_nom"]
        self.assertEqual(len(names), 10)
        for name in names:
            with self.subTest(param=name):
                moved = {**self.params, name: float(self.params[name]) * 1.001}
                problems = layout_problems(moved, self.report, self.gds_sha256)
                self.assertEqual([p.split(":")[0] for p in problems], [name])

    def test_a_different_gds_is_reported(self):
        self.assertEqual(
            layout_problems(self.params, self.report, "0" * 64),
            ["extraction is not of the committed GDS"],
        )


class BenchTests(unittest.TestCase):
    def test_every_pad_and_bias_is_graded(self):
        tb = load(EXPERIMENT)
        names = {f"cap_{p}_{b}_{part}" for p in PADS for b in BIASES for part in ("total", *LEGS)}
        self.assertEqual(set(tb.measure), names)
        self.assertEqual(set(tb.checks), names)
        for name, check in tb.checks.items():
            with self.subTest(check=name):
                self.assertGreater(check["min"], 0)
                self.assertEqual(check.get("max"), LIMIT_F if name.endswith("_total") else None)

    def test_grid_is_the_mandated_45_points(self):
        self.assertEqual(len(klt.resolve_envelope_grid(load(EXPERIMENT)).points), 45)


class EnvelopeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tb = load(EXPERIMENT)
        cls.directory = EXPERIMENT / "envelopes"
        cls.report = json.loads((cls.directory / f"{ENVELOPE_ID}.json").read_text())
        cls.readings = readings_of(cls.report, cls.tb)
        cls.corners = cls.report["corners"]
        (cls.binding_index,) = [
            i for i, c in enumerate(cls.corners)
            if (c["process"], c["temperature_c"], c["params"]["vdd_val"]) == ("ss", 125.0, 2.97)
        ]

    def _problems(self, corners: list[dict]) -> list[str]:
        """Keep klt's pass verdict so the bench's checks must catch each fault."""
        report = {**self.report, "corners": corners}
        return klt.grid_problems([(None, report)], self.tb)

    def _reading_problems(self, name: str, value: float | None) -> list[str]:
        corners = self.corners.copy()
        corner = copy.deepcopy(corners[self.binding_index])
        corners[self.binding_index] = corner
        measurements = corner["measurements"]
        (reading,) = [m for m in measurements if m["name"] == name]
        if value is None:
            measurements.remove(reading)
        else:
            reading["value"] = value
        return self._problems(corners)

    def test_committed_envelope_passes(self):
        self.assertEqual(self._problems(self.corners), [])
        self.assertEqual(len(self.readings), 45)

    def test_committed_request_is_this_bench(self):
        """The body cites the bench's own hashes, so a new pad geometry fails
        here until the grid is re-run at it."""
        body = assert_envelope_regenerates(
            self, self.tb, self.directory / f"{ENVELOPE_ID}.json"
        )
        self.assertEqual(
            self.report["provenance"]["input"]["content_hash"],
            "sha256:" + hashlib.sha256(body).hexdigest(),
        )

    def test_committed_report_is_of_the_bench_dut_and_fragment(self):
        """The body above names the DUT by path, so its hash stands still
        when the DUT moves; the digests the run recorded do not."""
        includes = self.tb.direct_includes()
        self.assertEqual([i.role for i in includes], ["DUT", "testbench"])
        self.assertEqual(include_problems(ENVELOPE_ID, self.report, includes), [])

    def test_a_pad_with_another_capacitor_is_not_the_pad_the_report_measured(self):
        """Issue #2100, replayed without a simulator: the report was taken
        on the DUT as committed, and the bench's DUT then gains 2 pF from
        the pad to VSS. Run the other way round -- the capacitor taken out
        while ngspice ran -- the same pair read 0.1485 pF for a 2.1485 pF
        pad and verified."""
        dut, fragment = self.tb.direct_includes()
        lines = dut.path.read_bytes().splitlines(keepends=True)
        (at,) = [i for i, line in enumerate(lines) if line.startswith(b"Cmetal ")]
        loaded = b"".join(lines[: at + 1] + [b"Cextra pad vss 2p\n"] + lines[at + 1 :])
        edited = replace(dut, sha256=hashlib.sha256(loaded).hexdigest())
        self.assertNotEqual(edited.sha256, dut.sha256)
        self.assertEqual(
            include_problems(ENVELOPE_ID, self.report, (edited, fragment)),
            [
                f"{ENVELOPE_ID}: DUT sim/pad-cap-budget/testbench/pad_cap_dut.spice:"
                f" environment.netlist_closure records sha256 {dut.sha256!r},"
                f" but the bench's file is sha256 {edited.sha256}"
            ],
        )

    def test_envelope_claims_no_spec_row(self):
        """Row 10 stays a declared gap: this pad is not the HBM-sized one."""
        for entry in self.report["measurements"]:
            self.assertIsNone(entry.get("spec_row"), entry["name"])

    def test_one_pad_over_the_limit_fails_only_its_own_check(self):
        for pad in PADS:
            for bias in BIASES:
                name = f"cap_{pad}_{bias}_total"
                with self.subTest(check=name):
                    problems = self._reading_problems(name, 2.001e-12)
                    self.assertEqual(len(problems), 1, problems)
                    self.assertIn(f"check {name} max:", problems[0])
                    self.assertIn(BINDING, problems[0])

    def test_missing_corner_is_a_problem(self):
        corners = self.corners.copy()
        del corners[self.binding_index]
        problems = self._problems(corners)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn(f"point {BINDING}: 0 report entries", problems[0])

    def test_missing_or_zero_junction_reading_is_a_problem(self):
        for name in self.tb.measure:
            if name.endswith("_total"):
                continue
            with self.subTest(missing=name):
                problems = self._reading_problems(name, None)
                self.assertEqual(len(problems), 1, problems)
                self.assertIn(BINDING, problems[0])
            with self.subTest(zero=name):
                problems = self._reading_problems(name, 0.0)
                self.assertEqual(len(problems), 1, problems)
                self.assertIn(f"check {name} min:", problems[0])

    def test_total_is_both_legs_plus_that_pads_metal(self):
        for corner, row in self.readings.items():
            for pad in PADS:
                for bias in BIASES:
                    with self.subTest(corner=corner, pad=pad, bias=bias):
                        parts = sum(row[f"cap_{pad}_{bias}_{leg}"] for leg in LEGS)
                        self.assertTrue(
                            math.isclose(
                                row[f"cap_{pad}_{bias}_total"],
                                parts + float(self.tb.params[f"cmetal_{pad}"]),
                                rel_tol=1e-5,
                            )
                        )

    def test_junctions_match_the_clamp_cv_records(self):
        records, _ = clamp_cv_readings()
        self.assertEqual(set(records), set(self.readings))
        for corner, row in self.readings.items():
            process_temp = corner.rsplit("_", 1)[0]
            expected = {
                ("padopv", "nd2ps"): records[corner]["cap_base_opv"],
                ("padopv", "pd2nw"): records[corner]["cap_pd2nw_base_padopv"],
                # Anode on VSS: this junction sees only the pad, so 3.3 V on
                # the pad is the record's 3.30 V supply point.
                ("padnom", "nd2ps"): records[f"{process_temp}_3.30v"]["cap_base_opv"],
                ("padnom", "pd2nw"): records[corner]["cap_pd2nw_f334_padnom"] * 20 / 334,
            }
            for pad in PADS:
                for (bias, leg), value in expected.items():
                    with self.subTest(corner=corner, pad=pad, bias=bias, leg=leg):
                        reading = row[f"cap_{pad}_{bias}_{leg}"]
                        self.assertTrue(
                            math.isclose(reading, value, rel_tol=1e-5), (reading, value)
                        )

    def test_every_total_peaks_at_the_binding_corner(self):
        """The four figures section 10.5d quotes, in fF."""
        for name, expected_ff in {
            "cap_outp_padopv_total": 166.6827,
            "cap_outn_padopv_total": 145.3845,
            "cap_outp_padnom_total": 181.8069,
            "cap_outn_padnom_total": 160.5087,
        }.items():
            with self.subTest(total=name):
                worst = max(self.readings, key=lambda c: self.readings[c][name])
                self.assertEqual(worst, BINDING)
                self.assertAlmostEqual(self.readings[worst][name] * 1e15, expected_ff, places=4)


if __name__ == "__main__":
    unittest.main()
