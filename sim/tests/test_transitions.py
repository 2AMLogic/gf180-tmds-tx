"""Level-relative 10-90 % transition measurements (issue #827).

Two kinds of test:

* **Expansion** (no ngspice): what a manifest's ``transitions`` block turns
  into, what the loader does with it, and what the two driver eye benches
  that grade DR-0013 row 5 declare.
* **Arithmetic** (needs ``ngspice``; skipped without it, no PDK either way):
  the expanded expressions are run on a synthetic RC edge and compared with
  crossings interpolated here, in Python, from the same saved samples; an
  amplitude-scaled, offset copy of that waveform must report the same
  transition times; an input written as arithmetic must read what the node
  carrying the same waveform reads (issue #2112); and an edge that is
  unsettled, missing or re-crossed must land outside the integrity bounds
  instead of reporting a time.
"""

from __future__ import annotations

import copy
import math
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

from _harness_fixtures import load_testbench, make_temp_dir  # noqa: E402
from harness import klt_envelope as klt  # noqa: E402
from harness import runner as runner_mod  # noqa: E402
from harness import transitions  # noqa: E402
from harness.testbench import load as load_tb  # noqa: E402

ROW5_BENCHES = ("cml-driver-eye", "cml-driver-eye-realmux")
COPIES = ("c0", "c1", "c2")

BLOCK = {
    "levels": {"b10": "v(glv10)", "b11": "v(glv11)", "b12": "v(glv12)"},
    "edges": {
        "fall": {"window": "v(gfall)", "from": "b10", "to": "b11"},
        "rise": {"window": "v(grise)", "from": "b11", "to": "b12"},
    },
    "reference": "v(ref)",
    "signals": {"y": "v(y)"},
}


def _block(**changes) -> dict:
    block = {key: (dict(value) if isinstance(value, dict) else value) for key, value in BLOCK.items()}
    block.update(changes)
    return block


