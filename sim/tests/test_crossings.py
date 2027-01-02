"""The ``crossings`` and ``input_pairs`` manifest blocks (issues #998, #2086;
``sim/harness/crossings.py``).

    python3 -m unittest sim.tests.test_crossings -v

Two kinds of test:

* **Expansion** (no ngspice): what each block turns into, what the loader
  does with it, and what the two standard-cell final-mux benches declare.
* **Arithmetic** (needs ``ngspice``; skipped without it, no PDK either way):
  pad crossings on synthetic samples and input skew on programmed pulses.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

SIM_DIR = Path(__file__).resolve().parents[1]
if str(SIM_DIR) not in sys.path:
    sys.path.insert(0, str(SIM_DIR))
TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from _harness_fixtures import load_testbench, make_point, make_temp_dir  # noqa: E402
from harness import klt_envelope as klt  # noqa: E402
from harness import runner as runner_mod  # noqa: E402
from harness.crossings import (  # noqa: E402
    SLOT_CHECK_DESCRIPTION,
    expand,
    expand_input_pairs,
    slot_checks,
)
from harness.report import evaluate_results  # noqa: E402
from harness.testbench import load as load_tb  # noqa: E402

BLOCK = {"gate": "v(g)", "ui": "v(tui)", "slots": 26, "signals": {"a": "v(vd)"}}

PAIRS = {
    "gate": "v(gin)",
    "supply": "v(vdd)",
    "pairs": {
        "d0": {"p": "v(d0p_c1)", "n": "v(d0n_c1)"},
        "ck": {"p": "v(ckp_c1)", "n": "v(ckn_c1)"},
    },
}

#: What ``sim/final-mux-stdcell/testbench/tb.json`` spelled out for its ``d0``
#: pair and that pair's P leg before the block existed, copied verbatim from
#: ``main`` at ``ce0c6e77``. The recorded evidence of both standard-cell
#: benches was measured with these formulas.
REFERENCE = {
    "vhi_d0p": (
        "vecmax(v(d0p_c1)*(v(gin) gt 0.5)-100*(1-(v(gin) gt 0.5)))"
    ),
    "vlo_d0p": (
        "vecmin(v(d0p_c1)*(v(gin) gt 0.5)+100*(1-(v(gin) gt 0.5)))"
    ),
    "nr_d0p": (
        "mean((((v(d0p_c1)[1,length(time)-1] gt (0.5*vecmax(v(vdd))))-(v(d0p_c1)[0,length(time)-"
        "2] gt (0.5*vecmax(v(vdd))))) gt 0.5)*(v(gin)[1,length(time)-1] gt 0.5))*(length(time)-1)"
    ),
    "nf_d0p": (
        "mean((((v(d0p_c1)[1,length(time)-1] gt (0.5*vecmax(v(vdd))))-(v(d0p_c1)[0,length(time)-"
        "2] gt (0.5*vecmax(v(vdd))))) lt -0.5)*(v(gin)[1,length(time)-1] gt 0.5))*(length(time)-1)"
    ),
    "tr_d0p": (
        "integ((v(d0p_c1) gt 0.1*vecmax(v(vdd)))*(v(d0p_c1) lt 0.9*vecmax(v(vdd)))*(v(gin) gt 0.5)*"
        "(deriv(v(d0p_c1)) gt 0))[length(time)-1]/m_nr_d0p"
    ),
    "tf_d0p": (
        "integ((v(d0p_c1) gt 0.1*vecmax(v(vdd)))*(v(d0p_c1) lt 0.9*vecmax(v(vdd)))*(v(gin) gt 0.5)*"
        "(deriv(v(d0p_c1)) lt 0))[length(time)-1]/m_nf_d0p"
    ),
    "skr_d0": (
        "mean((time[0,length(time)-2]+((0.5*vecmax(v(vdd)))-v(d0p_c1)[0,length(time)-2])*"
        "(time[1,length(time)-1]-time[0,length(time)-2])/((v(d0p_c1)[1,length(time)-1]-v(d0p_c1)"
        "[0,length(time)-2])*abs(((v(d0p_c1)[1,length(time)-1] gt (0.5*vecmax(v(vdd))))-(v(d0p_c1)"
        "[0,length(time)-2] gt (0.5*vecmax(v(vdd))))))+(1-abs(((v(d0p_c1)[1,length(time)-1] gt (0.5*"
        "vecmax(v(vdd))))-(v(d0p_c1)[0,length(time)-2] gt (0.5*vecmax(v(vdd)))))))))*((((v(d0p_c1)"
        "[1,length(time)-1] gt (0.5*vecmax(v(vdd))))-(v(d0p_c1)[0,length(time)-2] gt (0.5*"
        "vecmax(v(vdd))))) gt 0.5)*(v(gin)[1,length(time)-1] gt 0.5)))/mean(((((v(d0p_c1)"
        "[1,length(time)-1] gt (0.5*vecmax(v(vdd))))-(v(d0p_c1)[0,length(time)-2] gt (0.5*"
        "vecmax(v(vdd))))) gt 0.5)*(v(gin)[1,length(time)-1] gt 0.5)))-mean((time[0,length(time)-2]+"
        "((0.5*vecmax(v(vdd)))-v(d0n_c1)[0,length(time)-2])*(time[1,length(time)-1]-"
        "time[0,length(time)-2])/((v(d0n_c1)[1,length(time)-1]-v(d0n_c1)[0,length(time)-2])*"
        "abs(((v(d0n_c1)[1,length(time)-1] gt (0.5*vecmax(v(vdd))))-(v(d0n_c1)[0,length(time)-"
        "2] gt (0.5*vecmax(v(vdd))))))+(1-abs(((v(d0n_c1)[1,length(time)-1] gt (0.5*vecmax(v(vdd))))-"
        "(v(d0n_c1)[0,length(time)-2] gt (0.5*vecmax(v(vdd)))))))))*((((v(d0n_c1)[1,length(time)-"
        "1] gt (0.5*vecmax(v(vdd))))-(v(d0n_c1)[0,length(time)-2] gt (0.5*vecmax(v(vdd))))) lt -0.5)*"
        "(v(gin)[1,length(time)-1] gt 0.5)))/mean(((((v(d0n_c1)[1,length(time)-1] gt (0.5*"
        "vecmax(v(vdd))))-(v(d0n_c1)[0,length(time)-2] gt (0.5*vecmax(v(vdd))))) lt -0.5)*(v(gin)"
        "[1,length(time)-1] gt 0.5)))"
    ),
    "skf_d0": (
        "mean((time[0,length(time)-2]+((0.5*vecmax(v(vdd)))-v(d0p_c1)[0,length(time)-2])*"
        "(time[1,length(time)-1]-time[0,length(time)-2])/((v(d0p_c1)[1,length(time)-1]-v(d0p_c1)"
        "[0,length(time)-2])*abs(((v(d0p_c1)[1,length(time)-1] gt (0.5*vecmax(v(vdd))))-(v(d0p_c1)"
        "[0,length(time)-2] gt (0.5*vecmax(v(vdd))))))+(1-abs(((v(d0p_c1)[1,length(time)-1] gt (0.5*"
        "vecmax(v(vdd))))-(v(d0p_c1)[0,length(time)-2] gt (0.5*vecmax(v(vdd)))))))))*((((v(d0p_c1)"
        "[1,length(time)-1] gt (0.5*vecmax(v(vdd))))-(v(d0p_c1)[0,length(time)-2] gt (0.5*"
        "vecmax(v(vdd))))) lt -0.5)*(v(gin)[1,length(time)-1] gt 0.5)))/mean(((((v(d0p_c1)"
        "[1,length(time)-1] gt (0.5*vecmax(v(vdd))))-(v(d0p_c1)[0,length(time)-2] gt (0.5*"
        "vecmax(v(vdd))))) lt -0.5)*(v(gin)[1,length(time)-1] gt 0.5)))-mean((time[0,length(time)-2]+"
        "((0.5*vecmax(v(vdd)))-v(d0n_c1)[0,length(time)-2])*(time[1,length(time)-1]-"
        "time[0,length(time)-2])/((v(d0n_c1)[1,length(time)-1]-v(d0n_c1)[0,length(time)-2])*"
        "abs(((v(d0n_c1)[1,length(time)-1] gt (0.5*vecmax(v(vdd))))-(v(d0n_c1)[0,length(time)-"
        "2] gt (0.5*vecmax(v(vdd))))))+(1-abs(((v(d0n_c1)[1,length(time)-1] gt (0.5*vecmax(v(vdd))))-"
        "(v(d0n_c1)[0,length(time)-2] gt (0.5*vecmax(v(vdd)))))))))*((((v(d0n_c1)[1,length(time)-"
        "1] gt (0.5*vecmax(v(vdd))))-(v(d0n_c1)[0,length(time)-2] gt (0.5*vecmax(v(vdd))))) gt 0.5)*"
        "(v(gin)[1,length(time)-1] gt 0.5)))/mean(((((v(d0n_c1)[1,length(time)-1] gt (0.5*"
        "vecmax(v(vdd))))-(v(d0n_c1)[0,length(time)-2] gt (0.5*vecmax(v(vdd))))) gt 0.5)*(v(gin)"
        "[1,length(time)-1] gt 0.5)))"
    ),
}
LEG_NAMES = ("vhi", "vlo", "nr", "nf", "tr", "tf")
PROBE = re.compile(r"v\([^()]*\)")


def _reference(name: str, p: str, n: str) -> str:
    """The reference formula ``name`` for a pair probed at ``p`` and ``n``."""
    return REFERENCE[name].replace("v(d0p_c1)", p).replace("v(d0n_c1)", n)


def _pairs(**changes) -> dict:
    return {**PAIRS, **changes}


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

    def test_each_slot_interpolates_once_without_searching_past_the_previous_time(self):
        measures = expand(BLOCK, "tb.json")
        for k in range(1, BLOCK["slots"] + 1):
            expr = measures[f"xt{k}_a"]
            self.assertNotRegex(expr, r"m_xt\d+_")
            self.assertEqual(expr.count("time[1,length(time)-1]"), 1)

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
        a, b = f"{node}[0,length(time)-2]", f"{node}[1,length(time)-1]"
        self.assertEqual(
            measures["xn_a"],
            f"mean(((({a} lt m_xthr_a)*({b} ge m_xthr_a)"
            f"+({a} gt m_xthr_a)*({b} le m_xthr_a))"
            "*(v(g)[1,length(time)-1] gt 0.5)))*(length(time)-1)",
        )

    def test_the_input_pairs_rule_does_not_narrow_this_block(self):
        # ``input_pairs`` takes one node's voltage only. This block takes any
        # single group, and whether it should go on taking ``v(a,b)`` is open
        # in issue #1957, so the two blocks' rules stay separate.
        for probe in ("v(a,b)", "v(a b)", "v( a )"):
            for block in (
                {**BLOCK, "gate": probe},
                {**BLOCK, "ui": probe},
                {**BLOCK, "signals": {"a": probe}},
            ):
                with self.subTest(block=block):
                    self.assertEqual(
                        list(expand(block, "tb.json")), list(expand(BLOCK, "tb.json"))
                    )
            with self.subTest(input_pairs=probe), self.assertRaises(ValueError):
                expand_input_pairs(_pairs(gate=probe), "tb.json")


@unittest.skipUnless(shutil.which("ngspice"), "ngspice is not installed")
class CrossingsArithmeticTests(unittest.TestCase):
    def check_crossings(self, samples, times, *, gate=None, slots=4):
        """One sample per 1 ns UI. Check every slot against the expected times in UI."""
        manifest = {
            "netlist": "frag.spice",
            "measure": {"samples": "length(time)"},
            "crossings": {**BLOCK, "slots": slots, "check_slots": True},
        }
        tb = load_testbench(self, manifest)
        if gate is None:
            gate = [1] * len(samples)
        deck = [
            "Synthetic pad crossings", ".control", "set numdgt=15",
            f"let time = vector({len(samples)})*1n", "let v(tui) = 1",
            "compose v(g) values " + " ".join(map(str, gate)),
            "compose v(vd) values " + " ".join(f"({v})" for v in samples),
            *runner_mod._control_commands(tb).measure,
            "quit", ".endc", ".end",
        ]
        run = subprocess.run(
            ["ngspice", "-n", "-b"], input="\n".join(deck) + "\n",
            capture_output=True, text=True, check=True, timeout=30,
        )
        m = runner_mod.parse_measurements(run.stdout)
        self.assertEqual(m.keys(), tb.measure.keys(), run.stdout + run.stderr)
        self.assertEqual(m["samples"], len(samples))
        self.assertAlmostEqual(m["xn_a"], len(times))
        # Grade the full arrival count, even when the last arrival has no slot.
        result = runner_mod.PointResult(point=make_point(), status="ok", measurements=m)
        verdict = evaluate_results(tb, [result])
        self.assertEqual(verdict["status"], "fail" if len(times) > slots else "pass")
        for k in range(1, slots + 1):
            if k <= len(times):
                self.assertAlmostEqual(m[f"xt{k}_a"] * 1e9, times[k - 1])
            else:
                self.assertGreaterEqual(m[f"xt{k}_a"], 1)
        stored = times[:slots]
        if len(stored) >= 2:
            self.assertAlmostEqual(m["xmin_a"], min(b - a for a, b in zip(stored, stored[1:])))
        else:
            # Two consecutive missing slots give the one-second sentinel.
            self.assertAlmostEqual(m["xmin_a"] * 1e-9, 1)
        return m

    def test_touch_counts_on_arrival_in_either_polarity(self):
        for sign in (1, -1):
            samples = [sign * v for v in (-0.5, 0, -0.5, 0.5, 0.5, 0.5, -0.5)]
            for slots in (2, 3, 4):
                with self.subTest(sign=sign, slots=slots):
                    m = self.check_crossings(samples, [1, 2.5, 5.5], slots=slots)
                    self.assertAlmostEqual(m["xoff_a"], 0)
                    self.assertAlmostEqual(m["xdisp_a"], 0.5)

    def test_plateau_counts_only_its_first_sample(self):
        self.check_crossings([5, 3, 3, 3, 5, 1, 3, 3, 1], [1, 4.5, 6])

    def test_gate_selects_the_completing_sample_at_both_boundaries(self):
        # Touches at 1 and 5 UI and the final high sample are outside the window.
        m = self.check_crossings([-1, 0, -1, 1, -1, 0, 2], [2.5, 3.5], gate=[0, 0, 0, 1, 1, 0, 0])
        self.assertAlmostEqual(m["xdisp_a"], 0)
        self.check_crossings([2, 0, 2, 0, -2, 0, -2], [3], gate=[0, 0, 1, 1, 1, 0, 0])

    def test_flat_signal_leaves_all_slots_empty(self):
        self.check_crossings([2, 2, 2, 2], [])

    def test_non_crossing_pairs_cannot_extrapolate_before_an_earlier_crossing(self):
        m = self.check_crossings([-4, 4, 4, 2, 3, -1, -4], [0.5, 4.75])
        self.assertAlmostEqual(m["xdisp_a"], 0.25)

    def test_overflow_affects_count_and_displacement_but_not_shortest_pulse(self):
        m = self.check_crossings([-1, 1, 1, 1, -1, 0, -1], [0.5, 3.5, 5], slots=2)
        self.assertAlmostEqual(m["xdisp_a"], 0.5)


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


class InputPairsExpandTests(unittest.TestCase):
    def test_a_pair_expands_to_its_two_skews(self):
        self.assertEqual(
            list(expand_input_pairs(PAIRS, "tb.json")),
            ["skr_d0", "skf_d0", "skr_ck", "skf_ck"],
        )

    def test_per_leg_figures_come_first_and_each_edge_time_follows_its_count(self):
        names = list(expand_input_pairs(_pairs(per_leg=True), "tb.json"))
        legs = [f"{name}_{leg}" for leg in ("d0p", "d0n", "ckp", "ckn") for name in LEG_NAMES]
        self.assertEqual(names, [*legs, "skr_d0", "skf_d0", "skr_ck", "skf_ck"])
        measures = expand_input_pairs(_pairs(per_leg=True), "tb.json")
        for leg in ("d0p", "d0n", "ckp", "ckn"):
            self.assertTrue(measures[f"tr_{leg}"].endswith(f"/m_nr_{leg}"))
            self.assertTrue(measures[f"tf_{leg}"].endswith(f"/m_nf_{leg}"))

    def test_per_leg_false_is_the_default(self):
        self.assertEqual(
            expand_input_pairs(_pairs(per_leg=False), "tb.json"),
            expand_input_pairs(PAIRS, "tb.json"),
        )

    def test_formulas_are_the_ones_the_manifests_spelled_out(self):
        measures = expand_input_pairs(_pairs(per_leg=True), "tb.json")
        for name in ("skr_d0", "skf_d0", *(f"{leg}_d0p" for leg in LEG_NAMES)):
            with self.subTest(name):
                self.assertEqual(measures[name], REFERENCE[name])
        for pair, (p, n) in (("d0", ("v(d0p_c1)", "v(d0n_c1)")), ("ck", ("v(ckp_c1)", "v(ckn_c1)"))):
            for skew in ("skr", "skf"):
                with self.subTest(pair=pair, skew=skew):
                    self.assertEqual(measures[f"{skew}_{pair}"], _reference(f"{skew}_d0", p, n))
            for leg, probe in ((f"{pair}p", p), (f"{pair}n", n)):
                for name in LEG_NAMES:
                    with self.subTest(leg=leg, name=name):
                        expected = REFERENCE[f"{name}_d0p"].replace("v(d0p_c1)", probe)
                        self.assertEqual(
                            measures[f"{name}_{leg}"], expected.replace("_d0p", f"_{leg}")
                        )

    def test_rising_skew_takes_the_n_fall_from_the_p_rise_and_falling_the_reverse(self):
        measures = expand_input_pairs(PAIRS, "tb.json")
        for name, p_edge, n_edge in (("skr_d0", "gt 0.5", "lt -0.5"), ("skf_d0", "lt -0.5", "gt 0.5")):
            with self.subTest(name):
                p_mean, n_mean = measures[name].split(")))-mean(")
                self.assertEqual(set(PROBE.findall(p_mean)), {"v(d0p_c1)", "v(vdd)", "v(gin)"})
                self.assertEqual(set(PROBE.findall(n_mean)), {"v(d0n_c1)", "v(vdd)", "v(gin)"})
                self.assertIn(f") {p_edge})*(v(gin)", p_mean)
                self.assertNotIn(f") {n_edge})*(v(gin)", p_mean)
                self.assertIn(f") {n_edge})*(v(gin)", n_mean)
                self.assertNotIn(f") {p_edge})*(v(gin)", n_mean)

    def test_the_threshold_is_half_the_supply(self):
        half = "(0.5*vecmax(v(vdd)))"
        for name, expr in expand_input_pairs(PAIRS, "tb.json").items():
            with self.subTest(name):
                # Every level a sample is compared with, and the level both
                # interpolations solve for.
                self.assertGreater(expr.count(f" gt {half}"), 0)
                self.assertEqual(expr.count(" gt ("), expr.count(f" gt {half}"))
                self.assertEqual(expr.count(f"+({half}-"), 2)

    def test_a_measurement_reads_no_node_outside_its_own_pair(self):
        """The copying mistake the block rules out: a formula for one pair
        that reads a leg of another."""
        measures = expand_input_pairs(_pairs(per_leg=True), "tb.json")
        shared = {"v(gin)", "v(vdd)"}
        for tag, pair in PAIRS["pairs"].items():
            for skew in ("skr", "skf"):
                self.assertEqual(
                    set(PROBE.findall(measures[f"{skew}_{tag}"])), shared | set(pair.values())
                )
            for leg, probe in pair.items():
                for name in LEG_NAMES:
                    self.assertEqual(
                        set(PROBE.findall(measures[f"{name}_{tag}{leg}"])) - shared, {probe}
                    )

    def test_every_measurement_is_one_line_without_redirection(self):
        for expr in expand_input_pairs(_pairs(per_leg=True), "tb.json").values():
            self.assertNotRegex(expr, r"[<>\n]")
            self.assertFalse(runner_mod._is_raw_meas_expr(expr))

    def test_malformed_blocks_are_load_errors(self):
        d0, ck = PAIRS["pairs"]["d0"], PAIRS["pairs"]["ck"]
        for why, bad in (
            ("not an object", ["v(gin)", "v(vdd)"]),
            ("empty", {}),
            ("no gate", {k: v for k, v in PAIRS.items() if k != "gate"}),
            ("no supply", {k: v for k, v in PAIRS.items() if k != "supply"}),
            ("no pairs", {k: v for k, v in PAIRS.items() if k != "pairs"}),
            ("unknown key", _pairs(threshold=0.5)),
            ("misspelled option", _pairs(per_legs=True)),
            ("per_leg as a string", _pairs(per_leg="true")),
            ("per_leg as a number", _pairs(per_leg=1)),
            ("pairs empty", _pairs(pairs={})),
            ("pairs as a list", _pairs(pairs=[d0])),
            ("tag with a hyphen", _pairs(pairs={"d-0": d0})),
            ("empty tag", _pairs(pairs={"": d0})),
            ("pair as a list", _pairs(pairs={"d0": ["v(d0p_c1)", "v(d0n_c1)"]})),
            ("pair as one probe", _pairs(pairs={"d0": "v(d0p_c1)"})),
            ("pair without its n leg", _pairs(pairs={"d0": {"p": "v(d0p_c1)"}})),
            ("pair with a third leg", _pairs(pairs={"d0": {**d0, "ref": "v(vref)"}})),
            ("pair with upper-case legs", _pairs(pairs={"d0": {"P": "v(d0p_c1)", "N": "v(d0n_c1)"}})),
            ("gate as an expression", _pairs(gate="v(gin)*2")),
            ("supply as a number", _pairs(supply=3.3)),
            ("leg as a two-node probe", _pairs(pairs={"d0": {**d0, "n": "v(d0n_c1,0)"}})),
            ("leg as a difference", _pairs(pairs={"d0": {**d0, "n": "v(d0n_c1)-v(ref)"}})),
            ("leg as a current", _pairs(pairs={"d0": {**d0, "n": "i(vd0n)"}})),
            ("leg as a bare node", _pairs(pairs={"d0": {**d0, "n": "d0n_c1"}})),
            ("leg with no node", _pairs(pairs={"d0": {**d0, "n": "v()"}})),
            ("leg padded with a space", _pairs(pairs={"d0": {**d0, "n": " v(d0n_c1)"}})),
            ("leg holding a second line", _pairs(pairs={"d0": {**d0, "n": "v(d0n_c1)\nquit"}})),
            ("leg as null", _pairs(pairs={"d0": {**d0, "n": None}})),
        ):
            with self.subTest(why), self.assertRaisesRegex(ValueError, r"tb\.json: 'input_pairs"):
                expand_input_pairs(bad, "tb.json")
        self.assertEqual(len(expand_input_pairs(_pairs(pairs={"d0": d0, "ck": ck}), "tb.json")), 4)

    def test_a_node_named_twice_is_a_load_error(self):
        d0, ck = PAIRS["pairs"]["d0"], PAIRS["pairs"]["ck"]
        for why, bad, first, second in (
            (
                "one pair reads another pair's P leg",
                _pairs(pairs={"d0": d0, "ck": {**ck, "p": "v(d0p_c1)"}}),
                "pairs.ck.p",
                "pairs.d0.p",
            ),
            (
                "one pair reads another pair's N leg as its P leg",
                _pairs(pairs={"d0": d0, "ck": {**ck, "p": "v(d0n_c1)"}}),
                "pairs.ck.p",
                "pairs.d0.n",
            ),
            (
                "both legs of a pair are one node",
                _pairs(pairs={"d0": {"p": "v(d0p_c1)", "n": "v(d0p_c1)"}}),
                "pairs.d0.n",
                "pairs.d0.p",
            ),
            (
                "the same node in another letter case",
                _pairs(pairs={"d0": d0, "ck": {**ck, "n": "v(D0N_C1)"}}),
                "pairs.ck.n",
                "pairs.d0.n",
            ),
            ("a leg is the gate", _pairs(pairs={"d0": {**d0, "n": "v(gin)"}}), "pairs.d0.n", "gate"),
            ("a leg is the supply", _pairs(pairs={"d0": {**d0, "p": "v(vdd)"}}), "pairs.d0.p", "supply"),
            ("the gate is the supply", _pairs(gate="v(vdd)"), "supply", "gate"),
        ):
            with self.subTest(why), self.assertRaises(ValueError) as refused:
                expand_input_pairs(bad, "tb.json")
            self.assertIn(
                f"'input_pairs.{first}' and 'input_pairs.{second}' both name",
                str(refused.exception),
            )

    def test_legs_are_expanded_p_then_n_however_the_pair_is_written(self):
        swapped = _pairs(pairs={"d0": {"n": "v(d0n_c1)", "p": "v(d0p_c1)"}})
        direct = _pairs(pairs={"d0": PAIRS["pairs"]["d0"]})
        for per_leg in (False, True):
            self.assertEqual(
                list(expand_input_pairs({**swapped, "per_leg": per_leg}, "tb.json").items()),
                list(expand_input_pairs({**direct, "per_leg": per_leg}, "tb.json").items()),
            )


class InputPairsLoaderTests(unittest.TestCase):
    MANIFEST = {
        "netlist": "frag.spice",
        "input_pairs": {**PAIRS, "per_leg": True},
        "measure": {"swse_c1": "vecmax(v(outp_c1))-vecmin(v(outp_c1))"},
        "crossings": {**BLOCK, "slots": 2},
    }

    def test_expanded_measurements_precede_the_manifest_s_own_and_crossings_follow(self):
        tb = load_testbench(self, self.MANIFEST)
        pairs = expand_input_pairs(self.MANIFEST["input_pairs"], "tb.json")
        crossings = expand(self.MANIFEST["crossings"], "tb.json")
        self.assertEqual(
            list(tb.measure.items()),
            [*pairs.items(), *self.MANIFEST["measure"].items(), *crossings.items()],
        )

    def test_the_block_follows_a_transitions_block(self):
        transitions = {
            "levels": {"b0": "v(glv0)", "b1": "v(glv1)"},
            "edges": {"rise": {"window": "v(grise)", "from": "b0", "to": "b1"}},
            "signals": {"y": "v(y)"},
        }
        tb = load_testbench(self, {**self.MANIFEST, "transitions": transitions})
        names = list(tb.measure)
        self.assertLess(names.index("xbrk_y"), names.index("vhi_d0p"))
        self.assertLess(names.index("skf_ck"), names.index("swse_c1"))

    def test_measure_may_not_redefine_an_expanded_name(self):
        for name in ("skr_d0", "skf_ck", "nr_d0p", "tf_ckn"):
            manifest = {**self.MANIFEST, "measure": {**self.MANIFEST["measure"], name: "1e-10"}}
            with self.subTest(name), self.assertRaisesRegex(
                ValueError, rf"\['{name}'\] are also expanded by the 'input_pairs' block"
            ):
                load_testbench(self, manifest)

    def test_a_name_the_block_does_not_expand_stays_the_manifest_s(self):
        """Without ``per_leg`` the leg names are not taken."""
        manifest = {
            **self.MANIFEST,
            "input_pairs": PAIRS,
            "measure": {**self.MANIFEST["measure"], "nr_d0p": "1"},
        }
        self.assertEqual(load_testbench(self, manifest).measure["nr_d0p"], "1")

    def test_a_malformed_block_fails_the_load(self):
        manifest = {**self.MANIFEST, "input_pairs": _pairs(pairs={})}
        with self.assertRaisesRegex(ValueError, r"tb\.json: 'input_pairs\.pairs'"):
            load_testbench(self, manifest)

    def test_a_pair_reading_another_pair_s_probe_fails_the_load(self):
        """Issue #2086's reproduction, as a manifest can now spell it: the
        ``ck`` pair's P leg names the ``d0`` pair's."""
        pairs = {**PAIRS["pairs"], "ck": {**PAIRS["pairs"]["ck"], "p": "v(d0p_c1)"}}
        with self.assertRaisesRegex(ValueError, r"both name v\(d0p_c1\)"):
            load_testbench(self, {**self.MANIFEST, "input_pairs": _pairs(pairs=pairs)})

    def test_a_pair_or_a_leg_written_twice_fails_the_load(self):
        """``json`` keeps the last of two members with one key, so a pair
        written twice would lose its first probes without a sign. The loader
        refuses a repeated key in any object (issue #2031)."""
        text = json.dumps(self.MANIFEST)
        d0 = json.dumps(PAIRS["pairs"]["d0"])
        for why, repeated in (
            ("tag", text.replace(f'"d0": {d0}', f'"d0": {d0}, "d0": {{"p": "v(x)", "n": "v(y)"}}')),
            ("leg", text.replace('"p": "v(d0p_c1)"', '"p": "v(d0p_c1)", "p": "v(x)"')),
        ):
            self.assertNotEqual(repeated, text)
            with self.subTest(why), self.assertRaisesRegex(ValueError, "repeats key '(d0|p)'"):
                load_testbench(self, repeated)

    def test_control_block_saves_each_probe_and_declares_a_count_before_its_edge_time(self):
        tb = load_testbench(self, self.MANIFEST)
        commands = runner_mod._control_commands(tb)
        saved = commands.save[0].split()[1:]
        self.assertEqual(len(saved), len(set(saved)))
        self.assertLessEqual(
            {"v(gin)", "v(vdd)", "v(d0p_c1)", "v(d0n_c1)", "v(ckp_c1)", "v(ckn_c1)"}, set(saved)
        )
        lines = [line.strip() for line in commands.measure]
        for leg in ("d0p", "d0n", "ckp", "ckn"):
            for edge in ("r", "f"):
                count = next(i for i, line in enumerate(lines) if line.startswith(f"let m_n{edge}_{leg} ="))
                time = next(i for i, line in enumerate(lines) if line.startswith(f"let m_t{edge}_{leg} ="))
                self.assertLess(count, time)
        self.assertIn("print m_skr_d0", lines)

    def test_klt_sim_gets_every_expanded_measurement_as_an_expr(self):
        tb = load_testbench(self, self.MANIFEST)
        entries = {entry["name"]: entry for entry in klt.translate_measurements(tb)}
        for name in expand_input_pairs(self.MANIFEST["input_pairs"], "tb.json"):
            self.assertIn("expr", entries[name], name)
            self.assertNotIn("m_", entries[name]["expr"], name)
        self.assertTrue(entries["tr_d0p"]["expr"].endswith("/nr_d0p"))

    def test_slot_limit_applies_only_to_pad_counts_in_the_request(self):
        manifest = {
            **self.MANIFEST,
            "crossings": {**self.MANIFEST["crossings"], "check_slots": True},
            "checks": {"xn_a": {"min": 1}, "nr_d0p": {"min": 3}},
        }
        tb = load_testbench(self, manifest)
        limits = {
            entry["name"]: entry["limits"]
            for entry in klt.request_measurements(tb)
            if "limits" in entry
        }
        self.assertEqual(limits, {"xn_a": {"min": 1, "max": 2}, "nr_d0p": {"min": 3}})


class StdcellBenchTests(unittest.TestCase):
    """What the two standard-cell final-mux benches declare."""

    @classmethod
    def setUpClass(cls):
        cls.manifests = {}
        cls.tbs = {}
        for slug in ("final-mux-stdcell", "final-mux-stdcell-skew"):
            path = SIM_DIR / slug / "testbench" / "tb.json"
            cls.manifests[slug] = json.loads(path.read_text(encoding="utf-8"))
            cls.tbs[slug] = load_tb(path)

    def test_each_pair_is_declared_once_and_measured_with_the_reference_formulas(self):
        for slug, manifest in self.manifests.items():
            block = manifest["input_pairs"]
            self.assertEqual((block["gate"], block["supply"]), ("v(gin)", "v(vdd)"))
            measure = self.tbs[slug].measure
            for tag, pair in block["pairs"].items():
                for skew in ("skr", "skf"):
                    with self.subTest(slug, measure=f"{skew}_{tag}"):
                        self.assertEqual(
                            measure[f"{skew}_{tag}"], _reference(f"{skew}_d0", pair["p"], pair["n"])
                        )
            # No skew is left spelled out beside the block.
            self.assertFalse([name for name in manifest["measure"] if name.startswith(("skr_", "skf_"))])

    def test_each_pair_probes_the_two_legs_of_its_own_copy(self):
        """The fragments name a mux input ``<pair><leg>_<copy>``. The main
        bench measures its three pairs on the 1 pF copy; the skew bench's
        tag is the copy, and starts with the pair that copy skews."""
        main = self.manifests["final-mux-stdcell"]["input_pairs"]["pairs"]
        self.assertEqual(list(main), ["d0", "d1", "ck"])
        for tag, pair in main.items():
            self.assertEqual(pair, {"p": f"v({tag}p_c1)", "n": f"v({tag}n_c1)"})
        skew = self.manifests["final-mux-stdcell-skew"]["input_pairs"]["pairs"]
        self.assertEqual({tag[:2] for tag in skew}, {"ck", "d0"})
        for tag, pair in skew.items():
            with self.subTest(tag):
                self.assertEqual(pair, {"p": f"v({tag[:2]}p_{tag})", "n": f"v({tag[:2]}n_{tag})"})
        # One copy per pad crossing signal, and a skew for each.
        self.assertEqual(list(skew), list(self.manifests["final-mux-stdcell-skew"]["crossings"]["signals"]))

    def test_every_probe_is_a_node_of_the_bench_s_fragment(self):
        for slug, manifest in self.manifests.items():
            fragment = self.tbs[slug].netlist_text.lower()
            for tag, pair in manifest["input_pairs"]["pairs"].items():
                for probe in pair.values():
                    with self.subTest(slug, tag=tag, probe=probe):
                        self.assertRegex(fragment, rf"(?m)\s{re.escape(probe[2:-1])}(\s|$)")

    def test_only_the_main_bench_reports_each_leg(self):
        main = self.tbs["final-mux-stdcell"].measure
        skew = self.tbs["final-mux-stdcell-skew"].measure
        pairs = ("d0", "d1", "ck")
        legs = [f"{name}_{pair}{leg}" for pair in pairs for leg in "pn" for name in LEG_NAMES]
        skews = [f"{name}_{pair}" for pair in pairs for name in ("skr", "skf")]
        self.assertEqual(list(main)[: len(legs) + len(skews)], [*legs, *skews])
        self.assertEqual(main["tr_ckn"], REFERENCE["tr_d0p"].replace("d0p", "ckn"))
        self.assertNotIn("per_leg", self.manifests["final-mux-stdcell-skew"]["input_pairs"])
        leg_prefixes = tuple(f"{name}_" for name in LEG_NAMES)
        self.assertFalse([name for name in skew if name.startswith(leg_prefixes)])

    def test_pad_swing_follows_the_pairs_and_pad_crossings_come_last(self):
        for slug, tb in self.tbs.items():
            names = list(tb.measure)
            swing = [i for i, name in enumerate(names) if name.startswith("swse_")]
            skews = [i for i, name in enumerate(names) if name.startswith(("skr_", "skf_"))]
            pads = [i for i, name in enumerate(names) if name.startswith("x")]
            with self.subTest(slug):
                self.assertEqual(list(self.manifests[slug]["measure"]), [names[i] for i in swing])
                self.assertLess(max(skews), min(swing))
                self.assertLess(max(swing), min(pads))
                self.assertEqual(max(pads), len(names) - 1)


# ---------------------------------------------------------------------------
# Arithmetic: pulse pairs with a programmed skew (ngspice, no PDK)
# ---------------------------------------------------------------------------
VDD = 3.3
PERIOD, EDGE = 7e-9, 150e-12
#: The N leg stays low longer than the P leg stays high, so a pair's falling
#: skew is not its rising skew and the two cannot be taken for each other.
P_WIDTH, N_WIDTH = 3.0e-9, 3.2e-9
TSTOP, TMAX = 28e-9, 20e-12
#: The window closes after three of the four periods' edges on every leg.
GATE_OPEN, GATE_CLOSE = 0.5e-9, 21.5e-9
#: tag -> (when the P leg starts to rise, when the N leg starts to fall). The
#: first pair is issue #2086's: N falls at 1 ns and P rises at 2.4 ns.
LAUNCH = {"a": (2.4e-9, 1.0e-9), "b": (2.2e-9, 1.0e-9), "c": (1.0e-9, 1.3e-9)}


def _pulse(node: str, low_first: bool, delay: float, width: float) -> list[str]:
    start, end = (0, VDD) if low_first else (VDD, 0)
    return [
        f"v{node} {node} 0 PULSE({start} {end} {delay:g} {EDGE:g} {EDGE:g} {width:g} {PERIOD:g})",
        f"r{node} {node} 0 1k",
    ]


PAIR_FRAGMENT = "\n".join(
    [
        "* pulse pairs with a programmed skew for the input_pairs expansion (no PDK)",
        f"vvdd vdd 0 {VDD}",
        "rvdd vdd 0 1k",
        f"vgin gin 0 PWL(0 0 {GATE_OPEN:g} 0 {GATE_OPEN + 1e-12:g} 1 "
        f"{GATE_CLOSE:g} 1 {GATE_CLOSE + 1e-12:g} 0)",
        "rgin gin 0 1k",
        *(
            line
            for tag, (p_rise, n_fall) in LAUNCH.items()
            for line in (
                *_pulse(f"{tag}p", True, p_rise, P_WIDTH),
                *_pulse(f"{tag}n", False, n_fall, N_WIDTH),
            )
        ),
        "",
    ]
)

PAIR_MANIFEST = {
    "netlist": "frag.spice",
    "input_pairs": {
        "gate": "v(gin)",
        "supply": "v(vdd)",
        "per_leg": True,
        "pairs": {tag: {"p": f"v({tag}p)", "n": f"v({tag}n)"} for tag in LAUNCH},
    },
    "measure": {"vdd_seen": "vecmax(v(vdd))"},
}


@unittest.skipUnless(shutil.which("ngspice"), "ngspice is not installed")
class InputPairsArithmeticTests(unittest.TestCase):
    """The expanded expressions, run by ngspice on pulses whose answers are
    set in the deck. The control block's lines are the runner's own."""

    @classmethod
    def setUpClass(cls):
        holder = unittest.TestCase()
        cls.addClassCleanup(holder.doCleanups)
        cls.tb = load_testbench(holder, PAIR_MANIFEST, PAIR_FRAGMENT)
        workdir = make_temp_dir(holder)
        commands = runner_mod._control_commands(cls.tb)
        deck = "\n".join(
            [
                "* input_pairs arithmetic",
                PAIR_FRAGMENT,
                ".control",
                "set numdgt=15",
                *commands.save,
                f"tran 1e-11 {TSTOP:g} 0 {TMAX:g}",
                *commands.measure,
                ".endc",
                ".end",
                "",
            ]
        )
        (workdir / "deck.spice").write_text(deck)
        run = subprocess.run(
            ["ngspice", "-b", "deck.spice"],
            cwd=workdir,
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
        cls.transcript = run.stdout + run.stderr
        cls.m = runner_mod.parse_measurements(run.stdout)

    def test_every_measurement_was_evaluated(self):
        self.assertEqual(sorted(set(self.tb.measure) - set(self.m)), [], self.transcript[-2000:])
        self.assertAlmostEqual(self.m["vdd_seen"], VDD, delta=1e-9)

    def test_skew_is_the_programmed_delay_between_the_two_legs(self):
        """Every edge is the same ramp, so two mid-supply crossings are apart
        by what their launches are: 1.40 ns between the P rise and the N
        fall of issue #2086's pair. The opposite edges are launched one
        pulse width later on each leg."""
        for tag, (p_rise, n_fall) in LAUNCH.items():
            with self.subTest(tag=tag):
                rising = p_rise - n_fall
                self.assertAlmostEqual(self.m[f"skr_{tag}"], rising, delta=1e-13)
                self.assertAlmostEqual(
                    self.m[f"skf_{tag}"], rising + P_WIDTH - N_WIDTH, delta=1e-13
                )
        self.assertAlmostEqual(self.m["skr_a"], 1.40e-9, delta=1e-13)
        self.assertAlmostEqual(self.m["skf_a"], 1.20e-9, delta=1e-13)
        self.assertLess(self.m["skr_c"], 0)

    def test_crossings_are_counted_inside_the_window_only(self):
        """Each leg makes four edges of each direction in the transient and
        three of them while the gate is high."""
        for tag in LAUNCH:
            for leg in "pn":
                for count in ("nr", "nf"):
                    with self.subTest(leg=f"{tag}{leg}", count=count):
                        self.assertAlmostEqual(self.m[f"{count}_{tag}{leg}"], 3, delta=1e-9)

    def test_levels_and_edge_times_are_each_leg_s_own(self):
        """A linear edge spends 0.8 of itself between 10 % and 90 % of the
        supply. The time is an integral of a 0/1 mask over the samples, so
        each end of it is placed to within one step."""
        for tag in LAUNCH:
            for leg in "pn":
                name = f"{tag}{leg}"
                with self.subTest(leg=name):
                    self.assertAlmostEqual(self.m[f"vhi_{name}"], VDD, delta=1e-6)
                    self.assertAlmostEqual(self.m[f"vlo_{name}"], 0.0, delta=1e-6)
                    self.assertAlmostEqual(self.m[f"tr_{name}"], 0.8 * EDGE, delta=TMAX)
                    self.assertAlmostEqual(self.m[f"tf_{name}"], 0.8 * EDGE, delta=TMAX)


if __name__ == "__main__":
    unittest.main()
