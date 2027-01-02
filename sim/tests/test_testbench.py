"""Tests for manifest discovery, loading and transient analysis windows."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

SIM_DIR = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
for _dir in (SIM_DIR, TESTS_DIR):
    if str(_dir) not in sys.path:
        sys.path.insert(0, str(_dir))

from _harness_fixtures import (  # noqa: E402
    DEFAULT_TRAN_LINE,
    SHORT_TRAN_LINE,
    _experiment,
    _write_manifest,
    dut_testbench,
    fake_pdk,
    load_testbench,
    make_point,
    make_temp_dir,
    metadata_pdk,
    per_rate_testbench,
)
from harness import corners as corners_mod  # noqa: E402
from harness import report as report_mod  # noqa: E402
from harness import runner as runner_mod  # noqa: E402
from harness import testbench as tb_mod  # noqa: E402


class ManifestLineListTests(unittest.TestCase):
    def _load(self, **fields):
        return load_testbench(
            self, {"netlist": "frag.spice", "measure": {"x": "v(x)"}, **fields}
        )

    def test_omitted_and_empty_lists(self):
        default = self._load()
        self.assertEqual(default.analyses, ("op",))
        self.assertEqual(default.options, ())
        empty = self._load(analyses=[], options=[])
        self.assertEqual(empty.analyses, ())
        self.assertEqual(empty.options, ())

    def test_each_field_requires_a_list_of_strings(self):
        for field, line in (("analyses", "op"), ("options", "method=gear")):
            for value in (line, None, {line: True}, [line, 1], [line, None], [[line]]):
                with self.subTest(field=field, value=value):
                    with self.assertRaises(ValueError) as caught:
                        self._load(**{field: value})
                    self.assertIn(f"tb.json: '{field}' must be a list", str(caught.exception))

    def test_explicit_supply_and_line_lists_are_checked_independently(self):
        fields = {
            "nominal_supply_v": "3.2", "supply_tolerance": 0,
            "analyses": ["op"], "options": ["reltol=1e-5"],
        }
        for field, invalid in (
            ("analyses", "op"), ("options", "reltol=1e-5"), ("supply_tolerance", 1e308),
        ):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, f"'{field}'"):
                self._load(**{**fields, field: invalid})


class TestbenchTransientValidationTests(unittest.TestCase):
    def test_rates_without_transient_is_rejected(self):
        with self.assertRaises(ValueError):
            load_testbench(
                self,
                {
                    "netlist": "frag.spice",
                    "measure": {"x": "v(x)"},
                    "rates_mbps": [742.5],
                },
            )

    def test_transient_without_rates_is_rejected(self):
        with self.assertRaises(ValueError):
            load_testbench(
                self,
                {
                    "netlist": "frag.spice",
                    "measure": {"x": "v(x)"},
                    "transient": {"tstep_s": 2e-12, "tstop_s": 20e-9},
                    "analyses": ["tran 2e-12 20e-9"],
                },
            )

    def test_transient_missing_required_key_is_rejected(self):
        with self.assertRaises(ValueError):
            load_testbench(
                self,
                {
                    "netlist": "frag.spice",
                    "measure": {"x": "v(x)"},
                    "rates_mbps": [742.5],
                    "transient": {"tstop_s": 20e-9},
                    "analyses": ["tran 2e-12 20e-9"],
                },
            )

    def test_transient_with_no_tran_analysis_is_rejected(self):
        with self.assertRaises(ValueError):
            load_testbench(
                self,
                {
                    "netlist": "frag.spice",
                    "measure": {"x": "v(x)"},
                    "rates_mbps": [742.5],
                    "transient": {"tstep_s": 2e-12, "tstop_s": 20e-9},
                    "analyses": ["op"],
                },
            )

    def test_transient_settings_disagreeing_with_tran_line_is_rejected(self):
        with self.assertRaises(ValueError):
            load_testbench(
                self,
                {
                    "netlist": "frag.spice",
                    "measure": {"x": "v(x)"},
                    "rates_mbps": [742.5],
                    "transient": {"tstep_s": 2e-12, "tstop_s": 99e-9},
                    "analyses": ["tran 2e-12 20e-9"],
                },
            )

    def test_every_tran_in_the_analysis_list_must_match(self):
        settings = {"tstep_s": 2e-12, "tstop_s": 20e-9, "tmax_s": 20e-12}
        first = "tran 2e-12 20e-9 0 20e-12"
        second = "TrAn\t2p 20n 1n 20p"
        for lines in (["op", second], [first, second]):
            tb = per_rate_testbench(self, transient=settings, analyses=lines, analyses_by_rate={})
            self.assertEqual(tb.analyses, tuple(lines))
        for key, conflict in (
            ("tstep_s", "tran 1e-12 20e-9 0 20e-12"),
            ("tstop_s", "TrAn\t2e-12 10e-9 0 20e-12"),
            ("tmax_s", "tran 2e-12 20e-9 0 5e-12"),
        ):
            with self.subTest(key=key):
                with self.assertRaisesRegex(ValueError, key) as caught:
                    per_rate_testbench(
                        self, transient=settings, analyses=[first, conflict], analyses_by_rate={}
                    )
                self.assertIn(repr(conflict), str(caught.exception))

    def test_each_time_on_a_tran_line_is_converted_once(self):
        settings = {"tstep_s": 2e-12, "tstop_s": 20e-9, "tmax_s": 20e-12}
        lines = ["tran 2e-12 20e-9 0 20e-12", "op", "TrAn\t2p 20n 1n 20p uic"]
        with mock.patch.object(
            tb_mod, "_tran_seconds", wraps=tb_mod._tran_seconds
        ) as convert:
            per_rate_testbench(self, transient=settings, analyses=lines, analyses_by_rate={})
        self.assertEqual(
            [call.args[0] for call in convert.call_args_list],
            ["2e-12", "20e-9", "0", "20e-12", "2p", "20n", "1n", "20p"],
        )
        # Without a declared maximum step, nothing past the stop time is read.
        with mock.patch.object(
            tb_mod, "_tran_seconds", wraps=tb_mod._tran_seconds
        ) as convert:
            per_rate_testbench(self)
        self.assertEqual(
            [call.args[0] for call in convert.call_args_list],
            ["2e-12", "20e-9", "2e-12", "5e-9"],
        )

    def test_an_analysis_entry_holding_a_line_break_is_rejected(self):
        """Issue #2051: the timing checks read an entry as one command, so a
        second ``tran`` behind a line break ran unchecked -- and was the run
        the measurements read -- while the record showed the first one's
        times. Two entries were already held to the declared times."""
        settings = {"tstep_s": 2e-12, "tstop_s": 20e-9, "tmax_s": 20e-12}
        declared = "tran 2e-12 20e-9 0 20e-12"
        finer = "tran 2e-12 20e-9 0 5e-12"
        with self.assertRaisesRegex(ValueError, "tmax_s"):
            per_rate_testbench(
                self, transient=settings, analyses=[declared, finer], analyses_by_rate={}
            )
        for label, brk in (("LF", "\n"), ("CR", "\r"), ("CRLF", "\r\n")):
            joined = declared + brk + finer
            behind_op = "op" + brk + finer
            twice = declared + brk + declared
            for where, entry, fields in (
                ("analyses[0]", joined, {"analyses": [joined]}),
                # A second command behind one that is not a transient.
                ("analyses[1]", behind_op, {"analyses": [declared, behind_op]}),
                ("analyses_by_rate[742.5]", joined, {"analyses_by_rate": {"742.5": joined}}),
                # The declared command twice, or ending in a break, is not one line.
                ("analyses[0]", twice, {"analyses": [twice]}),
                ("analyses[0]", declared + brk, {"analyses": [declared + brk]}),
            ):
                fields = {"analyses": [declared], "analyses_by_rate": {}, **fields}
                with self.subTest(line_break=label, where=where, entry=entry):
                    with self.assertRaises(ValueError) as caught:
                        per_rate_testbench(self, transient=settings, **fields)
                    message = str(caught.exception)
                    self.assertRegex(message, r"^/.*/exp/testbench/tb\.json: ")
                    self.assertIn(f"{where!r} entry {entry!r} holds a line break", message)
                    # The refusal itself stays one line for the ``--list`` row.
                    self.assertFalse(tb_mod.has_line_break(message))

    def test_a_bench_with_no_rate_axis_is_held_to_one_command_per_entry(self):
        for analyses, where in (
            (["op\ntran 1n 10n"], "analyses[0]"),
            (["op", "dc vin 0 1 0.1\rop"], "analyses[1]"),
        ):
            with self.subTest(analyses=analyses):
                with self.assertRaisesRegex(ValueError, "holds a line break") as caught:
                    load_testbench(
                        self,
                        {"netlist": "frag.spice", "measure": {"x": "v(x)"}, "analyses": analyses},
                    )
                self.assertIn(f"tb.json: {where!r} entry ", str(caught.exception))

    def test_separate_commands_and_a_continued_raw_card_stay_valid(self):
        """Separate commands, tabs and SPICE suffixes within a command, and
        a raw ``meas`` card continued over two lines reach the deck as written."""
        card = "TRIG v(x) VAL=0.1 RISE=1\n+ TARG v(x) VAL=0.9 RISE=1"
        lines = ["op", "tran 2e-12 20e-9 0 20e-12", "TrAn\t2p\t20n 1n 20p"]
        tb = per_rate_testbench(
            self,
            transient={"tstep_s": 2e-12, "tstop_s": 20e-9, "tmax_s": 20e-12},
            analyses=lines,
            analyses_by_rate={},
            measure={"trise": card},
        )
        self.assertEqual(tb.analyses, tuple(lines))
        deck = runner_mod.compose_deck(tb, fake_pdk(), make_point(rate_mbps=742.5))
        control = deck[deck.index(".control\n") :]
        for line in (*lines, f"meas tran m_trise {card}"):
            self.assertIn(f"\n  {line}\n", control)
        self.assertEqual(control.lower().count("\n  tran"), 2)

    def test_maximum_step_hidden_from_ngspice_by_a_comment_is_rejected(self):
        settings = {"tstep_s": 2e-12, "tstop_s": 20e-9, "tmax_s": 20e-12}
        for start in (";", "$", ";0", "uic"):
            line = f"tran 2e-12 20e-9 {start} 20e-12"
            with self.subTest(start=start), self.assertRaisesRegex(ValueError, "tmax_s"):
                per_rate_testbench(
                    self, transient=settings, analyses=[line], analyses_by_rate={}
                )

    def test_valid_transient_testbench_loads(self):
        tb = load_testbench(
            self,
            {
                "netlist": "frag.spice",
                "measure": {"x": "v(x)"},
                "rates_mbps": [742.5, 270.0],
                "transient": {
                    "tstep_s": 2e-12,
                    "tstop_s": 20e-9,
                    "reltol": 1e-6,
                },
                "analyses": ["tran 2e-12 20e-9"],
            },
        )
        self.assertEqual(tb.rates_mbps, (742.5, 270.0))
        self.assertEqual(tb.transient["reltol"], 1e-6)

    def test_dc_testbench_with_no_rate_axis_loads_unchanged(self):
        """A manifest with neither `rates_mbps` nor `transient` behaves
        exactly like the un-adapted gf180-bandgap harness."""
        tb = load_testbench(
            self,
            {
                "netlist": "frag.spice",
                "measure": {"x": "v(x)"},
            },
        )
        self.assertEqual(tb.rates_mbps, ())
        self.assertEqual(tb.transient, {})


class MeasureLineBreakTests(unittest.TestCase):
    """Issue #2111: a ``measure`` entry is one deck command.

    The deck carries each value verbatim after the analysis, so a line
    break inside one started a command of its own: a second ``tran`` with a
    finer maximum step than ``transient`` declares ran unchecked, the later
    measurements read it, and a check the declared run failed was graded as
    passed. The loader refuses every line break but a raw ``TRIG`` card's
    ``+`` continuation, and a carriage return anywhere.
    """

    TRIG = "TRIG v(out) VAL=0.5 RISE=1"
    TARG = "TARG v(out) VAL=0.5 FALL=1"
    CONTINUED = f"{TRIG}\n+ {TARG}"
    DECLARED = "tran 10e-12 20e-9 0 40e-12"
    FINER = "tran 10e-12 20e-9 0 20e-12"
    BREAKS = {"LF": "\n", "CR": "\r", "CRLF": "\r\n"}
    #: A command that re-runs the analysis, and three that do not.
    COMMANDS = (FINER, "reset", "alter c1 = 1p", "let m_first = 0")
    RULE = (
        "A measurement is one command: write an expression on one line, and "
        "continue a raw 'TRIG' card only with a line feed followed by '+'"
    )
    EXPRESSION = (
        "is an expression holding a line break, and ngspice would read the text "
        "after it as a separate command or, behind a '+', as a continuation that "
        "drops the '+'"
    )
    CARRIAGE_RETURN = (
        "holds a carriage return, which ngspice drops, joining the text on either "
        "side of it"
    )
    #: The issue's bench: a 40 ps maximum step is declared and recorded.
    TRANSIENT = {
        "rates_mbps": [742.5],
        "transient": {"tstep_s": 10e-12, "tstop_s": 20e-9, "tmax_s": 40e-12},
        "analyses": [DECLARED],
    }

    @staticmethod
    def _card_line(number: int, line: str) -> str:
        return (
            f"is a raw 'TRIG' card whose line {number} {line!r} does not start with "
            "'+' and so is not part of the card: ngspice would run a command there "
            "separately"
        )

    def _load(self, measure: dict[str, str], **fields: object) -> tb_mod.Testbench:
        return load_testbench(self, {"netlist": "frag.spice", "measure": measure, **fields})

    def _refused(self, measure: dict[str, str], entry: str, problem: str, **fields: object):
        """``measure`` is refused on ``entry`` -- its quoted name, with the
        block it was expanded from when there is one -- for ``problem``, in
        one line naming the manifest, ``measure`` and the entry."""
        with self.assertRaises(ValueError) as caught:
            self._load(measure, **fields)
        message = str(caught.exception)
        self.assertRegex(message, r"^/.*/exp/testbench/tb\.json: ")
        self.assertEqual(
            message.split("tb.json: ", 1)[1], f"'measure' entry {entry} {problem}. {self.RULE}"
        )
        # The refusal is a ``--list`` row and a one-line CLI error.
        self.assertEqual(message.splitlines(), [message])

    def test_an_expression_takes_no_line_break_on_any_bench(self):
        """With or without a rate axis and a ``transient`` block: a hidden
        ``tran`` (the issue's false pass), a break before ``+1``, and a
        break at either end."""
        for bench, fields in (("rateless", {}), ("transient", self.TRANSIENT)):
            for label, brk in self.BREAKS.items():
                problem = self.CARRIAGE_RETURN if label == "CR" else self.EXPRESSION
                for first in (
                    f"0{brk}  {self.FINER}{brk}  let m_first = 0",
                    f"vecmax(v(x)){brk}+1",
                    f"v(x){brk}*2",
                    f"{brk}v(x)",
                    f"v(x){brk}",
                ):
                    with self.subTest(bench=bench, line_break=label, first=first):
                        self._refused(
                            {"first": first, "npts": "length(time)"}, "'first'", problem, **fields
                        )

    def test_a_declared_entry_between_generated_blocks_keeps_its_own_name(self):
        self._refused(
            {"card": self.CONTINUED, "late": "m_skr_d0\n*2", "z": "v(z)"},
            "'late'",
            self.EXPRESSION,
            input_pairs={
                "gate": "v(gin)", "supply": "v(vdd)",
                "pairs": {"d0": {"p": "v(d0p)", "n": "v(d0n)"}},
            },
            crossings={"gate": "v(g)", "ui": "v(tui)", "slots": 2, "signals": {"a": "v(a)"}},
        )

    def test_measure_pairs_cannot_hide_a_command_after_a_continuation(self):
        pairs = [("first", self.CONTINUED), ("npts", "length(time)")]
        manifest = {"netlist": "frag.spice", "measure": pairs, **self.TRANSIENT}
        tb = load_testbench(self, manifest)
        self.assertEqual(list(tb.measure.items()), pairs)

        pairs[0] = ("first", f"{self.CONTINUED}\n  {self.FINER}")
        with self.assertRaisesRegex(ValueError, r"tb\.json: 'measure' entry 'first'.*line 3"):
            load_testbench(self, manifest)

    def test_a_continued_card_cannot_replace_a_per_rate_window_with_the_default(self):
        tb = per_rate_testbench(self, measure={"first": self.CONTINUED})
        for rate, analysis in ((742.5, SHORT_TRAN_LINE), (270.0, DEFAULT_TRAN_LINE)):
            with self.subTest(rate=rate):
                deck = runner_mod.compose_deck(tb, fake_pdk(), make_point(rate_mbps=rate))
                self.assertIn(f"  {analysis}\n  meas tran m_first {self.CONTINUED}\n", deck)

        hidden = f"{self.CONTINUED}\n  {DEFAULT_TRAN_LINE}"
        with self.assertRaisesRegex(ValueError, r"tb\.json: 'measure' entry 'first'.*line 3"):
            per_rate_testbench(self, measure={"first": hidden})

    def test_a_raw_card_continued_with_a_plus_loads_and_reaches_the_deck_whole(self):
        """The continued card stays one ``meas`` command, in manifest order,
        ahead of the next entry's own command."""
        for label, card in (
            ("the issue's card", self.CONTINUED),
            ("lower case", "trig v(out) val=0.5 rise=1\n+ targ v(out) val=0.5 fall=1"),
            ("indented", f"{self.TRIG}\n  + {self.TARG}"),
            ("tab", f"{self.TRIG}\n\t+ {self.TARG}"),
            ("three lines", f"{self.TRIG}\n+ TARG v(out)\n+ VAL=0.5 FALL=1"),
            ("nothing behind the plus", f"{self.TRIG} {self.TARG}\n+"),
        ):
            with self.subTest(card=label):
                measure = {"before": "v(x)", "first": card, "npts": "length(time)"}
                tb = self._load(measure, **self.TRANSIENT)
                self.assertEqual(list(tb.measure.items()), list(measure.items()))
                deck = runner_mod.compose_deck(tb, fake_pdk(), make_point(rate_mbps=742.5))
                control = deck[deck.index(".control\n") : deck.index(".endc\n")]
                self.assertEqual(
                    control.split(f"  {self.DECLARED}\n", 1)[1],
                    "  let m_before = v(x)\n"
                    f"  meas tran m_first {card}\n"
                    "  let m_npts = length(time)\n"
                    "  print m_before\n"
                    "  print m_npts\n",
                )

    def test_single_line_entries_load_as_written(self):
        measure = {
            "npts": "length(time)",
            "upper": f"{self.TRIG} {self.TARG}",
            "lower": "trig v(out) val=0.5 rise=1 targ v(out) val=0.5 fall=1",
            "padded": "  TrIg v(out) VAL=0.5 RISE=1 TARG v(out) VAL=0.5 FALL=1  ",
            "ratio": "m_npts/2 + 1",
        }
        tb = self._load(measure, **self.TRANSIENT)
        self.assertEqual(list(tb.measure.items()), list(measure.items()))
        self.assertEqual(
            [name for name, expr in tb.measure.items() if tb_mod.is_raw_measure(expr)],
            ["upper", "lower", "padded"],
        )

    def test_a_command_on_any_line_after_a_raw_card_is_rejected(self):
        """Directly behind the card's first line, behind a valid
        continuation, and between two continuation lines -- whatever the
        command and whichever line ending carries it."""
        for command in self.COMMANDS:
            for label, brk in self.BREAKS.items():
                for where, card, line in (
                    ("behind the first line", f"{self.TRIG} {self.TARG}{brk}  {command}", 2),
                    ("behind a continuation", f"{self.CONTINUED}{brk}  {command}", 3),
                    (
                        "between continuations",
                        f"{self.TRIG}{brk}  {command}\n+ {self.TARG}",
                        2,
                    ),
                ):
                    # A bare carriage return ends no line: ngspice joins the
                    # command into the card, and the entry is refused for it.
                    problem = (
                        self.CARRIAGE_RETURN
                        if label == "CR"
                        else self._card_line(line, f"  {command}")
                    )
                    with self.subTest(command=command, line_break=label, where=where):
                        self._refused(
                            {"first": card, "npts": "length(time)"},
                            "'first'",
                            problem,
                            **self.TRANSIENT,
                        )

    def test_a_raw_card_line_that_is_no_continuation_is_rejected(self):
        for label, card, problem in (
            ("a blank line", f"{self.TRIG}\n\n+ {self.TARG}", self._card_line(2, "")),
            ("a comment", f"{self.TRIG}\n* note\n+ {self.TARG}", self._card_line(2, "* note")),
            ("a trailing break", f"{self.CONTINUED}\n", self._card_line(3, "")),
            (
                "a leading break",
                f"\n{self.TRIG} {self.TARG}",
                self._card_line(2, f"{self.TRIG} {self.TARG}"),
            ),
            ("no plus", f"{self.TRIG}\n{self.TARG}", self._card_line(2, self.TARG)),
            # A carriage return is no part of a continuation, alone or paired.
            ("a CRLF continuation", f"{self.TRIG}\r\n+ {self.TARG}", self.CARRIAGE_RETURN),
            ("a CR continuation", f"{self.TRIG}\r+ {self.TARG}", self.CARRIAGE_RETURN),
            ("a CR inside a line", f"{self.TRIG} TARG v(o\rut) VAL=0.5 FALL=1", self.CARRIAGE_RETURN),
        ):
            with self.subTest(card=label):
                self._refused({"first": card}, "'first'", problem)

    def test_crossings_rejects_a_hidden_command_before_expansion(self):
        hidden = f"v(vd)\n  {self.FINER}\n  let m_q = v(vd)"
        crossings = {"gate": "v(g)", "ui": "v(tui)", "slots": 2, "signals": {"a": hidden}}
        with self.assertRaisesRegex(
            ValueError, r"tb\.json: 'crossings' 'a' must be a node vector v\(\.\.\.\)\Z"
        ):
            self._load({"x": "v(x)"}, crossings=crossings)

    def test_carriage_return_in_transitions_names_the_expanded_measurement(self):
        self._refused(
            {"x": "v(x)"},
            "'lv_b10_y' (expanded from the 'transitions' block)",
            self.CARRIAGE_RETURN,
            transitions={
                "levels": {"b10": "v(glv10)", "b11": "v(glv11)"},
                "edges": {"fall": {"window": "v(gfall)", "from": "b10", "to": "b11"}},
                "signals": {"y": "v(y\r)"},
            },
        )

    def test_every_shipped_bench_loads_with_one_line_measurements(self):
        benches = [tb_mod.load(directory) for directory in tb_mod.discover(SIM_DIR)]
        self.assertGreaterEqual(len(benches), 2, "expected several shipped benches")
        for tb in benches:
            for name, expr in tb.measure.items():
                self.assertFalse(tb_mod.has_line_break(expr), f"{tb.name}: {name}")

    @unittest.skipUnless(shutil.which("ngspice"), "ngspice is needed to run the decks")
    def test_ngspice_runs_an_accepted_card_as_one_command(self):
        """Every continuation the loader accepts is one ``meas`` to ngspice:
        the declared transient runs once and the measurements are its own."""
        point = make_point(rate_mbps=742.5)
        pdk = metadata_pdk(self)
        pdk.design_include.parent.mkdir(parents=True)
        pdk.design_include.write_text("* empty design include\n")
        pdk.model_lib.write_text(
            "".join(f".lib {section}\n.endl {section}\n" for section in point.corner.sections)
        )
        fragment = "V1 in 0 PULSE(0 1 1n 100p 100p 5n 10n)\nR1 in out 1k\nC1 out 0 100f\n"
        readings = []
        for card in (
            f"{self.TRIG} {self.TARG}",
            self.CONTINUED,
            f"{self.TRIG}\n  + {self.TARG}",
            f"{self.TRIG}\n\t+ TARG v(out)\n+ VAL=0.5 FALL=1",
        ):
            with self.subTest(card=card):
                tb = load_testbench(
                    self,
                    {
                        "netlist": "frag.spice",
                        "measure": {"first": card, "npts": "length(time)"},
                        **self.TRANSIENT,
                    },
                    fragment,
                )
                run = subprocess.run(
                    ["ngspice", "-n", "-b"],
                    input=runner_mod.compose_deck(tb, pdk, point),
                    text=True, capture_output=True, cwd=tb.directory, timeout=60,
                )
                self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                self.assertEqual(run.stdout.count("No. of Data Rows"), 1, run.stdout)
                measured = runner_mod.parse_measurements(run.stdout)
                self.assertEqual(sorted(measured), ["first", "npts"], run.stdout)
                readings.append((measured["first"], measured["npts"]))
        # One run, so every spelling of the card reads the same waveform.
        self.assertEqual(len(set(readings)), 1, readings)


class CrossingSlotCheckTests(unittest.TestCase):
    """``crossings.check_slots`` (issue #2085): the loader holds every
    counted signal to the ``slots`` its shortest pulse walks, so the limit
    cannot lag a changed search depth.

    The issue's reproduction: ``sim/final-mux-stdcell`` wrote ``"max": 26``
    by hand on each of its four counts. With ``slots`` shortened to 2 the
    1 pF copy's shortest pulse read 2.958 UI -- its first interval -- where
    the whole window's is 0.959 UI, and the bench still passed, because the
    four maxima still read 26.
    """

    BENCH = SIM_DIR / "final-mux-stdcell" / "testbench"
    #: Crossing counts from the bench's first archived run
    #: (``records/20261225-210017-102dd54.md``): twelve ideal edges on each
    #: pad copy, 22 on the same-edge negative control.
    ARCHIVED = {"xn_c0": 12, "xn_c1": 12, "xn_c2": 12, "xn_se": 22}

    @staticmethod
    def _manifest(checks=None, **block) -> dict:
        manifest = {
            "netlist": "frag.spice",
            "analyses": ["op"],
            "measure": {"vout": "v(out)"},
            "crossings": {
                "gate": "v(g)",
                "ui": "v(tui)",
                "slots": 5,
                "signals": {"b": "v(vb)", "a": "v(va)"},
                **block,
            },
        }
        if checks is not None:
            manifest["checks"] = checks
        return manifest

    def _shipped_with_slots(self, slots: int) -> tb_mod.Testbench:
        """The shipped bench, loaded from a copy whose search walks ``slots``
        crossings and is otherwise the committed text."""
        bench = make_temp_dir(self) / "final-mux-stdcell" / "testbench"
        bench.mkdir(parents=True)
        manifest = json.loads((self.BENCH / tb_mod.MANIFEST_NAME).read_text())
        manifest["crossings"]["slots"] = slots
        netlist = self.BENCH / manifest["netlist"]
        _write_manifest(bench, manifest)
        (bench / netlist.name).write_bytes(netlist.read_bytes())
        return tb_mod.load(bench)

    def test_opting_in_derives_one_maximum_per_signal_in_signal_order(self):
        for slots in (2, 5, 26):
            with self.subTest(slots=slots):
                tb = load_testbench(self, self._manifest(check_slots=True, slots=slots))
                self.assertEqual(list(tb.checks), ["xn_b", "xn_a"])
                for check in tb.checks.values():
                    limits = tb_mod.configured_limits(check, tb_mod.POINT_CHECKS)
                    self.assertEqual(limits, {"max": slots})
                    self.assertIn(f"walks {slots} crossings", check["description"])
                # An ordinary check: it names a measurement and grades.
                self.assertLessEqual(tb.checks.keys(), tb.measure.keys())
                tb_mod.validate_checks(tb)

    def test_a_graded_count_cannot_share_an_ngspice_vector_with_a_declared_measurement(self):
        manifest = self._manifest(check_slots=True)
        manifest["measure"]["XN_A"] = "0"
        with self.assertRaisesRegex(ValueError, r"duplicate measurement names \['XN_A', 'xn_a'\]"):
            load_testbench(self, manifest)

    def test_a_manifest_check_on_a_counted_signal_keeps_its_other_limits(self):
        tb = load_testbench(
            self,
            self._manifest(
                {
                    "vout": {"min": 0.5},
                    "xn_a": {"min": 3, "max_spread_pct": 10.0, "description": "the control"},
                },
                check_slots=True,
            ),
        )
        # Derived checks lead in signal order; the manifest's others follow.
        self.assertEqual(list(tb.checks), ["xn_b", "xn_a", "vout"])
        self.assertEqual(
            tb.checks["xn_a"],
            {"max": 5, "min": 3, "max_spread_pct": 10.0, "description": "the control"},
        )
        self.assertEqual(tb.checks["vout"], {"min": 0.5})
        self.assertIn("walks 5 crossings", tb.checks["xn_b"]["description"])

    def test_an_explicit_maximum_beside_the_derived_one_is_refused(self):
        # A larger one is the defect; an equal or unset one is still a
        # second statement of the depth that a changed 'slots' leaves behind.
        for competing in (26, 5, 4, None):
            with self.subTest(max=competing):
                with self.assertRaisesRegex(
                    ValueError,
                    r"tb\.json: check 'xn_a' sets 'max', but 'crossings\.check_slots' "
                    r"derives that limit from 'crossings\.slots' \(5\)",
                ):
                    load_testbench(
                        self,
                        self._manifest({"xn_a": {"min": 3, "max": competing}}, check_slots=True),
                    )

    def test_without_the_option_checks_load_as_the_manifest_wrote_them(self):
        """The legacy form: hand-written maxima stay legal, nothing is added
        or reordered, and a block with no checks grades nothing."""
        written = {"xn_a": {"max": 26, "min": 3}, "vout": {"min": 0.5}}
        for block in ({}, {"check_slots": False}):
            with self.subTest(block=block):
                tb = load_testbench(self, self._manifest(written, **block))
                self.assertEqual(list(tb.checks.items()), list(written.items()))
                self.assertEqual(load_testbench(self, self._manifest(**block)).checks, {})
        self.assertEqual(
            list(load_testbench(self, self._manifest(check_slots=True)).measure),
            list(load_testbench(self, self._manifest()).measure),
        )

    def test_a_malformed_check_or_option_is_still_refused_by_name(self):
        with self.assertRaisesRegex(ValueError, r"check 'xn_a' must be a map of limits, not int"):
            load_testbench(self, self._manifest({"xn_a": 26}, check_slots=True))
        with self.assertRaisesRegex(ValueError, r"'crossings\.check_slots' must be true or false"):
            load_testbench(self, self._manifest(check_slots="yes"))

    def test_the_shipped_bench_writes_its_search_depth_once(self):
        manifest = json.loads((self.BENCH / tb_mod.MANIFEST_NAME).read_text())
        block = manifest["crossings"]
        self.assertIs(block["check_slots"], True)
        # The manifest keeps the negative control's floor and no maximum.
        self.assertEqual(list(manifest["checks"]), ["xn_se"])
        self.assertEqual(
            tb_mod.configured_limits(manifest["checks"]["xn_se"], tb_mod.POINT_CHECKS),
            {"min": 13},
        )
        tb = tb_mod.load(self.BENCH)
        self.assertEqual(list(tb.checks), [f"xn_{tag}" for tag in block["signals"]])
        limits = {
            name: tb_mod.configured_limits(check, tb_mod.POINT_CHECKS)
            for name, check in tb.checks.items()
        }
        depth = {"max": block["slots"]}
        self.assertEqual(
            limits,
            {"xn_c0": depth, "xn_c1": depth, "xn_c2": depth, "xn_se": {"min": 13, **depth}},
        )
        self.assertTrue(tb.checks["xn_se"]["description"].startswith("Negative control"))

    def test_the_skew_bench_stays_ungraded(self):
        tb = tb_mod.load(SIM_DIR / "final-mux-stdcell-skew")
        self.assertTrue(any(name.startswith("xn_") for name in tb.measure))
        self.assertEqual(tb.checks, {})

    def test_a_shortened_search_fails_the_counts_it_no_longer_covers(self):
        """The archived counts against the shipped bench at each depth: a
        search shorter than a signal's count fails that signal, and the
        shipped 26 (like 22, the largest count) passes."""
        point = make_point("ss", 125.0, 2.97, 270.0)
        expected = {
            2: [("xn_c0", "max"), ("xn_c1", "max"), ("xn_c2", "max"), ("xn_se", "max")],
            13: [("xn_se", "max")],
            22: [],
            26: [],
        }
        for slots, failing in expected.items():
            with self.subTest(slots=slots):
                tb = self._shipped_with_slots(slots)
                result = runner_mod.PointResult(
                    point=point, status="ok", measurements=dict(self.ARCHIVED)
                )
                verdict = report_mod.evaluate_results(tb, [result], expected_points=1)
                self.assertEqual(
                    [(f["measurement"], f["kind"]) for f in verdict["failures"]], failing
                )
                limits = {f["limit"] for f in verdict["failures"]}
                self.assertEqual(limits, {slots} if failing else set())
                self.assertEqual(verdict["status"], "fail" if failing else "pass")

    def test_the_negative_control_floor_survives_the_merge(self):
        """A bench that cannot see the same-edge defect still fails: the
        control's count at the ideal 12 is under its floor of 13."""
        tb = tb_mod.load(self.BENCH)
        blind = {**self.ARCHIVED, "xn_se": 12}
        result = runner_mod.PointResult(
            point=make_point("ss", 125.0, 2.97, 270.0), status="ok", measurements=blind
        )
        failures = report_mod.evaluate_results(tb, [result], expected_points=1)["failures"]
        self.assertEqual(
            [(f["measurement"], f["kind"], f["limit"]) for f in failures], [("xn_se", "min", 13)]
        )


class RateAxisTests(unittest.TestCase):
    """Issue #2042: ``rates_mbps`` meets the sweep check before it is
    converted. The grid crosses every PVT point with every entry, so a rate
    written twice would put its points in the grid twice and an envelope
    graded against that grid would count each of their readings twice."""

    TRANSIENT = {
        "netlist": "frag.spice",
        "measure": {"x": "v(x)"},
        "transient": {"tstep_s": 2e-12, "tstop_s": 20e-9},
        "analyses": [DEFAULT_TRAN_LINE],
    }
    REFUSAL = r"tb\.json: 'rates_mbps' sweep needs a list of distinct finite numeric values$"

    def test_rates_load_as_floats_in_the_order_written(self):
        for written in ([742.5, 270.0], [270, 742.5], [270.0, 1485, 742.5], [540]):
            with self.subTest(rates_mbps=written):
                tb = load_testbench(self, {**self.TRANSIENT, "rates_mbps": written})
                self.assertEqual(tb.rates_mbps, tuple(written))
                self.assertEqual({type(r) for r in tb.rates_mbps}, {float})
                grid = corners_mod.resolve_grid(tb)
                # The order written is the order each PVT point is run in.
                self.assertEqual(
                    [p.rate_mbps for p in grid.points[: len(written)]], written
                )
                self.assertEqual(len(grid.points), 45 * len(written))

    def test_an_omitted_or_empty_list_is_a_bench_with_no_rate_axis(self):
        rateless = {"netlist": "frag.spice", "measure": {"x": "v(x)"}}
        for label, manifest in (("omitted", rateless), ("empty", {**rateless, "rates_mbps": []})):
            with self.subTest(rates_mbps=label):
                tb = load_testbench(self, manifest)
                self.assertEqual(tb.rates_mbps, ())
                grid = corners_mod.resolve_grid(tb)
                self.assertIsNone(grid.rates_mbps)
                self.assertEqual({p.rate_mbps for p in grid.points}, {None})
                self.assertEqual(len(grid.points), 45)
        # Neither adds a rate axis for a 'transient' block to pair with.
        for label, rates in (("omitted", {}), ("empty", {"rates_mbps": []})):
            with self.subTest(transient_beside=label):
                with self.assertRaisesRegex(ValueError, "must be declared together"):
                    load_testbench(self, {**self.TRANSIENT, **rates})

    def test_a_rate_written_twice_is_refused(self):
        repeats = {
            "the first rate again": [742.5, 270.0, 742.5],
            "the last rate again": [742.5, 270.0, 270.0],
            "one rate twice": [270.0, 270.0],
            "an integer beside its float": [270, 270.0],
            "a float beside its integer": [742.5, 270.0, 270],
            "two integers that are one float": [2**53, 2**53 + 1],
        }
        for label, rates in repeats.items():
            with self.subTest(rates_mbps=label):
                with self.assertRaisesRegex(ValueError, self.REFUSAL):
                    load_testbench(self, {**self.TRANSIENT, "rates_mbps": rates})

    def test_unique_per_rate_windows_still_require_distinct_rates(self):
        with self.assertRaisesRegex(ValueError, self.REFUSAL):
            per_rate_testbench(self, rates_mbps=[742.5, 270, 742.5])

    def test_anything_but_a_list_of_finite_numbers_is_refused(self):
        malformed = {
            "a string": "270",
            "an empty string": "",
            "a bare number": 742.5,
            "null": None,
            "a map": {"742.5": DEFAULT_TRAN_LINE},
            "an empty map": {},
            "a quoted number": [742.5, "270"],
            "a boolean": [True],
            "a boolean beside a number": [742.5, False],
            "a null entry": [742.5, None],
            "an infinity": [742.5, float("inf")],
            "a NaN": [float("nan")],
            "an integer too large for a float": [742.5, 10**400],
            "a nested list": [[742.5, 270.0]],
        }
        for label, rates in malformed.items():
            # Beside a 'transient' block and without one: the refusal is the
            # rate list's own, whatever else the manifest declares.
            for beside, manifest in (
                ("transient", self.TRANSIENT),
                ("no transient", {"netlist": "frag.spice", "measure": {"x": "v(x)"}}),
            ):
                with self.subTest(rates_mbps=label, beside=beside):
                    with self.assertRaisesRegex(ValueError, self.REFUSAL):
                        load_testbench(self, {**manifest, "rates_mbps": rates})


class FiniteNumberTests(unittest.TestCase):
    """``is_finite_number`` -- the one number rule for a manifest's sweep
    values and for what the ``klt sim`` report readers count as a reading or
    a coordinate (issue #1937)."""

    def test_only_a_finite_int_or_float_is_a_number(self):
        for value in (0, -3, 2.5, -0.0, 1.5e308, 2**1023):
            with self.subTest(value=repr(value)[:12]):
                self.assertIs(tb_mod.is_finite_number(value), True)
        unusable = (float("inf"), float("-inf"), float("nan"), 2**1024, -(10**400))
        for value in (*unusable, True, False, None, "2", [1], {"value": 1}):
            with self.subTest(value=repr(value)[:12]):
                self.assertIs(tb_mod.is_finite_number(value), False)

    def test_the_loader_holds_sweep_values_to_it(self):
        def load_with(values):
            return load_testbench(
                self,
                {
                    "netlist": "frag.spice",
                    "measure": {"x": "v(x)"},
                    "params": {"duty_pct": 50},
                    "envelope_sweeps": {"duty_pct": values},
                },
            )

        swept = load_with([50, 44.375]).envelope_sweeps
        self.assertEqual(swept, {"duty_pct": (50, 44.375)})
        # Each value stays the number the manifest wrote: nothing is converted.
        self.assertEqual([type(v) for v in swept["duty_pct"]], [int, float])
        # An integer too large for a float is refused as a manifest error,
        # like the rest, rather than escaping as an OverflowError.
        for bad in (float("inf"), float("nan"), 10**400, True, "45"):
            with self.subTest(bad=repr(bad)[:12]):
                with self.assertRaisesRegex(ValueError, "distinct finite numeric values"):
                    load_with([50, bad])
        for bad in ([], "45", [50, 50.0]):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(
                    ValueError, "'duty_pct' sweep needs a nonempty list of distinct finite"
                ):
                    load_with(bad)

    def test_supply_fields_refuse_booleans_and_unusable_numbers_before_conversion(self):
        manifest = {"netlist": "frag.spice", "measure": {"x": "v(x)"}}
        invalid = (
            True, False, None, [], {}, "", "3V", "NaN", "-1e999",
            float("inf"), float("-inf"), float("nan"), 10**400,
        )
        for key in ("nominal_supply_v", "supply_tolerance"):
            for value in invalid:
                with self.subTest(key=key, value=value), self.assertRaisesRegex(
                    ValueError, rf"tb\.json: '{key}'.*finite"
                ):
                    load_testbench(self, {**manifest, key: value})

    def test_supply_strings_are_floats_and_only_the_rails_are_rounded(self):
        tb = load_testbench(
            self,
            {
                "netlist": "frag.spice", "measure": {"x": "v(x)"},
                "nominal_supply_v": "3.1234567", "supply_tolerance": "7.5e-2",
            },
        )
        self.assertEqual(tb.provenance()["nominal_supply_v"], 3.1234567)
        self.assertEqual(tb.provenance()["supply_tolerance"], 0.075)
        grid = corners_mod.resolve_grid(tb)
        # Rounding the nominal before applying the tolerance gives 2.889198.
        self.assertEqual(grid.supplies, (2.889197, 3.123457, 3.357716))

    def test_the_loader_holds_temperatures_to_the_sweep_rule(self):
        """Issue #1993: ``temperatures_c`` meets the sweep check before it is
        converted, so an empty list cannot leave a grid with no point to
        fail, and a string is not read as one temperature per character."""

        def load_with(**manifest):
            return load_testbench(
                self, {"netlist": "frag.spice", "measure": {"x": "v(x)"}, **manifest}
            )

        self.assertEqual(load_with().temperatures_c, (-40.0, 27.0, 125.0))
        self.assertEqual(load_with(temperatures_c=[125]).temperatures_c, (125.0,))
        # Manifest order is kept and every value is a float, a fraction included.
        ordered = load_with(temperatures_c=[125, -40, 4.5]).temperatures_c
        self.assertEqual(ordered, (125.0, -40.0, 4.5))
        self.assertEqual({type(t) for t in ordered}, {float})
        malformed = {
            "an empty list": [],
            "a string": "125",
            "a bare number": 125,
            "null": None,
            "a boolean": [True],
            "a boolean beside a number": [27, False],
            "a repeat": [27, 27],
            "a repeat across int and float": [27, 27.0],
            "a quoted number": [27, "125"],
            "an infinity": [27, float("inf")],
            "a NaN": [float("nan")],
            "an integer too large for a float": [27, 10**400],
            "a nested list": [[27]],
        }
        for label, value in malformed.items():
            with self.subTest(temperatures_c=label):
                with self.assertRaisesRegex(
                    ValueError,
                    r"tb\.json: 'temperatures_c' sweep needs a nonempty list of distinct "
                    "finite numeric values$",
                ):
                    load_with(temperatures_c=value)


class DuplicateKeyTests(unittest.TestCase):
    """Issue #2031: a key an object of the manifest repeats is refused while
    the file is decoded, naming the manifest and the key. ``json.loads`` kept
    only the last member, so two ``min`` lines in one check loaded as one
    limit, whichever came last, and every check after loading read the one
    surviving entry: nothing downstream could see the repeat. Every case is
    raw JSON, since ``json.dumps`` cannot write a repeat. ``test_cli.py``
    covers the refusal through ``--list``, the path CI gates on."""

    FIELDS = ("measure", "params", "checks", "transient")
    REFUSAL = r"tb\.json: object repeats key '%s' -- combine the entries into one$"

    def _assert_refused(self, text: str, key: str) -> None:
        with self.assertRaisesRegex(ValueError, self.REFUSAL % key):
            load_testbench(self, text)

    @staticmethod
    def _member(key: str, value: object) -> str:
        return f"{json.dumps(key)}: {json.dumps(value)}"

    def test_two_floors_in_one_check_are_refused_in_either_order(self):
        """The issue's reproduction: which of two ``min`` lines came last in
        a copy of ``cml-driver-eye-mask``'s manifest flipped 90 archived
        readings between PASS and six failures."""
        for order in ('"min": 0.2, "min": 0.9', '"min": 0.9, "min": 0.2'):
            with self.subTest(order=order):
                self._assert_refused(
                    '{"netlist": "frag.spice", "measure": {"margin": "v(out)"}, '
                    '"checks": {"margin": {%s}}}' % order,
                    "min",
                )

    def test_a_repeat_in_any_object_of_the_manifest_is_refused(self):
        """From the top level to a rate map two objects down, the refusal is
        the same and names the repeated key."""
        self._assert_refused(
            '{"netlist": "frag.spice", "netlist": "frag.spice", "measure": {"vout": "v(out)"}}',
            "netlist",
        )
        base = '{"netlist": "frag.spice", "measure": {"vout": "v(out)"}, %s}'
        repeated = {
            "measure": ('"measure": {"vout": "v(out)", "vout": "v(cm)"}', "vout"),
            "a top-level field written twice": (
                '"measure": {"vcm": "v(cm)"}',
                "measure",
            ),
            "params": ('"params": {"iload": "10u", "iload": "20u"}', "iload"),
            "a check": ('"checks": {"vout": {"min": 0}, "vout": {"max": 1}}', "vout"),
            "transient": (
                '"transient": {"tstep_s": 2e-12, "tstop_s": 20e-9, "tstop_s": 99e-9}',
                "tstop_s",
            ),
            "transient.tstop_s_by_rate": (
                '"transient": {"tstep_s": 2e-12, "tstop_s": 20e-9, '
                '"tstop_s_by_rate": {"742.5": 5e-9, "742.5": 9e-9}}',
                "742.5",
            ),
            "analyses_by_rate": (
                '"analyses_by_rate": {"742.5": "tran 2e-12 5e-9", "742.5": "tran 2e-12 9e-9"}',
                "742.5",
            ),
            "transitions.levels": (
                '"transitions": {"levels": {"lo": "v(a)", "lo": "v(b)"}, "edges": {"rise": {}}, '
                '"signals": {"c0": "v(c0)"}}',
                "lo",
            ),
            "crossings.signals": (
                '"crossings": {"slots": 2, "gate": "v(ck)", "ui": "v(ui)", '
                '"signals": {"out": "v(out)", "out": "v(cm)"}}',
                "out",
            ),
            "envelope_sweeps": (
                '"params": {"duty_pct": 50}, '
                '"envelope_sweeps": {"duty_pct": [50], "duty_pct": [40]}',
                "duty_pct",
            ),
        }
        for where, (member, key) in repeated.items():
            with self.subTest(where=where):
                self._assert_refused(base % member, key)

    def test_an_escaped_spelling_of_the_repeated_key_is_refused(self):
        """``json`` decodes an escape before the object is built, so
        ``\\u006din`` is ``min`` to the rule, whichever side of the repeat it
        is written on."""
        check = (
            '{"netlist": "frag.spice", "measure": {"vout": "v(out)"}, '
            '"checks": {"vout": {%s}}}'
        )
        spellings = (
            ('"min": 0.2', '"\\u006din": 0.9', "min"),
            ('"\\u006din": 0.2', '"min": 0.9', "min"),
            ('"m\\u0069n": 0.2', '"mi\\u006e": 0.9', "min"),
            ('"\\u006d\\u0069\\u006e": 0.2', '"min": 0.9', "min"),
            ('"description": "a"', '"\\u0064escription": "b"', "description"),
        )
        for first, second, key in spellings:
            with self.subTest(first=first, second=second):
                self._assert_refused(check % f"{first}, {second}", key)

    def test_the_same_key_in_two_objects_loads(self):
        """Uniqueness is scoped to the one object: ``min`` under every
        check, ``description`` at three depths, ``vout`` as a parameter, a
        measurement and a check, and ``742.5`` in two rate maps is a legal
        manifest, each member kept where it was written."""
        tb = load_testbench(
            self,
            '{"description": "top", "netlist": "frag.spice", "params": {"vout": "1"},'
            ' "measure": {"vcm": "v(cm)", "vout": "v(out)"},'
            ' "checks": {"vout": {"min": 0, "description": "single-ended"},'
            '  "vcm": {"description": "common mode", "min": 1}},'
            ' "rates_mbps": [742.5, 270.0], "analyses": ["tran 2e-12 20e-9"],'
            ' "analyses_by_rate": {"742.5": "tran 2e-12 5e-9"},'
            ' "transient": {"tstep_s": 2e-12, "tstop_s": 20e-9,'
            '  "tstop_s_by_rate": {"742.5": 5e-9}}}',
        )
        self.assertEqual(tb.description, "top")
        self.assertEqual(tb.params, {"vout": "1"})
        self.assertEqual(tb.measure, {"vcm": "v(cm)", "vout": "v(out)"})
        self.assertEqual(
            tb.checks,
            {
                "vout": {"min": 0, "description": "single-ended"},
                "vcm": {"description": "common mode", "min": 1},
            },
        )
        self.assertEqual(list(tb.checks), ["vout", "vcm"])
        self.assertEqual(tb.analyses_by_rate, {742.5: "tran 2e-12 5e-9"})
        self.assertEqual(tb.transient["tstop_s_by_rate"], {"742.5": 5e-9})

    def test_an_array_of_unique_pairs_loads_and_a_repeated_name_is_refused(self):
        """``dict()`` accepted a JSON array of pairs for ``measure``,
        ``checks`` and ``transient``, and kept the last of a repeated name as
        silently as a repeated object member. The unique array still loads;
        the repeated one meets the same refusal."""
        measure = ', "measure": {"vout": "v(out)"}'
        transient = measure + ', "rates_mbps": [742.5], "analyses": ["tran 2e-12 20e-9"]'
        for field, before, pairs, again in (
            ("measure", "", [["vout", "v(out)"], ["vcm", "v(cm)"]], ["vout", "v(cm)"]),
            ("checks", measure, [["vout", {"min": 0}], ["vcm", {"max": 1}]], ["vout", {"max": 1}]),
            ("transient", transient, [["tstep_s", 2e-12], ["tstop_s", 20e-9]], ["tstop_s", 20e-9]),
        ):
            def text(members: list) -> str:
                return '{"netlist": "frag.spice"%s, "%s": %s}' % (
                    before,
                    field,
                    json.dumps(members),
                )

            with self.subTest(field=field, members="unique"):
                self.assertEqual(getattr(load_testbench(self, text(pairs)), field), dict(pairs))
            with self.subTest(field=field, members="repeated"):
                self._assert_refused(text([*pairs, again]), again[0])

    def test_params_stays_an_object(self):
        """A ``params`` that is not an object never loaded -- its entries
        were read with ``.items()``. The refusal names the manifest and the
        field now instead of surfacing as an ``AttributeError``."""
        for value, kind in (
            ('[["iload", "10u"]]', "list"),
            ('["10u"]', "list"),
            ("null", "NoneType"),
            ('"10u"', "str"),
            ("5", "int"),
        ):
            with self.subTest(params=value):
                with self.assertRaisesRegex(
                    ValueError,
                    rf"tb\.json: 'params' must be a map of parameter -> value, not {kind}$",
                ):
                    load_testbench(
                        self,
                        '{"netlist": "frag.spice", "measure": {"vout": "v(out)"}, '
                        '"params": %s}' % value,
                    )

    def test_every_member_of_the_shipped_manifests_is_refused_when_doubled(self):
        """Each member of the four fields in every shipped manifest, written
        twice in place. The refusal comes while the file is decoded, before
        the netlist the manifest names is looked for, so the bench's own
        netlist and DUT are never read: the doubled text is handed to the
        loader in place of its read of the file."""
        bench = make_temp_dir(self) / "exp" / "testbench"
        bench.mkdir(parents=True)
        _write_manifest(bench, {"netlist": "frag.spice", "measure": {"vout": "v(out)"}})
        manifest = bench / tb_mod.MANIFEST_NAME
        shipped = sorted(SIM_DIR.glob(f"*/{tb_mod.TESTBENCH_DIRNAME}/{tb_mod.MANIFEST_NAME}"))
        self.assertTrue(shipped)
        doubled = 0
        for path in shipped:
            decoded = json.loads(path.read_text(encoding="utf-8"))
            written = {key: self._member(key, value) for key, value in decoded.items()}
            for field in self.FIELDS:
                entries = decoded.get(field, {})
                members = [self._member(name, limit) for name, limit in entries.items()]
                around = ", ".join(member for key, member in written.items() if key != field)
                for index, name in enumerate(entries):
                    text = "{%s, %s: {%s}}" % (
                        around,
                        json.dumps(field),
                        ", ".join(
                            [*members[:index], *members[index : index + 1] * 2, *members[index + 1 :]]
                        ),
                    )
                    with (
                        self.subTest(bench=path.parent.parent.name, field=field, name=name),
                        mock.patch.object(tb_mod, "digest_and_text", return_value=("", text)),
                        self.assertRaises(ValueError) as caught,
                    ):
                        tb_mod.load(bench)
                    self.assertEqual(
                        str(caught.exception),
                        f"{manifest}: object repeats key {name!r} -- "
                        "combine the entries into one",
                    )
                    doubled += 1
        self.assertGreater(doubled, 0)


class MeasurementNameTests(unittest.TestCase):
    """All measurement declarations share ngspice's vector names (#2123)."""

    TRANSITIONS = {
        "levels": {"lo": "v(lo)", "hi": "v(hi)"},
        "edges": {"rise": {"window": "v(g)", "from": "lo", "to": "hi"}},
        "signals": {"c2": "v(out)"},
    }
    INPUT_PAIRS = {
        "gate": "v(g)",
        "supply": "v(vdd)",
        "pairs": {"d0": {"p": "v(dp)", "n": "v(dn)"}},
    }
    CROSSINGS = {"gate": "v(g)", "ui": "v(ui)", "slots": 2, "signals": {"c1": "v(out)"}}

    def _load_with_blocks(self, measure):
        return load_testbench(
            self,
            {
                "netlist": "frag.spice",
                "crossings": self.CROSSINGS,
                "measure": measure,
                "input_pairs": self.INPUT_PAIRS,
                "transitions": self.TRANSITIONS,
            },
        )

    def test_explicit_names_collide_in_either_order(self):
        for names in (("Rise", "rise"), ("rise", "Rise")):
            with self.subTest(names=names), self.assertRaisesRegex(
                ValueError, r"tb\.json: .*\['Rise', 'rise'\]"
            ):
                load_testbench(
                    self, {"netlist": "frag.spice", "measure": dict.fromkeys(names, "1")}
                )

    def test_generated_names_cannot_be_redefined_even_with_different_case(self):
        generated = ["xn_c1", "trise_c2", "skr_d0"]
        for names in (generated, [name.upper() for name in generated]):
            with self.subTest(names=names):
                with self.assertRaises(ValueError) as caught:
                    self._load_with_blocks(dict.fromkeys(names, "1"))
                conflicts = sorted(set(generated + names))
                self.assertIn(f"duplicate measurement names {conflicts}", str(caught.exception))

    def test_tags_differing_only_in_case_collide_within_a_generated_block(self):
        for field, block, name in (
            ("transitions", self.TRANSITIONS, "trise"),
            ("crossings", self.CROSSINGS, "xn"),
        ):
            with self.subTest(field=field), self.assertRaisesRegex(
                ValueError, f"'{name}_Y', '{name}_y'"
            ):
                signals = {"y": "v(a)", "Y": "v(b)"}
                manifest = {"netlist": "frag.spice", "measure": {"other": "1"}}
                load_testbench(self, {**manifest, field: {**block, "signals": signals}})

    def test_invalid_vector_names_are_still_refused(self):
        for name in ("bad-name", "___"):
            with self.subTest(name=name), self.assertRaisesRegex(
                ValueError, f"measurement name {name!r} must be alphanumeric/underscore"
            ):
                self._load_with_blocks({name: "1"})

    def test_distinct_names_keep_their_spelling_expressions_and_order(self):
        declared = {"Rise": "m_trise_c2", "half": "m_Rise/2"}
        tb = self._load_with_blocks(declared)
        expected = [
            *tb_mod.expand_transitions(self.TRANSITIONS, "tb.json").items(),
            *tb_mod.expand_input_pairs(self.INPUT_PAIRS, "tb.json").items(),
            *declared.items(),
            *tb_mod.expand_crossings(self.CROSSINGS, "tb.json").items(),
        ]
        self.assertEqual(list(tb.measure.items()), expected)


class CheckKeyTests(unittest.TestCase):
    """``validate_checks``: a check holds the grading keys and its metadata,
    nothing else (issue #1980), and every limit it sets is a finite number
    (issue #2038). ``test_cli.py`` covers both through ``--list``, the path
    CI gates on."""

    #: Every limit a check can set, point limits first.
    LIMIT_KEYS = (*tb_mod.POINT_CHECKS, *tb_mod.SPREAD_CHECKS)

    #: Values no limit can be, each with what its refusal says it was read as.
    NOT_A_LIMIT = (
        (False, "the boolean false"),
        (True, "the boolean true"),
        ("50.0", "a string"),
        ("", "a string"),
        ([2.0], "an array"),
        ({"value": 2.0}, "an object"),
        (float("inf"), "inf"),
        (float("-inf"), "-inf"),
        (float("nan"), "nan"),
        (10**400, "an integer too large for a float"),
    )

    #: Numbers a limit can be, the edges of the rule included: zero in each
    #: spelling, the smallest subnormal, and the largest integer and float a
    #: float can hold.
    A_LIMIT = (0, 0.0, -0.0, 5e-324, -5e-324, -3, 2.5, 1.5e308, 2**1023)

    @staticmethod
    def _refusal(manifest, key, read_as) -> str:
        return (
            f"{manifest}: check 'vout' limit {key!r} must be a finite number, "
            f"or null to leave it unset, not {read_as}"
        )

    def _load(self, check):
        return load_testbench(
            self,
            {"netlist": "frag.spice", "measure": {"vout": "v(out)"}, "checks": {"vout": check}},
        )

    def test_every_grading_key_loads_and_a_null_limit_stays_unset(self):
        check = {
            "min": 0,
            "max": None,
            "max_spread_pct": 10.0,
            "min_spread_pct": None,
            "description": "output level",
        }
        self.assertEqual(
            list(check), [*tb_mod.POINT_CHECKS, *tb_mod.SPREAD_CHECKS, *tb_mod.CHECK_METADATA_KEYS]
        )
        self.assertEqual(self._load(check).checks, {"vout": check})
        self.assertEqual(self._load({}).checks, {"vout": {}})

    def test_every_unknown_key_of_a_check_is_quoted(self):
        with self.assertRaises(ValueError) as caught:
            self._load({"min": 0, "Max": 2, "max": 3, "unit": "V"})
        self.assertIn(
            f"{tb_mod.MANIFEST_NAME}: check 'vout' has unknown key(s) 'Max', 'unit' -- "
            "a check holds only min, max, max_spread_pct, min_spread_pct, description,",
            str(caught.exception),
        )

    def test_a_check_that_is_not_a_map_is_refused_by_name(self):
        for check, kind in ((2e-12, "float"), (["max", 2.0], "list"), ("max", "str"), (None, "NoneType")):
            with self.subTest(check=check):
                with self.assertRaisesRegex(
                    ValueError, rf"check 'vout' must be a map of limits, not {kind}$"
                ):
                    self._load(check)

    def test_a_limit_that_is_not_a_finite_number_is_refused_by_name(self):
        """Issue #2038: Python compares a boolean as 0 or 1, so a limit
        written ``false`` loaded and a 50 % minimum spread held against a
        flat 0 % sweep read as met. Each of the four limits is held to
        ``is_finite_number``, and its refusal names the manifest, the
        measurement and the limit. One loaded bench serves every case."""
        tb = self._load({})
        manifest = tb.directory / tb_mod.MANIFEST_NAME
        for key in self.LIMIT_KEYS:
            for value, read_as in self.NOT_A_LIMIT:
                with self.subTest(key=key, value=repr(value)[:12]):
                    self.assertIs(tb_mod.is_finite_number(value), False)
                    with self.assertRaises(ValueError) as caught:
                        tb_mod.validate_checks(replace(tb, checks={"vout": {key: value}}))
                    self.assertEqual(
                        str(caught.exception), self._refusal(manifest, key, read_as)
                    )

    def test_a_bad_limit_is_found_behind_valid_ones_and_after_the_key_check(self):
        tb = self._load({})
        manifest = tb.directory / tb_mod.MANIFEST_NAME
        # The first bad limit in report order is the one named, whatever
        # order the manifest wrote them in and whatever sits beside it.
        check = {"min_spread_pct": False, "description": "d", "max": True, "min": 0}
        with self.assertRaises(ValueError) as caught:
            tb_mod.validate_checks(replace(tb, checks={"ok": {"max": 1.0}, "vout": check}))
        self.assertEqual(
            str(caught.exception), self._refusal(manifest, "max", "the boolean true")
        )
        # A misspelled key is still reported first: its value is never read.
        with self.assertRaisesRegex(ValueError, r"check 'vout' has unknown key\(s\) 'Max' -- "):
            tb_mod.validate_checks(replace(tb, checks={"vout": {"Max": True, "min": False}}))
        # A description grades nothing and is not held to the number rule.
        tb_mod.validate_checks(replace(tb, checks={"vout": {"max": 1, "description": True}}))

    def test_every_finite_number_is_a_limit_and_a_null_one_stays_unset(self):
        tb = self._load({})
        for key in self.LIMIT_KEYS:
            for value in (*self.A_LIMIT, None):
                with self.subTest(key=key, value=repr(value)[:12]):
                    check = {key: value, "description": "kept"}
                    edited = replace(tb, checks={"vout": check})
                    tb_mod.validate_checks(edited)
                    # Nothing is converted or dropped: the check is as written.
                    self.assertEqual(
                        list(edited.checks["vout"].items()),
                        [(key, value), ("description", "kept")],
                    )
                    self.assertIs(type(edited.checks["vout"][key]), type(value))
                    # Zero is a limit; only null leaves one unset.
                    configured = tb_mod.configured_limits(check, self.LIMIT_KEYS)
                    self.assertEqual(list(configured), [] if value is None else [key])
                    if value is not None:
                        self.assertIs(configured[key], value)

    def test_configured_limits_keep_the_order_of_the_kinds_asked_for(self):
        check = {"min_spread_pct": 0, "max": 0.0, "description": "d", "min": None}
        self.assertEqual(
            list(tb_mod.configured_limits(check, self.LIMIT_KEYS).items()),
            [("max", 0.0), ("min_spread_pct", 0)],
        )
        self.assertEqual(tb_mod.configured_limits(check, tb_mod.POINT_CHECKS), {"max": 0.0})
        self.assertEqual(
            tb_mod.configured_limits(check, tb_mod.SPREAD_CHECKS), {"min_spread_pct": 0}
        )
        self.assertEqual(tb_mod.configured_limits({}, self.LIMIT_KEYS), {})

    def _load_literal(self, key: str, literal: str):
        """The manifest whose ``vout`` check sets ``key`` to the JSON text
        ``literal``, and what the real loader makes of it."""
        directory = make_temp_dir(self) / "exp" / tb_mod.TESTBENCH_DIRNAME
        directory.mkdir(parents=True)
        manifest = _write_manifest(
            directory,
            {
                "netlist": "frag.spice",
                "measure": {"vout": "v(out)"},
                "checks": {"vout": {key: "LIMIT", "description": "output level"}},
            },
        )
        text = manifest.read_text()
        self.assertEqual(text.count('"LIMIT"'), 1)
        manifest.write_text(text.replace('"LIMIT"', literal))
        return manifest, lambda: tb_mod.load(directory)

    def test_the_loader_applies_the_rule_to_the_manifest_text(self):
        """The literals as an author writes them: ``json`` decodes an
        out-of-range number to an infinity and accepts ``NaN``, and an
        integer literal has no size limit a float shares."""
        refused = {
            "false": "the boolean false",
            "true": "the boolean true",
            '"50.0"': "a string",
            "1e999": "inf",
            "-1e999": "-inf",
            "NaN": "nan",
            "1" + "0" * 400: "an integer too large for a float",
        }
        kept = {"0": 0, "0.0": 0.0, "5e-324": 5e-324, "50.0": 50.0, "-3": -3, "null": None}
        for key in self.LIMIT_KEYS:
            for literal, read_as in refused.items():
                with self.subTest(key=key, literal=literal[:8]):
                    manifest, load = self._load_literal(key, literal)
                    with self.assertRaises(ValueError) as caught:
                        load()
                    self.assertEqual(
                        str(caught.exception), self._refusal(manifest, key, read_as)
                    )
            for literal, value in kept.items():
                with self.subTest(key=key, literal=literal):
                    _, load = self._load_literal(key, literal)
                    check = load().checks["vout"]
                    self.assertEqual(check, {key: value, "description": "output level"})
                    self.assertIs(type(check[key]), type(value))


class LoadForCommandTests(unittest.TestCase):
    """``load_for_command``: the loader for a command that reports a refused
    manifest as one line (``sim/run_envelope.py``, ``sim/pex/gen_requests.py``).
    The refusal stays a ``ValueError`` with the loader's own text, under a
    type the command can catch without catching every other ``ValueError``."""

    MANIFEST = {"netlist": "frag.spice", "measure": {"vout": "v(out)"}}

    def test_a_valid_bench_loads_as_the_loader_loads_it(self):
        _, bench, _ = _experiment(self)
        _write_manifest(bench, {**self.MANIFEST, "checks": {"vout": {"max": 2}}})
        self.assertEqual(tb_mod.load_for_command(bench), tb_mod.load(bench))

    def test_the_options_reach_the_loader(self):
        with mock.patch.object(tb_mod, "load", return_value="tb") as load:
            self.assertEqual(tb_mod.load_for_command("d", dut="x.spice", solver_method="gear"), "tb")
        load.assert_called_once_with("d", dut="x.spice", solver_method="gear")

    def test_a_refused_manifest_keeps_the_loader_text_under_its_own_type(self):
        _, bench, _ = _experiment(self)
        manifest = _write_manifest(bench, {**self.MANIFEST, "checks": {"vout": {"max": True}}})
        with self.assertRaises(ValueError) as plain:
            tb_mod.load(bench)
        self.assertNotIsInstance(plain.exception, tb_mod.ManifestRefused)
        with self.assertRaises(tb_mod.ManifestRefused) as refused:
            tb_mod.load_for_command(bench)
        self.assertIsInstance(refused.exception, ValueError)
        self.assertEqual(str(refused.exception), str(plain.exception))
        self.assertTrue(str(refused.exception).startswith(f"{manifest}: check 'vout' limit 'max' "))
        self.assertIsInstance(refused.exception.__cause__, ValueError)

    def test_an_error_that_is_not_a_refusal_is_left_alone(self):
        missing = make_temp_dir(self) / "no-such-bench"
        with self.assertRaises(FileNotFoundError):
            tb_mod.load_for_command(missing)


class TestbenchNetlistTextTests(unittest.TestCase):
    """Issue #689: ``load`` keeps the fragment text it validated on the
    ``Testbench`` (``netlist_text``), so a caller that renders the fragment
    uses what was checked instead of reading the file again."""

    def test_loaded_testbench_carries_the_text_that_was_validated(self):
        fragment = '\ufeff* .incl "example.spice"\nV1 in 0 DC 1\n'
        tb = load_testbench(
            self, {"netlist": "frag.spice", "measure": {"x": "v(x)"}}, fragment
        )
        self.assertEqual(tb.netlist_text, fragment)

    def test_forbidden_directive_is_rejected_with_its_line(self):
        with self.assertRaises(ValueError) as ctx:
            load_testbench(
                self,
                {"netlist": "frag.spice", "measure": {"x": "v(x)"}},
                "V1 in 0 DC 1\n.temp 27\n.END\n",
            )
        message = str(ctx.exception)
        self.assertIn("netlist fragments must not contain", message)
        self.assertIn("line 2: .temp 27", message)
        self.assertIn("line 3: .END", message)

    def test_bom_prefixed_include_is_rejected_with_the_original_card(self):
        manifest = {"netlist": "frag.spice", "measure": {"x": "v(x)"}}
        for card in ('\ufeff.InCl "pad-load.spice"', '\ufeff  .inc "pad-load.spice"'):
            with self.subTest(card=card):
                with self.assertRaises(ValueError) as ctx:
                    load_testbench(self, manifest, card + "\n")
                self.assertEqual(str(ctx.exception).splitlines()[1:], [f"  line 1: {card}"])

    def test_bare_carriage_return_is_rejected_with_its_line(self):
        """ngspice drops a carriage return, so it reads each of these as one card."""
        manifest = {"netlist": "frag.spice", "measure": {"x": "v(x)"}}
        for card in ('.in\rc "pad-load.spice"', '.\rinc "pad-load.spice"'):
            with self.subTest(card=card):
                with self.assertRaisesRegex(ValueError, "frag.spice: carriage return") as ctx:
                    load_testbench(self, manifest, f"* stimulus\r\n{card}\nR1 x 0 1\n")
                self.assertEqual(str(ctx.exception).splitlines()[1:], [f"  line 2: {card!r}"])
        with self.assertRaisesRegex(ValueError, "carriage return") as ctx:
            dut_testbench(self, dut_body=".te\rmp 27\n.subckt cell x\n.ends cell\n")
        self.assertEqual(str(ctx.exception).splitlines()[1:], ["  line 1: '.te\\rmp 27'"])

    def test_crlf_fragment_loads_and_matches_its_capture(self):
        manifest = {"netlist": "frag.spice", "measure": {"x": "v(x)"}}
        tb = load_testbench(self, manifest, "* stimulus\r\nV1 in 0 DC 1\r\n")
        self.assertIn(b"\r\n", tb.netlist.read_bytes())
        self.assertEqual(tb.netlist_text, "* stimulus\nV1 in 0 DC 1\n")
        self.assertEqual(report_mod.capture_unchanged_inputs(tb, []).netlist.text, tb.netlist_text)
        with self.assertRaises(ValueError) as ctx:
            load_testbench(self, manifest, 'V1 in 0 DC 1\r\n.incl "pad-load.spice"\r\n')
        self.assertEqual(
            str(ctx.exception).splitlines()[1:], ['  line 2: .incl "pad-load.spice"']
        )

    def test_ngspice_includes_are_forbidden_in_stimuli_but_allowed_in_duts(self):
        manifest = {"netlist": "frag.spice", "measure": {"x": "v(x)"}}
        for token in (".include", ".inc", ".InC", ".incl", ".inclu", ".includ", ".inc_extra"):
            with self.subTest(token=token):
                card = f'{token}\t"pad-load.spice"'
                with self.assertRaises(ValueError) as ctx:
                    load_testbench(self, manifest, f"* {card}\nR1 x 0 1 ; {card}\n  {card}\n")
                self.assertEqual(str(ctx.exception).splitlines()[1:], [f"  line 3: {card}"])
                dut_testbench(self, dut_body=f"  {card}\n.subckt cell x\n.ends cell\n")

    def test_library_cards_and_end_are_rejected_in_fragments_and_duts(self):
        for card in (
            '.lib "pad-load.spice" tt',
            '.libx "pad-load.spice" tt',
            '  .LiBx "pad-load.spice" tt',
            '.LIB_extra "pad-load.spice" tt',
            ".end",
        ):
            for source in ("fragment", "dut"):
                with self.subTest(source=source, card=card):
                    tb, dut = dut_testbench(self)
                    path = tb.netlist if source == "fragment" else dut
                    path.write_text(f"* example\n{card}\n")
                    with self.assertRaises(ValueError) as ctx:
                        tb_mod.load(tb.directory)
                    header, *problems = str(ctx.exception).splitlines()
                    self.assertIn(str(path), header)
                    self.assertEqual(problems, [f"  line 2: {card.strip()}"])

    def test_library_mentions_and_ends_load_in_fragments_and_duts(self):
        cards = '* .libx "pad-load.spice" tt\nR1 x 0 1 ; .LIB_extra "pad-load.spice" tt\n'
        tb, _ = dut_testbench(self, dut_body=f".subckt cell x\n{cards}.ends cell\n")
        tb.netlist.write_text(cards)
        self.assertEqual(tb_mod.load(tb.directory).netlist_text, cards)

    def test_only_the_leading_token_is_matched_exactly_and_case_blind(self):
        problems = tb_mod._offending_directives(
            "  \t.TeMp 27  \n.ends cell\n* .end\nR1 a b 1 ; .end\n.param x=.END\n\t.End\n",
            (".temp", ".end"),
        )
        self.assertEqual(problems, ["  line 1: .TeMp 27", "  line 6: .End"])


class LiveDigestTests(unittest.TestCase):
    def test_digest_only_reads_stream_raw_bytes(self):
        tb, dut = dut_testbench(self)
        data = b"\xff" * ((1 << 20) - 1) + b"\r\n"
        dut.write_bytes(data)
        tb.netlist.write_bytes(b"")
        with mock.patch.object(Path, "read_bytes", side_effect=AssertionError("whole-file read")):
            self.assertEqual(tb.dut_sha256, hashlib.sha256(data).hexdigest())
            self.assertEqual(tb.netlist_sha256, hashlib.sha256(b"").hexdigest())
            self.assertEqual(tb.manifest_sha256, tb.manifest_digest)
            self.assertEqual(
                [i.sha256 for i in tb.direct_includes()], [tb.dut_sha256, tb.netlist_sha256]
            )

    def test_only_an_undeclared_dut_has_an_empty_digest(self):
        tb, dut = dut_testbench(self)
        self.assertEqual(replace(tb, dut=None).dut_sha256, "")
        dut.unlink()
        with self.assertRaises(FileNotFoundError):
            _ = tb.dut_sha256


class TestbenchManifestDigestTests(unittest.TestCase):
    """Issue #704: ``load`` parses the manifest and derives its digest from
    the same bytes, keeping the digest on the ``Testbench`` for
    ``provenance``. The settings a loaded testbench carries and the digest it
    cites therefore describe one read, whatever an edit does to the file
    afterwards; the ``manifest_sha256`` property stays the live file's
    digest, and a fresh load sees the edit."""

    CRLF_MANIFEST = (
        b'{\r\n  "netlist": "frag.spice",\r\n  "measure": {"x": "v(x)"},\r\n'
        b'  "nominal_supply_v": 3.3\r\n}\r\n'
    )

    def _load(self, data: bytes) -> tuple[tb_mod.Testbench, Path]:
        directory = make_temp_dir(self) / "exp" / "testbench"
        directory.mkdir(parents=True)
        (directory / "frag.spice").write_text("* fragment\nV1 in 0 DC 1\n")
        manifest_path = directory / tb_mod.MANIFEST_NAME
        manifest_path.write_bytes(data)
        return tb_mod.load(directory), manifest_path

    def test_loaded_testbench_cites_the_bytes_its_settings_were_parsed_from(self):
        original = hashlib.sha256(self.CRLF_MANIFEST).hexdigest()
        tb, manifest_path = self._load(self.CRLF_MANIFEST)
        self.assertEqual(tb.nominal_supply_v, 3.3)
        self.assertEqual(tb.provenance()["manifest_sha256"], original)
        # The digest is of the bytes on disk, CRLF included -- not of the
        # newline-normalised text the parse saw.
        lf_only = self.CRLF_MANIFEST.replace(b"\r\n", b"\n")
        self.assertNotEqual(tb.provenance()["manifest_sha256"], hashlib.sha256(lf_only).hexdigest())

        edited = self.CRLF_MANIFEST.replace(b"3.3", b"5.0")
        manifest_path.write_bytes(edited)

        self.assertEqual(tb.nominal_supply_v, 3.3)
        self.assertEqual(tb.provenance()["manifest_sha256"], original)
        self.assertEqual(tb.manifest_sha256, hashlib.sha256(edited).hexdigest())

        reloaded = tb_mod.load(manifest_path)
        self.assertEqual(reloaded.nominal_supply_v, 5.0)
        self.assertEqual(reloaded.provenance()["manifest_sha256"], tb.manifest_sha256)

    def test_provenance_hashes_the_live_manifest_for_a_testbench_built_directly(self):
        directory = make_temp_dir(self) / "exp" / "testbench"
        directory.mkdir(parents=True)
        netlist = directory / "frag.spice"
        netlist.write_text("* fragment\n")
        manifest_path = directory / tb_mod.MANIFEST_NAME
        data = b'{"netlist": "frag.spice", "measure": {"x": "v(x)"}}\n'
        manifest_path.write_bytes(data)
        tb = tb_mod.Testbench(directory=directory, name="exp", netlist=netlist)
        self.assertEqual(tb.provenance()["manifest_sha256"], hashlib.sha256(data).hexdigest())

        edited = data.replace(b"v(x)", b"v(y)")
        manifest_path.write_bytes(edited)
        self.assertEqual(tb.provenance()["manifest_sha256"], hashlib.sha256(edited).hexdigest())


class PerRateTransientWindowTests(unittest.TestCase):
    """Issue #405: a transient bench may map individual rates to their own
    ``.tran`` window (one ``tstop`` sized for the 270 Mbps fallback simulates
    dead time at 742.5 Mbps that Linux ngspice-47 aborts inside). The mapped
    line must reach the composed deck for that rate's points, leave every
    unmapped rate / DC point on the default ``analyses``, and stay
    cross-checked against ``transient`` exactly as the default line is.
    """

    def _tb(self, **extra) -> tb_mod.Testbench:
        return per_rate_testbench(self, **extra)

    def _deck(self, tb, rate_mbps=None) -> list[str]:
        return runner_mod.compose_deck(
            tb, fake_pdk(), make_point(rate_mbps=rate_mbps)
        ).splitlines()

    def test_mapped_rate_runs_its_own_window_in_the_deck(self):
        deck = self._deck(self._tb(), rate_mbps=742.5)
        self.assertIn(f"  {SHORT_TRAN_LINE}", deck)
        self.assertNotIn(f"  {DEFAULT_TRAN_LINE}", deck)

    def test_unmapped_rate_runs_the_default_window(self):
        deck = self._deck(self._tb(), rate_mbps=270.0)
        self.assertIn(f"  {DEFAULT_TRAN_LINE}", deck)
        self.assertNotIn(f"  {SHORT_TRAN_LINE}", deck)

    def test_rateless_point_runs_the_default_window(self):
        deck = self._deck(self._tb(), rate_mbps=None)
        self.assertIn(f"  {DEFAULT_TRAN_LINE}", deck)

    def test_real_eye_mask_manifest_windows(self):
        # The bench this scheme exists for: 742.5 Mbps gets the bit-count
        # derived 205e-9 window (Linux ngspice-47 aborts inside the dead
        # time of the old 560e-9 one), 270 Mbps keeps 560e-9 byte-identical
        # so its committed records stay reproducible (issue #405).
        tb = tb_mod.load(SIM_DIR / "cml-driver-eye-mask")
        self.assertEqual(
            tb.analyses_for_rate(742.5), ("tran 20e-12 205e-9 0 40e-12",)
        )
        self.assertEqual(
            tb.analyses_for_rate(270.0), ("tran 20e-12 560e-9 0 40e-12",)
        )
        self.assertEqual(tb.analyses, ("tran 20e-12 560e-9 0 40e-12",))

    def test_mapped_tstop_disagreeing_with_the_tran_line_is_rejected(self):
        with self.assertRaises(ValueError):
            self._tb(
                transient={"tstep_s": 2e-12, "tstop_s": 20e-9},
            )

    def test_each_window_map_rejects_a_repeated_numeric_rate(self):
        # The other map agrees with the last entry, so silently overwriting
        # the first would let the shorter window pass the timing checks.
        for first, last in (("270", "270.0"), ("270.0", "270")):
            both_lines = {first: DEFAULT_TRAN_LINE, last: SHORT_TRAN_LINE}
            both_stops = {first: 20e-9, last: 5e-9}
            for field, lines, stops in (
                ("analyses_by_rate", both_lines, {last: 5e-9}),
                ("transient.tstop_s_by_rate", {last: SHORT_TRAN_LINE}, both_stops),
            ):
                with self.subTest(field=field, first=first):
                    settings = {"tstep_s": 2e-12, "tstop_s": 20e-9, "tstop_s_by_rate": stops}
                    with self.assertRaises(ValueError) as caught:
                        self._tb(analyses_by_rate=lines, transient=settings)
                    self.assertIn(
                        f"tb.json: {field!r} has duplicate rate 270 Mbps", str(caught.exception)
                    )

    def test_rate_spellings_can_differ_across_window_maps(self):
        for line_key, stop_key in (("270", "270.0"), ("270.0", "270")):
            with self.subTest(line_key=line_key):
                settings = {
                    "tstep_s": 2e-12, "tstop_s": 20e-9,
                    "tstop_s_by_rate": {stop_key: "5e-9"},
                }
                tb = self._tb(analyses_by_rate={line_key: SHORT_TRAN_LINE}, transient=settings)
                self.assertIn(f"  {SHORT_TRAN_LINE}", self._deck(tb, 270.0))
                self.assertEqual(tb.provenance()["transient"], settings)

    def test_per_rate_fields_must_be_maps(self):
        with self.assertRaisesRegex(ValueError, "'analyses_by_rate' must be a map"):
            self._tb(analyses_by_rate=[])
        with self.assertRaisesRegex(ValueError, r"'transient\.tstop_s_by_rate' must be a map"):
            self._tb(transient={"tstep_s": 2e-12, "tstop_s": 20e-9, "tstop_s_by_rate": None})

    def _with_tmax(self, default="20e-12", mapped="20e-12", **overrides):
        return self._tb(
            transient={
                "tstep_s": 2e-12, "tstop_s": 20e-9, "tmax_s": 20e-12,
                "tstop_s_by_rate": {"742.5": 5e-9},
                **overrides,
            },
            analyses=[f"{DEFAULT_TRAN_LINE} 0 {default}".rstrip()],
            analyses_by_rate={"742.5": f"{SHORT_TRAN_LINE} 0 {mapped}".rstrip()},
        )

    def test_declared_tmax_applies_to_default_and_per_rate_windows(self):
        tb = self._with_tmax("20p", "20PS")
        record = {"grid": {"rates_mbps": tb.rates_mbps}, "testbench": tb.provenance()}
        self.assertIn("tmax=2.000000e-11s", report_mod._operating_point_lines(record)[-1])
        self.assertIn(f"  {DEFAULT_TRAN_LINE} 0 20p", self._deck(tb, 270.0))
        self.assertIn(f"  {SHORT_TRAN_LINE} 0 20PS", self._deck(tb, 742.5))
        self._with_tmax("20.0005p", "19.9995p")  # Within the 1 fs absolute tolerance.
        for window in ("default", "mapped"):
            for invalid in ("5e-12", "20.002p", "", "NaN", "inf", "1e999", "uic"):
                with self.subTest(window=window, invalid=invalid), self.assertRaisesRegex(
                    ValueError, "tmax_s"
                ):
                    self._with_tmax(**{window: invalid})

    def test_mapped_window_can_use_default_stop_and_an_undeclared_maximum(self):
        settings = {"tstep_s": 2e-12, "tstop_s": "20e-9"}
        tb = self._tb(
            transient=settings,
            analyses_by_rate={"742.5": "tran 2p 20n 0 5p"},
        )
        self.assertEqual(tb.provenance()["transient"], settings)

    def test_nonfinite_declared_times_are_rejected(self):
        for key, value in (
            ("tstep_s", float("nan")),
            ("tstop_s", float("inf")),
            ("tstop_s_by_rate", {"742.5": "NaN"}),
            ("tstop_s_by_rate", {"742.5": "5ns"}),
            ("tmax_s", float("nan")),
        ):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, key):
                self._with_tmax(**{key: value})

    def test_invalid_tolerances_are_rejected_at_load(self):
        invalid = (True, False, None, [], {}, float("nan"), float("inf"), float("-inf"), 10**400)
        for key in tb_mod.TRAN_TOLERANCES:
            for value in invalid:
                with self.subTest(key=key, value=value), self.assertRaisesRegex(
                    ValueError, rf"tb\.json: 'transient\.{key}'"
                ):
                    self._with_tmax(**{key: value})

    def test_optional_tolerances_keep_spice_strings_and_option_order(self):
        tb = self._with_tmax(vntol=1e-6, reltol="1u")
        options = [line for line in self._deck(tb, 742.5) if line.startswith(".options ")]
        self.assertEqual(
            options, [".options reltol='1u'", ".options vntol=1e-06", ".options noinit"]
        )
        record = {"grid": {"rates_mbps": tb.rates_mbps}, "testbench": tb.provenance()}
        settings = report_mod._operating_point_lines(record)[-1]
        self.assertIn("reltol=1u abstol=n/a vntol=1.000000e-06", settings)

    def test_orphan_rate_key_is_rejected(self):
        with self.assertRaises(ValueError):
            self._tb(
                analyses_by_rate={
                    "742.5": SHORT_TRAN_LINE,
                    "148.5": SHORT_TRAN_LINE,
                },
                transient={
                    "tstep_s": 2e-12,
                    "tstop_s": 20e-9,
                    "tstop_s_by_rate": {"742.5": 5e-9, "148.5": 5e-9},
                },
            )

    def test_analyses_by_rate_without_a_rate_axis_is_rejected(self):
        with self.assertRaises(ValueError):
            load_testbench(
                self,
                {
                    "netlist": "frag.spice",
                    "measure": {"x": "v(x)"},
                    "analyses": [DEFAULT_TRAN_LINE],
                    "analyses_by_rate": {"742.5": SHORT_TRAN_LINE},
                },
            )

    def test_tstop_s_by_rate_entry_without_a_matching_line_is_rejected(self):
        # A per-rate tstop with no analyses_by_rate entry for that rate is a
        # manifest that declares a window nothing runs -- same drift class
        # the default cross-check exists to catch.
        with self.assertRaises(ValueError):
            self._tb(
                transient={
                    "tstep_s": 2e-12,
                    "tstop_s": 20e-9,
                    "tstop_s_by_rate": {"742.5": 5e-9, "270": 9e-9},
                },
            )

    def test_record_transient_settings_spell_out_per_rate_tstops(self):
        lines = report_mod._operating_point_lines(
            {
                "grid": {"rates_mbps": [742.5, 270.0]},
                "testbench": {
                    "transient": {
                        "tstep_s": 20e-12,
                        "tstop_s": 560e-9,
                        "tstop_s_by_rate": {"742.5": 205e-9, "270": 560e-9},
                    }
                },
            }
        )
        settings = [ln for ln in lines if ln.startswith("- **Transient settings**")][0]
        self.assertIn("tstep=2.000000e-11s tstop=5.600000e-07s tmax=n/as", settings)
        self.assertIn("2.050000e-07s@742.5 Mbps", settings)
        self.assertIn("5.600000e-07s@270 Mbps", settings)


