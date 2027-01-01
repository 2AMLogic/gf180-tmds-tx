"""The ``crossings`` manifest block (issue #998, ``sim/harness/crossings.py``).

    python3 -m unittest sim.tests.test_crossings -v
"""

from __future__ import annotations

import unittest

from sim.harness.crossings import expand

BLOCK = {"gate": "v(g)", "ui": "v(tui)", "slots": 26, "signals": {"a": "v(vd)"}}


def _min_depth(expr: str) -> int:
    """The deepest nesting of ``min(`` calls in ``expr``."""
    stack: list[bool] = []
    depth = 0
    for i, char in enumerate(expr):
        if char == "(":
            stack.append(expr[:i].endswith("min") and not expr[:i].endswith("vecmin"))
            depth = max(depth, sum(stack))
        elif char == ")":
            stack.pop()
    return depth


class CrossingsExpandTests(unittest.TestCase):
    def test_names_are_in_dependency_order(self):
        names = list(expand(BLOCK, "tb.json"))
        self.assertEqual(names[:3], ["xthr_a", "xpp_a", "xn_a"])
        self.assertEqual(names[3:29], [f"xt{k}_a" for k in range(1, 27)])
        self.assertEqual(names[29:], ["xoff_a", "xdisp_a", "xmin_a"])

    def test_shortest_pulse_fold_stays_shallow(self):
        # ngspice's evaluation time doubles with each nested min() level.
        self.assertLessEqual(_min_depth(expand(BLOCK, "tb.json")["xmin_a"]), 5)

    def test_every_measurement_is_one_line_without_redirection(self):
        for expr in expand(BLOCK, "tb.json").values():
            self.assertNotRegex(expr, r"[<>\n]")

    def test_malformed_blocks_are_load_errors(self):
        for bad in (
            {},
            {**BLOCK, "slots": 1},
            {**BLOCK, "signals": {}},
            {**BLOCK, "gate": "v(g)*2"},
            {**BLOCK, "signals": {"a-b": "v(vd)"}},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                expand(bad, "tb.json")

    def test_an_input_that_is_not_one_probe_is_a_load_error(self):
        # Issue #2088: each of these starts with "v(" and ends with ")". A
        # slice appended to the first three binds to the last probe alone,
        # and the subtraction read 12 crossings of a differential as fewer.
        # The last two would leave the line their measurement is written on.
        for probes in ("v(outn)-v(outp)", "v(a)*v(b)", "v(v(a))", "v(a\n+b)", "v(a\r)"):
            for bad, name in (
                ({**BLOCK, "gate": probes}, "gate"),
                ({**BLOCK, "ui": probes}, "ui"),
                ({**BLOCK, "signals": {"a": "v(vd)", "b": probes}}, "b"),
            ):
                with self.subTest(probes=probes, name=name):
                    with self.assertRaises(ValueError) as refused:
                        expand(bad, "tb.json")
                    self.assertEqual(
                        str(refused.exception),
                        f"tb.json: 'crossings' {name!r} must be a node vector v(...)",
                    )

    def test_a_hierarchical_node_is_sliced_whole(self):
        node = "v(xdut.xmux.outp)"
        for block in (
            {**BLOCK, "gate": node},
            {**BLOCK, "ui": node},
            {**BLOCK, "signals": {"a": node}},
        ):
            with self.subTest(block=block):
                self.assertEqual(list(expand(block, "tb.json")), list(expand(BLOCK, "tb.json")))
        measures = expand({**BLOCK, "signals": {"a": node}}, "tb.json")
        self.assertEqual(
            measures["xn_a"],
            f"mean((abs((({node}[1,length(time)-1] gt m_xthr_a)"
            f"-({node}[0,length(time)-2] gt m_xthr_a)))"
            "*(v(g)[1,length(time)-1] gt 0.5)))*(length(time)-1)",
        )


if __name__ == "__main__":
    unittest.main()
