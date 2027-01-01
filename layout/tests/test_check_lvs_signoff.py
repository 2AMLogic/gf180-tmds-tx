#!/usr/bin/env python3
"""Tests for layout/scripts/check_lvs_signoff.py (issue #129).

Stdlib ``unittest``, no PDK and no ``klt`` -- run by ``python3 -m unittest
discover -s layout/tests`` locally and by CI's PDK-free ``test`` job.

The load-bearing test is ``test_regressed_negative_control_fails``: it runs
the checker against ``fixtures/klayout_tools_1196/``, a **real, captured**
``klt lvs`` report pair produced by the drifted extraction deck that issue
#129 reports (see that directory's README for the exact klayout-tools commit
and deck ``content_hash``). That report says ``status: match`` on a cell whose
drawn geometry still shorts PAD to VSS. If the checker ever passes that
fixture, the guard has stopped guarding.
"""

import io
import json
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "layout" / "scripts"))

import check_lvs_signoff  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"
REGRESSED = FIXTURES / "klayout_tools_1196"
COMMITTED_REPORTS = REPO_ROOT / "layout" / "lvs_reports"


def run_checker(reports_dir: Path, *flags: str) -> tuple[int, str]:
    buffer = io.StringIO()
    with redirect_stdout(buffer):
        code = check_lvs_signoff.main(["--reports-dir", str(reports_dir), *flags])
    return code, buffer.getvalue()


