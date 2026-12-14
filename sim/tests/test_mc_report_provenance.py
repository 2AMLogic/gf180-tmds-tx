"""run_mc.py reads sample index / seed / engine version / job id from the report.

    python3 -m unittest sim.tests.test_mc_report_provenance -v

No PDK, ngspice or network: canned ``klt sim`` report dicts only.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

SIM_DIR = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
for _dir in (SIM_DIR, TESTS_DIR):
    if str(_dir) not in sys.path:
        sys.path.insert(0, str(_dir))

from _harness_fixtures import load_run_mc, make_point  # noqa: E402
from harness import batch  # noqa: E402
from harness.runner import PointResult  # noqa: E402

run_mc = load_run_mc("run_mc")


def _entry(cid, mc=None):
    e = {
        "corner_id": cid,
        "status": "ok",
        "runtime_s": 1.0,
        "measurements": [
            {"name": "swing_dc", "value": 0.4},
            {"name": "vcm_dc", "value": 1.2},
        ],
    }
    if mc is not None:
        e["monte_carlo"] = mc
    return e


def _samples(entries, **kw):
    corner = run_mc.CORNERS["tt"]
    return run_mc._samples_from_report(
        {"corners": entries}, [corner], lambda i: f"mc{i + 1:03d}",
        run_mc.PAR_TAIL_NOMINAL, 1, lambda c, i: 1000 + i, need_index=True, **kw,
    )


class SampleIdentityTests(unittest.TestCase):
    def test_reported_index_and_seed_win(self):
        got = _samples([_entry("tt/novdd/27C/mc9", {"sample_index": 2, "seed": 777})])
        self.assertEqual(got[0].label, "mc003")
        self.assertEqual(got[0].seed, 777)

    def test_fallback_when_block_absent(self):
        got = _samples([_entry("tt/novdd/27C/mc4")])
        self.assertEqual(got[0].label, "mc005")
        self.assertEqual(got[0].seed, 1004)

    def test_no_index_anywhere_is_batch_error(self):
        with self.assertRaises(batch.BatchError):
            _samples([_entry("tt/novdd/27C")])

    def test_index_from_block_without_mcn_suffix(self):
        got = _samples([_entry("tt/novdd/27C", {"sample_index": 0, "seed": 5})])
        self.assertEqual((got[0].label, got[0].seed), ("mc001", 5))


class EngineVersionTests(unittest.TestCase):
    """The three entry points share one rendering rule (issue #381); the
    per-report field read is ``engine_version_from_report`` (issue #578)."""

    MIXED = ("ngspice-48", "47", "46", "47", "")

    @staticmethod
    def _results(versions):
        return [
            PointResult(
                point=make_point(),
                status="ok",
                engine_version=v,
            )
            for v in versions
        ]

    def test_reads_a_reports_version(self):
        self.assertEqual(
            batch.engine_version_from_report({"environment": {"engine_version": "47"}}), "47"
        )
        self.assertEqual(
            batch.engine_version_from_report({"environment": {"engine_version": "ngspice-48"}}),
            "ngspice-48",
        )

    def test_absent_null_and_empty_fields_read_as_empty(self):
        reports = (
            {},
            {"environment": None},
            {"environment": {}},
            {"environment": {"engine_version": None}},
            {"environment": {"engine_version": ""}},
        )
        for report in reports:
            with self.subTest(report=report):
                self.assertEqual(batch.engine_version_from_report(report), "")

    def test_reads_report_versions(self):
        reports = [
            {"environment": {"engine_version": "47"}},
            {"environment": {"engine_version": "46"}},
            {"environment": {}},
        ]
        self.assertEqual(batch.engine_from_reports(reports), "ngspice-46, ngspice-47")

    def test_unreported(self):
        self.assertEqual(batch.engine_from_reports([{}]), "unreported (batch)")

    def test_mixed_versions_render_identically(self):
        expected = "ngspice-46, ngspice-47, ngspice-48"
        reports = [{"environment": {"engine_version": v}} for v in self.MIXED]
        self.assertEqual(batch.engine_from_reports(reports), expected)
        self.assertEqual(batch.engine_summary(self._results(self.MIXED)), expected)
        self.assertEqual(batch.engine_from_versions(self.MIXED), expected)

    def test_unreported_through_every_entry_point(self):
        self.assertEqual(
            batch.engine_summary(self._results(("", ""))), "unreported (batch)"
        )
        self.assertEqual(
            batch.engine_from_reports([{}, {"environment": None}, {"environment": {}}]),
            "unreported (batch)",
        )
        self.assertEqual(batch.engine_from_versions(("", "")), "unreported (batch)")
        self.assertEqual(batch.engine_from_versions([]), "unreported (batch)")

    def test_absent_null_and_empty_environment_are_unreported(self):
        for report in ({}, {"environment": None}, {"environment": {}}):
            with self.subTest(report=report):
                self.assertEqual(batch.engine_from_reports([report]), "unreported (batch)")


class JobIdTests(unittest.TestCase):
    """Both fleet paths -- batch PVT and the Monte Carlo runner -- read the
    job id of a ``klt sim`` receipt through the one ``job_id_from_report``
    reader (issue #660), so a receipt layout change is one edit."""

    def test_reads_the_receipts_job_id(self):
        self.assertEqual(
            batch.job_id_from_report({"environment": {"remote": {"job_id": "job-a"}}}), "job-a"
        )

    def test_numeric_job_id_reads_as_a_string(self):
        self.assertEqual(
            batch.job_id_from_report({"environment": {"remote": {"job_id": 20261214001}}}),
            "20261214001",
        )

    def test_absent_and_null_fields_read_as_empty(self):
        reports = (
            {},
            {"environment": None},
            {"environment": {}},
            {"environment": {"remote": None}},
            {"environment": {"remote": {}}},
            {"environment": {"remote": {"job_id": None}}},
            {"environment": {"remote": {"job_id": ""}}},
        )
        for report in reports:
            with self.subTest(report=report):
                self.assertEqual(batch.job_id_from_report(report), "")


if __name__ == "__main__":
    unittest.main()