class ExpansionTests(unittest.TestCase):
    def test_names_come_out_in_evaluation_order(self):
        """Every name an expression reads as ``m_<name>`` is defined before
        it: the control block evaluates ``measure`` top to bottom."""
        measures = transitions.expand(BLOCK, "tb.json")
        self.assertEqual(
            list(measures),
            [
                "tref_fall", "tref_rise", "xbrk_ref",
                "lv_b10_y", "lv_b11_y", "lv_b12_y", "lvspan_y",
                "v10_fall_y", "t10_fall_y", "v90_fall_y", "t90_fall_y", "tfall_y",
                "v10_rise_y", "t10_rise_y", "v90_rise_y", "t90_rise_y", "trise_y",
                "xbrk_y",
            ],
        )  # fmt: skip
        seen: set[str] = set()
        for name, expr in measures.items():
            for token in expr.replace("(", " ").replace(")", " ").replace("*", " ").replace(
                "+", " "
            ).replace("-", " ").replace("/", " ").replace(",", " ").split():
                if token.startswith("m_"):
                    self.assertIn(token[2:], seen, f"{name} reads {token} before it is defined")
            seen.add(name)

    def test_thresholds_are_ten_and_ninety_percent_of_the_edge_s_own_levels(self):
        measures = transitions.expand(BLOCK, "tb.json")
        self.assertEqual(measures["v10_fall_y"], "m_lv_b10_y+0.1*(m_lv_b11_y-m_lv_b10_y)")
        self.assertEqual(measures["v90_fall_y"], "m_lv_b10_y+0.9*(m_lv_b11_y-m_lv_b10_y)")
        self.assertEqual(measures["v10_rise_y"], "m_lv_b11_y+0.1*(m_lv_b12_y-m_lv_b11_y)")
        self.assertEqual(measures["v90_rise_y"], "m_lv_b11_y+0.9*(m_lv_b12_y-m_lv_b11_y)")
        self.assertEqual(measures["tfall_y"], "m_t90_fall_y-m_t10_fall_y")
        self.assertEqual(measures["trise_y"], "m_t90_rise_y-m_t10_rise_y")

    def test_each_crossing_is_searched_inside_its_own_edge_window(self):
        measures = transitions.expand(BLOCK, "tb.json")
        for edge, gate, other in (("fall", "v(gfall)", "v(grise)"), ("rise", "v(grise)", "v(gfall)")):
            for name in (f"t10_{edge}_y", f"t90_{edge}_y", f"tref_{edge}"):
                self.assertIn(gate, measures[name])
                self.assertNotIn(other, measures[name])
        # A falling crossing is bracketed by "above, then at or below"; a
        # rising one by "below, then at or above".
        self.assertIn("(v(y) gt m_v10_fall_y)", measures["t10_fall_y"])
        self.assertIn("(v(y) le m_v10_fall_y)", measures["t10_fall_y"])
        self.assertIn("(v(y) lt m_v90_rise_y)", measures["t90_rise_y"])
        self.assertIn("(v(y) ge m_v90_rise_y)", measures["t90_rise_y"])

    def test_level_is_a_time_weighted_mean_over_its_gate(self):
        measures = transitions.expand(BLOCK, "tb.json")
        self.assertEqual(
            measures["lv_b11_y"],
            "integ(v(y)*(v(glv11) gt 0.5))[length(time)-1]/integ((v(glv11) gt 0.5))[length(time)-1]",
        )
        for gate in ("v(glv10)", "v(glv11)", "v(glv12)"):
            self.assertIn(gate, measures["lvspan_y"])

    def test_expressions_are_valid_in_a_control_block_and_as_a_klt_expr(self):
        """One line each, and no bare ``<``/``>``: ngspice's control
        language reads those as redirection."""
        for name, expr in transitions.expand(BLOCK, "tb.json").items():
            self.assertNotIn("\n", expr, name)
            self.assertNotIn("<", expr, name)
            self.assertNotIn(">", expr, name)
            self.assertFalse(runner_mod._is_raw_meas_expr(expr), name)

    def test_reference_is_optional_and_signals_expand_independently(self):
        block = _block(signals={"a": "v(a)", "b": "v(b)"})
        del block["reference"]
        measures = transitions.expand(block, "tb.json")
        self.assertNotIn("tref_fall", measures)
        self.assertNotIn("xbrk_ref", measures)
        for tag in ("a", "b"):
            for name in (f"lv_b10_{tag}", f"lvspan_{tag}", f"tfall_{tag}", f"trise_{tag}", f"xbrk_{tag}"):
                self.assertIn(name, measures)
        self.assertNotIn("v(b)", measures["trise_a"] + measures["t90_rise_a"] + measures["xbrk_a"])

    def test_a_single_declared_edge_expands_only_that_edge(self):
        block = _block(edges={"rise": dict(BLOCK["edges"]["rise"])})
        measures = transitions.expand(block, "tb.json")
        self.assertIn("trise_y", measures)
        self.assertNotIn("tfall_y", measures)
        self.assertNotIn("tref_fall", measures)

    def test_an_arithmetic_input_is_one_operand_wherever_the_probe_it_replaces_was(self):
        """Issue #2112. Every formula multiplies, compares or subtracts its
        inputs, so an input that is not a single probe has to enter each one
        grouped: ``v(clkp)-v(clkn)*mask`` masks only ``v(clkn)``. Writing any
        input as arithmetic must therefore give the single-probe expansion
        with that probe replaced by the parenthesised expression -- the same
        formulas, in the same order, and no other change."""
        probes = transitions.expand(BLOCK, "tb.json")
        cases = {
            "signal": ("v(y)", "0.37*v(y)+0.2", _block(signals={"y": "0.37*v(y)+0.2"})),
            "reference": ("v(ref)", "v(clkp)-v(clkn)", _block(reference="v(clkp)-v(clkn)")),
            "reference, sum": ("v(ref)", "-v(clkn)+v(clkp)", _block(reference="-v(clkn)+v(clkp)")),
            "level gate": (
                "v(glv11)",
                "v(glv11)+v(glv12)",
                _block(levels={**BLOCK["levels"], "b11": "v(glv11)+v(glv12)"}),
            ),
            "edge window": (
                "v(grise)",
                "v(grise)-v(gfall)",
                _block(
                    edges={
                        **BLOCK["edges"],
                        "rise": {**BLOCK["edges"]["rise"], "window": "v(grise)-v(gfall)"},
                    }
                ),
            ),
        }
        for label, (probe, written, block) in cases.items():
            with self.subTest(label):
                measures = transitions.expand(block, "tb.json")
                self.assertEqual(list(measures), list(probes))
                changed = [name for name in probes if probe in probes[name]]
                self.assertTrue(changed)
                for name, expr in probes.items():
                    self.assertEqual(measures[name], expr.replace(probe, f"({written})"), name)

    def test_the_two_masked_products_group_the_whole_input(self):
        """The two formulas issue #2112 found an ungrouped sum in, spelled
        out: the level integral and the sample picked at a bracket time."""
        measures = transitions.expand(
            _block(reference="v(clkp)-v(clkn)", signals={"ys": "0.37*v(y)+0.2"}), "tb.json"
        )
        self.assertEqual(
            measures["lv_b11_ys"],
            "integ((0.37*v(y)+0.2)*(v(glv11) gt 0.5))[length(time)-1]"
            "/integ((v(glv11) gt 0.5))[length(time)-1]",
        )
        for name in ("tref_fall", "tref_rise"):
            self.assertIn("(v(clkp)-v(clkn))*(time eq ", measures[name])
            self.assertNotIn("v(clkn)", measures[name].replace("(v(clkp)-v(clkn))", ""), name)

    def test_a_single_probe_is_used_exactly_as_written(self):
        """Grouping is for arithmetic. A whole ``v(...)`` probe is already
        one operand and gains no parentheses: the archived ``klt sim``
        requests of the benches that declare this block regenerate byte for
        byte from these strings (``test_klt_envelope.CitedEnvelopeTests``)."""
        block = _block(signals={"y": "v(y)", "d": "v(outp,outn)", "h": "v(xdut.x1.net3)"})
        text = "\n".join(transitions.expand(block, "tb.json").values())
        inputs = [
            *block["levels"].values(),
            *(spec["window"] for spec in block["edges"].values()),
            block["reference"],
            *block["signals"].values(),
        ]
        for probe in inputs:
            with self.subTest(probe):
                self.assertIn(probe, text)
                self.assertNotIn(f"({probe})", text)
        self.assertEqual(
            transitions.expand(BLOCK, "tb.json")["tref_rise"],
            "vecmax(time*(v(grise) gt 0.5)*(v(ref) lt 0))"
            "+(0-(vecmax(v(ref)*(time eq vecmax(time*(v(grise) gt 0.5)*(v(ref) lt 0))))"
            "+vecmin(v(ref)*(time eq vecmax(time*(v(grise) gt 0.5)*(v(ref) lt 0))))))"
            "*(vecmin(time+(1-(v(grise) gt 0.5)*(v(ref) ge 0)))"
            "-vecmax(time*(v(grise) gt 0.5)*(v(ref) lt 0)))"
            "/((vecmax(v(ref)*(time eq vecmin(time+(1-(v(grise) gt 0.5)*(v(ref) ge 0)))))"
            "+vecmin(v(ref)*(time eq vecmin(time+(1-(v(grise) gt 0.5)*(v(ref) ge 0))))))"
            "-(vecmax(v(ref)*(time eq vecmax(time*(v(grise) gt 0.5)*(v(ref) lt 0))))"
            "+vecmin(v(ref)*(time eq vecmax(time*(v(grise) gt 0.5)*(v(ref) lt 0))))))",
        )

    def test_expanding_leaves_the_block_as_it_was_given(self):
        block = _block(reference="v(clkp)-v(clkn)", signals={"ys": "0.37*v(y)+0.2"})
        given = copy.deepcopy(block)
        transitions.expand(block, "tb.json")
        self.assertEqual(block, given)
        self.assertEqual(list(block["signals"]), list(given["signals"]))

    def test_a_refused_expression_is_named_by_its_own_field(self):
        rise = BLOCK["edges"]["rise"]
        for bad in ("", "   ", "v(y)\n+1", "v(a) < v(b)", "v(a) > v(b)", 3, None, "v(a))+(v(b)", "(v(a)"):
            cases = {
                "transitions.levels.b11": _block(levels={**BLOCK["levels"], "b11": bad}),
                "transitions.signals.y": _block(signals={"y": bad}),
                "transitions.edges.rise.window": _block(
                    edges={**BLOCK["edges"], "rise": {**rise, "window": bad}}
                ),
            }
            if bad is not None:  # an absent reference is simply not expanded
                cases["transitions.reference"] = _block(reference=bad)
            for field, block in cases.items():
                with self.subTest(field, expression=bad):
                    with self.assertRaises(ValueError) as caught:
                        transitions.expand(block, "bench/tb.json")
                    self.assertTrue(
                        str(caught.exception).startswith(f"bench/tb.json: '{field}' "),
                        str(caught.exception),
                    )

    def test_unbalanced_parentheses_are_refused_not_regrouped(self):
        """``v(a))+(v(b)`` wrapped in one pair reads ``(v(a))+(v(b))``: it
        balances, parses, and is two operands again."""
        for bad in ("v(a))+(v(b)", "(v(a)", "v(a))", ")v(a)("):
            with self.subTest(bad), self.assertRaisesRegex(ValueError, "unbalanced parenthes"):
                transitions.expand(_block(signals={"y": bad}), "bench/tb.json")

    def test_malformed_blocks_are_load_errors(self):
        cases = {
            "not an object": [],
            "unknown key": _block(thresholds=[0.2, 0.8]),
            "no signals": _block(signals={}),
            "no levels": _block(levels={}),
            "no edges": _block(edges={}),
            "signal name": _block(signals={"c-0": "v(y)"}),
            "level name": _block(levels={"b 10": "v(g)", "b11": "v(g)", "b12": "v(g)"}),
            "redirection in a signal": _block(signals={"y": "v(y) > 0"}),
            "two-line signal": _block(signals={"y": "v(y)\n+1"}),
            "redirection in the reference": _block(reference="v(a) < v(b)"),
            "unknown edge": _block(edges={"glitch": dict(BLOCK["edges"]["rise"])}),
            "edge missing a key": _block(edges={"rise": {"window": "v(grise)", "from": "b11"}}),
            "edge with an extra key": _block(
                edges={"rise": {**BLOCK["edges"]["rise"], "threshold": 0.4}}
            ),
            "undeclared level": _block(
                edges={"rise": {"window": "v(grise)", "from": "b11", "to": "b13"}}
            ),
            "edge to its own level": _block(
                edges={"rise": {"window": "v(grise)", "from": "b11", "to": "b11"}}
            ),
        }
        for label, block in cases.items():
            with self.subTest(label), self.assertRaises(ValueError) as caught:
                transitions.expand(block, "bench/tb.json")
            self.assertIn("bench/tb.json", str(caught.exception))


