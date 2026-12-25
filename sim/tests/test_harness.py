"""Evidence lint tests for rate-bearing records and shared evidence paths."""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

SIM_DIR = Path(__file__).resolve().parents[1]
if str(SIM_DIR) not in sys.path:
    sys.path.insert(0, str(SIM_DIR))

from harness import evidence_lint as lint_mod  # noqa: E402
from harness import report as report_mod  # noqa: E402


class EvidenceLintCornerIdTests(unittest.TestCase):
    def test_parses_dc_corner_id(self):
        self.assertIsNone(lint_mod.parse_corner_id("tt_27c_3.30v"))
        self.assertIsNone(lint_mod.parse_corner_id("ss_-40c_2.97v"))
        self.assertIsNone(lint_mod.parse_corner_id("bjt_ff_125c_3.63v"))
        self.assertIsNone(lint_mod.parse_corner_id("res_typical_27c_nosupply"))

    def test_parses_rate_bearing_corner_id(self):
        self.assertIsNone(lint_mod.parse_corner_id("tt_27c_3.30v_742p5mbps"))
        self.assertIsNone(lint_mod.parse_corner_id("tt_27c_3.30v_270mbps"))
        self.assertIsNone(lint_mod.parse_corner_id("bjt_ff_-40c_2.97v_742p5mbps"))

    def test_rejects_malformed_rate_field(self):
        # "742p5" with no trailing "mbps" does not match _RATE_RE, so this
        # falls back to being parsed as a (malformed) <supply> field.
        reason = lint_mod.parse_corner_id("tt_27c_3.30v_742p5")
        self.assertIsNotNone(reason)

    def test_rejects_missing_temp_field(self):
        reason = lint_mod.parse_corner_id("tt_3.30v")
        self.assertIsNotNone(reason)

    def test_internal_parse_returns_the_rate_of_an_id_that_parses(self):
        self.assertEqual(
            lint_mod._parse_corner_id("tt_27c_3.30v_742p5mbps"), (None, "742p5mbps")
        )
        self.assertEqual(lint_mod._parse_corner_id("tt_27c_3.30v"), (None, None))

    def test_internal_parse_names_the_first_failing_field_and_lends_no_rate(self):
        for corner_id, field in (
            ("TT_27c_3.30v_742p5mbps", "process field 'TT'"),
            ("tt_hot_3.30v_742p5mbps", "temperature field 'hot'"),
            ("tt_27c_nominal_742p5mbps", "supply field 'nominal'"),
        ):
            with self.subTest(corner_id=corner_id):
                reason, rate_token = lint_mod._parse_corner_id(corner_id)
                self.assertIn(field, reason)
                self.assertIsNone(rate_token)

    def test_a_three_field_id_keeps_its_last_field_as_the_supply(self):
        """The optional ``<rate>`` exists only as a fourth field: a three-field
        id's last field is its supply, however much it looks like a rate."""
        reason, rate_token = lint_mod._parse_corner_id("tt_27c_742p5mbps")
        self.assertIn("supply field '742p5mbps'", reason)
        self.assertIsNone(rate_token)

    def test_public_validator_returns_the_internal_parses_diagnostic(self):
        for corner_id in (
            "tt_27c_3.30v",
            "tt_27c_3.30v_742p5mbps",
            "tt_27c_742p5mbps",
            "tt_27c_nominal_742p5mbps",
            "tt",
        ):
            with self.subTest(corner_id=corner_id):
                self.assertEqual(
                    lint_mod.parse_corner_id(corner_id),
                    lint_mod._parse_corner_id(corner_id)[0],
                )

    def test_decode_rate_token_round_trip(self):
        self.assertEqual(lint_mod.decode_rate_token("742p5mbps"), 742.5)
        self.assertEqual(lint_mod.decode_rate_token("270mbps"), 270.0)


class _Field:
    """Minimal stand-in for evidence_lint.RecordField in these unit tests."""

    def __init__(self, value: str):
        self.value = value


class OperatingPointCheckTests(unittest.TestCase):
    def test_dc_record_skips_check_entirely(self):
        problems = lint_mod._check_operating_point("path", {}, rate_tokens=set())
        self.assertEqual(problems, [])

    def test_missing_both_fields_on_rate_bearing_record(self):
        problems = lint_mod._check_operating_point("path", {}, rate_tokens={"742p5mbps"})
        self.assertEqual(len(problems), 2)
        messages = " ".join(p.message for p in problems)
        self.assertIn("Operating point", messages)
        self.assertIn("Transient settings", messages)

    def test_operating_point_matches_logged_rate(self):
        fields = {
            "Operating point": _Field("742.5 Mbps/lane (target (720p60))"),
            "Transient settings": _Field("tstep=2e-12s tstop=2e-08s"),
        }
        problems = lint_mod._check_operating_point("path", fields, rate_tokens={"742p5mbps"})
        self.assertEqual(problems, [])

    def test_operating_point_mismatch_is_flagged(self):
        """A record covering only the 480p fallback cannot pass lint while
        its Operating point field claims the 720p60 target row -- this is
        the acceptance-criterion scenario from issue #8, exercised directly.
        """
        fields = {
            "Operating point": _Field("742.5 Mbps/lane (target (720p60))"),
            "Transient settings": _Field("tstep=2e-12s tstop=2e-08s"),
        }
        problems = lint_mod._check_operating_point("path", fields, rate_tokens={"270mbps"})
        self.assertEqual(len(problems), 1)
        self.assertIn("declares", problems[0].message)
        self.assertIn("270.0", problems[0].message)

    def test_operating_point_covering_both_rates_is_accepted(self):
        fields = {
            "Operating point": _Field(
                "270 Mbps/lane (fallback (480p)), 742.5 Mbps/lane (target (720p60))"
            ),
            "Transient settings": _Field("tstep=2e-12s tstop=2e-08s"),
        }
        problems = lint_mod._check_operating_point(
            "path", fields, rate_tokens={"270mbps", "742p5mbps"}
        )
        self.assertEqual(problems, [])

    def test_empty_transient_settings_field_is_flagged(self):
        fields = {
            "Operating point": _Field("270 Mbps/lane (fallback (480p))"),
            "Transient settings": _Field(""),
        }
        problems = lint_mod._check_operating_point("path", fields, rate_tokens={"270mbps"})
        self.assertEqual(len(problems), 1)
        self.assertIn("Transient settings", problems[0].message)


