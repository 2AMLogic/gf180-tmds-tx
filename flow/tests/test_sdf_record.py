#!/usr/bin/env python3
"""Tests for how the encoder SDF record cites the routed DEF it read
(issue #1965).

Stdlib ``unittest``, no PDK, no ``klt``, no ``openroad`` -- run by
``python3 -m unittest discover -s flow/tests`` locally and by CI's PDK-free
``test`` job. Both ``render_record`` functions are string renderers whose only
file access is hashing the routed DEF, which is pointed at a temporary file;
``main()`` and every OpenROAD-touching helper are never called.

The SDF record used to cite its upstream P&R run by a record ID fixed in the
driver and edited by hand after each P&R run, so it named the same run
whichever DEF was extracted: two committed records
(``20260817-000944-f65df6f``, ``20260817-001519-c991002``) cite a run whose
layout they did not read. The record must identify the DEF by its SHA-256
instead -- two DEFs at the same path give two different citations -- and the
P&R record must print that hash in its "Routed DEF" link, so an SDF record
can be matched to the run that wrote its DEF. The commit the SDF driver ran
at is not the P&R run's, and must not be offered as the P&R revision.
"""

from __future__ import annotations

import hashlib
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _fixtures import PDK, RID, WHEN, prose, slice_between  # noqa: E402
from flow import pnr_tmds_encoder as pnr  # noqa: E402
from flow import sdf_tmds_encoder as sdf  # noqa: E402

#: The commit the driver ran at -- shares no substring with ``RID``.
COMMIT = "fedcba9876543210"
RECORD_ID_RE = re.compile(r"\b\d{8}-\d{6}-[0-9a-f]{7}\b")


class RoutedDefCitationTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.routed_def = Path(tmp.name) / "tmds_encoder.def"
        patcher = mock.patch.object(pnr, "FINAL_DEF", self.routed_def)
        patcher.start()
        self.addCleanup(patcher.stop)

    def route(self, contents: bytes) -> str:
        """Overwrite the routed DEF, as a P&R run does; its SHA-256."""
        self.routed_def.write_bytes(contents)
        return hashlib.sha256(contents).hexdigest()

    def sdf_record(self) -> str:
        return sdf.render_record(
            RID, WHEN, PDK, "1.234", "7 nets, 9 rsegs, 9 caps, 3 coupling caps", "v0", False, COMMIT
        )

    def pnr_record(self) -> str:
        gds_log = Path(f"flow/tmds_encoder/reports/{RID}.gds_merge.log")
        return pnr.render_record(RID, WHEN, PDK, {}, False, COMMIT, gds_log)

    def test_each_sdf_record_cites_the_def_it_read_and_no_other_run(self):
        first_hash = self.route(b"DESIGN tmds_encoder ;\n# first P&R run\n")
        first = self.sdf_record()
        second_hash = self.route(b"DESIGN tmds_encoder ;\n# second P&R run\n")
        second = self.sdf_record()

        for text, own, other in (
            (first, first_hash, second_hash),
            (second, second_hash, first_hash),
        ):
            cited = prose(slice_between(text, "- **P&R revision cited**", "- **Tool versions**"))
            self.assertIn(f"SHA-256 {own}", cited)
            self.assertNotIn(other, text)
            self.assertEqual(set(RECORD_ID_RE.findall(text)), {RID})

    def test_sdf_record_does_not_offer_its_own_commit_as_the_pnr_revision(self):
        self.route(b"DESIGN tmds_encoder ;\n")
        text = self.sdf_record()
        self.assertIn(COMMIT, slice_between(text, "- **Reproducibility**", "- **Links**"))
        self.assertEqual(text.count(COMMIT), 1)

    def test_pnr_record_links_the_def_by_the_hash_the_sdf_record_cites(self):
        digest = self.route(b"DESIGN tmds_encoder ;\n")
        (link,) = [
            line for line in self.pnr_record().splitlines() if line.startswith("  - Routed DEF:")
        ]
        self.assertIn(f"SHA-256 `{digest}`", link)
        self.assertIn(f"`{digest}`", self.sdf_record())


if __name__ == "__main__":
    unittest.main()
