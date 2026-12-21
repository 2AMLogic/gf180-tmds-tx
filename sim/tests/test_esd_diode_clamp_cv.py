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


class DiodeClampProbeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        experiment = SIM_DIR / "esd-diode-clamp-cv"
        cls.tb = load(experiment)
        record = load_record(experiment / "records" / "20261221-071332-d655221.md")
        cls.probes, readings, statuses = parse_results(record)
        cls.results = []
        for point in resolve_grid(cls.tb).points:
            corner = point.corner_id
            if statuses[corner].startswith("ERROR"):
                cls.results.append(PointResult(point, "error", message=statuses[corner]))
            else:
                cls.results.append(PointResult(point, "ok", readings[corner]))
        cls.completed = [row for row in cls.results if row.status == "ok"]

    def test_recorded_readings_and_incomplete_grid(self):
        self.assertCountEqual(self.probes, self.tb.measure)
        self.assertEqual(len(self.completed), 25)
        self.assertEqual(len(self.results), 45)
        good = evaluate_results(self.tb, self.completed, expected_points=25)
        self.assertEqual(good["status"], "pass", good["failures"])
        full = evaluate_results(self.tb, self.results, expected_points=45)
        self.assertEqual((full["status"], full["n_ok"]), ("error", 25))

    def test_each_zero_identifies_its_probe_and_corner(self):
        row = self.completed[0]
        for probe in self.probes:
            with self.subTest(probe=probe, corner=row.point.corner_id):
                opened = replace(row, measurements={**row.measurements, probe: 0.0})
                verdict = evaluate_results(
                    self.tb, [opened, *self.completed[1:]], expected_points=25
                )
                self.assertEqual(verdict["status"], "fail")
                self.assertEqual(
                    [(f["measurement"], f["at"], f["kind"]) for f in verdict["failures"]],
                    [(probe, row.point.corner_id, "min")],
                )