class EvidenceLayoutContractTests(unittest.TestCase):
    """The writer and the checker share one ``sim/`` evidence layout.

    ``report.py``'s provenance ignore pattern and ``evidence_lint.py``'s
    capture pattern are both derived from the linter's directory constants,
    so a directory change cannot make a run's own outputs count as modified
    inputs, or make the writer emit paths the linter skips. The match scopes
    stay different on purpose: the linter needs the path *below* the
    directory to validate it, while provenance must also accept the bare
    directory ``git status --porcelain`` prints for untracked output.
    """

    def test_report_reuses_the_linter_layout_constants(self):
        for name in ("RECORDS_DIR", "SNAPSHOT_DIR", "CORNERS_DIR", "MANIFEST_DIR"):
            with self.subTest(constant=name):
                self.assertIs(getattr(report_mod, name), getattr(lint_mod, name))

    def test_both_path_patterns_derive_from_the_shared_directory_prefix(self):
        evidence_dirs = (lint_mod.RECORDS_DIR, lint_mod.SNAPSHOT_DIR, lint_mod.CORNERS_DIR)
        expected_prefix = r"sim/(?P<slug>[^/]+)/(?P<kind>%s)/" % "|".join(
            re.escape(d) for d in evidence_dirs
        )
        self.assertEqual(lint_mod.EVIDENCE_DIR_PREFIX, expected_prefix)
        self.assertEqual(lint_mod.EVIDENCE_PATH_RE.pattern, rf"^{expected_prefix}(?P<rest>.+)$")
        self.assertEqual(
            report_mod._EVIDENCE_PATH_RE.pattern,
            rf"^(?:{expected_prefix}|{re.escape(lint_mod.MANIFEST_DIR)}/)",
        )

    def test_provenance_and_linter_agree_on_which_paths_are_evidence(self):
        # path, directory the linter validates below (None: not captured),
        # whether provenance ignores it, whether the manifest rule protects it
        record_id = "20260731-112754-861c7a8"
        cases = [
            (f"sim/x/records/{record_id}.md", "records", True, False),
            (f"sim/x/records/{record_id}.job.json", "records", True, False),
            (f"sim/x/netlist-snapshots/{record_id}.spice", "netlist-snapshots", True, False),
            (f"sim/x/corners/{record_id}/tt_27c_3.30v.log", "corners", True, False),
            (f"sim/x/records/nested/{record_id}.md", "records", True, False),
            # An untracked directory as git collapses it: no filename below.
            ("sim/x/records/", None, True, False),
            ("sim/x/netlist-snapshots/", None, True, False),
            ("sim/x/corners/", None, True, False),
            ("manifests/artifacts/", None, True, False),
            # Under the artifact directory only a manifest is protected.
            (f"manifests/artifacts/x-{record_id}.manifest.json", None, True, True),
            ("manifests/artifacts/README.md", None, True, False),
            ("manifests/artifacts/extra/thing.bin", None, True, False),
            # Neighbours sharing only a name prefix are inputs like any other.
            ("sim/x/testbench/tb.json", None, False, False),
            (f"sim/x/records-archive/{record_id}.md", None, False, False),
            ("sim/x/corners-old/tt_27c_3.30v.log", None, False, False),
            ("sim/harness/report.py", None, False, False),
            ("sim/README.md", None, False, False),
            ("manifests/artifacts-extra/x.manifest.json", None, False, False),
            ("manifests/README.md", None, False, False),
            (f"flow/tmds_encoder/records/{record_id}.md", None, False, False),
            (f"records/{record_id}.md", None, False, False),
        ]
        for path, kind, ignored, protected in cases:
            with self.subTest(path=path):
                match = lint_mod.EVIDENCE_PATH_RE.match(path)
                self.assertEqual(match.group("kind") if match else None, kind)
                if match:
                    self.assertEqual(
                        f"sim/{match.group('slug')}/{match.group('kind')}/{match.group('rest')}",
                        path,
                    )
                self.assertEqual(bool(report_mod._EVIDENCE_PATH_RE.match(path)), ignored)
                self.assertEqual(bool(lint_mod.MANIFEST_PATH_RE.match(path)), protected)


if __name__ == "__main__":
    unittest.main()
