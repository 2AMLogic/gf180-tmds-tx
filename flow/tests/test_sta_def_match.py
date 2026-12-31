#!/usr/bin/env python3
"""Tests for the encoder STA netlist-vs-DEF consistency check (issue #646).

Stdlib ``unittest``, no PDK, no ``klt``, no ``openroad`` -- run by
``python3 -m unittest discover -s flow/tests`` locally and by CI's PDK-free
``test`` job. Only ``assert_def_matches_netlist`` and the pure-text parsers
it uses are called; ``main()`` and every OpenROAD-touching helper are never
called.

The check classifies every DEF component the netlist lacks as a physical-only
cell, as a ``SOURCE TIMING`` insertion, or as unexplained layout content.
``test_sta_pnr_citation.py`` reaches it once, through the tracked netlist and
DEF, where every added component is explained and no cell carries both
markers. These tests pin the classification itself on synthetic inputs: the
precedence between the two accepted categories, the counts and sorted details
it returns, the sorted diagnostic for unexplained components, and the two
rejections that run before any component is classified.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from flow import pnr_tmds_encoder as pnr  # noqa: E402
from flow import sta_tmds_encoder as sta  # noqa: E402
from flow import synth_tmds_encoder as synth  # noqa: E402

LIB = pnr.STD_CELL_LIB

#: Three netlist instances: `(cell suffix, instance name)`.
INSTANCES = (("buf_1", "u_buf"), ("inv_1", "u_inv"), ("oai21_1", "u_oai"))

#: Added DEF components as `(name, cell suffix, properties)`.
FILL = ("FILL_0", "fill_4", " + SOURCE DIST")
ENDCAP = ("ENDCAP_0", "endcap", "")
CTS_BUFFER = ("clkbuf_0_clk", "clkbuf_16", " + SOURCE TIMING")
HOLD_CELL = ("hold_1", "dlyc_4", " + SOURCE TIMING")


def synth_netlist(*instances: tuple[str, str]) -> str:
    """A netlist with one standard-cell instance card per `(cell, name)`."""
    cards = "".join(
        f"  {LIB}__{cell} {name} (\n    .a(in),\n  );\n" for cell, name in instances
    )
    return f"module tmds_encoder (in);\n{cards}endmodule\n"


def routed_def(*components: tuple[str, str, str]) -> str:
    """A DEF whose COMPONENTS section holds `(name, cell, properties)` triples."""
    lines = "".join(
        f"    - {name} {LIB}__{cell}{properties} ;\n"
        for name, cell, properties in components
    )
    return f"COMPONENTS {len(components)} ;\n{lines}END COMPONENTS\n"


def as_components(*instances: tuple[str, str]) -> tuple[tuple[str, str, str], ...]:
    """`instances` as unchanged DEF components."""
    return tuple((name, cell, "") for cell, name in instances)


def check(netlist_text: str, def_text: str) -> tuple[int, int, int, list[str]]:
    """`assert_def_matches_netlist` on the two texts, written to a temp dir."""
    with tempfile.TemporaryDirectory() as tmp:
        netlist = Path(tmp) / "tmds_encoder.synth.v"
        netlist.write_text(netlist_text)
        routed = Path(tmp) / "tmds_encoder.def"
        routed.write_text(def_text)
        return sta.assert_def_matches_netlist(netlist, routed)


class ExtraComponentClassificationTest(unittest.TestCase):
    def test_tracked_design(self):
        instance_count, physical_only, timing_inserted, resized = (
            sta.assert_def_matches_netlist(synth.NETLIST_PATH, pnr.FINAL_DEF)
        )
        self.assertEqual(
            (instance_count, physical_only, timing_inserted), (342, 970, 27)
        )
        self.assertEqual(len(resized), 3)
        self.assertEqual(resized, sorted(resized))

    def test_def_with_no_extra_components(self):
        result = check(
            synth_netlist(*INSTANCES), routed_def(*as_components(*INSTANCES))
        )
        self.assertEqual(result, (3, 0, 0, []))

    def test_added_components_are_counted_per_category(self):
        result = check(
            synth_netlist(*INSTANCES),
            routed_def(*as_components(*INSTANCES), HOLD_CELL, FILL, CTS_BUFFER, ENDCAP),
        )
        self.assertEqual(result, (3, 2, 2, []))

    def test_physical_only_cell_stays_physical_only_under_source_timing(self):
        marked_fill = ("FILL_1", "fill_8", " + SOURCE TIMING")
        result = check(
            synth_netlist(*INSTANCES),
            routed_def(*as_components(*INSTANCES), marked_fill),
        )
        self.assertEqual(result, (3, 1, 0, []))

    def test_netlist_instance_marked_source_timing_is_not_an_insertion(self):
        resized_buf = ("u_buf", "buf_2", " + SOURCE TIMING")
        result = check(
            synth_netlist(*INSTANCES),
            routed_def(resized_buf, ("u_inv", "inv_1", ""), ("u_oai", "oai21_1", "")),
        )
        self.assertEqual(result, (3, 0, 0, [f"u_buf: {LIB}__buf_1 -> {LIB}__buf_2"]))

    def test_unexplained_components_fail_with_sorted_examples(self):
        strays = tuple((f"stray_{i}", "nand2_1", "") for i in (6, 3, 0, 9, 1, 4, 2))
        with self.assertRaises(sta.StaError) as ctx:
            check(
                synth_netlist(*INSTANCES),
                routed_def(
                    *as_components(*INSTANCES),
                    FILL,
                    *strays[:3],
                    CTS_BUFFER,
                    *strays[3:],
                ),
            )
        self.assertEqual(
            str(ctx.exception),
            "7 DEF component(s) are neither netlist instances, physical-only cells, "
            "nor SOURCE TIMING (CTS/hold-repair) insertions "
            "(e.g. ['stray_0', 'stray_1', 'stray_2', 'stray_3', 'stray_4']) "
            "-- unexplained layout content",
        )

    def test_resized_instances_are_listed_sorted(self):
        netlist = synth_netlist(
            ("oai21_1", "u_z"), ("buf_1", "u_buf"), ("oai21_1", "u_a")
        )
        routed = routed_def(
            ("u_buf", "buf_1", ""), ("u_z", "oai21_2", ""), ("u_a", "oai21_4", "")
        )
        self.assertEqual(
            check(netlist, routed),
            (
                3,
                0,
                0,
                [
                    f"u_a: {LIB}__oai21_1 -> {LIB}__oai21_4",
                    f"u_z: {LIB}__oai21_1 -> {LIB}__oai21_2",
                ],
            ),
        )


class EarlierRejectionTest(unittest.TestCase):
    """A missing or retyped instance fails before any added component is
    classified, so an unexplained component never masks it."""

    STRAY = ("stray", "nand2_1", "")

    def test_missing_netlist_instance(self):
        routed = routed_def(
            ("u_buf", "buf_1", ""), ("u_oai", "oai21_1", ""), self.STRAY
        )
        with self.assertRaises(sta.StaError) as ctx:
            check(synth_netlist(*INSTANCES), routed)
        message = str(ctx.exception)
        self.assertIn(
            "1 netlist instance(s) absent from the routed DEF (e.g. ['u_inv'])", message
        )
        self.assertIn("-- the DEF does not realize this netlist", message)

    def test_instance_with_a_different_cell_function(self):
        routed = routed_def(
            ("u_buf", "buf_1", ""),
            ("u_inv", "nand2_1", ""),
            ("u_oai", "oai21_1", ""),
            self.STRAY,
        )
        with self.assertRaises(sta.StaError) as ctx:
            check(synth_netlist(*INSTANCES), routed)
        message = str(ctx.exception)
        self.assertIn("1 instance(s) have a different cell *function*", message)
        self.assertIn(f"u_inv: {LIB}__inv_1 -> {LIB}__nand2_1", message)


if __name__ == "__main__":
    unittest.main()