class ManifestLocatorTests(unittest.TestCase):
    """One manifest locator feeds both ``load()`` and the CLI (issue #549)."""

    def test_locator_accepts_manifest_testbench_dir_and_experiment_dir(self):
        exp, bench, manifest = _experiment(self)
        self.assertEqual(tb_mod.locate_manifest(manifest), manifest)
        self.assertEqual(tb_mod.locate_manifest(bench), manifest)
        self.assertEqual(tb_mod.locate_manifest(exp), manifest)

    def test_locator_returns_none_when_no_manifest_is_present(self):
        empty = make_temp_dir(self) / "exp"
        empty.mkdir()
        (empty / "notes.txt").write_text("not a manifest\n")
        self.assertIsNone(tb_mod.locate_manifest(empty))
        self.assertIsNone(tb_mod.locate_manifest(empty / "notes.txt"))
        self.assertIsNone(tb_mod.locate_manifest(empty / "missing"))

    def test_locator_follows_a_linked_directory_and_a_symlink_named_tb_json(self):
        exp, bench, manifest = _experiment(self)
        linked_dir = exp.parent / "linked-exp"
        linked_dir.symlink_to(exp, target_is_directory=True)
        self.assertEqual(
            tb_mod.locate_manifest(linked_dir),
            linked_dir / tb_mod.TESTBENCH_DIRNAME / tb_mod.MANIFEST_NAME,
        )
        link_home = exp.parent / "link-home"
        link_home.mkdir()
        linked_manifest = link_home / tb_mod.MANIFEST_NAME
        linked_manifest.symlink_to(manifest)
        self.assertEqual(tb_mod.locate_manifest(linked_manifest), linked_manifest)
        self.assertEqual(tb_mod.locate_manifest(link_home), linked_manifest)
        # The loader canonicalizes the path it is given: the ``tb.json`` symlink
        # itself resolves onto the real manifest, while the directory holding it
        # stays that directory -- so the netlist is sought beside the symlink.
        self.assertEqual(tb_mod.load(linked_manifest).directory, bench.resolve())
        with self.assertRaises(FileNotFoundError) as caught:
            tb_mod.load(link_home)
        self.assertEqual(
            str(caught.exception),
            f"{link_home.resolve() / tb_mod.MANIFEST_NAME}: netlist "
            f"{(link_home / 'frag.spice').resolve()} does not exist",
        )

    def test_load_keeps_canonicalizing_before_it_locates(self):
        _, bench, _ = _experiment(self)
        differently_named = bench / "other.json"
        differently_named.write_text("{}")
        link_home = make_temp_dir(self) / "link-home"
        link_home.mkdir()
        (link_home / tb_mod.MANIFEST_NAME).symlink_to(differently_named)
        self.assertIsNotNone(tb_mod.locate_manifest(link_home / tb_mod.MANIFEST_NAME))
        with self.assertRaises(FileNotFoundError) as caught:
            tb_mod.load(link_home / tb_mod.MANIFEST_NAME)
        self.assertEqual(
            str(caught.exception), f"no {tb_mod.MANIFEST_NAME} in {differently_named.resolve()}"
        )

    def test_load_reports_the_resolved_directory_when_no_manifest_is_present(self):
        exp = make_temp_dir(self) / "exp"
        exp.mkdir()
        with self.assertRaises(FileNotFoundError) as caught:
            tb_mod.load(exp)
        self.assertEqual(str(caught.exception), f"no {tb_mod.MANIFEST_NAME} in {exp.resolve()}")

    def test_nested_manifest_wins_over_a_direct_one_from_every_entry_path(self):
        exp, bench, nested = _experiment(self)
        nested.write_text(
            json.dumps({"netlist": "frag.spice", "measure": {"vout": "v(out)"}, "name": "nested"})
        )
        direct = _write_manifest(
            exp, {"netlist": "frag.spice", "measure": {"vout": "v(out)"}, "name": "direct"}
        )
        self.assertEqual(tb_mod.locate_manifest(exp), nested)
        self.assertEqual(tb_mod.locate_manifest(direct), nested)
        for entry in (exp, bench, nested, direct):
            with self.subTest(entry=str(entry.relative_to(exp.parent))):
                tb = tb_mod.load(entry)
                self.assertEqual(tb.directory, bench.resolve())
                self.assertEqual(tb.name, "nested")

    def test_located_manifest_with_a_missing_netlist_surfaces_its_own_error(self):
        exp, bench, _ = _experiment(self)
        manifest = _write_manifest(bench, {"netlist": "gone.spice", "measure": {"vout": "v(out)"}})
        self.assertEqual(tb_mod.locate_manifest(exp), manifest)
        with self.assertRaises(FileNotFoundError) as caught:
            tb_mod.load(exp)
        self.assertEqual(
            str(caught.exception),
            f"{manifest.resolve()}: netlist {(bench / 'gone.spice').resolve()} does not exist",
        )