class LoaderTests(unittest.TestCase):
    MANIFEST = {
        "netlist": "frag.spice",
        "transitions": BLOCK,
        "measure": {"ui_tr": "m_tref_rise-m_tref_fall", "trise_ui_y": "m_trise_y/m_ui_tr"},
        "checks": {"trise_ui_y": {"min": 0.0, "max": 0.2}},
    }

    def test_expanded_measurements_precede_the_manifest_s_own(self):
        tb = load_testbench(self, self.MANIFEST)
        names = list(tb.measure)
        expanded = list(transitions.expand(BLOCK, "tb.json"))
        self.assertEqual(names[: len(expanded)], expanded)
        self.assertEqual(names[len(expanded) :], ["ui_tr", "trise_ui_y"])

    def test_measure_may_not_redefine_an_expanded_name(self):
        manifest = {**self.MANIFEST, "measure": {**self.MANIFEST["measure"], "trise_y": "1e-10"}}
        with self.assertRaisesRegex(ValueError, "trise_y"):
            load_testbench(self, manifest)

    def test_a_malformed_block_fails_the_load(self):
        manifest = {**self.MANIFEST, "transitions": _block(signals={})}
        with self.assertRaisesRegex(ValueError, "transitions.signals"):
            load_testbench(self, manifest)

    def test_control_block_declares_every_expanded_measurement_before_use(self):
        tb = load_testbench(self, self.MANIFEST)
        lines = [line.strip() for line in runner_mod._control_commands(tb).measure]
        lets = [line for line in lines if line.startswith("let ")]
        self.assertEqual(len(lets), len(tb.measure))
        self.assertLess(lines.index(next(line for line in lets if line.startswith("let m_trise_y ="))),
                        lines.index("let m_trise_ui_y = m_trise_y/m_ui_tr"))
        self.assertIn("print m_lvspan_y", lines)

    def test_klt_sim_gets_every_expanded_measurement_as_an_expr(self):
        """A ``.meas`` card's ``VAL=`` cannot read a measured level, so the
        whole chain is expression entries, with ``m_<name>`` rewritten to
        the entry it names."""
        tb = load_testbench(self, self.MANIFEST)
        entries = {entry["name"]: entry for entry in klt.translate_measurements(tb)}
        for name in transitions.expand(BLOCK, "tb.json"):
            self.assertIn("expr", entries[name], name)
            self.assertNotIn("m_", entries[name]["expr"], name)
        self.assertEqual(entries["v10_rise_y"]["expr"], "lv_b11_y+0.1*(lv_b12_y-lv_b11_y)")
        self.assertEqual(entries["trise_ui_y"]["expr"], "trise_y/ui_tr")

    def test_an_arithmetic_input_reaches_both_backends_as_one_operand(self):
        """Issue #2112. The control block and the ``klt sim`` request are
        written from the one expansion, and translation only drops the
        ``m_`` prefix, so the grouping survives into both."""
        written = {"reference": "v(clkp)-v(clkn)", "signals": {"y": "0.37*v(y)+0.2"}}
        tb = load_testbench(self, {**self.MANIFEST, "transitions": _block(**written)})
        level = (
            "integ((0.37*v(y)+0.2)*(v(glv11) gt 0.5))[length(time)-1]"
            "/integ((v(glv11) gt 0.5))[length(time)-1]"
        )
        lines = [line.strip() for line in runner_mod._control_commands(tb).measure]
        self.assertIn(f"let m_lv_b11_y = {level}", lines)
        entries = {entry["name"]: entry for entry in klt.translate_measurements(tb)}
        self.assertEqual(entries["lv_b11_y"]["expr"], level)
        for name in transitions.expand(_block(**written), "tb.json"):
            translated = entries[name]["expr"]
            with self.subTest(name):
                self.assertEqual(translated, re.sub(r"\bm_", "", tb.measure[name]))
                self.assertIn(f"let m_{name} = {tb.measure[name]}", lines)
                for expr in ("v(clkp)-v(clkn)", "0.37*v(y)+0.2"):
                    self.assertNotIn(expr, translated.replace(f"({expr})", ""))
        self.assertIn("(v(clkp)-v(clkn))*(time eq ", entries["tref_rise"]["expr"])


