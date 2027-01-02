#!/usr/bin/env python3
"""Tests for which bytes the three input hashes in an encoder STA record name
(issue #2150).

Stdlib ``unittest``, no PDK, no ``klt``, no ``openroad``, no ``yosys`` -- run by
``python3 -m unittest discover -s flow/tests`` locally and by CI's PDK-free
``test`` job. Each driver's ``main()`` runs with its tool stubbed and every
output path pointed at a temporary directory (``test_sdf_record``'s harness).
The STA passes replay the ten logs archived for run ``ARCHIVED_STA_ID``.

The netlist, the routed DEF and the SPEF are each one shared path per
checkout. The STA driver used to read them where they were: for the
netlist/DEF check, again in each of the ten OpenSTA passes, and once more for
the hashes, after the last pass. A P&R run that replaced the DEF after the
fifth pass left a record with five passes on each layout that cited only the
second, at exit 0. A run must copy the three once and check, time and hash the
copies: ``SharedInputRaceTest`` replaces the shared files at each of those
points.

The record names no upstream run, so its hashes lead somewhere only if the run
that wrote each file printed the same hash. ``UpstreamRecordTest`` runs the
four drivers in order and matches them. ``CommittedInputsTest`` reads the
committed tree: its inputs were written before two of the drivers printed a
hash, and must stay traceable the way ``flow/README.md`` says.
"""

from __future__ import annotations

import os
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _fixtures import RECORD_ID_RE, RID, prose, slice_between, tcl_path  # noqa: E402
from test_sdf_record import DriverHarness, nothing, sha256  # noqa: E402
from flow import pnr_tmds_encoder as pnr  # noqa: E402
from flow import sdf_tmds_encoder as sdf  # noqa: E402
from flow import sta_tmds_encoder as sta  # noqa: E402
from flow import synth_tmds_encoder as synth  # noqa: E402

# The committed tree, read before any test points these names elsewhere.
COMMITTED_INPUTS = (synth.NETLIST_PATH, pnr.FINAL_DEF, sdf.SPEF_PATH)
REPORTS_DIR = sta.REPORTS_DIR
RECORDS_DIR = synth.RECORDS_DIR
GUIDE = REPO_ROOT / "flow" / "README.md"
ARCHIVED_STA_ID = "20260817-110611-37e197a"

#: The upstream driver of each input, and the line of its record that prints
#: the hash of the file it wrote.
UPSTREAM = (
    ("flow/synth_tmds_encoder.py", "  - Netlist: "),
    ("flow/pnr_tmds_encoder.py", "  - Routed DEF: "),
    ("flow/sdf_tmds_encoder.py", "  - SPEF: "),
)
#: The three inputs as an STA record labels them: provenance bullet, link.
LABELS = (
    ("Netlist", "Netlist"),
    ("Routed DEF", "Routed DEF"),
    ("Parasitics (SPEF)", "Parasitics"),
)
CELL = f"{pnr.STD_CELL_LIB}__inv_1"
PASSES = len(sta.TARGETS) * len(sta.CORNERS)


def run_inputs(run: str) -> tuple[bytes, bytes, bytes]:
    """The netlist, routed DEF and SPEF of upstream run ``run``.

    The DEF realizes the netlist's one instance, so the real netlist/DEF check
    passes. Two runs differ in both halves of each file, so a mix is neither.
    """
    return (
        f"// synthesis run {run}\nmodule tmds_encoder;\n  {CELL} u1 (\n  );\n"
        f"endmodule\n// end of run {run}\n".encode(),
        f"# P&R run {run}\nDESIGN tmds_encoder ;\nCOMPONENTS 1 ;\n"
        f" - u1 {CELL} + PLACED ( 0 0 ) N ;\nEND COMPONENTS\nEND DESIGN\n"
        f"# end of run {run}\n".encode(),
        f'*SPEF "extraction run {run}"\n*DESIGN "tmds_encoder"\n// end of run {run}\n'.encode(),
    )


RUN_A, RUN_B = run_inputs("A"), run_inputs("B")


def archived_log(log_path: Path) -> str:
    """The archived run's log for the corner and target ``log_path`` names."""
    return (REPORTS_DIR / (ARCHIVED_STA_ID + log_path.name[len(RID) :])).read_text()


def hash_line(record: str, start: str) -> str:
    """The one line of ``record`` that begins with ``start``."""
    (line,) = [line for line in record.splitlines() if line.startswith(start)]
    return line


