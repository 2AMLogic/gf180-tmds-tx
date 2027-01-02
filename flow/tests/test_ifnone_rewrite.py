#!/usr/bin/env python3
"""Regressions for the vendor-library filter: the ``ifnone`` edge-path rewrite
(issue #1188) and the choice of which cell models to keep (issues #1437 and #2253).

Stdlib ``unittest``, no PDK and no simulator: the inputs are hand-written
fragments in the vendor file's and the netlist's shapes.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from flow import gate_level_sim_tmds_encoder as gl  # noqa: E402
from flow import pnr_tmds_encoder  # noqa: E402
from flow.verilog import CELL_PREFIX, STD_CELL_LIB  # noqa: E402

LIB = STD_CELL_LIB
PREFIX = CELL_PREFIX


def guarded(cell: str, body: str = "") -> str:
    guard = gl.guard_for(PREFIX + cell)
    return f"`ifndef {guard}\n`define {guard}\nmodule {PREFIX}{cell} ();\n{body}endmodule\n`endif // {guard}\n"


class CellSelectionTests(unittest.TestCase):
    def filtered(self, netlist_text: str, *, inv_body: str = f"  {PREFIX}inv_func inv_inst ();\n") -> str:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            verilog = root / "libs.ref" / LIB / "verilog"
            verilog.mkdir(parents=True)
            (verilog / f"{LIB}.v").write_text(
                guarded("inv_1", inv_body) + guarded("inv_func") + guarded("buf_1")
            )
            with mock.patch.object(gl, "BUILD_DIR", root / "build"), mock.patch("builtins.print"):
                return gl.build_filtered_library(SimpleNamespace(path=root), netlist_text).read_text()

    def test_only_instances_and_their_dependencies_select_models(self) -> None:
        out = self.filtered(
            f"// {PREFIX}absent_1 and {PREFIX}buf_1 are not instantiated here\n"
            f"module top ();\n {PREFIX}inv_1 u0 ();\nendmodule\n"
        )

        self.assertIn(f"module {PREFIX}inv_1 ", out)
        self.assertIn(f"module {PREFIX}inv_func ", out)
        self.assertNotIn(f"{PREFIX}buf_1", out)

    def test_comment_inside_a_declaration_is_whitespace(self) -> None:
        for gap in (" /* gate */ ", "/* gate */", " // gate\n  "):
            with self.subTest(gap=gap):
                out = self.filtered(f"module top ();\n {PREFIX}buf_1{gap}u0 ();\nendmodule\n")

                self.assertIn(f"module {PREFIX}buf_1 ", out)

    def test_declaration_inside_a_block_comment_is_ignored(self) -> None:
        out = self.filtered(
            f"module top ();\n {PREFIX}buf_1 u0 ();\nendmodule\n"
            f"/* unused example\n {PREFIX}absent_1 spare ();\n*/\n"
        )

        self.assertNotIn("absent_1", out)

    def test_comment_markers_in_other_tokens_do_not_hide_instances(self) -> None:
        for token in ('(* src = "a/*b" *)', "wire \\a/*b ;", "// a /* b"):
            with self.subTest(token=token):
                out = self.filtered(
                    f"module top ();\n {token}\n {PREFIX}buf_1 u0 ();\n /* c */\nendmodule\n"
                )

                self.assertIn(f"module {PREFIX}buf_1 ", out)

    def test_instance_of_a_missing_cell_is_refused(self) -> None:
        with self.assertRaisesRegex(gl.GateLevelSimError, "no vendor-library block found.*ABSENT_1_V"):
            self.filtered(f"module top ();\n {PREFIX}absent_1 u0 ();\nendmodule\n")

    def test_comments_in_vendor_dependencies(self) -> None:
        out = self.filtered(
            f"module top ();\n {PREFIX}inv_1 u0 ();\nendmodule\n",
            inv_body=(
                f"  // {PREFIX}absent_1 spare ();\n"
                f"  /* unused\n  {PREFIX}absent_2 spare ();\n  */\n"
                f"  {PREFIX}inv_func/* gate */inv_inst ();\n"
            ),
        )

        self.assertIn(f"module {PREFIX}inv_func ", out)

    def test_missing_vendor_dependency_is_refused(self) -> None:
        with self.assertRaisesRegex(gl.GateLevelSimError, "no vendor-library block found.*ABSENT_FUNC_V"):
            self.filtered(
                f"module top ();\n {PREFIX}inv_1 u0 ();\nendmodule\n",
                inv_body=f"  {PREFIX}absent_func /* gate */ inv_inst ();\n",
            )

    def test_macro_as_vendor_instance_name(self) -> None:
        top = f"module top ();\n {PREFIX}inv_1 u0 ();\nendmodule\n"

        def inv_body(cell: str) -> str:
            return f"`define INAME u1\n  {PREFIX}{cell} `INAME ();\n`undef INAME\n"

        with self.subTest(model="present"):
            out = self.filtered(top, inv_body=inv_body("inv_func"))
            self.assertIn(f"module {PREFIX}inv_func ", out)
        with self.subTest(model="absent"):
            with self.assertRaisesRegex(gl.GateLevelSimError, "no vendor-library block found.*ABSENT_1_V"):
                self.filtered(top, inv_body=inv_body("absent_1"))

    def test_declaration_need_not_start_its_line(self) -> None:
        top = f"module top ();\n {PREFIX}inv_1 u0 ();\nendmodule\n"
        for lead in (
            f"{PREFIX}inv_func u1 (); ",
            f"{PREFIX}inv_func u1 ();",
            '(* keep = "true" *) ',
            "(* keep *)",
            "generate if (1) begin ",
            f"/* {PREFIX}absent_2 spare (); */ ",
        ):
            with self.subTest(lead=lead, model="present"):
                out = self.filtered(top, inv_body=f"  {lead}{PREFIX}buf_1 u2 ();\n")
                self.assertIn(f"module {PREFIX}buf_1 ", out)
            with self.subTest(lead=lead, model="absent"):
                with self.assertRaisesRegex(
                    gl.GateLevelSimError, "no vendor-library block found.*ABSENT_1_V"
                ):
                    self.filtered(top, inv_body=f"  {lead}{PREFIX}absent_1 u2 ();\n")

    def test_text_that_only_resembles_a_declaration_is_ignored(self) -> None:
        for text in (
            f"wire a; // {PREFIX}absent_1 spare ();",
            f"wire a; /* {PREFIX}absent_1 spare (); */",
            f'(* src = "{PREFIX}absent_1 spare ();" *) wire a;',
            f"endmodule module {PREFIX}absent_1 ((* keep *) input a);",
            f"endmodule module {PREFIX}absent_1 #(parameter WIDTH = 1) (input a);",
            f"endmodule module {PREFIX}absent_1#(parameter WIDTH = 1) (input a);",
            f"endmodule module {PREFIX}absent_1/* cell */#(parameter WIDTH = 1) (input a);",
            f"endmodule module /* cell */ automatic {PREFIX}absent_1 #(parameter WIDTH = 1) (input a);",
            f"endmodule macromodule \\{PREFIX}absent_1 #(parameter WIDTH = 1) (input a);",
        ):
            with self.subTest(text=text):
                out = self.filtered(
                    f"module top ();\n {PREFIX}inv_1 u0 ();\nendmodule\n",
                    inv_body=f"  {text}\n  {PREFIX}inv_func u1 ();\n",
                )
                self.assertIn(f"module {PREFIX}inv_func ", out)
                self.assertNotIn(f"module {PREFIX}buf_1 ", out)

    def test_parameterized_vendor_dependency(self) -> None:
        top = f"module top ();\n {PREFIX}inv_1 u0 ();\nendmodule\n"
        for declaration in (
            "#(.WIDTH(1)) u1 ();",
            '#(.WIDTH((1 + 2) * 3), .NAME(")")) u1 ();',
            "/* gate */#( 1 )/* name */u1 ();",
            "#(.NET(\\a) )) u1 ();",
            "#`WIDTHS(1) u1 ();",
            "#`WIDTH u1 ();",
            "#(1) u1 [3:0] ();",
        ):
            with self.subTest(declaration=declaration, model="present"):
                out = self.filtered(top, inv_body=f"  {PREFIX}buf_1 {declaration}\n")
                self.assertIn(f"module {PREFIX}buf_1 ", out)
            with self.subTest(declaration=declaration, model="absent"):
                with self.assertRaisesRegex(
                    gl.GateLevelSimError, "no vendor-library block found.*ABSENT_1_V"
                ):
                    self.filtered(top, inv_body=f"  {PREFIX}absent_1 {declaration}\n")
            with self.subTest(declaration=declaration, result="mapping"):
                self.assertEqual(
                    pnr_tmds_encoder.netlist_instances(
                        f"{PREFIX}inv_1 #(.WIDTH(2)) u0 (); {PREFIX}buf_1 {declaration}"
                    ),
                    {"u0": PREFIX + "inv_1", "u1": PREFIX + "buf_1"},
                )

    def test_one_guard_can_reuse_an_instance_name_in_two_modules(self) -> None:
        blocks = {
            gl.guard_for(PREFIX + "wrapper"): (
                f"module {PREFIX}wrapper ();\n  {PREFIX}inv_1 u0 ();\nendmodule\n"
                f"module helper ();\n{PREFIX}buf_1 u0 ();\nendmodule\n"
            ),
            gl.guard_for(PREFIX + "inv_1"): f"  {PREFIX}inv_func inv_inst ();\n",
            gl.guard_for(PREFIX + "inv_func"): "",
            gl.guard_for(PREFIX + "buf_1"): "",
        }

        self.assertEqual(gl.transitive_closure({PREFIX + "wrapper"}, blocks), sorted(blocks))


class IfnoneRewriteTests(unittest.TestCase):
    def test_rewrite_count_and_first_seen_dedupe(self) -> None:
        unmatched = "specify\n\t// keep \\1 this\n\t(B => Z) = (2.0,2.0);\n"
        text = (
            unmatched
            + "\tifnone\n"
            + "\t// comb arc posedge A1 --> (Z:A1)\n"
            + "\t (posedge A1 => (Z:A1)) = (1.0,1.0);\n\n"
            + "\tifnone\n"
            + "\t// comb arc negedge A1 --> (Z:A1)\n"
            + "\t (negedge A1 => (Z:A1)) = (3.0,3.0);\n\n"
            + "endspecify\n"
        )

        rewritten, count = gl.rewrite_ifnone_edge_paths(text)

        # Both arcs count, although they share one pin pair.
        self.assertEqual(count, 2)
        self.assertEqual(
            rewritten,
            unmatched
            + "\t(A1 => Z) = (1.0,1.0);\n\n"
            + "\t(A1 => Z) = (3.0,3.0);\n\n"
            + "endspecify\n",
        )
        self.assertEqual(
            gl.dedupe_module_paths(rewritten),
            unmatched + "\t(A1 => Z) = (1.0,1.0);\n\n\nendspecify\n",
        )


if __name__ == "__main__":
    unittest.main()
