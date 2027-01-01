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
``OverlappingExtractionTest`` starts a second extraction while the first is in
OpenROAD, with ``subprocess.run`` stubbed so the real launcher writes the
script the stub opens.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _fixtures import (  # noqa: E402
    PDK,
    RID,
    not_root,
    overlap_replacement,
    prose,
    slice_between,
    tcl_path,
    touch,
)
from flow import pnr_tmds_encoder as pnr  # noqa: E402
from flow import sdf_tmds_encoder as sdf  # noqa: E402
from flow import synth_tmds_encoder as synth  # noqa: E402

#: The commit the driver ran at -- shares no substring with ``RID``.
COMMIT = "fedcba9876543210"
RECORD_ID_RE = re.compile(r"\b\d{8}-\d{6}-[0-9a-f]{7}\b")

# Each differs from the other in both halves, so a mix of the two is neither.
DEF_A = b"# P&R run A\nDESIGN tmds_encoder ;\n# end of run A\n"
DEF_B = b"# P&R run B\nDESIGN tmds_encoder ;\n# end of run B\n"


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
                    RECORDS_DIR=root / "records",
                    record_id=lambda when: RID,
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

    def run_driver(self, module) -> tuple[int, str]:
        """``(exit code, stderr)`` of one ``main()`` run of ``module``."""
        err = io.StringIO()
        with (
            mock.patch.object(sys, "argv", [module.__name__]),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(err),
        ):
            code = module.main()
        return code, err.getvalue()

    def record(self, module, launch) -> str:
        """The record one ``main()`` run of ``module`` publishes."""
        with (
            tempfile.TemporaryDirectory(dir=self.root) as records,
            mock.patch.object(synth, "RECORDS_DIR", Path(records)),
            mock.patch.object(pnr, "run_openroad", launch),
        ):
            self.assertEqual(self.run_driver(module), (0, ""))
            (path,) = Path(records).glob("*.md")
            return path.read_text()

    def sdf_record(self, before_read=nothing, after_read=nothing) -> tuple[str, bytes]:
        """An extraction's record and the DEF bytes OpenROAD read for it."""
        read = []

        def extract(script, log_path):
            before_read()
            read.append(tcl_path(script, "read_def").read_bytes())
            after_read()
            tcl_path(script, "write_sdf").write_text("SDF")
            tcl_path(script, "write_spef").write_text("SPEF")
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

    def test_sdf_record_when_the_def_is_replaced_partway_through_its_copy(self):
        copyfile = shutil.copyfile

        def interrupted(src, dst, **kwargs):
            if src != self.routed_def:
                return copyfile(src, dst, **kwargs)
            with src.open("rb", buffering=0) as reader, dst.open("wb") as copy:
                copy.write(reader.read(len(DEF_A) // 2))
                self.pnr_record(DEF_B)
                copy.write(reader.read())

        with mock.patch.object(shutil, "copyfile", interrupted):
            self.assert_sdf_binds_def_a()

    def test_failed_publication_keeps_the_previous_def(self):
        self.routed_def.write_bytes(DEF_A)

        def disk_full(src, dst):
            dst.write_bytes(src.read_bytes()[: len(DEF_B) // 2])
            raise OSError("disk full")

        with (
            mock.patch.object(shutil, "copyfile", disk_full),
            self.assertRaisesRegex(OSError, "disk full"),
        ):
            self.pnr_record(DEF_B)
        self.assertEqual(self.routed_def.read_bytes(), DEF_A)
        self.assertEqual(list(self.routed_def.parent.iterdir()), [self.routed_def])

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


class ExtractionPublicationTest(DriverHarness):
    def extract(self, script, log_path):
        self.assertTrue(tcl_path(script, "read_def").is_relative_to(pnr.BUILD_DIR))
        tcl_path(script, "write_sdf").write_text("new SDF")
        tcl_path(script, "write_spef").write_text("new SPEF")
        return 0, ""

    def test_extraction_stages_both_outputs_on_the_destination_filesystem(self):
        replace = Path.replace

        def local_replace(source, destination):
            # Simulate flow/build on a different mount from sta/.
            self.assertTrue(source.is_relative_to(sdf.STA_DIR))
            return replace(source, destination)

        with mock.patch.object(Path, "replace", local_replace):
            self.record(sdf, self.extract)
        self.assertEqual(sdf.SDF_PATH.read_text(), "new SDF")
        self.assertEqual(sdf.SPEF_PATH.read_text(), "new SPEF")
        self.assertCountEqual(sdf.STA_DIR.iterdir(), [sdf.SDF_PATH, sdf.SPEF_PATH])

    def test_empty_extraction_output_keeps_the_previous_pair(self):
        sdf.STA_DIR.mkdir()
        sdf.SDF_PATH.write_text("old SDF")
        sdf.SPEF_PATH.write_text("old SPEF")

        def write_empty(script, log_path):
            self.extract(script, log_path)
            tcl_path(script, command).write_bytes(b"")
            return 0, ""

        for command in ("write_sdf", "write_spef"):
            with self.subTest(command=command), mock.patch.object(pnr, "run_openroad", write_empty):
                code, err = self.run_driver(sdf)
                self.assertEqual(code, 1)
                self.assertIn("is empty", err)
                self.assertEqual(sdf.SDF_PATH.read_text(), "old SDF")
                self.assertEqual(sdf.SPEF_PATH.read_text(), "old SPEF")
                self.assertEqual(list(synth.RECORDS_DIR.glob("*.md")), [])

    def test_staged_hard_link_keeps_the_previous_pair(self):
        sdf.STA_DIR.mkdir()
        sdf.SDF_PATH.write_text("old SDF")
        sdf.SPEF_PATH.write_text("old SPEF")

        def link_previous(script, log_path):
            self.extract(script, log_path)
            tcl_path(script, command).unlink()
            os.link(previous, tcl_path(script, command))
            return 0, ""

        for command, previous in (("write_sdf", sdf.SDF_PATH), ("write_spef", sdf.SPEF_PATH)):
            with self.subTest(command=command), mock.patch.object(pnr, "run_openroad", link_previous):
                before = previous.stat()
                code, err = self.run_driver(sdf)
                self.assertEqual(code, 1)
                self.assertIn(f"{previous} was staged as a hard link", err)
                self.assertTrue(os.path.samestat(before, previous.stat()))
                self.assertEqual(previous.stat().st_mode, before.st_mode)
                self.assertEqual(sdf.SDF_PATH.read_text(), "old SDF")
                self.assertEqual(sdf.SPEF_PATH.read_text(), "old SPEF")
                self.assertEqual(list(synth.RECORDS_DIR.glob("*.md")), [])

    def test_overlapping_extractions_do_not_widen_either_output(self):
        def first():
            self.assertEqual(self.run_driver(sdf), (0, ""))

        def second():
            other_id = "20990101-000001-0a1b2c3"
            with mock.patch.object(synth, "record_id", return_value=other_id):
                first()

        with mock.patch.object(pnr, "run_openroad", self.extract):
            result = overlap_replacement(first, second, sdf.SDF_PATH)
        for path in (sdf.SDF_PATH, sdf.SPEF_PATH):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(result, (["blocked"], 0))

    def test_extraction_does_not_widen_either_output(self):
        def extract(script, log_path):
            reply = self.extract(script, log_path)
            tcl_path(script, "write_sdf").chmod(0o644)
            tcl_path(script, "write_spef").chmod(0o600)
            return reply

        sdf.STA_DIR.mkdir()
        sdf.SDF_PATH.write_text("old SDF")
        sdf.SDF_PATH.chmod(0o600)
        sdf.SPEF_PATH.write_text("old SPEF")
        sdf.SPEF_PATH.chmod(0o644)
        self.record(sdf, extract)
        for path, contents in ((sdf.SDF_PATH, "new SDF"), (sdf.SPEF_PATH, "new SPEF")):
            self.assertEqual(path.read_text(), contents)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    @not_root
    def test_read_only_output_keeps_the_previous_pair(self):
        sdf.STA_DIR.mkdir()
        for protected in (sdf.SDF_PATH, sdf.SPEF_PATH):
            sdf.SDF_PATH.write_text("old SDF")
            sdf.SPEF_PATH.write_text("old SPEF")

            def extract(script, log_path):
                protected.chmod(0o444)
                return self.extract(script, log_path)

            # Writable until OpenROAD runs, then already read-only at the start.
            for launched in (1, 0):
                with (
                    self.subTest(protected=protected.name, launched=launched),
                    mock.patch.object(pnr, "run_openroad", side_effect=extract) as launch,
                ):
                    code, err = self.run_driver(sdf)
                    self.assertEqual((code, launch.call_count), (1, launched))
                    self.assertIn(f"{protected} is not writable", err)
                    self.assertEqual(sdf.SDF_PATH.read_text(), "old SDF")
                    self.assertEqual(sdf.SPEF_PATH.read_text(), "old SPEF")
                    self.assertEqual(stat.S_IMODE(protected.stat().st_mode), 0o444)
                    self.assertEqual(list(synth.RECORDS_DIR.glob("*.md")), [])
            protected.chmod(0o644)

    def test_failed_spef_replacement_undoes_the_sdf_replacement(self):
        replace = Path.replace

        def fail_second(source, destination):
            if destination == sdf.SPEF_PATH:
                raise OSError("could not replace SPEF")
            return replace(source, destination)

        sdf.STA_DIR.mkdir()
        for previous in (False, True):
            if previous:
                sdf.SDF_PATH.write_text("old SDF")
                sdf.SPEF_PATH.write_text("old SPEF")
            with (
                self.subTest(previous=previous),
                mock.patch.object(pnr, "run_openroad", self.extract),
                mock.patch.object(Path, "replace", fail_second),
            ):
                code, err = self.run_driver(sdf)
                self.assertEqual(code, 1)
                self.assertIn("could not replace SPEF", err)
                self.assertEqual(list(synth.RECORDS_DIR.glob("*.md")), [])
                if previous:
                    self.assertEqual(sdf.SDF_PATH.read_text(), "old SDF")
                    self.assertEqual(sdf.SPEF_PATH.read_text(), "old SPEF")
                else:
                    self.assertEqual(list(sdf.STA_DIR.iterdir()), [])


class OverlappingExtractionTest(DriverHarness):
    def test_run_without_outputs_cannot_use_a_concurrent_extraction(self):
        self.routed_def.write_bytes(DEF_A)
        other_id = "20990101-000001-0a1b2c3"

        def openroad(argv, **_kwargs):
            script = Path(argv[-1]).read_text()
            if tcl_path(script, "read_def").read_bytes() == DEF_A:
                self.another_run_routes()
                with mock.patch.object(synth, "record_id", return_value=other_id):
                    self.assertEqual(self.run_driver(sdf), (0, ""))
                # This launch returns success without writing either file.
            else:
                tcl_path(script, "write_sdf").write_text("SDF B")
                tcl_path(script, "write_spef").write_text("SPEF B")
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        with mock.patch("subprocess.run", openroad):
            code, err = self.run_driver(sdf)

        self.assertEqual(code, 1)
        self.assertIn("was not written", err)
        (record,) = synth.RECORDS_DIR.glob("*.md")
        self.assertEqual(record.stem, other_id)
        self.assert_sdf_cites(record.read_text(), DEF_B)
        self.assertEqual(sdf.SDF_PATH.read_text(), "SDF B")
        self.assertEqual(sdf.SPEF_PATH.read_text(), "SPEF B")

    def test_second_run_is_refused_before_openroad_opens_the_first_ones_script(self):
        self.assert_same_id_refused(after_writes=False)

    def test_second_run_is_refused_after_openroad_writes_both_files(self):
        self.assert_same_id_refused(after_writes=True)

    def assert_same_id_refused(self, *, after_writes):
        self.routed_def.write_bytes(DEF_A)
        read, second = [], []

        def collide():
            if not second:
                second.append(None)
                self.another_run_routes()
                second[0] = self.run_driver(sdf)

        def openroad(argv, **_kwargs):
            if not after_writes:
                collide()
            script = Path(argv[-1]).read_text()
            read.append(tcl_path(script, "read_def").read_bytes())
            tcl_path(script, "write_sdf").write_text("SDF A")
            tcl_path(script, "write_spef").write_text("SPEF A")
            if after_writes:
                collide()
            return subprocess.CompletedProcess(argv, 0, stdout=f"launch {len(read)}\n", stderr="")

        with mock.patch("subprocess.run", openroad):
            first = self.run_driver(sdf)

        script = sdf.REPORTS_DIR / f"{RID}.sta.tcl"
        refusal = f"ERROR: OpenROAD script {script} already exists -- refusing to overwrite another run's\n"
        self.assertEqual((first, second), ((0, ""), [(1, refusal)]))
        self.assertEqual(read, [DEF_A])
        self.assertEqual(sdf.SDF_PATH.read_text(), "SDF A")
        self.assertEqual(sdf.SPEF_PATH.read_text(), "SPEF A")
        self.assert_sdf_cites((synth.RECORDS_DIR / f"{RID}.md").read_text(), DEF_A)
        self.assertEqual(tcl_path(script.read_text(), "read_def").read_bytes(), DEF_A)
        self.assertEqual(script.with_suffix(".log").read_text(), "launch 1\n")


if __name__ == "__main__":
    unittest.main()