class CommittedReportsTest(unittest.TestCase):
    """The reports actually committed under layout/lvs_reports/ must pass."""

    def test_committed_reports_pass(self):
        code, output = run_checker(COMMITTED_REPORTS)
        self.assertEqual(code, 0, output)
        self.assertIn("PASS", output)

    def test_every_shorted_report_is_a_failing_negative_control(self):
        controls = sorted(COMMITTED_REPORTS.glob("*_shorted.lvs.json"))
        self.assertTrue(controls, "no _shorted negative-control reports found")
        for path in controls:
            with self.subTest(report=path.name):
                report = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(report["status"], "mismatch")
                self.assertGreaterEqual(check_lvs_signoff._error_count(report), 1)

    def test_pad_v2_pair_is_the_issue_129_verdict(self):
        """The specific cell issue #129 is about, pinned both ways."""
        intact = json.loads(
            (COMMITTED_REPORTS / "gf180_tmds_pad_v2.lvs.json").read_text(
                encoding="utf-8"
            )
        )
        shorted = json.loads(
            (COMMITTED_REPORTS / "gf180_tmds_pad_v2_shorted.lvs.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(intact["status"], "match")
        self.assertEqual(shorted["status"], "mismatch")
        # The intact cell's two nets are the real drawn PAD/VSS pair, with no
        # deck-synthesized `vsubs` among them -- the DR-0011
        # `device.body_unverified` claim layout/README.md makes for this cell.
        nets = {
            entry.get("layout")
            for entry in intact.get("net_correspondence", [])
            if isinstance(entry, dict)
        }
        self.assertNotIn("vsubs", nets)


class RegressedFixtureTest(unittest.TestCase):
    """The captured klayout-tools#1196 regression must be rejected."""

    def test_fixture_is_the_regression(self):
        report = json.loads(
            (REGRESSED / "gf180_tmds_pad_v2_shorted.lvs.json").read_text(
                encoding="utf-8"
            )
        )
        # Sanity-check the fixture really is the defeated control, so this
        # test cannot quietly degrade into asserting nothing.
        self.assertTrue(report["top"].endswith("_shorted"))
        self.assertEqual(report["status"], "match")

    def test_regressed_negative_control_fails(self):
        code, output = run_checker(REGRESSED)
        self.assertEqual(code, 1, output)
        self.assertIn("DEFEATED", output)


class SyntheticCaseTest(unittest.TestCase):
    """Cases with no captured artifact, built by mutating a real report."""

    def _copy_report_pair(self, cell: str) -> Path:
        """Isolate one cell so only its reports can trigger a diagnostic."""
        reports_dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, reports_dir)
        for suffix in (".json", ".txt"):
            shutil.copy(COMMITTED_REPORTS / f"{cell}.lvs{suffix}", reports_dir)
        return reports_dir / f"{cell}.lvs.json"

    def test_warning_only_mismatch_is_not_a_negative_control(self):
        """`mismatch` reached without a single error-severity finding.

        The verdict has to come from the findings, whatever the report's own
        ``error_count`` says (issue #1985). Zeroing the total along with the
        severities passes even for a checker that never reads a finding, so
        the total the real run left behind -- stale, still positive, and the
        case that used to exit 0 -- is exercised beside it.
        """
        for total in ("zeroed", "stale"):
            with self.subTest(total=total):
                path = self._copy_report_pair("gf180_tmds_pad_v2_shorted")
                report = json.loads(path.read_text(encoding="utf-8"))
                # Sanity-check the starting point: a full report whose total
                # is positive, so leaving it alone really is the stale case.
                self.assertIsNot(report.get("mismatches_omitted"), True)
                self.assertGreaterEqual(report["error_count"], 1)
                if total == "zeroed":
                    report["error_count"] = 0
                for finding in report["mismatches"]:
                    finding["severity"] = "warning"
                path.write_text(json.dumps(report), encoding="utf-8")
                code, output = run_checker(path.parent, "--list")
                self.assertEqual(code, 1, output)
                self.assertIn("0 error-severity findings", output)
                # `--list` reports what the findings say, not the total.
                self.assertRegex(output, r"(?<!\d)0 error\(s\)")

    def test_zero_total_over_error_findings_fails(self):
        """The contradiction the other way round still fails the build.

        Counting from the findings alone would let this one through: the
        errors are all there, only the total denies them.
        """
        path = self._copy_report_pair("gf180_tmds_pad_v2_shorted")
        report = json.loads(path.read_text(encoding="utf-8"))
        self.assertGreaterEqual(check_lvs_signoff._error_count(report), 1)
        report["error_count"] = 0
        path.write_text(json.dumps(report), encoding="utf-8")
        code, output = run_checker(path.parent)
        self.assertEqual(code, 1, output)
        self.assertIn("error_count 0 contradicts", output)

    def test_report_without_a_total_is_counted_from_its_findings(self):
        """Reports committed before ``error_count`` existed keep passing."""
        path = self._copy_report_pair("gf180_tmds_pad_v2_shorted")
        report = json.loads(path.read_text(encoding="utf-8"))
        del report["error_count"]
        path.write_text(json.dumps(report), encoding="utf-8")
        code, output = run_checker(path.parent)
        self.assertEqual(code, 0, output)

    def test_total_stands_in_only_for_explicitly_omitted_findings(self):
        """``klt lvs --omit-mismatches``: the total is all such a report has.

        That run empties ``mismatches`` beside ``mismatches_omitted: true``
        and keeps the totals, so there the total is the count. The same
        emptied list without the declaration is a full report listing no
        errors, and its positive total is as stale as any other.
        """
        for omitted, expected in ((True, 0), (False, 1)):
            with self.subTest(mismatches_omitted=omitted):
                path = self._copy_report_pair("gf180_tmds_pad_v2_shorted")
                report = json.loads(path.read_text(encoding="utf-8"))
                self.assertGreaterEqual(report["error_count"], 1)
                report["mismatches"] = []
                report["mismatches_omitted"] = omitted
                path.write_text(json.dumps(report), encoding="utf-8")
                code, output = run_checker(path.parent)
                self.assertEqual(code, expected, output)

    def test_omission_flag_over_listed_findings_fails(self):
        """``mismatches_omitted: true`` cannot overrule findings that are there.

        `klt lvs` only sets the flag beside an empty list. Trusting it alone
        let a stale total stand in for findings that were all warnings. The
        flag is rejected over real errors too, where the total is right.
        """
        for severity, expected in (("warning", 0), (None, 6)):
            with self.subTest(severity=severity or "unchanged"):
                path = self._copy_report_pair("gf180_tmds_pad_ring_assembly_shorted")
                report = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(report["error_count"], 6)
                report["mismatches_omitted"] = True
                if severity:
                    for finding in report["mismatches"]:
                        finding["severity"] = severity
                path.write_text(json.dumps(report), encoding="utf-8")
                code, output = run_checker(path.parent, "--list")
                self.assertEqual(code, 1, output)
                self.assertIn("mismatches_omitted true contradicts the 8", output)
                self.assertRegex(output, rf"(?<!\d){expected} error\(s\)")

    def test_supplied_total_must_be_a_count(self):
        """A malformed ``error_count`` fails; it is not treated as absent.

        Checked with the findings listed and omitted. ``0.0`` is the integer
        ``0`` contradiction respelled, and ``true`` is an ``int`` to Python.
        """
        for omitted in (False, True):
            for total in (0.0, 4.0, True, False, None, "4", -1):
                with self.subTest(omitted=omitted, total=total):
                    path = self._copy_report_pair("gf180_tmds_pad_v2_shorted")
                    report = json.loads(path.read_text(encoding="utf-8"))
                    report["error_count"] = total
                    if omitted:
                        report["mismatches"] = []
                        report["mismatches_omitted"] = True
                    path.write_text(json.dumps(report), encoding="utf-8")
                    code, output = run_checker(path.parent)
                    self.assertEqual(code, 1, output)
                    self.assertIn(
                        f"error_count is {json.dumps(total)}, expected", output
                    )

    def test_findings_that_are_not_a_list_fail_readably(self):
        """``mismatches: null`` is a diagnostic, not a traceback."""
        path = self._copy_report_pair("gf180_tmds_pad_v2_shorted")
        report = json.loads(path.read_text(encoding="utf-8"))
        report["mismatches"] = None
        path.write_text(json.dumps(report), encoding="utf-8")
        code, output = run_checker(path.parent)
        self.assertEqual(code, 1, output)
        self.assertIn("mismatches is NoneType, expected a list", output)

    def test_txt_json_disagreement_fails(self):
        """The klayout-tools#1185 hazard: two runs, two different verdicts."""
        path = self._copy_report_pair("gf180_tmds_pad_v2_shorted")
        txt = path.with_suffix(".txt")
        txt.write_text(
            txt.read_text(encoding="utf-8").replace(
                "status: mismatch", "status: match", 1
            ),
            encoding="utf-8",
        )
        code, output = run_checker(path.parent)
        self.assertEqual(code, 1, output)
        self.assertIn("contradicts", output)

    def test_missing_txt_fails(self):
        path = self._copy_report_pair("gf180_tmds_pad_v2_shorted")
        path.with_suffix(".txt").unlink()
        code, output = run_checker(path.parent)
        self.assertEqual(code, 1, output)
        self.assertIn("missing text report", output)

    def test_undocumented_intact_mismatch_fails(self):
        path = self._copy_report_pair("gf180_tmds_pad_v2")
        report = json.loads(path.read_text(encoding="utf-8"))
        report["status"] = "mismatch"
        path.write_text(json.dumps(report), encoding="utf-8")
        code, output = run_checker(path.parent)
        self.assertEqual(code, 1, output)
        self.assertIn("DOCUMENTED_MISMATCHES", output)

    def test_documented_intact_mismatch_passes(self):
        """An allowlisted mismatch is excused; the allowlist still works.

        Exercised against a *synthetic* entry rather than whichever cell
        happens to be allowlisted today. ``DOCUMENTED_MISMATCHES`` is empty as
        of issue #142 (``tmds_encoder``'s entry went away when its reference
        netlist started coming from the post-P&R netlist and its report became
        a real ``match``), and a test that asserts a specific cell is
        allowlisted turns "we fixed the mismatch" into a test failure -- which
        is backwards.
        """
        path = self._copy_report_pair("gf180_tmds_pad_v2")
        report = json.loads(path.read_text(encoding="utf-8"))
        report["status"] = "mismatch"
        path.write_text(json.dumps(report), encoding="utf-8")
        txt = path.with_suffix(".txt")
        txt.write_text(
            txt.read_text(encoding="utf-8").replace("status: match", "status: mismatch"),
            encoding="utf-8",
        )

        original = dict(check_lvs_signoff.DOCUMENTED_MISMATCHES)
        check_lvs_signoff.DOCUMENTED_MISMATCHES["gf180_tmds_pad_v2"] = "synthetic test entry"
        try:
            code, output = run_checker(path.parent)
        finally:
            check_lvs_signoff.DOCUMENTED_MISMATCHES.clear()
            check_lvs_signoff.DOCUMENTED_MISMATCHES.update(original)
        # Exit 0 is the whole claim: the identical report *without* the
        # allowlist entry exits 1 (test_undocumented_intact_mismatch_fails).
        self.assertEqual(code, 0, output)

    def test_reference_side_control_is_classified_as_a_control(self):
        """A `_negctl` report is a control even though its layout `top` is not.

        A reference-side control breaks the *reference* netlist and leaves the
        layout half untouched, so the report's recorded layout ``top`` is the
        intact cell's name. Classification must therefore also consult the
        file stem -- otherwise the control is misread as an intact cell
        reporting ``mismatch`` and fails the build for working correctly.
        """
        report = {"top": "tmds_encoder", "status": "mismatch"}
        self.assertTrue(
            check_lvs_signoff._is_negative_control(report, "tmds_encoder_negctl")
        )
        self.assertFalse(
            check_lvs_signoff._is_negative_control(report, "tmds_encoder")
        )

    def test_tmds_encoder_shorted_pair_is_the_issue_146_verdict(self):
        """The layout-side `tmds_encoder_shorted` control, pinned both ways.

        Restored by issue #146 once klayout-tools#1366 (the `--abstract-cells`
        pin-binding regression that made a layout-side twin untrustworthy for
        this cell) was fixed upstream. `tmds_encoder_negctl` (the
        reference-side control #142 shipped while #146 was blocked) is kept
        alongside it rather than retired -- the two exercise different parts
        of the pipeline: `_negctl` never runs `klt extract --abstract-cells`
        at all (it only compares two netlists), while `_shorted` does, so
        only `_shorted` can catch an extraction-side regression like #1366
        itself. Both are checked here.
        """
        intact = json.loads(
            (COMMITTED_REPORTS / "tmds_encoder.lvs.json").read_text(encoding="utf-8")
        )
        shorted = json.loads(
            (COMMITTED_REPORTS / "tmds_encoder_shorted.lvs.json").read_text(
                encoding="utf-8"
            )
        )
        negctl = json.loads(
            (COMMITTED_REPORTS / "tmds_encoder_negctl.lvs.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(intact["status"], "match")
        self.assertEqual(shorted["status"], "mismatch")
        self.assertGreaterEqual(check_lvs_signoff._error_count(shorted), 1)
        self.assertEqual(negctl["status"], "mismatch")
        self.assertGreaterEqual(check_lvs_signoff._error_count(negctl), 1)

    def test_reference_side_control_that_passes_fails_the_build(self):
        """The #129 invariant, applied to the reference-side control kind."""
        path = self._copy_report_pair("tmds_encoder_negctl")
        report = json.loads(path.read_text(encoding="utf-8"))
        report["status"] = "match"
        path.write_text(json.dumps(report), encoding="utf-8")
        txt = path.with_suffix(".txt")
        txt.write_text(
            txt.read_text(encoding="utf-8").replace("status: mismatch", "status: match"),
            encoding="utf-8",
        )
        code, output = run_checker(path.parent)
        self.assertEqual(code, 1, output)
        self.assertIn("DEFEATED", output)


if __name__ == "__main__":
    unittest.main()
