#!/usr/bin/env python3
"""Tests for ``synth_tmds_encoder.write_flow_record`` (issue #724).

Stdlib ``unittest``, no PDK, no ``yosys`` -- run by
``python3 -m unittest discover -s flow/tests`` locally and by CI's PDK-free
``test`` job. ``write_flow_record`` is the shared evidence-record tail of the
four flow drivers that mint records (synthesis, P&R, SDF extraction and STA),
so it is exercised directly against a temporary records directory with git
stubbed. The encoder provenance test also runs the synthesis driver's
``main()`` with stubbed tool output to check the record it actually writes.

The load-bearing regression is the same-ID race. The writer used to look the
record up and then call ``Path.write_text``: two writers that both passed the
lookup both reported success, and the file kept whichever payload was written
last. The destination is now claimed through the simulation harness's
exclusive-create helper (issue #575), so exactly one writer returns 0 and the
bytes on disk belong to that one -- the same discipline ``sim/README.md``
establishes for analog records.
"""

from __future__ import annotations

import contextlib
import io
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _fixtures import RID, SHA, tcl_path  # noqa: E402
from flow import synth_tmds_encoder as synth  # noqa: E402

REFUSAL = "already exists -- refusing to overwrite"
WRITTEN = "Evidence record written to"
TAGS = ("a", "b")


def markdown(tag: str) -> str:
    """A record's Markdown, including line breaks and characters outside
    ASCII, so a change to the default text encoding would alter its bytes."""
    return (
        f"# Evidence record `{RID}` ({tag})\n\n"
        "- corner: tt_025C_3v30, period 13.4680 ns\n"
        "- verdict: ≤ 0 violations at 25 °C (Tmax 1.35 µs)\n"
    )


