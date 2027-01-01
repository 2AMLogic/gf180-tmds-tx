#!/usr/bin/env python3
"""Tests for how the encoder P&R and SDF records cite the routed DEF
(issue #1965).

Stdlib ``unittest``, no PDK, no ``klt``, no ``openroad`` -- run by
``python3 -m unittest discover -s flow/tests`` locally and by CI's PDK-free
``test`` job. Each driver's ``main()`` runs with OpenROAD and the GDS merge
stubbed and every output path, ``synth.RECORDS_DIR`` included, pointed at a
temporary directory.

The SDF record used to cite its upstream P&R run by a record ID fixed in the
driver and edited by hand after each P&R run, so it named the same run
whichever DEF was extracted: two committed records
(``20260817-000944-f65df6f``, ``20260817-001519-c991002``) cite a run whose
layout they did not read. The record must identify the DEF by its SHA-256
instead, and the P&R record must print that hash in its "Routed DEF" link, so
an SDF record can be matched to the run that wrote its DEF. The commit the SDF
driver ran at is not the P&R run's, and must not be offered as the P&R
revision.

The hash must be that of the bytes the tool processed. The routed DEF is one
shared path per checkout, so ``SharedDefRaceTest`` has another P&R run replace
it at each point where a driver could hash one DEF and process another.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import re
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _fixtures import PDK, RID, prose, slice_between, tcl_path, touch  # noqa: E402
from flow import pnr_tmds_encoder as pnr  # noqa: E402
from flow import sdf_tmds_encoder as sdf  # noqa: E402
from flow import synth_tmds_encoder as synth  # noqa: E402

#: The commit the driver ran at -- shares no substring with ``RID``.
COMMIT = "fedcba9876543210"
RECORD_ID_RE = re.compile(r"\b\d{8}-\d{6}-[0-9a-f]{7}\b")

DEF_A = b"DESIGN tmds_encoder ;\n# P&R run A\n"
DEF_B = b"DESIGN tmds_encoder ;\n# P&R run B\n"


def sha256(contents: bytes) -> str:
    return hashlib.sha256(contents).hexdigest()


def nothing() -> None:
    """No other run touches the routed DEF."""


class DriverHarness(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = root = Path(tmp.name)
        pdk = SimpleNamespace(**{**vars(PDK), "path": root / "pdk"})
        lib = pnr.STD_CELL_LIB
        touch(pdk.path / "libs.ref" / lib / "gds" / f"{lib}.gds")
        self.routed_def = touch(root / "pnr" / "tmds_encoder.def")
        for module, attrs in (
            (
                pnr,
                dict(
                    BUILD_DIR=root / "build",
                    REPORTS_DIR=root / "reports",
                    FINAL_DEF=self.routed_def,
                    FINAL_GDS=root / "gds" / "tmds_encoder.gds",
                    find_pdk=lambda: pdk,
                    lef_paths=lambda pdk: (root / "tech.tlef", root / "sc.lef"),
                    preprocess_netlist_for_openroad=lambda src, dst: None,
                ),
            ),
            (
                sdf,
                dict(
                    REPORTS_DIR=root / "reports",
                    STA_DIR=root / "sta",
                    SDF_PATH=root / "sta" / "tmds_encoder.sdf",
                    SPEF_PATH=root / "sta" / "tmds_encoder.spef",
                    find_pdk=lambda: pdk,
                ),
            ),
            (
                synth,
                dict(
                    liberty_path=lambda pdk, corner=None: root / "cells.lib",
                    _git=lambda *args: COMMIT,
                    working_tree_dirty=lambda: False,
                ),
            ),
        ):
            for name, value in attrs.items():
                self.replace(module, name, value)

    def replace(self, module, name, value):
        patcher = mock.patch.object(module, name, value)
        patcher.start()
        self.addCleanup(patcher.stop)

    def another_run_routes(self, contents: bytes = DEF_B) -> None:
        """Replace the shared routed DEF, as a P&R run in this checkout does."""
        self.routed_def.write_bytes(contents)

    def record(self, module, launch) -> str:
        """The record one ``main()`` run of ``module`` publishes."""
        with (
            tempfile.TemporaryDirectory(dir=self.root) as records,
            mock.patch.object(synth, "RECORDS_DIR", Path(records)),
            mock.patch.object(synth, "record_id", lambda when: RID),
            mock.patch.object(pnr, "run_openroad", launch),
            mock.patch.object(sys, "argv", [module.__name__]),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(module.main(), 0)
            (path,) = Path(records).glob("*.md")
            return path.read_text()

    def sdf_record(self, before_read=nothing, after_read=nothing) -> tuple[str, bytes]:
        """An extraction's record and the DEF bytes OpenROAD read for it."""
        read = []

        def extract(script, log_path):
            before_read()
            read.append(tcl_path(script, "read_def").read_bytes())
            after_read()
            touch(sdf.SDF_PATH)
            touch(sdf.SPEF_PATH)
            return 0, ""

        text = self.record(sdf, extract)
        (contents,) = read
        return text, contents

    def pnr_record(self, routed: bytes, after_route=nothing, before_merge=nothing):
        """A P&R run's record and the DEF bytes its GDS was merged from."""
        merged = []

        def route(script, log_path):
            tcl_path(script, "write_def").write_bytes(routed)
            after_route()
            return 0, ""

        def merge(def_path, *_args):
            before_merge()
            merged.append(def_path.read_bytes())
            touch(pnr.FINAL_GDS)
            return "0.0.0"

        with mock.patch.object(pnr, "merge_gds", merge):
            text = self.record(pnr, route)
        (contents,) = merged
        return text, contents

    def assert_sdf_cites(self, text: str, contents: bytes):
        cited = prose(slice_between(text, "- **P&R revision cited**", "- **Tool versions**"))
        self.assertIn(f"SHA-256 {sha256(contents)}", cited)

    def assert_pnr_links(self, text: str, contents: bytes):
        (link,) = [line for line in text.splitlines() if line.startswith("  - Routed DEF:")]
        self.assertIn(f"SHA-256 `{sha256(contents)}`", link)