class DutPathTests(unittest.TestCase):
    def test_external_symlink_reports_its_target_after_one_resolve(self):
        tmp = make_temp_dir(self)
        target = tmp / "target.spice"
        target.write_text("* dut\n")
        link = tmp / "link.spice"
        link.symlink_to(target)
        tb = replace(per_rate_testbench(self), dut=link)
        with mock.patch.object(Path, "resolve", autospec=True, side_effect=Path.resolve) as spy:
            self.assertEqual(tb.dut_path, str(target))
            spy.assert_called_once_with(link)

            spy.reset_mock()
            record = tb.provenance()
            self.assertEqual(
                (record["dut"], record["dut_provenance_class"]), (str(target), "schematic")
            )
            spy.assert_called_once_with(link)

            frozen = tmp / "frozen" / target.name
            frozen.parent.mkdir()
            target.rename(frozen)
            link.unlink()
            link.symlink_to(frozen)
            spy.reset_mock()
            snapshot = report_mod.write_netlist_snapshot(tb, tmp, "retargeted")
            self.assertIn(
                "* DUT netlist included by this testbench (frozen schematic)\n"
                f"* source     : {frozen}\n",
                snapshot.read_text(),
            )
            spy.assert_called_once_with(link)


class SymlinkedTmpdirTests(unittest.TestCase):
    """Fixture directories when ``TMPDIR`` is a symlink (issue #1838)."""

    def test_the_fixture_and_the_loader_name_the_directory_alike(self):
        scratch = make_temp_dir(self)
        physical = scratch / "physical"
        physical.mkdir()
        link = scratch / "link"
        link.symlink_to(physical, target_is_directory=True)
        with mock.patch.object(tempfile, "tempdir", str(link)):
            directory = make_temp_dir(self)
            tb, dut = dut_testbench(self)
        self.assertEqual(directory.parent, physical)
        self.assertEqual(tb.dut, dut)


if __name__ == "__main__":
    unittest.main()