class Row5BenchTests(unittest.TestCase):
    """What the two benches that grade DR-0013 row 5 declare."""

    @classmethod
    def setUpClass(cls):
        cls.tbs = {slug: load_tb(SIM_DIR / slug) for slug in ROW5_BENCHES}

    def test_row5_is_graded_on_the_level_relative_time_against_the_same_criterion(self):
        for slug, tb in self.tbs.items():
            for copy in COPIES:
                for edge in ("rise", "fall"):
                    name = f"t{edge}_ui_{copy}"
                    with self.subTest(slug, measure=name):
                        self.assertEqual(tb.measure[name], f"m_t{edge}_{copy}/m_ui_tr")
                        self.assertEqual(tb.measure[f"t{edge}_{copy}"], f"m_t90_{edge}_{copy}-m_t10_{edge}_{copy}")
                        self.assertEqual(klt.limits_of(tb.checks[name]), {"min": 0.0, "max": 0.2})
            self.assertEqual(tb.measure["ui_tr"], "m_tref_rise-m_tref_fall")

    def test_fixed_threshold_interval_stays_reported_but_ungraded(self):
        for slug, tb in self.tbs.items():
            for copy in COPIES:
                for edge in ("rise", "fall"):
                    name = f"t{edge}_fix_{copy}"
                    with self.subTest(slug, measure=name):
                        self.assertTrue(runner_mod._is_raw_meas_expr(tb.measure[name]))
                        self.assertIn("VAL=0.4", tb.measure[name])
                        self.assertIn("VAL=-0.4", tb.measure[name])
                        self.assertNotIn(name, tb.checks)

    def test_both_benches_grade_the_same_two_edges_the_same_way(self):
        """Bit-11 fall and bit-12 rise, sharing bit 11's level, with the
        level and edge windows written identically in both fragments."""
        import json

        blocks = {
            slug: json.loads((SIM_DIR / slug / "testbench" / "tb.json").read_text())["transitions"]
            for slug in ROW5_BENCHES
        }
        ideal, realmux = (blocks[slug] for slug in ROW5_BENCHES)
        for key in ("levels", "edges", "signals"):
            self.assertEqual(ideal[key], realmux[key], key)
        self.assertEqual(ideal["edges"]["fall"], {"window": "v(gfall)", "from": "b10", "to": "b11"})
        self.assertEqual(ideal["edges"]["rise"], {"window": "v(grise)", "from": "b11", "to": "b12"})
        gates = {}
        for slug, tb in self.tbs.items():
            gates[slug] = [
                line
                for line in tb.netlist_text.splitlines()
                if line.startswith((".param tlv_", "vglv", "vgfall ", "vgrise "))
            ]
        self.assertEqual(gates[ROW5_BENCHES[0]], gates[ROW5_BENCHES[1]])
        self.assertEqual(
            gates[ROW5_BENCHES[0]],
            [
                ".param tlv_a = 0.72",
                ".param tlv_b = 0.85",
                "vglv10 glv10 0 PWL(0 0 '{(10+tlv_a)*tbit_s}' 0 '{(10+tlv_a)*tbit_s+1p}' 1 '{(10+tlv_b)*tbit_s}' 1 '{(10+tlv_b)*tbit_s+1p}' 0)",
                "vglv11 glv11 0 PWL(0 0 '{(11+tlv_a)*tbit_s}' 0 '{(11+tlv_a)*tbit_s+1p}' 1 '{(11+tlv_b)*tbit_s}' 1 '{(11+tlv_b)*tbit_s+1p}' 0)",
                "vglv12 glv12 0 PWL(0 0 '{(12+tlv_a)*tbit_s}' 0 '{(12+tlv_a)*tbit_s+1p}' 1 '{(12+tlv_b)*tbit_s}' 1 '{(12+tlv_b)*tbit_s+1p}' 0)",
                "vgfall gfall 0 PWL(0 0 '{10.5*tbit_s}' 0 '{10.5*tbit_s+1p}' 1 '{11.5*tbit_s}' 1 '{11.5*tbit_s+1p}' 0)",
                "vgrise grise 0 PWL(0 0 '{11.5*tbit_s}' 0 '{11.5*tbit_s+1p}' 1 '{12.5*tbit_s}' 1 '{12.5*tbit_s+1p}' 0)",
            ],
        )

    def test_integrity_values_are_bounded(self):
        """A bracket is two adjacent solver samples, so its gap is positive
        and at most the transient's maximum step; a level window must hold a
        settled output. Unbounded, either would let a wrong time pass."""
        for slug, tb in self.tbs.items():
            tmax = tb.transient["tmax_s"]
            for name in ("xbrk_c0", "xbrk_c1", "xbrk_c2", "xbrk_ref"):
                with self.subTest(slug, measure=name):
                    limits = klt.limits_of(tb.checks[name])
                    self.assertEqual(limits["min"], 0.0)
                    self.assertGreaterEqual(limits["max"], tmax)
                    self.assertLessEqual(limits["max"], 1.05 * tmax + 1e-18)
                    self.assertLess(limits["max"], transitions.INVALID_GAP_S)
            for copy in COPIES:
                with self.subTest(slug, measure=f"lvspan_{copy}"):
                    self.assertEqual(klt.limits_of(tb.checks[f"lvspan_{copy}"]), {"max": 1e-3})
            self.assertIn("min_spread_pct", tb.checks["ui_tr"])

    def test_no_measurement_is_named_like_a_node_it_reads(self):
        """``klt sim`` rewrites ``m_<name>`` to ``<name>``, so a measurement
        sharing a probed node's name would shadow that node's vector."""
        import re

        for slug, tb in self.tbs.items():
            nodes = set()
            for expr in tb.measure.values():
                nodes.update(node.lower() for node in re.findall(r"\bv\((\w+)\)", expr))
            self.assertEqual(sorted(nodes & {name.lower() for name in tb.measure}), [], slug)


