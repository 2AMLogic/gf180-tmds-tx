#!/usr/bin/env python3
"""Tests for how the encoder STA record describes its upstream P&R run
(issue #488).

Stdlib ``unittest``, no PDK, no ``klt``, no ``openroad`` -- run by
``python3 -m unittest discover -s flow/tests`` locally and by CI's PDK-free
``test`` job. The ten OpenSTA logs archived for run ``ARCHIVED_STA_ID`` are
replayed through ``Result`` and ``render_record``; ``main()`` and every
OpenROAD-touching helper are never called.

The record used to carry two hand-maintained descriptions of the same
upstream P&R run. The opening claim said "two-corner P&R timing view"; the
first limitation said "single P&R corner" and named only ``tt_025C_3v30``,
"the corner its own liberty uses". The saved P&R Tcl declares both
``ss_125C_3v00`` and ``tt_025C_3v30`` and loads a Liberty file for each.
Following #469 (the P&R driver's own record), the STA record must restate
none of the upstream recipe: it cites that Tcl by the upstream
``PNR_RECORD_ID``, says plainly that one fixed layout is timed at five
liberty corners and both pixel clocks, and keeps the single-RC-corner caveat
and the measured verdicts. The archived evidence records are append-only:
the replayed record is compared against the archived one, never written.
"""

from __future__ import annotations

import datetime
import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parents[2]
REPORTS_DIR = REPO_ROOT / "flow" / "tmds_encoder" / "reports"
RECORDS_DIR = REPO_ROOT / "flow" / "tmds_encoder" / "records"

sys.path.insert(0, str(REPO_ROOT / "flow"))

import sta_tmds_encoder as sta  # noqa: E402

ARCHIVED_STA_ID = "20260817-110611-37e197a"
ARCHIVED_RECORD = RECORDS_DIR / f"{ARCHIVED_STA_ID}.md"
UPSTREAM_TCL = f"flow/tmds_encoder/reports/{sta.PNR_RECORD_ID}.pnr.tcl"

WHEN = datetime.datetime(2099, 1, 1, tzinfo=datetime.timezone.utc)
PDK = SimpleNamespace(variant="stubvariant", version="0.0.0", source="the stub PDK")

#: The two counts of the upstream P&R corners that contradicted each other.
CONFLICTING_COUNTS = ("single P&R corner", "two-corner", "corner its own liberty uses")

#: The upstream synthesis/P&R recipe: the saved Tcl's to state, not the
#: record's. ``repair_timing`` bare (the mechanism a caveat names) is fine;
#: a command with its options is a restatement.
UPSTREAM_RECIPE = (
    r"repair_timing\s+-",
    r"clock_tree_synthesis",
    r"timing-driven-synthesis",
    r"ABC delay target",
    r"CTS root/tree buffers",
    r"layer RC",
)

VERDICT_BULLETS = (
    "- **Verdict (setup, 720p60",
    "- **Verdict (setup, 480p",
    "- **Verdict (hold,",
    "- **Measured Fmax**",
)


def archived_results() -> list[sta.Result]:
    """The archived run's corner x target results, parsed from its ten logs."""
    results = []
    for target, freq_mhz in sta.TARGETS:
        for corner, _desc in sta.CORNERS:
            log_path = REPORTS_DIR / f"{ARCHIVED_STA_ID}.sta_{corner}_{target}.log"
            results.append(
                sta.Result(corner, target, freq_mhz, log_path.read_text(), log_path)
            )
    return results


def render() -> str:
    """The record ``main()`` would write for the archived run's logs."""
    instance_count, physical_only, timing_inserted, resized = (
        sta.assert_def_matches_netlist(sta.NETLIST, sta.ROUTED_DEF)
    )
    return sta.render_record(
        ARCHIVED_STA_ID,
        WHEN,
        PDK,
        "v0",
        archived_results(),
        instance_count,
        physical_only,
        timing_inserted,
        resized,
        False,
        "0123456789",
    )


def prose(text: str) -> str:
    """`text` with line breaks and indentation collapsed and markdown emphasis
    and code spans stripped, so a phrase assertion depends on neither."""
    return " ".join(text.replace("*", "").replace("`", "").split())


def slice_between(text: str, start_marker: str, end_marker: str) -> str:
    start = text.index(start_marker)
    return text[start : text.index(end_marker, start)]


def line_starting(text: str, start: str) -> str:
    return next(line for line in text.splitlines() if line.startswith(start))


class UpstreamRunDescriptionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = render()
        cls.text = prose(cls.raw)
        cls.claim = slice_between(cls.text, "Claim:", "Verdict (setup, 720p60")
        cls.first_limitation = slice_between(
            cls.text, "1. Post-CTS hold verdict", "2. One RC corner"
        )
        cls.provenance = slice_between(
            cls.text, "Netlist revision analyzed", "Tool versions"
        )

    def test_cites_the_upstream_pnr_tcl_by_its_record_id(self):
        cited = set(re.findall(r"flow/tmds_encoder/reports/\S+\.pnr\.tcl", self.raw))
        self.assertEqual(cited, {UPSTREAM_TCL})
        self.assertTrue(
            (REPO_ROOT / UPSTREAM_TCL).is_file(), f"{UPSTREAM_TCL} is not committed"
        )

    def test_cites_it_where_the_routed_def_is(self):
        self.assertIn(f"record {sta.PNR_RECORD_ID}", self.provenance)
        self.assertIn(UPSTREAM_TCL, self.provenance)

    def test_cited_tcl_is_the_timing_configuration(self):
        tcl = (REPO_ROOT / UPSTREAM_TCL).read_text()
        corners = re.search(r"(?m)^define_corners (.+)$", tcl)
        self.assertIsNotNone(corners, "the cited Tcl declares no corners")
        declared = corners.group(1).split()
        self.assertGreater(len(declared), 1, f"the cited Tcl declares only {declared}")
        for corner in declared:
            self.assertRegex(tcl, rf"(?m)^read_liberty -corner {corner} ")
        self.assertRegex(tcl, r"(?m)^repair_timing -setup ")
        self.assertRegex(tcl, r"(?m)^repair_timing -hold ")

    def test_claim_states_one_fixed_layout_at_five_corners_and_both_clocks(self):
        self.assertIn("one fixed layout", self.claim)
        self.assertRegex(
            self.claim,
            rf"all five 3\.3 V liberty corners the {sta.pnr.STD_CELL_LIB} library ships",
        )
        self.assertIn("both of spec/tmds-tx.md §2's pixel-clock rates", self.claim)
        self.assertEqual(len(sta.CORNERS), 5)
        self.assertEqual(len(sta.TARGETS), 2)

    def test_claim_points_to_the_cited_tcl_instead_of_the_upstream_recipe(self):
        self.assertIn("Netlist revision analyzed", self.claim)
        self.assertNotIn(UPSTREAM_TCL, self.claim)

    def test_record_gives_no_count_of_the_upstream_pnr_corners(self):
        for stale in CONFLICTING_COUNTS:
            self.assertNotIn(stale, self.text)

    def test_claim_and_first_limitation_restate_none_of_the_upstream_recipe(self):
        for pattern in UPSTREAM_RECIPE:
            with self.subTest(pattern=pattern):
                self.assertNotRegex(self.claim, pattern)
                self.assertNotRegex(self.first_limitation, pattern)

    def test_first_limitation_keeps_the_post_cts_hold_caveat(self):
        self.assertRegex(self.first_limitation, r"one (fixed )?layout.*?all five")
        self.assertRegex(self.first_limitation, r"not a per-corner repair")
        self.assertIn("re-checks hold at every corner", self.first_limitation)

    def test_single_rc_corner_caveat_is_kept(self):
        self.assertIn("2. One RC corner, five liberty corners.", self.text)


class ArchivedRunVerdictTest(unittest.TestCase):
    """The replayed run's tables, verdicts and Fmax are the archived ones."""

    @classmethod
    def setUpClass(cls):
        cls.raw = render()
        cls.archived = ARCHIVED_RECORD.read_text()

    def test_verdict_bullets_match_the_archived_record(self):
        for start in VERDICT_BULLETS:
            with self.subTest(bullet=start):
                self.assertEqual(
                    line_starting(self.raw, start), line_starting(self.archived, start)
                )

    def test_setup_passes_at_both_targets_and_hold_everywhere(self):
        self.assertIn(
            "**Verdict (setup, 720p60 target, 74.25 MHz)**: **PASS** -- setup met at every corner.",
            self.raw,
        )
        self.assertIn(
            "**Verdict (setup, 480p fallback, 27.000 MHz)**: **PASS** -- setup met at every corner.",
            self.raw,
        )
        self.assertIn(
            "**Verdict (hold, all corners and both targets)**: **PASS**", self.raw
        )

    def test_worst_corner_whole_design_fmax(self):
        self.assertIn("- **Measured Fmax**: **75.83 MHz** worst-corner", self.raw)

    def test_result_tables_match_the_archived_record(self):
        bounds = (
            "## Results -- 720p60 target",
            "- **DR-0003's flagged intermediate rate",
        )
        self.assertEqual(
            slice_between(self.raw, *bounds),
            slice_between(self.archived, *bounds),
        )


if __name__ == "__main__":
    unittest.main()
