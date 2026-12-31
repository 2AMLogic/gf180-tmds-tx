#!/usr/bin/env python3
"""Tests for the serializer rate check's mux and flip-flop arc readers.

Stdlib ``unittest`` on a synthetic liberty fragment, no PDK.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from flow import serializer_rate_feasibility as srf  # noqa: E402


def _table(name: str, value: float) -> str:
    rows = ", ".join(['"%s"' % ", ".join([str(value)] * 3)] * 2)
    return (
        f'{name}(t) {{ index_1("0.01, 0.111"); index_2("0.001, 0.005, 0.015"); '
        f"values({rows}); }}"
    )


def _cell_block(ff: srf.FlipFlop, omit: str = "") -> str:
    def group(timing_type: str, tables: dict[str, float], missing: str = "") -> str:
        body = " ".join(_table(n, v) for n, v in tables.items() if n != missing)
        return (
            f'timing() {{ related_pin : "{ff.clock_pin}"; '
            f"timing_type : {timing_type}; {body} }}"
        )

    return (
        "{ "
        + group(f"{ff.edge}_edge", {"cell_rise": 2.0, "cell_fall": 1.5})
        + group(f"{ff.edge}_edge", {"cell_rise": 1.0, "cell_fall": 1.2}, omit)
        + group(f"setup_{ff.edge}", {"rise_constraint": 0.2, "fall_constraint": 0.3})
        + group(f"setup_{ff.edge}", {"rise_constraint": 0.4, "fall_constraint": 0.7}, omit)
        + " }"
    )


class MuxArcTests(unittest.TestCase):
    def test_reads_first_matching_timing_group(self):
        def group(kind: str, pin: str, select: int, delay: float) -> str:
            return (
                f"""{kind}() {{ related_pin : "{pin}"; sdf_cond : "I1===1'b{select}"; """
                + _table("cell_fall", delay)
                + " }"
            )

        text = (
            f"cell({srf._MUX_CELL}) {{ "
            + group("internal_power", "I0", 0, 9.0)
            + group("timing", "I1", 0, 8.0)
            + group("timing", "I0", 1, 7.0)
            + group("timing", "I0", 0, 2.0)
            + group("timing", "I0", 0, 3.0)
            + " }"
        )
        self.assertEqual(srf.mux2_i0_to_z_fall_ns(text), 2.0)


class IndexTests(unittest.TestCase):
    def test_reads_only_the_first_quoted_row(self):
        block = 'index_1("0.01, 0.111", "unused"); index_2("0.001, 0.005, 0.015");'
        self.assertEqual(srf._parse_index(block, "index_1"), [0.01, 0.111])
        self.assertEqual(srf._parse_index(block, "index_2"), [0.001, 0.005, 0.015])

    def test_requires_a_complete_index_group(self):
        for block in ("", 'index_1("0.111"'):
            with self.subTest(block=block), self.assertRaisesRegex(
                srf.FeasibilityError, r"no index_1\(\.\.\.\) group found"
            ):
                srf._parse_index(block, "index_1")


class FlipFlopArcTests(unittest.TestCase):
    def test_reads_the_worst_of_each_pair_for_both_edges(self):
        for ff in (srf.RISING_FF, srf.FALLING_FF):
            with self.subTest(cell=ff.cell):
                block = _cell_block(ff)
                self.assertEqual(srf.dff_clk_to_q_ns(block, ff)[0], 2.0)
                self.assertEqual(srf.dff_setup_ns(block, ff)[0], 0.7)

    def test_a_missing_table_is_a_hard_failure(self):
        for ff in (srf.RISING_FF, srf.FALLING_FF):
            for omit, read in (
                ("cell_rise", srf.dff_clk_to_q_ns),
                ("cell_fall", srf.dff_clk_to_q_ns),
                ("rise_constraint", srf.dff_setup_ns),
                ("fall_constraint", srf.dff_setup_ns),
            ):
                with self.subTest(cell=ff.cell, omit=omit):
                    with self.assertRaises(srf.FeasibilityError):
                        read(_cell_block(ff, omit), ff)

class MarginTests(unittest.TestCase):
    def test_margin_is_rounded_before_the_strict_pass_test(self):
        for offset_ns, shown, passed in (
            (0.0, "+0.0000 ns (+0.0 %)  FAIL", False),
            (0.00004, "+0.0000 ns (+0.0 %)  FAIL", False),
            (0.0001, "+0.0001 ns (+0.0 %)  PASS", True),
        ):
            with self.subTest(offset_ns=offset_ns):
                self.assertEqual(
                    srf._margin(4.0 + offset_ns, 4.0),
                    (f"{4.0 + offset_ns:.4f} ns  margin={shown}", passed),
                )


if __name__ == "__main__":
    unittest.main()