class FlowRecordWriterTest(unittest.TestCase):
    """``write_flow_record`` against a temporary records directory."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.records = Path(tmp.name) / "records"
        self.record = self.records / f"{RID}.md"
        self.out, self.err = io.StringIO(), io.StringIO()
        for patcher in (
            mock.patch.object(synth, "RECORDS_DIR", self.records),
            mock.patch.object(synth, "_git", lambda *args: SHA),
            mock.patch.object(synth, "working_tree_dirty", lambda: True),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def write(self, render) -> tuple[int, str, str]:
        """``(status, stdout, stderr)`` of one call to the writer."""
        with contextlib.redirect_stdout(self.out), contextlib.redirect_stderr(self.err):
            status = synth.write_flow_record(RID, render)
        return status, self.out.getvalue(), self.err.getvalue()

    def text_bytes(self, text: str) -> bytes:
        """The bytes ``Path.write_text`` produces for ``text``: the default
        text encoding the writer has always used."""
        reference = self.records / "reference"
        reference.write_text(text)
        data = reference.read_bytes()
        reference.unlink()
        return data

    def test_success_writes_the_rendered_markdown_byte_for_byte(self):
        payload = markdown("solo")
        render = mock.Mock(return_value=payload)

        status, out, err = self.write(render)

        self.assertEqual((status, err), (0, ""))
        render.assert_called_once_with(SHA, True)
        self.assertEqual(out, f"{WRITTEN} {self.record}\n")
        self.assertEqual(self.record.read_bytes(), self.text_bytes(payload))

    def test_existing_record_is_refused_before_rendering(self):
        self.records.mkdir()
        self.record.write_bytes(b"earlier run\n")
        render = mock.Mock(side_effect=AssertionError("the renderer must not run"))

        status, out, err = self.write(render)

        self.assertEqual(status, 1)
        self.assertEqual(out, "")
        self.assertEqual(err, f"ERROR: record {self.record} {REFUSAL}\n")
        render.assert_not_called()
        self.assertEqual(self.record.read_bytes(), b"earlier run\n")

    def test_record_claimed_during_rendering_is_refused_not_overwritten(self):
        def render(sha, dirty):
            self.record.write_bytes(b"other writer\n")
            return markdown("late")

        status, out, err = self.write(render)

        self.assertEqual(status, 1)
        self.assertEqual(out, "")
        self.assertEqual(err, f"ERROR: record {self.record} {REFUSAL}\n")
        self.assertEqual(self.record.read_bytes(), b"other writer\n")

    def test_two_same_id_writers_reaching_rendering_together_leave_one_record(self):
        """Both writers are held inside the renderer until both have arrived,
        so neither can be turned away by the lookup and both reach the claim
        with a payload ready."""
        rendered = threading.Barrier(len(TAGS))
        outcomes: dict[str, object] = {}

        def render(tag: str):
            def inner(sha, dirty):
                rendered.wait(timeout=10)
                return markdown(tag)

            return inner

        def run(tag: str) -> None:
            try:
                outcomes[tag] = synth.write_flow_record(RID, render(tag))
            except BaseException as exc:
                outcomes[tag] = exc

        threads = [threading.Thread(target=run, args=(tag,)) for tag in TAGS]
        with contextlib.redirect_stdout(self.out), contextlib.redirect_stderr(self.err):
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=30)

        self.assertFalse(any(thread.is_alive() for thread in threads), "a writer hung")
        self.assertEqual(sorted(outcomes), sorted(TAGS), "a writer finished without an outcome")
        for tag, outcome in outcomes.items():
            self.assertNotIsInstance(outcome, BaseException, f"writer {tag} raised {outcome!r}")
        [winner] = [tag for tag, status in outcomes.items() if status == 0]
        [loser] = [tag for tag, status in outcomes.items() if status == 1]
        self.assertEqual({winner, loser}, set(TAGS))
        self.assertEqual(self.record.read_bytes(), self.text_bytes(markdown(winner)))
        self.assertEqual(self.out.getvalue(), f"{WRITTEN} {self.record}\n")
        self.assertEqual(self.err.getvalue(), f"ERROR: record {self.record} {REFUSAL}\n")

    def test_renderer_error_leaves_no_record(self):
        def render(sha, dirty):
            raise RuntimeError("provenance file missing")

        with (
            self.assertRaises(RuntimeError),
            contextlib.redirect_stdout(self.out),
            contextlib.redirect_stderr(self.err),
        ):
            synth.write_flow_record(RID, render)

        self.assertEqual(list(self.records.iterdir()), [])
        self.assertEqual((self.out.getvalue(), self.err.getvalue()), ("", ""))


class WorkingTreeStatusTest(unittest.TestCase):
    def test_dirty_wording_names_the_prefixes_the_filter_ignores(self):
        line = synth.working_tree_status(True)
        for prefix in ("flow/tmds_encoder/", "layout/gds/"):
            self.assertIn(prefix, line)
            self.assertIsNotNone(synth._OWN_OUTPUT_RE.match(prefix + "file"))
        for path in ("layout/scripts/file", "rtl/file"):
            self.assertIsNone(synth._OWN_OUTPUT_RE.match(path))
        self.assertEqual(synth.working_tree_status(False), "clean")


class EncoderRecordProvenanceTest(unittest.TestCase):
    def run_main(self, first_sha="0a1b2c3", dirty=False, log_text="", argv=()):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        records = root / "records"
        netlist = root / "netlist.v"
        pdk = synth.Pdk(root / "pdk", "gf180mcuD", "test")
        lib = pdk.path / "libs.ref" / synth.STD_CELL_LIB / "lib"
        lib.mkdir(parents=True)
        for corner in (synth.STD_CELL_CORNER, synth.TIMING_CORNER):
            (lib / f"{synth.STD_CELL_LIB}__{corner}.lib").touch()

        def run_yosys(args, log_path):
            output = tcl_path(args[1], "write_verilog -noattr")
            output.write_text(f"  {synth.CELL_PREFIX}inv_1 u1 (\n  );\n")
            return 0, log_text

        repo = mock.Mock()
        repo.git.side_effect = ["0a1b2c3", first_sha, "second"]
        repo.dirty.return_value = dirty
        with (
            mock.patch.object(sys, "argv", ["synth_tmds_encoder.py", *argv]),
            mock.patch.multiple(
                synth, NETLIST_PATH=netlist, REPORTS_DIR=root / "reports", RECORDS_DIR=records,
                _git=repo.git, working_tree_dirty=repo.dirty,
            ),
            mock.patch.object(synth, "find_pdk", return_value=pdk),
            mock.patch.object(synth, "run_yosys", run_yosys),
            mock.patch.object(synth, "yosys_version", return_value="stub"),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()) as stderr,
        ):
            status = synth.main()
        return status, stderr.getvalue(), records, repo

    def record_provenance(self, first_sha, dirty):
        status, _, records, repo = self.run_main(first_sha, dirty)
        self.assertEqual(status, 0)

        [record] = records.glob("*-0a1b2c3.md")
        line = next(line for line in record.read_text().splitlines() if "**Reproducibility**" in line)
        self.assertEqual(repo.mock_calls, [
            mock.call.git("rev-parse", "--short", "HEAD"),
            mock.call.git("rev-parse", "HEAD"),
            mock.call.dirty(),
        ], line)
        return line

    def test_moving_head_keeps_writers_sha(self):
        line = self.record_provenance("first", dirty=True)
        self.assertIn("working tree DIRTY", line)
        self.assertTrue(line.endswith("at commit `first`."), line)

    def test_missing_head_keeps_writers_fallback(self):
        line = self.record_provenance("", dirty=False)
        self.assertIn("working tree clean at commit `unknown`.", line)

    def test_unexplained_warning_refuses_before_writing_a_record(self):
        warning = "Warning: something new."
        for argv in ((), ("--no-record",)):
            with self.subTest(argv=argv):
                status, stderr, records, _ = self.run_main(log_text=warning, argv=argv)
                self.assertEqual(status, 1)
                self.assertIn(f"  {warning}", stderr)
                self.assertEqual(list(records.glob("*.md")), [])

    def test_known_warning_is_recorded_with_its_explanation(self):
        warning = 'ABC: Warning: The network is combinational (run "fraig" or "fraig_sweep").'
        status, _, records, _ = self.run_main(log_text=f"{warning}\n{warning}\n")
        self.assertEqual(status, 0)
        [record] = records.glob("*.md")
        expected = f"  - `{warning}` -- {synth.explain_warning(warning)}"
        self.assertEqual(record.read_text().count(expected), 1)


if __name__ == "__main__":
    unittest.main()