# ---------------------------------------------------------------------------
# Arithmetic, on a synthetic waveform
# ---------------------------------------------------------------------------

TBIT = 1.3468013468e-9  # 742.5 Mbps
TAU = 100e-12
HIGH, LOW = 0.50, -0.44  # deliberately not +/-0.5 V and not symmetric
SCALE, OFFSET = 0.37, 0.2
TMAX = 20e-12
LEVEL_WINDOW = (0.72, 0.85)

SIGNALS = {
    "y": "v(y)",  # one RC, tau = 100 ps: settled well before 0.72 UI
    "ys": "v(ys)",  # 0.37*y + 0.2: the same waveform at another amplitude
    "yx": f"{SCALE}*v(y)+{OFFSET}",  # ys again, written out instead of probed
    "slow": "v(slow)",  # tau = 200 ps: still moving in the level windows
    "ring": "v(ring)",  # y plus a 0.1 V ripple: re-crosses its thresholds
    "late": "v(late)",  # y delayed 0.6 UI: no edge in the fall window
}


def _gate(node: str, start_ui: float, stop_ui: float) -> str:
    start, stop = start_ui * TBIT, stop_ui * TBIT
    return (
        f"v{node} {node} 0 PWL(0 0 {start:.15e} 0 {start + 1e-12:.15e} 1 "
        f"{stop:.15e} 1 {stop + 1e-12:.15e} 0)"
    )