class RoutedDefCitationTest(DriverHarness):
    def test_each_sdf_record_cites_the_def_it_read_and_no_other_run(self):
        for own, other in ((DEF_A, DEF_B), (DEF_B, DEF_A)):
            self.routed_def.write_bytes(own)
            text, read = self.sdf_record()
            self.assertEqual(read, own)
            self.assert_sdf_cites(text, own)
            self.assertNotIn(sha256(other), text)
            self.assertEqual(set(RECORD_ID_RE.findall(text)), {RID})

    def test_sdf_record_does_not_offer_its_own_commit_as_the_pnr_revision(self):
        text, _read = self.sdf_record()
        self.assertIn(COMMIT, slice_between(text, "- **Reproducibility**", "- **Links**"))
        self.assertEqual(text.count(COMMIT), 1)

    def test_pnr_record_links_the_def_by_the_hash_the_sdf_record_cites(self):
        pnr_text, _merged = self.pnr_record(DEF_A)
        self.assertEqual(self.routed_def.read_bytes(), DEF_A)
        sdf_text, _read = self.sdf_record()
        self.assert_pnr_links(pnr_text, DEF_A)
        self.assert_sdf_cites(sdf_text, DEF_A)


class SharedDefRaceTest(DriverHarness):
    """Another P&R run replaces the shared routed DEF while a driver runs."""

    def assert_sdf_binds_def_a(self, **hooks):
        self.routed_def.write_bytes(DEF_A)
        text, read = self.sdf_record(**hooks)
        self.assertEqual(self.routed_def.read_bytes(), DEF_B)
        self.assertEqual(read, DEF_A)
        self.assert_sdf_cites(text, DEF_A)
        self.assertNotIn(sha256(DEF_B), text)

    def test_sdf_record_when_the_def_is_replaced_before_openroad_reads_it(self):
        self.assert_sdf_binds_def_a(before_read=self.another_run_routes)

    def test_sdf_record_when_the_def_is_replaced_after_openroad_reads_it(self):
        self.assert_sdf_binds_def_a(after_read=self.another_run_routes)

    def assert_pnr_binds_def_a(self, **hooks):
        text, merged = self.pnr_record(DEF_A, **hooks)
        self.assertEqual(merged, DEF_A)
        self.assert_pnr_links(text, DEF_A)
        self.assertNotIn(sha256(DEF_B), text)

    def test_pnr_record_when_the_def_is_replaced_before_openroad_returns(self):
        self.assert_pnr_binds_def_a(after_route=self.another_run_routes)

    def test_pnr_record_when_the_def_is_replaced_before_the_gds_merge(self):
        self.assert_pnr_binds_def_a(before_merge=self.another_run_routes)
        self.assertEqual(self.routed_def.read_bytes(), DEF_B)


if __name__ == "__main__":
    unittest.main()
