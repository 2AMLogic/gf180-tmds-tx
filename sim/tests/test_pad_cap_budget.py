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
  junction readings are the ones ``sim/esd-diode-clamp-cv`` recorded.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import sys
import unittest
from collections import defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SIM_DIR = REPO / "sim"
if str(SIM_DIR) not in sys.path:
    sys.path.insert(0, str(SIM_DIR))

from compare_records import load_record, parse_results  # noqa: E402
from harness import klt_envelope as klt  # noqa: E402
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

#: The clamp C-V records that together hold all 45 points (issue #850).
CV_RECORDS = (
    "20261221-183056-1363542",
    "20261221-194457-1363542",
    "20261221-195609-d1d3a61",
)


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

    def _problems(self, edit) -> list[str]:
        """``grid_problems`` over the committed report after ``edit`` changes
        it. ``edit`` gets the report and its binding-corner entry; klt's own
        pass verdict is left standing, so the bench's checks must catch it."""
        report = copy.deepcopy(self.report)
        edit(report, self._corner(report))
        return klt.grid_problems([(None, report)], self.tb)

    @staticmethod
    def _corner(report: dict) -> dict:
        (entry,) = [
            c for c in report["corners"]
            if (c["process"], c["temperature_c"], c["params"]["vdd_val"]) == ("ss", 125.0, 2.97)
        ]
        return entry

    @staticmethod
    def _measurement(corner: dict, name: str) -> dict:
        (entry,) = [m for m in corner["measurements"] if m["name"] == name]
        return entry

    def test_committed_envelope_passes(self):
        self.assertEqual(self._problems(lambda report, corner: None), [])
        self.assertEqual(len(self.readings), 45)

    def test_committed_request_is_this_bench(self):
        """The body cites the bench's own hashes, so a new pad geometry fails
        here until the grid is re-run at it."""
        body_path = self.directory / f"{ENVELOPE_ID}.body.spice"
        body, request = klt.render_envelope(self.tb, body_path)
        self.assertEqual(body.encode(), body_path.read_bytes())
        self.assertEqual(
            (json.dumps(request, indent=2) + "\n").encode(),
            (self.directory / f"{ENVELOPE_ID}.request.json").read_bytes(),
        )
        self.assertEqual(
            self.report["provenance"]["input"]["content_hash"],
            "sha256:" + hashlib.sha256(body_path.read_bytes()).hexdigest(),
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
                    problems = self._problems(
                        lambda _, corner, name=name: self._measurement(corner, name).update(value=2.001e-12)
                    )
                    self.assertEqual(len(problems), 1, problems)
                    self.assertIn(f"check {name} max:", problems[0])
                    self.assertIn(BINDING, problems[0])

    def test_missing_corner_is_a_problem(self):
        problems = self._problems(lambda report, corner: report["corners"].remove(corner))
        self.assertEqual(len(problems), 1, problems)
        self.assertIn(f"point {BINDING}: 0 report entries", problems[0])

    def test_missing_or_zero_junction_reading_is_a_problem(self):
        for name in self.tb.measure:
            if name.endswith("_total"):
                continue
            with self.subTest(missing=name):
                problems = self._problems(
                    lambda _, corner, name=name: corner["measurements"].remove(self._measurement(corner, name))
                )
                self.assertEqual(len(problems), 1, problems)
                self.assertIn(BINDING, problems[0])
            with self.subTest(zero=name):
                problems = self._problems(
                    lambda _, corner, name=name: self._measurement(corner, name).update(value=0.0)
                )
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
        records: dict[str, dict[str, float]] = {}
        for record_id in CV_RECORDS:
            path = SIM_DIR / "esd-diode-clamp-cv" / "records" / f"{record_id}.md"
            _, rows, statuses = parse_results(load_record(path))
            for corner, row in rows.items():
                if not statuses[corner].startswith("ERROR"):
                    records.setdefault(corner, row)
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