def _stimulus(node: str, delay_ui: float) -> str:
    fall, rise = (11 + delay_ui) * TBIT, (12 + delay_ui) * TBIT
    return (
        f"v{node} {node} 0 PWL(0 {HIGH} {fall:.15e} {HIGH} {fall + 1e-12:.15e} {LOW} "
        f"{rise:.15e} {LOW} {rise + 1e-12:.15e} {HIGH})"
    )


FRAGMENT = "\n".join(
    [
        "* synthetic single-pole edges for the transitions expansion (no PDK)",
        _stimulus("ref", 0.0),
        "ry ref y 50",
        "cy y 0 2p",
        f"bys ys 0 V={SCALE}*v(y)+{OFFSET}",
        "rslow ref slow 100",
        "cslow slow 0 2p",
        "bring ring 0 V=v(y)+0.1*sin(6.283185307179586*time/60p)",
        _stimulus("refl", 0.6),
        "rlate refl late 50",
        "clate late 0 2p",
        _gate("glv10", 10 + LEVEL_WINDOW[0], 10 + LEVEL_WINDOW[1]),
        _gate("glv11", 11 + LEVEL_WINDOW[0], 11 + LEVEL_WINDOW[1]),
        _gate("glv12", 12 + LEVEL_WINDOW[0], 12 + LEVEL_WINDOW[1]),
        _gate("gfall", 10.5, 11.5),
        _gate("grise", 11.5, 12.5),
        "",
    ]
)

SYNTHETIC_MANIFEST = {
    "netlist": "frag.spice",
    "transitions": {**BLOCK, "signals": SIGNALS},
    "measure": {"ui_tr": "m_tref_rise-m_tref_fall"},
}

DUMPED = ("y", "ys", "slow", "ring", "late")

# A differential reference (issue #2112): the real-mux bench's half-rate
# clock at 2.97 V -- complementary sources, and the unity-gain node its
# reference probes (``eckref``) -- added to the same fragment.
VIH_C, VIL_C, TEDGE_C = 1.782, 0.891, 150e-12


def _clock(node: str, first: float, second: float) -> str:
    return (
        f"v{node} {node} 0 PULSE({first} {second} {TBIT:.15e} {TEDGE_C:g} {TEDGE_C:g} "
        f"{TBIT - TEDGE_C:.15e} {2 * TBIT:.15e})"
    )


CLOCK_FRAGMENT = "\n".join(
    [
        FRAGMENT.rstrip("\n"),
        _clock("clkp", VIH_C, VIL_C),
        _clock("clkn", VIL_C, VIH_C),
        "eckref ckref 0 clkp clkn 1",
        "",
    ]
)

#: One clock, four ways to name it. The node is the control.
CLOCK_NODE = "v(ckref)"
CLOCK_WRITTEN = ("(v(clkp)-v(clkn))", "v(clkp)-v(clkn)", "-v(clkn)+v(clkp)")


def _level(times, values, bit):
    """Time-weighted mean over the samples inside the bit's level window --
    written from the window's times, not from the gate the bench masks by."""
    start, stop = (bit + LEVEL_WINDOW[0]) * TBIT, (bit + LEVEL_WINDOW[1]) * TBIT
    inside = [i for i, t in enumerate(times) if start + 1e-12 <= t <= stop]
    area = sum(
        0.5 * (values[i] + values[i + 1]) * (times[i + 1] - times[i]) for i in inside[:-1]
    )
    return area / (times[inside[-1]] - times[inside[0]])


def _crossing(times, values, threshold, start_ui, stop_ui, rising):
    """First crossing of ``threshold`` in the given direction among the
    segments inside the window, linearly interpolated."""
    start, stop = start_ui * TBIT, stop_ui * TBIT
    for i in range(len(times) - 1):
        if times[i] < start + 1e-12 or times[i + 1] > stop:
            continue
        before, after = values[i], values[i + 1]
        crossed = before < threshold <= after if rising else before > threshold >= after
        if crossed:
            return times[i] + (threshold - before) * (times[i + 1] - times[i]) / (after - before)
    raise AssertionError(f"no crossing of {threshold} in {start_ui}-{stop_ui} UI")