class StaHarness(DriverHarness):
    def setUp(self):
        super().setUp()
        self.replace(synth, "NETLIST_PATH", self.root / "netlist" / "tmds_encoder.synth.v")
        for name, value in dict(
            REPORTS_DIR=self.root / "reports",
            STA_DIR=self.root / "sta",
            SDC=self.root / "sta" / "tmds_encoder.sdc",
            find_pdk=pnr.find_pdk,
        ).items():
            self.replace(sta, name, value)
        self.inputs = (synth.NETLIST_PATH, pnr.FINAL_DEF, sdf.SPEF_PATH)
        self.write_inputs(RUN_A)

    def write_inputs(self, contents: tuple[bytes, bytes, bytes]) -> None:
        """Put an upstream run's three files at the shared paths."""
        for path, data in zip(self.inputs, contents):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)

    def assert_inputs_are(self, contents: tuple[bytes, bytes, bytes]) -> None:
        self.assertEqual(tuple(path.read_bytes() for path in self.inputs), contents)

    def sta_record(self, before_check=nothing, after_pass=lambda count: None):
        """An STA run's record, and the copies its check and its passes read.

        Returns ``(record, [(netlist, DEF) the check read], [(DEF, SPEF) each
        pass read])``, every entry a ``(path, bytes)`` pair read at that moment.
        """
        checked, timed = [], []
        check = sta.assert_def_matches_netlist

        def read(*paths):
            return tuple((path, path.read_bytes()) for path in paths)

        def check_copies(netlist, routed_def):
            before_check()
            checked.append(read(netlist, routed_def))
            return check(netlist, routed_def)

        def time(script, log_path):
            timed.append(read(tcl_path(script, "read_def"), tcl_path(script, "read_spef")))
            after_pass(len(timed))
            return 0, archived_log(log_path)

        with mock.patch.object(sta, "assert_def_matches_netlist", check_copies):
            text = self.record(sta, time)
        return text, checked, timed

    def synthesis_record(self, written: bytes) -> str:
        """The record of a synthesis run whose Yosys wrote the netlist ``written``."""
        pdk = pnr.find_pdk()

        def yosys(args, log_path):
            tcl_path(args[1], "write_verilog -noattr").write_bytes(written)
            return 0, ""

        with (
            tempfile.TemporaryDirectory(dir=self.root) as reports,
            mock.patch.multiple(
                synth,
                REPORTS_DIR=Path(reports),
                find_pdk=lambda: pdk,
                liberty_path=lambda pdk, corner=None: pdk.path / "cells.lib",
                run_yosys=yosys,
                yosys_version=lambda: "stub",
            ),
        ):
            return self.record(synth, mock.Mock(side_effect=AssertionError("not an OpenROAD run")))

    def extraction_record(self, written: bytes) -> str:
        """The record of an extraction whose OpenROAD wrote the SPEF ``written``."""

        def extract(script, log_path):
            tcl_path(script, "write_sdf").write_text("SDF")
            tcl_path(script, "write_spef").write_bytes(written)
            return 0, ""

        return self.record(sdf, extract)

    def cited(self, text: str) -> tuple[str, ...]:
        """The netlist, routed DEF and SPEF hashes an STA record gives."""
        section = slice_between(text, "- **Netlist revision analyzed**", "- **Tool versions**")
        return tuple(
            re.search(
                rf"(?m)^  - {re.escape(label)}: `[^`]+` -- SHA-256 `([0-9a-f]{{64}})`", section
            ).group(1)
            for label, _link in LABELS
        )

    def assert_run_used(self, contents, text, checked, timed):
        """The check, all ten passes and the record's hashes are ``contents``'s."""
        netlist, routed_def, spef = contents

        def data(reads):
            return [tuple(contents for _path, contents in read) for read in reads]

        self.assertEqual(data(checked), [(netlist, routed_def)])
        self.assertEqual(data(timed), [(routed_def, spef)] * PASSES)
        self.assertEqual(self.cited(text), tuple(map(sha256, contents)))


class InputCitationTest(StaHarness):
    def test_each_record_cites_the_inputs_it_read_and_no_other_run(self):
        for own, other in ((RUN_A, RUN_B), (RUN_B, RUN_A)):
            self.write_inputs(own)
            text, checked, timed = self.sta_record()
            self.assert_run_used(own, text, checked, timed)
            for contents in other:
                self.assertNotIn(sha256(contents), text)
            self.assertEqual(set(RECORD_ID_RE.findall(text)), {RID})

    def test_record_cites_and_hashes_each_input_at_its_relocated_path(self):
        text, _checked, _timed = self.sta_record()
        for (label, link), path, contents in zip(LABELS, self.inputs, RUN_A):
            citation = Path(os.path.relpath(path, REPO_ROOT)).as_posix()
            self.assertIn(f"  - {label}: `{citation}` -- SHA-256 `{sha256(contents)}`", text)
            self.assertIn(f"  - {link} (input, unmodified): `{citation}`", text)

    def test_check_and_every_pass_read_one_private_copy_of_each_input(self):
        _text, checked, timed = self.sta_record()
        self.assertEqual(len(timed), PASSES)
        (check_paths,) = [tuple(path for path, _data in read) for read in checked]
        (pass_paths,) = {tuple(path for path, _data in read) for read in timed}
        netlist, routed_def = check_paths
        self.assertEqual(pass_paths[0], routed_def)
        copies = (netlist, *pass_paths)
        (run_dir,) = {copy.parent for copy in copies}
        self.assertEqual(run_dir.parent, pnr.BUILD_DIR)
        # Named for the run, so a saved OpenSTA script leads back to its record.
        self.assertTrue(run_dir.name.startswith(f"{RID}."), run_dir.name)
        self.assertEqual([copy.name for copy in copies], [path.name for path in self.inputs])


