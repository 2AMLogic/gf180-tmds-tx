#!/usr/bin/env python3
"""Tests for the encoder P&R driver's OpenROAD input preprocessing (issue #384)."""

from __future__ import annotations

import re
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from flow import pnr_tmds_encoder as pnr  # noqa: E402

SYNTH_NETLIST = REPO_ROOT / "flow" / "tmds_encoder" / "netlist" / "tmds_encoder.synth.v"

#: One standard-cell instance card, whose first pin connection is rewritten
#: to read an assign-driven bit -- the exact shape of input issue #384
#: reports.
_FIRST_CONN_RE = re.compile(
    r"^(\s*gf180mcu_fd_sc_mcu9t5v0__\w+ \S+ \(\n\s*\.\w+\()\S+(\),)",
    re.MULTILINE,
)


def read_an_assign_bit(text: str, bit: str) -> str:
    """Rewrite the first cell connection in `text` to read `bit`."""
    mutated, n = _FIRST_CONN_RE.subn(r"\g<1>" + bit + r"\g<2>", text, count=1)
    assert n == 1, "no standard-cell instance connection found to rewrite"
    return mutated


class StripDeadTieAssignsTest(unittest.TestCase):
    """Exercise the text transformation on the committed netlist and mutants."""

    def test_committed_synth_netlist_strips_only_assigns(self):
        text = SYNTH_NETLIST.read_text()
        expected = "".join(line for line in text.splitlines(keepends=True) if not line.startswith("  assign "))
        self.assertEqual(pnr._strip_dead_tie_assigns(text), expected)

    def test_live_assign_target_bit_is_rejected(self):
        text = read_an_assign_bit(SYNTH_NETLIST.read_text(), "cnt[0]")
        with self.assertRaises(pnr.PnrError) as ctx:
            pnr._strip_dead_tie_assigns(text)
        self.assertIn("actually read: cnt[0] --", str(ctx.exception))

    def test_live_range_assign_target_bit_is_rejected(self):
        # word_keep_s3[9:8] is a *range* assign: its LHS never spells the
        # individual bits out, so occurrence-counting (the approach the old
        # private checker in gen_tmds_encoder_ref.py took) cannot see this.
        text = read_an_assign_bit(SYNTH_NETLIST.read_text(), "word_keep_s3[8]")
        with self.assertRaises(pnr.PnrError) as ctx:
            pnr._strip_dead_tie_assigns(text)
        self.assertIn("actually read: word_keep_s3[8] --", str(ctx.exception))

    def test_unrecognized_assign_form_is_rejected(self):
        text = SYNTH_NETLIST.read_text() + "  assign whole_net = other_net;\n"
        with self.assertRaises(pnr.PnrError) as ctx:
            pnr._strip_dead_tie_assigns(text)
        self.assertIn("bit-select", str(ctx.exception))


class PnrEntryPointTest(unittest.TestCase):
    """Exercise both OpenROAD rewrites and validation before the output write."""

    def test_committed_synth_netlist_preprocesses(self):
        with tempfile.TemporaryDirectory() as tmp:
            dst = Path(tmp) / "tmds_encoder.pnr_input.v"
            pnr.preprocess_netlist_for_openroad(SYNTH_NETLIST, dst)
            expected = b"".join(
                line.replace(b"wire signed [", b"wire [")
                for line in SYNTH_NETLIST.read_bytes().splitlines(keepends=True)
                if not line.startswith(b"  assign ")
            )
            self.assertEqual(dst.read_bytes(), expected)

    def test_invalid_assigns_are_rejected_before_creating_output(self):
        text = SYNTH_NETLIST.read_text()
        for mutated, reason in (
            (read_an_assign_bit(text, "cnt[0]"), "actually read: cnt[0]"),
            (read_an_assign_bit(text, "word_keep_s3[8]"), "actually read: word_keep_s3[8]"),
            (text + "  assign whole_net = other_net;\n", "unrecognized assignment"),
        ):
            with self.subTest(reason=reason), tempfile.TemporaryDirectory() as tmp:
                src = Path(tmp) / "mutated.synth.v"
                src.write_text(mutated)
                dst = Path(tmp) / "build" / "out.v"
                with self.assertRaises(pnr.PnrError) as ctx:
                    pnr.preprocess_netlist_for_openroad(src, dst)
                self.assertIn(reason, str(ctx.exception))
                self.assertTrue(str(ctx.exception).endswith("; investigate before place-and-route"))
                self.assertFalse(dst.parent.exists())


if __name__ == "__main__":
    unittest.main()