def _simulate(holder, manifest, fragment, dumped):
    """Run ``manifest``'s measurements on ``fragment`` in ngspice; return
    ``(transcript, measurements, times, waves)`` with ``waves`` keyed by the
    ``dumped`` node names. The control block's measurement lines are the
    runner's own. Temporary files are removed on ``holder``'s cleanup."""
    tb = load_testbench(holder, manifest, fragment)
    workdir = make_temp_dir(holder)
    deck = "\n".join(
        [
            "* transitions arithmetic",
            fragment,
            ".control",
            "set numdgt=15",
            f"tran 1e-11 2e-08 0 {TMAX:g}",
            *runner_mod._control_commands(tb).measure,
            "set wr_singlescale",
            "wrdata wave.data " + " ".join(f"v({node})" for node in dumped),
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
    rows = [
        [float(field) for field in line.split()]
        for line in (workdir / "wave.data").read_text().splitlines()
        if line.strip()
    ]
    times = [row[0] for row in rows]
    waves = {node: [row[1 + i] for row in rows] for i, node in enumerate(dumped)}
    return run.stdout + run.stderr, runner_mod.parse_measurements(run.stdout), times, waves


@unittest.skipUnless(shutil.which("ngspice"), "ngspice is not installed")
class ArithmeticTests(unittest.TestCase):
    """The expanded expressions, run by ngspice on a waveform whose answers
    are known. The control block's measurement lines are the runner's own."""

    @classmethod
    def setUpClass(cls):
        holder = unittest.TestCase()
        cls.addClassCleanup(holder.doCleanups)
        cls.transcript, cls.m, cls.times, cls.wave = _simulate(
            holder, SYNTHETIC_MANIFEST, FRAGMENT, DUMPED
        )
        cls.clock = {
            reference: _simulate(
                holder,
                {**SYNTHETIC_MANIFEST, "transitions": {**BLOCK, "reference": reference}},
                CLOCK_FRAGMENT,
                ("ckref",),
            )
            for reference in (CLOCK_NODE, *CLOCK_WRITTEN)
        }

    def test_every_measurement_was_evaluated(self):
        tb = load_testbench(self, SYNTHETIC_MANIFEST, FRAGMENT)
        self.assertEqual(sorted(set(tb.measure) - set(self.m)), [], self.transcript[-2000:])
        self.assertGreater(len(self.times), 900)

    def test_levels_match_the_levels_read_here_from_the_same_samples(self):
        for bit, level, expected in ((10, "b10", HIGH), (11, "b11", LOW), (12, "b12", HIGH)):
            mine = _level(self.times, self.wave["y"], bit)
            self.assertAlmostEqual(self.m[f"lv_{level}_y"], mine, delta=2e-6)
            self.assertAlmostEqual(mine, expected, delta=2e-4)

    def test_crossings_match_crossings_interpolated_here_from_the_same_samples(self):
        """At the bench's own reported thresholds the two interpolations are
        the same arithmetic on the same two samples, so they agree to the
        precision the values are printed and saved with."""
        windows = {"fall": (10.5, 11.5, False), "rise": (11.5, 12.5, True)}
        for tag in ("y", "ys"):
            for edge, (start, stop, rising) in windows.items():
                for label in ("10", "90"):
                    with self.subTest(tag=tag, edge=edge, point=label):
                        threshold = self.m[f"v{label}_{edge}_{tag}"]
                        mine = _crossing(self.times, self.wave[tag], threshold, start, stop, rising)
                        self.assertAlmostEqual(self.m[f"t{label}_{edge}_{tag}"], mine, delta=1e-18)

    def test_transition_times_match_a_derivation_that_shares_nothing_with_the_bench(self):
        """Levels, thresholds and crossings all recomputed here."""
        for edge, start_bit, stop_bit, window in (("fall", 10, 11, (10.5, 11.5)), ("rise", 11, 12, (11.5, 12.5))):
            a = _level(self.times, self.wave["y"], start_bit)
            b = _level(self.times, self.wave["y"], stop_bit)
            rising = edge == "rise"
            t10 = _crossing(self.times, self.wave["y"], a + 0.1 * (b - a), *window, rising)
            t90 = _crossing(self.times, self.wave["y"], a + 0.9 * (b - a), *window, rising)
            with self.subTest(edge=edge):
                self.assertAlmostEqual(self.m[f"t{edge}_y"], t90 - t10, delta=5e-14)
                # One pole: 10-90 % is tau*ln(9), whatever the two levels are.
                self.assertAlmostEqual(self.m[f"t{edge}_y"], TAU * math.log(9), delta=0.02 * TAU * math.log(9))

    def test_amplitude_scaled_copy_reports_the_same_transition_times(self):
        """``ys = 0.37*y + 0.2``: every level and threshold scales with the
        waveform, so the relative times do not move."""
        for level in ("b10", "b11", "b12"):
            self.assertAlmostEqual(
                self.m[f"lv_{level}_ys"], SCALE * self.m[f"lv_{level}_y"] + OFFSET, delta=1e-9
            )
        for name in ("tfall", "trise", "t10_fall", "t90_fall", "t10_rise", "t90_rise"):
            with self.subTest(name):
                self.assertAlmostEqual(self.m[f"{name}_ys"], self.m[f"{name}_y"], delta=1e-16)
        self.assertAlmostEqual(self.m["lvspan_ys"], SCALE * self.m["lvspan_y"], delta=1e-9)

    def test_signal_written_as_arithmetic_reads_what_its_node_reads(self):
        """Issue #2112. ``yx`` is the expression a source drives node
        ``ys`` with, so the two are one waveform and every measurement of
        one is the other's. Ungrouped, the level integral masked only the
        offset and read 18.66 V for a 0.385 V level."""
        names = [name[:-3] for name in self.m if name.endswith("_ys")]
        self.assertEqual(len(names), 15)
        for name in names:
            with self.subTest(name):
                delta = 1e-16 if name.startswith(("t", "xbrk")) else 1e-9
                self.assertAlmostEqual(self.m[f"{name}_yx"], self.m[f"{name}_ys"], delta=delta)
        self.assertAlmostEqual(self.m["lv_b10_yx"], SCALE * HIGH + OFFSET, delta=2e-4)

    def test_fixed_thresholds_do_not_have_that_property(self):
        """The same two copies between fixed -0.4/+0.4 V: ``y`` (+0.50/-0.44)
        reads 38 % long and the scaled copy never reaches -0.4 V at all."""
        t_a = _crossing(self.times, self.wave["y"], 0.4, 10.5, 11.5, False)
        t_b = _crossing(self.times, self.wave["y"], -0.4, 10.5, 11.5, False)
        self.assertGreater((t_b - t_a) / self.m["tfall_y"], 1.3)
        self.assertGreater(min(self.wave["ys"]), -0.4)

    def test_reference_crossings_give_the_unit_interval(self):
        self.assertAlmostEqual(self.m["ui_tr"], TBIT, delta=1e-13)
        self.assertGreater(self.m["xbrk_ref"], 0.0)
        self.assertLessEqual(self.m["xbrk_ref"], TMAX * 1.05)

    def test_differential_reference_node_reads_the_clock_s_own_crossings(self):
        """The control for the next test. Both clock edges cross zero half
        an edge time after a bit boundary, so the interval between them is
        one UI, and each is the crossing interpolated here from the node's
        saved samples."""
        transcript, m, times, waves = self.clock[CLOCK_NODE]
        self.assertIn("ui_tr", m, transcript[-2000:])
        self.assertAlmostEqual(m["tref_fall"], 11 * TBIT + TEDGE_C / 2, delta=1e-15)
        self.assertAlmostEqual(m["tref_rise"], 12 * TBIT + TEDGE_C / 2, delta=1e-15)
        self.assertAlmostEqual(m["ui_tr"], TBIT, delta=1e-15)
        for edge, start, stop, rising in (("fall", 10.5, 11.5, False), ("rise", 11.5, 12.5, True)):
            mine = _crossing(times, waves["ckref"], 0.0, start, stop, rising)
            self.assertAlmostEqual(m[f"tref_{edge}"], mine, delta=1e-18)

    def test_differential_reference_written_as_arithmetic_reads_what_its_node_reads(self):
        """Issue #2112. The two reference crossings give the UI every row-5
        ratio is divided by, and a differential clock is naturally written
        as a difference. Ungrouped, the sample picked at each bracket time
        was ``v(clkp)-v(clkn)*(time eq t)``: the subtraction read this
        1.346801 ns interval as 1.046801 ns and the same clock written as a
        sum as 1.646801 ns, each inside a valid 20 ps bracket."""
        _, node, _, _ = self.clock[CLOCK_NODE]
        for reference in CLOCK_WRITTEN:
            transcript, m, _, _ = self.clock[reference]
            self.assertEqual(sorted(set(node) - set(m)), [], (reference, transcript[-2000:]))
            for name in ("tref_fall", "tref_rise", "ui_tr", "xbrk_ref"):
                with self.subTest(reference, measure=name):
                    self.assertAlmostEqual(m[name], node[name], delta=1e-16)
            with self.subTest(reference, bound="xbrk_ref"):
                self.assertGreater(m["xbrk_ref"], 0.0)
                self.assertLessEqual(m["xbrk_ref"], TMAX * 1.05)

    def test_clean_edges_sit_inside_the_integrity_bounds(self):
        for tag in ("y", "ys"):
            self.assertGreater(self.m[f"xbrk_{tag}"], 0.0)
            self.assertLessEqual(self.m[f"xbrk_{tag}"], TMAX * 1.05)
            self.assertLess(self.m[f"lvspan_{tag}"], 1e-3)
        span = max(self.wave["y"][i] for i in self._window(10)) - min(
            self.wave["y"][i] for i in self._window(10)
        )
        self.assertGreaterEqual(self.m["lvspan_y"], span - 1e-9)

    def _window(self, bit):
        start, stop = (bit + LEVEL_WINDOW[0]) * TBIT, (bit + LEVEL_WINDOW[1]) * TBIT
        return [i for i, t in enumerate(self.times) if start + 1e-12 <= t <= stop]

    def test_unsettled_level_is_reported_as_a_wide_level_window(self):
        """tau = 200 ps is still moving at 0.72 UI. Both crossings of each
        edge are clean, so the brackets are valid, but the levels are read
        a few millivolts short and the 10-90 % time comes out about 2 %
        under the true tau*ln(9) -- and ``lvspan`` is what says so."""
        true_time = 2 * TAU * math.log(9)
        self.assertGreater(self.m["xbrk_slow"], 0.0)
        self.assertLessEqual(self.m["xbrk_slow"], TMAX * 1.05)
        for edge in ("fall", "rise"):
            self.assertLess(self.m[f"t{edge}_slow"], 0.99 * true_time)
            self.assertGreater(self.m[f"t{edge}_slow"], 0.95 * true_time)
        self.assertGreater(self.m["lvspan_slow"], 1e-3)

    def test_recrossed_threshold_is_reported_as_an_invalid_bracket(self):
        self.assertGreaterEqual(self.m["xbrk_ring"], 0.5 * transitions.INVALID_GAP_S)

    def test_missing_crossing_is_reported_as_an_invalid_bracket(self):
        self.assertGreater(self.m["xbrk_late"], 100 * TMAX)


if __name__ == "__main__":
    unittest.main()
