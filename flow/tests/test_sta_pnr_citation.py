#!/usr/bin/env python3
"""Tests for how the encoder STA record describes its upstream P&R run
(issues #488, #2150).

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
none of the upstream recipe: it sends the reader to the saved script of the
P&R run that wrote the routed DEF, says plainly that one fixed layout is
timed at five liberty corners and both pixel clocks, and keeps the
single-RC-corner caveat and the measured verdicts. The archived evidence
records are append-only: the replayed record is compared against the archived
one, never written.

The record used to name that P&R run, and the synthesis and extraction runs,
by three record IDs fixed in the driver, so it named the same runs whichever
files it read (issue #2150). It must identify the netlist, the routed DEF and
the SPEF by SHA-256 and name no run but its own. ``test_sta_inputs.py`` covers
which bytes those hashes are taken from.
"""

from __future__ import annotations

import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
REPORTS_DIR = REPO_ROOT / "flow" / "tmds_encoder" / "reports"
RECORDS_DIR = REPO_ROOT / "flow" / "tmds_encoder" / "records"

sys.path.insert(0, str(REPO_ROOT))

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _fixtures import INPUT_SHA256, PDK, RECORD_ID_RE, WHEN, prose, slice_between  # noqa: E402
from flow import pnr_tmds_encoder as pnr  # noqa: E402
from flow import sdf_tmds_encoder as sdf  # noqa: E402
from flow import sta_tmds_encoder as sta  # noqa: E402
from flow import synth_tmds_encoder as synth  # noqa: E402

ARCHIVED_STA_ID = "20260817-110611-37e197a"
ARCHIVED_RECORD = RECORDS_DIR / f"{ARCHIVED_STA_ID}.md"
#: The P&R run that wrote the committed routed DEF. Its record predates the
#: "Routed DEF" hash, so the flow guide's table is what links the two.
COMMITTED_DEF_PNR_ID = "20260817-105608-049c240"
UPSTREAM_TCL = f"flow/tmds_encoder/reports/{COMMITTED_DEF_PNR_ID}.pnr.tcl"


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
        for corner in sta.CORNERS:
            log_path = REPORTS_DIR / f"{ARCHIVED_STA_ID}.sta_{corner}_{target}.log"
            results.append(
                sta.Result(corner, target, freq_mhz, log_path.read_text(), log_path)
            )
    return results


def render() -> str:
    """The record ``main()`` would write for the archived run's logs."""
    instance_count, physical_only, timing_inserted, resized = (
        sta.assert_def_matches_netlist(synth.NETLIST_PATH, pnr.FINAL_DEF)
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
        INPUT_SHA256,
    )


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

    def test_identifies_each_input_by_its_hash_and_names_no_other_run(self):
        netlist, routed_def, spef = INPUT_SHA256
        for label, sha256 in (
            ("Netlist", netlist),
            ("Routed DEF", routed_def),
            ("Parasitics (SPEF)", spef),
        ):
            (line,) = [
                line for line in self.raw.splitlines() if line.startswith(f"  - {label}: ")
            ]
            self.assertIn(f" -- SHA-256 `{sha256}`", line)
            self.assertEqual(self.raw.count(sha256), 1)
        self.assertEqual(set(RECORD_ID_RE.findall(self.raw)), {ARCHIVED_STA_ID})
        self.assertEqual(re.findall(r"\S+\.pnr\.tcl", self.raw), [])

    def test_sends_the_reader_to_the_pnr_script_where_the_routed_def_is(self):
        routed_def = slice_between(self.provenance, "- Routed DEF:", "- Parasitics (SPEF):")
        self.assertRegex(
            routed_def, r"timing configuration that produced it .*? is in the saved OpenROAD script"
        )
        self.assertIn('the "OpenROAD script" link of that run\'s record', routed_def)
        self.assertRegex(
            self.provenance, r'match its hash against .*? P&R record\'s "Routed DEF" link'
        )

    def test_record_explains_how_to_check_the_spef_against_the_def(self):
        spef = slice_between(self.provenance, "- Parasitics (SPEF):", "- Netlist/DEF")
        self.assertIn("does not check whether the SPEF was extracted from this DEF", spef)
        self.assertIn('SDF record\'s "SPEF" link', spef)
        self.assertIn('"P&R revision cited"', spef)

    def test_record_cites_each_input_at_its_relocated_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            netlist, spef = Path(tmp) / "relocated.v", Path(tmp) / "relocated.spef"
            # The originals stay in place: a hardcoded path still resolves.
            netlist.write_bytes(synth.NETLIST_PATH.read_bytes())
            with (
                mock.patch.object(synth, "NETLIST_PATH", netlist),
                mock.patch.object(sdf, "SPEF_PATH", spef),
            ):
                text = render()
        for label, link, path in (
            ("Netlist", "Netlist", netlist),
            ("Parasitics (SPEF)", "Parasitics", spef),
        ):
            citation = Path(os.path.relpath(path, REPO_ROOT)).as_posix()
            self.assertIn(f"{label}: `{citation}` -- SHA-256", text)
            self.assertIn(f"{link} (input, unmodified): `{citation}`", text)

    def test_committed_def_s_pnr_script_is_the_timing_configuration(self):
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
            rf"all five 3\.3 V liberty corners the {pnr.STD_CELL_LIB} library ships",
        )
        self.assertIn("both of spec/tmds-tx.md §2's pixel-clock rates", self.claim)
        self.assertEqual(len(sta.CORNERS), 5)
        self.assertEqual(len(sta.TARGETS), 2)

    def test_claim_points_to_the_cited_tcl_instead_of_the_upstream_recipe(self):
        self.assertIn("Netlist revision analyzed", self.claim)
        self.assertNotRegex(self.claim, r"\.pnr\.tcl")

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
