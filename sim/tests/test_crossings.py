"""The ``crossings`` manifest block (issue #998, ``sim/harness/crossings.py``).

    python3 -m unittest sim.tests.test_crossings -v
"""

from __future__ import annotations

import unittest

from sim.harness.crossings import SLOT_CHECK_DESCRIPTION, expand, slot_checks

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
            {**BLOCK, "check_slot": True},
            {key: value for key, value in BLOCK.items() if key != "ui"},
        ):
            for reader in (expand, slot_checks):
                with self.subTest(bad=bad, reader=reader.__name__):
                    with self.assertRaises(ValueError):
                        reader(bad, "tb.json")


class SlotChecksTests(unittest.TestCase):
    """``check_slots`` (issue #2085): the block derives each signal's
    ``xn_<tag>`` maximum from the ``slots`` its shortest pulse walks."""

    SIGNALS = {"c1": "v(vd_c1)", "c0": "v(vd_c0)", "se": "v(vd_se)"}

    def _block(self, **extra):
        return {**BLOCK, "signals": self.SIGNALS, **extra}

    def test_each_signal_is_held_to_the_slots_the_search_walks(self):
        for slots in (2, 13, 26):
            with self.subTest(slots=slots):
                checks = slot_checks(self._block(slots=slots, check_slots=True), "tb.json")
                # Block order, not sorted: the order the grader reports in.
                self.assertEqual(list(checks), ["xn_c1", "xn_c0", "xn_se"])
                description = SLOT_CHECK_DESCRIPTION.format(slots=slots)
                self.assertIn(f"walks {slots} crossings", description)
                for check in checks.values():
                    self.assertEqual(check, {"max": slots, "description": description})
                    self.assertIs(type(check["max"]), int)

    def test_every_derived_check_names_a_measurement_the_block_expands(self):
        block = self._block(check_slots=True)
        self.assertLessEqual(slot_checks(block, "tb.json").keys(), expand(block, "tb.json").keys())

    def test_the_block_declares_no_check_unless_it_opts_in(self):
        for block in (self._block(), self._block(check_slots=False)):
            with self.subTest(block=block):
                self.assertEqual(slot_checks(block, "tb.json"), {})

    def test_the_option_changes_no_measurement(self):
        plain = expand(self._block(), "tb.json")
        for value in (True, False):
            with self.subTest(check_slots=value):
                graded = expand(self._block(check_slots=value), "tb.json")
                self.assertEqual(list(graded.items()), list(plain.items()))

    def test_the_option_is_a_boolean_and_nothing_else(self):
        # 1 == True in Python, so the values are matched by type.
        for bad in (1, 0, "true", "", None, [], 26):
            for reader in (expand, slot_checks):
                with self.subTest(bad=bad, reader=reader.__name__):
                    with self.assertRaisesRegex(
                        ValueError, r"^tb\.json: 'crossings\.check_slots' must be true or false$"
                    ):
                        reader(self._block(check_slots=bad), "tb.json")


if __name__ == "__main__":
    unittest.main()