class SharedInputRaceTest(StaHarness):
    """Upstream runs replace the shared inputs while the STA driver runs."""

    def assert_binds_run_a(self, **hooks):
        self.write_inputs(RUN_A)
        text, checked, timed = self.sta_record(**hooks)
        self.assert_inputs_are(RUN_B)
        self.assert_run_used(RUN_A, text, checked, timed)
        for contents in RUN_B:
            self.assertNotIn(sha256(contents), text)

    def replace_after(self, passes: int):
        def after_pass(count):
            if count == passes:
                self.write_inputs(RUN_B)

        return after_pass

    def test_inputs_replaced_before_the_netlist_def_check(self):
        self.assert_binds_run_a(before_check=lambda: self.write_inputs(RUN_B))

    def test_inputs_replaced_between_passes(self):
        for passes in (1, PASSES // 2, PASSES - 1):
            with self.subTest(passes=passes):
                self.assert_binds_run_a(after_pass=self.replace_after(passes))

    def test_inputs_replaced_after_the_last_pass(self):
        self.assert_binds_run_a(after_pass=self.replace_after(PASSES))

    def test_one_input_replaced_after_the_fifth_pass(self):
        for index, path in enumerate(self.inputs):

            def after_pass(count):
                if count == 5:
                    path.write_bytes(RUN_B[index])

            with self.subTest(replaced=path.name):
                self.write_inputs(RUN_A)
                text, checked, timed = self.sta_record(after_pass=after_pass)
                self.assertEqual(path.read_bytes(), RUN_B[index])
                self.assert_run_used(RUN_A, text, checked, timed)
                self.assertNotIn(sha256(RUN_B[index]), text)

    def test_input_replaced_partway_through_its_copy(self):
        """Each upstream driver publishes with one rename, so a copy that is
        under way keeps the revision it opened."""
        netlist, routed_def, spef = RUN_B
        upstream_runs = (
            lambda: self.synthesis_record(netlist),
            lambda: self.pnr_record(routed_def),
            lambda: self.extraction_record(spef),
        )
        copyfile = shutil.copyfile
        for index, (path, upstream_run) in enumerate(zip(self.inputs, upstream_runs)):
            interrupted = []

            def interrupt(src, dst, **kwargs):
                if src != path or interrupted:
                    return copyfile(src, dst, **kwargs)
                interrupted.append(src)
                with src.open("rb", buffering=0) as reader, open(dst, "wb") as copy:
                    copy.write(reader.read(len(RUN_A[index]) // 2))
                    upstream_run()
                    copy.write(reader.read())

            with self.subTest(replaced=path.name):
                self.write_inputs(RUN_A)
                with mock.patch.object(shutil, "copyfile", interrupt):
                    text, checked, timed = self.sta_record()
                self.assertEqual(interrupted, [path])
                self.assertEqual(path.read_bytes(), RUN_B[index])
                self.assert_run_used(RUN_A, text, checked, timed)
                self.assertNotIn(sha256(RUN_B[index]), text)

    def test_input_that_cannot_be_copied_stops_the_run_before_the_check(self):
        copyfile = shutil.copyfile
        for path in self.inputs:

            def vanished(src, dst, **kwargs):
                if src == path:
                    raise FileNotFoundError(f"No such file or directory: '{src}'")
                return copyfile(src, dst, **kwargs)

            with (
                self.subTest(missing=path.name),
                mock.patch.object(shutil, "copyfile", vanished),
                mock.patch.object(sta, "assert_def_matches_netlist") as check,
                mock.patch.object(pnr, "run_openroad") as launch,
            ):
                code, err = self.run_driver(sta)
                self.assertEqual(code, 1)
                self.assertEqual(err, f"ERROR: No such file or directory: '{path}'\n")
                check.assert_not_called()
                launch.assert_not_called()
                self.assertEqual(list(synth.RECORDS_DIR.glob("*.md")), [])


class UpstreamRecordTest(StaHarness):
    """Each hash in an STA record is the one the run that wrote the file printed."""

    def upstream_records(self, contents: tuple[bytes, bytes, bytes]) -> tuple[str, str, str]:
        """Run synthesis, P&R and extraction in order; return their records."""
        netlist, routed_def, spef = contents
        return (
            self.synthesis_record(netlist),
            self.pnr_record(routed_def)[0],
            self.extraction_record(spef),
        )

    def test_each_hash_leads_to_the_record_of_the_run_that_wrote_the_file(self):
        records_a = self.upstream_records(RUN_A)
        text_a, *_ = self.sta_record()
        records_b = self.upstream_records(RUN_B)
        self.assert_inputs_are(RUN_B)
        text_b, checked, timed = self.sta_record()
        self.assert_run_used(RUN_B, text_b, checked, timed)
        for text, own, other in ((text_a, records_a, records_b), (text_b, records_b, records_a)):
            for digest, record, foreign, (_driver, start) in zip(
                self.cited(text), own, other, UPSTREAM
            ):
                self.assertIn(f" -- SHA-256 `{digest}`", hash_line(record, start))
                self.assertNotIn(digest, foreign)

    def test_sdf_record_ties_its_spef_to_the_def_it_extracted(self):
        _synthesis, _pnr, extraction = self.upstream_records(RUN_A)
        text, *_ = self.sta_record()
        _netlist, def_digest, spef_digest = self.cited(text)
        self.assert_sdf_cites(extraction, RUN_A[1])
        self.assertIn(f"SHA-256 {def_digest}", prose(extraction))
        self.assertIn(f"SHA-256 `{spef_digest}`", hash_line(extraction, UPSTREAM[2][1]))

    def overwritten_after_publication(self, destination: Path, contents: bytes):
        """Another run replaces ``destination`` as soon as this one publishes it."""
        replace = Path.replace

        def publish(staged, target):
            result = replace(staged, target)
            if target == destination:
                target.write_bytes(contents)
            return result

        return mock.patch.object(Path, "replace", publish)

    def test_synthesis_record_hashes_the_netlist_that_run_wrote(self):
        with self.overwritten_after_publication(synth.NETLIST_PATH, RUN_B[0]):
            text = self.synthesis_record(RUN_A[0])
        self.assertEqual(synth.NETLIST_PATH.read_bytes(), RUN_B[0])
        self.assertIn(f" -- SHA-256 `{sha256(RUN_A[0])}`", hash_line(text, UPSTREAM[0][1]))
        self.assertNotIn(sha256(RUN_B[0]), text)

    def test_sdf_record_hashes_the_spef_that_run_wrote(self):
        with self.overwritten_after_publication(sdf.SPEF_PATH, RUN_B[2]):
            text = self.extraction_record(RUN_A[2])
        self.assertEqual(sdf.SPEF_PATH.read_bytes(), RUN_B[2])
        self.assertIn(f" -- SHA-256 `{sha256(RUN_A[2])}`", hash_line(text, UPSTREAM[2][1]))
        self.assertNotIn(sha256(RUN_B[2]), text)


class CommittedInputsTest(unittest.TestCase):
    """The committed netlist, DEF and SPEF can be traced to the runs that wrote them."""

    def test_a_committed_record_prints_the_hash_of_each_committed_input(self):
        records = [path.read_text() for path in sorted(RECORDS_DIR.glob("*.md"))]
        for path in COMMITTED_INPUTS:
            digest = sha256(path.read_bytes())
            self.assertTrue(
                any(f"SHA-256 `{digest}`" in record for record in records),
                f"no record under {RECORDS_DIR} prints the SHA-256 of {path.name} ({digest}): "
                "commit the record of the run that wrote it",
            )

    def test_guide_links_each_older_hash_to_the_run_the_archived_record_names(self):
        section = slice_between(
            GUIDE.read_text(), "### Finding the run that wrote an input", "\n**Item 7 digital"
        )
        self.assertIn(f"STA record `{ARCHIVED_STA_ID}`", section)
        rows = re.findall(r"(?m)^\| [^|`]+ \| `([0-9a-f]{64})` \| `([^`|]+)` \|$", section)
        archived = prose((RECORDS_DIR / f"{ARCHIVED_STA_ID}.md").read_text())
        provenance = slice_between(archived, "Netlist revision analyzed", "Tool versions")
        named = re.findall(r"record (\S+) -- SHA-256 ([0-9a-f]{64})", provenance)
        self.assertEqual(rows, [(digest, rid) for rid, digest in named])
        self.assertEqual(len(rows), len(UPSTREAM))
        for (_digest, rid), (driver, _start) in zip(rows, UPSTREAM):
            self.assertRegex(rid, f"^{RECORD_ID_RE.pattern}$")
            record = (RECORDS_DIR / f"{rid}.md").read_text()
            self.assertIn(f"`{driver}` (agent-run)", hash_line(record, "- **Timestamp / author**"))


if __name__ == "__main__":
    unittest.main()
