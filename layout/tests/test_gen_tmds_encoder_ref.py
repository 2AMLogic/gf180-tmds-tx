#!/usr/bin/env python3
"""Tests for layout/scripts/gen_tmds_encoder_ref.py (issues #142, #384).

Stdlib ``unittest``, no PDK, no ``klt``, no KLayout -- run by
``python3 -m unittest discover -s layout/tests`` locally and by CI's
PDK-free ``test`` job.

Both references must regenerate byte for byte from the committed post-P&R
netlist and the pin order in the committed layout extraction. Taking pins
from a reference itself would let a truncated header reproduce its own
missing connections. ``check_lvs_signoff.py`` separately checks the committed
LVS reports.

The generator's pre-P&R (synthesized-netlist) input mode, and the
``SynthModeTest`` cases that exercised it, were removed by issue #976: a
reference built from that netlist cannot match the routed layout. The
P&R driver's dead-tie validation is covered by ``flow/tests/test_pnr_preprocess.py``.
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
EXTRACTION = REPO_ROOT / "layout" / "gds" / "tmds_encoder.lvs_extracted.spice"
COMMITTED_REF = REPO_ROOT / "layout" / "lvs" / "tmds_encoder.ref.spice"
COMMITTED_NEGCTL = REPO_ROOT / "layout" / "lvs" / "tmds_encoder_negctl.ref.spice"


def run_gen(headers: Path, out: Path, *options: str) -> None:
    with contextlib.redirect_stdout(io.StringIO()):
        gen.main([
            "--netlist", str(PNR_NETLIST),
            "--subckt-headers-from", str(headers),
            "-o", str(out), *options,
        ])


class ParseInstancesTest(unittest.TestCase):
    def test_commented_cell_does_not_change_the_routed_instances(self):
        text = PNR_NETLIST.read_text()
        example = "/* unused\n gf180mcu_fd_sc_mcu9t5v0__dffq_1 spare (.Q(clk));\n*/\n"
        self.assertEqual(gen.parse_instances(example + text), gen.parse_instances(text))

    def test_comments_between_tokens_and_after_pins_are_whitespace(self):
        cell = "gf180mcu_fd_sc_mcu9t5v0__Cell"
        instances = gen.parse_instances(
            f" {cell}/* gate */first (.A(\\a/*b ), // .A(fake));\n"
            "    .Z/* output */(out) /* .Z(fake) */);\n"
        )
        self.assertEqual(instances, [(cell, "first", {"A": "\\a/*b", "Z": "out"})])

    def test_parameter_override_is_outside_the_named_pins(self):
        cell = "gf180mcu_fd_sc_mcu9t5v0__Cell"
        text = f'{cell} #(.DELAY(1), .NAME("/*")) live (.Q(clk));'
        self.assertEqual(gen.parse_instances(text), [(cell, "live", {"Q": "clk"})])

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
    def test_wrapped_header_keeps_output_and_power_pins_across_comment(self):
        cell = "gf180mcu_fd_sc_mcu9t5v0__dffq_1"
        headers = gen.parse_subckt_headers(
            f".SUBCKT {cell} CLK D\n* remaining pins\n+ Q VDD VSS\n"
        )
        self.assertEqual(headers[cell], ["CLK", "D", "Q", "VDD", "VSS"])

    def test_last_standard_cell_declaration_supplies_ordered_pins(self):
        cell = "gf180mcu_fd_sc_mcu9t5v0__Cell"
        headers = gen.parse_subckt_headers(
            f".SUBCKT {cell} A Z\n"
            f"  .sUbCkT\t{cell}\tZ  a\tVSS VDD\n"
            f"* .SUBCKT {cell} ignored\n"
            f".SUBCKT {cell.upper()} ignored\n"
            ".SUBCKT tmds_encoder clk data\n"
        )
        self.assertEqual(headers, {cell: ["Z", "a", "VSS", "VDD"]})


class FromPnrRegenerationTest(unittest.TestCase):
    """The issue #384 verification, kept as a regression: both routed
    references regenerate byte-for-byte from the committed post-P&R netlist."""

    def test_intact_reference_regenerates_byte_for_byte(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "ref.spice"
            run_gen(EXTRACTION, out)
            self.assertEqual(out.read_bytes(), COMMITTED_REF.read_bytes())

    def test_negative_control_regenerates_byte_for_byte(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "negctl.spice"
            run_gen(EXTRACTION, out, "--negative-control")
            self.assertEqual(out.read_bytes(), COMMITTED_NEGCTL.read_bytes())

    def test_stray_continuation_reports_input_path_before_writing(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "extracted.spice"
            source.write_text("* comment\n+ Q VDD VSS\n" + EXTRACTION.read_text())
            out = Path(tmp) / "ref.spice"
            with self.assertRaises(SystemExit) as ctx:
                run_gen(source, out)
            self.assertIn(str(source), str(ctx.exception))
            self.assertIn("continuation line with no card to continue", str(ctx.exception))
            self.assertFalse(out.exists())


if __name__ == "__main__":
    unittest.main()
