#!/usr/bin/env python3
"""Tests for layout/scripts/gen_tmds_encoder_ref.py (issues #142, #384).

Stdlib ``unittest``, no PDK, no ``klt``, no KLayout -- run by
``python3 -m unittest discover -s layout/tests`` locally and by CI's
PDK-free ``test`` job.

The byte-for-byte regenerations pin the *signoff* path: both committed
references must regenerate exactly from the committed post-P&R netlist,
so a change to the translation cannot silently move what the routed
layout is graded against. The header source is the committed reference
itself -- its ``.SUBCKT`` lines are what the original run embedded
verbatim from the ``klt extract`` output that is not committed. That
makes these determinism checks, not live extraction evidence; the live
signoff runs remain the committed ``layout/lvs_reports/`` pair that
``check_lvs_signoff.py`` grades.

The generator's pre-P&R (synthesized-netlist) input mode, and the
``SynthModeTest`` cases that exercised it, were removed by issue #976: a
reference built from that netlist cannot match the routed layout. The
dead-tie validator that mode ran (``flow/synth_assign_check.py``) keeps
its own coverage in ``flow/tests/test_synth_assign_check.py``.
"""

from __future__ import annotations

import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "layout" / "scripts"))

import gen_tmds_encoder_ref as gen  # noqa: E402

PNR_NETLIST = REPO_ROOT / "flow" / "tmds_encoder" / "netlist" / "tmds_encoder.pnr.v"
COMMITTED_REF = REPO_ROOT / "layout" / "lvs" / "tmds_encoder.ref.spice"
COMMITTED_NEGCTL = REPO_ROOT / "layout" / "lvs" / "tmds_encoder_negctl.ref.spice"


def run_gen(argv: list[str]) -> str:
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        gen.main(argv)
    return buffer.getvalue()


class ParseInstancesTest(unittest.TestCase):
    def test_connections_stay_with_their_instance_and_last_pin_value_wins(self):
        cell = "gf180mcu_fd_sc_mcu9t5v0__Cell"
        instances = gen.parse_instances(
            f" {cell} first (.A(old),\r\n    .Z(out), .A(new));\r\n"
            f" {cell} empty ();\r\n"
            f" {cell} last (.A(other));\r\n"
        )
        self.assertEqual(instances, [
            (cell, "first", {"A": "new", "Z": "out"}),
            (cell, "empty", {}),
            (cell, "last", {"A": "other"}),
        ])


class SubcktHeaderTest(unittest.TestCase):
    def test_last_standard_cell_declaration_supplies_ordered_pins(self):
        cell = "gf180mcu_fd_sc_mcu9t5v0__Cell"
        headers = gen.parse_subckt_headers(
            f".SUBCKT {cell} A Z\n"
            f"  .sUbCkT\t{cell}\tZ  a\tVSS VDD\n"
            f"* .SUBCKT {cell} ignored\n"
            ".SUBCKT tmds_encoder clk data\n"
        )
        self.assertEqual(headers, {cell: ["Z", "a", "VSS", "VDD"]})


class FromPnrRegenerationTest(unittest.TestCase):
    """The issue #384 verification, kept as a regression: both routed
    references regenerate byte-for-byte from the committed post-P&R netlist."""

    def test_intact_reference_regenerates_byte_for_byte(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "ref.spice"
            run_gen(
                ["--netlist", str(PNR_NETLIST),
                 "--subckt-headers-from", str(COMMITTED_REF), "-o", str(out)]
            )
            self.assertEqual(out.read_text(), COMMITTED_REF.read_text())

    def test_negative_control_regenerates_byte_for_byte(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "negctl.spice"
            run_gen(
                ["--netlist", str(PNR_NETLIST), "--negative-control",
                 "--subckt-headers-from", str(COMMITTED_REF), "-o", str(out)]
            )
            self.assertEqual(out.read_text(), COMMITTED_NEGCTL.read_text())


if __name__ == "__main__":
    unittest.main()
