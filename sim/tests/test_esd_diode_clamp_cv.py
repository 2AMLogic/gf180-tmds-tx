"""Replay the diode-clamp probe checks against the recorded PVT readings."""

import sys
import unittest
from dataclasses import replace
from pathlib import Path

SIM_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SIM_DIR))

from compare_records import load_record, parse_results  # noqa: E402
from harness.corners import resolve_grid  # noqa: E402
from harness.report import evaluate_results  # noqa: E402
from harness.runner import PointResult  # noqa: E402
from harness.testbench import load  # noqa: E402

#: Records of the extended bench (issue #850), oldest first: the 45-point
#: grid run, then the subset re-run of the points the batch fleet refused
#: for capacity during it. Together they measure every point of the grid.
RECORDS = (
    "20261221-183056-1363542",
    "20261221-194457-1363542",
    "20261221-195609-d1d3a61",
)
#: The 25/45 record the grid run supersedes: its probes must read unchanged.
SUPERSEDED = "20261221-071332-d655221"
BINDING = "ss_125c_2.97v"
WINDOW_FINGERS = (111, 222, 334)


def _load(experiment, record_id):
    return parse_results(load_record(experiment / "records" / f"{record_id}.md"))


class DiodeClampProbeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.experiment = SIM_DIR / "esd-diode-clamp-cv"
        cls.tb = load(cls.experiment)
        cls.readings = {}
        for record_id in RECORDS:
            probes, readings, statuses = _load(cls.experiment, record_id)
            assert sorted(probes) == sorted(cls.tb.measure), record_id
            for corner, point in readings.items():
                refused = statuses[corner].startswith("ERROR")
                if corner not in cls.readings and not refused:
                    cls.readings[corner] = point
        cls.results = []
        for point in resolve_grid(cls.tb).points:
            corner = point.corner_id
            if corner in cls.readings:
                cls.results.append(PointResult(point, "ok", cls.readings[corner]))
            else:
                cls.results.append(
                    PointResult(point, "error", message="not measured")
                )
        cls.completed = [row for row in cls.results if row.status == "ok"]

    def test_recorded_readings_and_complete_grid(self):
        _, grid_rows, grid_status = _load(self.experiment, RECORDS[0])
        self.assertEqual(len(grid_rows), 45)
        for corner in grid_rows:
            if grid_status[corner].startswith("ERROR"):
                with self.subTest(refused_corner=corner):
                    self.assertIn(corner, self.readings)
        self.assertEqual(len(self.completed), 45)
        verdict = evaluate_results(self.tb, self.completed, expected_points=45)
        self.assertEqual(verdict["status"], "pass", verdict["failures"])

    def test_each_zero_identifies_its_probe_and_corner(self):
        row = self.completed[0]
        for probe in self.tb.measure:
            with self.subTest(probe=probe, corner=row.point.corner_id):
                opened = replace(row, measurements={**row.measurements, probe: 0.0})
                verdict = evaluate_results(
                    self.tb, [opened, *self.completed[1:]], expected_points=45
                )
                self.assertEqual(verdict["status"], "fail")
                self.assertEqual(
                    [(f["measurement"], f["at"], f["kind"]) for f in verdict["failures"]],
                    [(probe, row.point.corner_id, "min")],
                )

    def test_preexisting_probes_read_unchanged(self):
        _, before, before_status = _load(self.experiment, SUPERSEDED)
        shared = sorted(
            c
            for c in before
            if c in self.readings and not before_status[c].startswith("ERROR")
        )
        self.assertEqual(len(shared), 25)
        for corner in shared:
            for probe, value in before[corner].items():
                with self.subTest(corner=corner, probe=probe):
                    self.assertEqual(self.readings[corner][probe], value)

    def test_folded_arrays_scale_with_finger_count(self):
        """A window branch is N as-drawn fingers in parallel: at the same
        junction bias it reads N/20 times the 20-finger branch, and the
        receiver-rail branch N/111 times its 111-finger reading."""
        row = self.readings[BINDING]
        for fingers in WINDOW_FINGERS:
            ratio = fingers / 20
            for folded, base in (
                (f"cap_f{fingers}_0v", "cap_base_0v"),
                (f"cap_f{fingers}_opv", "cap_base_opv"),
                (f"cap_pd2nw_f{fingers}_pad0v", "cap_pd2nw_base_pad0v"),
                (f"cap_pd2nw_f{fingers}_padopv", "cap_pd2nw_base_padopv"),
            ):
                with self.subTest(probe=folded):
                    self.assertAlmostEqual(
                        row[folded] / row[base], ratio, delta=ratio * 1e-6
                    )
            nominal = fingers / 111
            with self.subTest(probe=f"cap_pd2nw_f{fingers}_padnom"):
                self.assertAlmostEqual(
                    row[f"cap_pd2nw_f{fingers}_padnom"] / row["cap_pd2nw_f111_padnom"],
                    nominal,
                    delta=nominal * 1e-6,
                )

    def test_window_probes_peak_at_the_binding_corner(self):
        for probe in self.tb.measure:
            if not probe.startswith(("cap_f", "cap_pd2nw_f")):
                continue
            with self.subTest(probe=probe):
                peak = max(self.readings[c][probe] for c in self.readings)
                self.assertEqual(self.readings[BINDING][probe], peak)

    def test_window_end_at_the_binding_corner(self):
        """The 20-finger readings the issue names, and the 334-finger pair
        that closes -- or exceeds -- the 2 pF budget at the window's end."""
        row = self.readings[BINDING]
        self.assertEqual(round(row["cap_pd2nw_base_padopv"] * 1e15, 3), 64.759)
        self.assertEqual(round(row["cap_base_opv"] * 1e15, 3), 45.030)
        for probe, expected_ff in (
            ("cap_pd2nw_f334_padopv", 1081.5),
            ("cap_pd2nw_f334_padnom", 1345.6),
            ("cap_f334_opv", 752.0),
        ):
            with self.subTest(probe=probe):
                self.assertLess(
                    abs(row[probe] * 1e15 - expected_ff), 0.01 * expected_ff
                )


if __name__ == "__main__":
    unittest.main()
