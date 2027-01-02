"""Tests for netlist composition, ngspice output filtering and local grid execution."""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import io
import os
import re
import shutil
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

SIM_DIR = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
for _dir in (SIM_DIR, TESTS_DIR):
    if str(_dir) not in sys.path:
        sys.path.insert(0, str(_dir))

from _harness_fixtures import (  # noqa: E402
    DEFAULT_TRAN_LINE,
    FALLBACK_VOUT,
    LEGACY_SOURCES,
    NAMED_SOURCES,
    SELECTED_VOUT,
    SHORT_TRAN_LINE,
    SOLVER_METHOD_TRANSIENT,
    both_options_lines,
    counted_byte_reads,
    counted_sources_reads,
    dut_testbench,
    fake_pdk,
    load_testbench,
    make_point,
    make_temp_dir,
    metadata_pdk,
    options_testbench,
    per_rate_testbench,
    recorded_ngspice_launches,
    shadowed_ngspice_engines,
)
from harness import batch as batch_mod  # noqa: E402
from harness import cli as cli_mod  # noqa: E402
from harness import klt_envelope as envelope_mod  # noqa: E402
from harness import report as report_mod  # noqa: E402
from harness import runner as runner_mod  # noqa: E402
from harness import testbench as tb_mod  # noqa: E402


@contextlib.contextmanager
def counted_preparations():
    """Count the control-command preparations ``runner`` makes inside the
    block: one per nonempty grid, one per standalone call (issue #656)."""
    with mock.patch.object(
        runner_mod, "_control_commands", wraps=runner_mod._control_commands
    ) as prepared:
        yield prepared


@contextlib.contextmanager
def recorded_mkdirs():
    """Record the directory of every ``Path.mkdir`` call made inside the
    block, in call order (issue #2181).

    ``mkdir(parents=True)`` calls itself once more for each missing level, so
    the record is one entry per directory only where the parent exists.
    """
    made = []
    real_mkdir = Path.mkdir

    def mkdir(directory, *args, **kwargs):
        made.append(directory)
        return real_mkdir(directory, *args, **kwargs)

    with mock.patch.object(Path, "mkdir", autospec=True, side_effect=mkdir):
        yield made


class ComposeDeckSaveLineTests(unittest.TestCase):
    """Issue #154: ``compose_deck`` emits an explicit ``.save`` line naming
    only the vectors ``tb.measure``'s expressions actually reference,
    instead of relying on ngspice's default of saving every node -- see
    ``sim/harness/runner.py``'s own module docstring for why (the "memory
    required ... is more than memory available" allocation guard on a
    large post-layout-extracted DUT). No PDK, no ngspice: ``compose_deck``
    only renders text, it does not invoke ngspice or read the netlist
    fragment/PDK files it names.
    """

    def _tb(self, measure: dict) -> tb_mod.Testbench:
        return load_testbench(
            self, {"netlist": "frag.spice", "measure": measure, "analyses": ["op"]}
        )

    def test_compose_deck_emits_save_line_naming_every_referenced_vector(self):
        cases = (
            (
                {"swing": "vecmax(v(outp))-vecmin(v(outn))", "icc": "i(vsens)"},
                ["  save v(outp) v(outn) i(vsens)"],
            ),
            (
                {"trise": "TRIG v(vdiff) VAL=-0.4 RISE=1 TARG v(vdiff) VAL=0.4 RISE=1"},
                ["  save v(vdiff)"],
            ),
            (
                {"a": "v(x)-v(y)", "b": "v(y)-v(x)", "c": "v(z)"},
                ["  save v(x) v(y) v(z)"],
            ),
            ({"vdiff": "V(a,b)", "icc": "I(Vsens)"}, ["  save V(a,b) I(Vsens)"]),
            ({"constant": "2 + 3"}, []),
        )
        for measure, expected in cases:
            with self.subTest(measure=measure):
                deck = runner_mod.compose_deck(self._tb(measure), fake_pdk(), make_point())
                save_lines = [
                    line for line in deck.splitlines() if line.lstrip().startswith("save")
                ]
                self.assertEqual(save_lines, expected)

    def test_compose_deck_save_line_precedes_the_analysis_line(self):
        # ngspice's `save` must be issued before the `.tran`/`.op`/etc.
        # analysis it applies to, or nothing is actually restricted.
        tb = self._tb({"swing": "v(outp)-v(outn)"})
        deck = runner_mod.compose_deck(tb, fake_pdk(), make_point())
        lines = deck.splitlines()
        save_idx = next(i for i, line in enumerate(lines) if line.strip().startswith("save "))
        op_idx = next(i for i, line in enumerate(lines) if line.strip() == "op")
        self.assertLess(save_idx, op_idx)

    def test_compose_deck_save_line_does_not_change_which_measurements_are_printed(self):
        # The optimization must be invisible to every downstream `let`/`meas`
        # line -- same measure keys, same `print m_<name>` lines, regardless
        # of whether `.save` narrows what ngspice additionally stores.
        tb = self._tb(
            {
                "swing": "v(outp)-v(outn)",
                "trise": "TRIG v(vdiff) VAL=-0.4 RISE=1 TARG v(vdiff) VAL=0.4 RISE=1",
            }
        )
        deck = runner_mod.compose_deck(tb, fake_pdk(), make_point())
        self.assertIn("let m_swing = v(outp)-v(outn)", deck)
        self.assertIn(
            "meas tran m_trise TRIG v(vdiff) VAL=-0.4 RISE=1 TARG v(vdiff) VAL=0.4 RISE=1",
            deck,
        )
        self.assertIn("print m_swing", deck)
        # trise is a raw `meas` fragment -- it prints via `meas` itself, no
        # separate `print` line (see compose_deck's own comment).
        self.assertNotIn("print m_trise", deck)


class ComposeDeckMeasurementOrderTests(unittest.TestCase):
    """Issue #609: ``compose_deck`` classifies each ``tb.measure`` entry once.

    An entry is either a raw ``meas`` fragment (``TRIG ...``, which prints its
    own ``m_<name>`` result) or a ``let`` vector expression (which needs a
    following ``print m_<name>``). The deck keeps its two-block layout --
    every declaration in manifest order, then every ``print`` in manifest
    order -- but one pass over ``tb.measure`` now decides both halves: the
    branch that emits a ``let`` also collects its ``print``. These tests pin
    the rendered control block so the single pass stays byte-identical to the
    two-pass deck it replaced, and count the classifications.

    Text-only: ``compose_deck`` renders a string, it does not invoke ngspice
    or read the PDK/netlist files it names.
    """

    RAW_TRISE = "TRIG v(vdiff) VAL=-0.4 RISE=1 TARG v(vdiff) VAL=0.4 RISE=1"
    RAW_TFALL = "trig v(vd) VAL=0.4 FALL=1 TARG v(vd) VAL=-0.4 FALL=1"

    def _tb(self, analyses: list, measure: dict) -> tb_mod.Testbench:
        return load_testbench(
            self, {"netlist": "frag.spice", "measure": measure, "analyses": analyses}
        )

    def _mixed_tb(self) -> tb_mod.Testbench:
        # Raw and vector entries interleaved, a raw entry first: the deck must
        # keep manifest order for the declarations and print only the vectors.
        return self._tb(
            ["tran 2e-12 20e-9"],
            {
                "trise": self.RAW_TRISE,
                "swing": "vecmax(v(outp))-vecmin(v(outn))",
                "tfall": self.RAW_TFALL,
                "icc": "i(vsens)",
            },
        )

    def _vector_only_tb(self) -> tb_mod.Testbench:
        return self._tb(
            ["op"], {"vout": "v(out)", "icc": "i(vsens)", "vdiff": "V(a,b)"}
        )

    @staticmethod
    def _control_block(deck: str) -> list[str]:
        lines = deck.splitlines()
        return lines[lines.index(".control") : lines.index(".endc") + 1]

    def test_mixed_bench_renders_each_declaration_then_each_print(self):
        deck = runner_mod.compose_deck(self._mixed_tb(), fake_pdk(), make_point())
        self.assertEqual(
            self._control_block(deck),
            [
                ".control",
                "set numdgt=10",
                "set noaskquit",
                "  save v(vdiff) v(outp) v(outn) v(vd) i(vsens)",
                "  tran 2e-12 20e-9",
                f"  meas tran m_trise {self.RAW_TRISE}",
                "  let m_swing = vecmax(v(outp))-vecmin(v(outn))",
                f"  meas tran m_tfall {self.RAW_TFALL}",
                "  let m_icc = i(vsens)",
                "  print m_swing",
                "  print m_icc",
                ".endc",
            ],
        )

    def test_vector_only_bench_renders_each_let_then_each_print(self):
        deck = runner_mod.compose_deck(self._vector_only_tb(), fake_pdk(), make_point())
        self.assertEqual(
            self._control_block(deck),
            [
                ".control",
                "set numdgt=10",
                "set noaskquit",
                "  save v(out) i(vsens) V(a,b)",
                "  op",
                "  let m_vout = v(out)",
                "  let m_icc = i(vsens)",
                "  let m_vdiff = V(a,b)",
                "  print m_vout",
                "  print m_icc",
                "  print m_vdiff",
                ".endc",
            ],
        )

    def test_raw_only_bench_emits_no_print_line(self):
        # A `meas` prints "m_<name> = ..." itself; with no vector entry in the
        # manifest the deck must carry no `print` command at all.
        tfall = "TRIG v(vdiff) VAL=0.4 FALL=1 TARG v(vdiff) VAL=-0.4 FALL=1"
        tb = self._tb(["tran 2e-12 20e-9"], {"trise": self.RAW_TRISE, "tfall": tfall})
        block = self._control_block(
            runner_mod.compose_deck(tb, fake_pdk(), make_point())
        )
        self.assertEqual(
            [line for line in block if line.startswith("  meas ")],
            [f"  meas tran m_trise {self.RAW_TRISE}", f"  meas tran m_tfall {tfall}"],
        )
        self.assertEqual([line for line in block if line.startswith("  print ")], [])

    def test_every_print_follows_every_declaration(self):
        # A `let` must be able to read any vector an earlier declaration made,
        # and a `print` must see its own `let`: all declarations first, then
        # all prints, whatever the manifest's interleaving.
        for tb in (self._mixed_tb(), self._vector_only_tb()):
            with self.subTest(measure=list(tb.measure)):
                deck = runner_mod.compose_deck(tb, fake_pdk(), make_point())
                commands = [
                    line
                    for line in deck.splitlines()
                    if line.startswith(("  let ", "  meas ", "  print "))
                ]
                prints = [
                    i for i, line in enumerate(commands) if line.startswith("  print ")
                ]
                self.assertEqual(
                    prints,
                    list(range(len(commands) - len(prints), len(commands))),
                )

    def test_each_expression_is_classified_once(self):
        # The composer used to walk `tb.measure` twice -- once to choose the
        # declaration, once to decide on a `print` -- re-classifying every
        # expression. One pass must classify each entry exactly once, in
        # manifest order.
        tb = self._mixed_tb()
        with mock.patch.object(
            runner_mod, "_is_raw_meas_expr", wraps=runner_mod._is_raw_meas_expr
        ) as classify:
            runner_mod.compose_deck(tb, fake_pdk(), make_point())
        expected = [mock.call(expr) for expr in tb.measure.values()]
        self.assertEqual(classify.call_args_list, expected)


class NoinitOptionTests(unittest.TestCase):
    """Issue #305: both netlist-assembly paths emit ``.options noinit`` so
    ngspice stops printing its operating-point node table into every log --
    76.8 MB of the 92.7 MB this repo's 1211 committed logs hold, a table
    nothing in the tree reads. ``runner.compose_deck`` (local) and
    ``batch.compose_swept_body`` (batch) must agree, and a testbench must be
    able to keep the table. These tests check the rendered text.
    """

    def test_both_backends_emit_noinit_by_default(self):
        deck_opts, body_opts = both_options_lines(self)
        self.assertIn(".options noinit", deck_opts)
        self.assertIn(".options noinit", body_opts)

    def test_both_backends_emit_the_same_options_block(self):
        # The anti-drift assertion: one helper feeds both paths, so a deck and
        # a batch body can never disagree about what they ask ngspice for.
        deck_opts, body_opts = both_options_lines(self, 
            rates_mbps=[742.5],
            transient={
                "tstep_s": 1e-11,
                "tstop_s": 6.1e-08,
                "tmax_s": 2e-11,
                "reltol": 1e-06,
                "abstol": 1e-09,
                "vntol": 1e-06,
            },
            analyses=["tran 10e-12 61e-9 0 20e-12"],
        )
        self.assertEqual(deck_opts, body_opts)

    def test_noinit_follows_the_declared_transient_tolerances(self):
        # The directive is appended after the tolerances, so the existing
        # reltol/abstol/vntol provenance lines are unchanged and still present.
        deck_opts, body_opts = both_options_lines(self, 
            rates_mbps=[742.5],
            transient={
                "tstep_s": 1e-11,
                "tstop_s": 6.1e-08,
                "tmax_s": 2e-11,
                "reltol": 1e-06,
                "abstol": 1e-09,
                "vntol": 1e-06,
            },
            analyses=["tran 10e-12 61e-9 0 20e-12"],
        )
        for opts in (deck_opts, body_opts):
            self.assertEqual(
                opts,
                [
                    ".options reltol=1e-06",
                    ".options abstol=1e-09",
                    ".options vntol=1e-06",
                    ".options noinit",
                ],
            )

    def test_a_manifest_options_entry_keeps_its_place_and_wording(self):
        deck_opts, body_opts = both_options_lines(self, options=["gmin=1e-13", "method=gear"])
        for opts in (deck_opts, body_opts):
            self.assertEqual(
                opts,
                [".options gmin=1e-13", ".options method=gear", ".options noinit"],
            )

    def test_noinit_zero_manifest_entry_keeps_the_op_point_table(self):
        # ngspice's `noinit` is a presence-only flag -- `.options noinit=0`
        # suppresses the table exactly as `.options noinit` does -- so the
        # opt-out has to be consumed by the harness, never passed through.
        deck_opts, body_opts = both_options_lines(self, options=["noinit=0"])
        for opts in (deck_opts, body_opts):
            self.assertEqual(opts, [])

    def test_noinit_zero_opt_out_is_whitespace_and_case_insensitive(self):
        deck_opts, body_opts = both_options_lines(self, options=[" NoInit = 0 "])
        for opts in (deck_opts, body_opts):
            self.assertEqual(opts, [])

    def test_noinit_zero_opt_out_leaves_other_declared_options_alone(self):
        deck_opts, body_opts = both_options_lines(self, options=["gmin=1e-13", "noinit=0"])
        for opts in (deck_opts, body_opts):
            self.assertEqual(opts, [".options gmin=1e-13"])

    def test_a_testbench_wording_noinit_itself_is_not_given_a_second_one(self):
        deck_opts, body_opts = both_options_lines(self, options=["noinit"])
        for opts in (deck_opts, body_opts):
            self.assertEqual(opts, [".options noinit"])

    def test_an_explicitly_worded_noinit_keeps_its_place_and_wording(self):
        deck_opts, body_opts = both_options_lines(
            self, options=["gmin=1e-13", "NoInit", "method=gear"]
        )
        for opts in (deck_opts, body_opts):
            self.assertEqual(
                opts,
                [".options gmin=1e-13", ".options NoInit", ".options method=gear"],
            )

    def test_each_option_is_normalized_once(self):
        options = ["method=gear", "maxord=2", " REFTRACE = 1 "]
        tb = options_testbench(self, options=options)
        with mock.patch.object(
            runner_mod, "_normalized_option", wraps=runner_mod._normalized_option
        ) as normalize:
            runner_mod.compose_deck(tb, fake_pdk(), make_point())
        expected = [mock.call(option) for option in options]
        self.assertEqual(normalize.call_args_list, expected)

    def test_noinit_does_not_change_which_measurements_are_printed(self):
        # The suppression must be invisible to every `let`/`print`/`meas`
        # line -- the `m_*` lines are what `_MEASURE_RE` parses out of the log.
        tb = options_testbench(
            self,
            measure={
                "swing": "v(outp)-v(outn)",
                "trise": "TRIG v(vd) VAL=-0.4 RISE=1 TARG v(vd) VAL=0.4 RISE=1",
            },
        )
        deck = runner_mod.compose_deck(tb, fake_pdk(), make_point())
        self.assertIn("let m_swing = v(outp)-v(outn)", deck)
        self.assertIn("print m_swing", deck)
        self.assertIn(
            "meas tran m_trise TRIG v(vd) VAL=-0.4 RISE=1 TARG v(vd) VAL=0.4 RISE=1",
            deck,
        )

    def test_noinit_precedes_the_control_block(self):
        # `.options` is a deck-level directive: it must land before `.control`,
        # not inside it.
        tb = options_testbench(self)
        deck = runner_mod.compose_deck(tb, fake_pdk(), make_point())
        lines = deck.splitlines()
        noinit_idx = lines.index(".options noinit")
        self.assertLess(noinit_idx, lines.index(".control"))


class ProgressTraceFilterTests(unittest.TestCase):
    """Issue #317: the log write path drops ngspice's `` Reference value :
    <float>`` transient solver progress trace. It is not suppressible by any
    netlist directive, so the write site through which raw ngspice text
    reaches a log -- ``runner._simulate_point`` (local backend) -- drops them
    through ``runner.filter_progress_trace``. The batch backend is
    deliberately uncovered: its log is a klt CLI wrapper around klt's own
    JSON report, and raw ngspice text never reaches that write.

    Fixture text only, never a live run: the trace is non-deterministic
    run-to-run (the same deck printed 5 lines then 4 at different times,
    issue #317), so any assertion on a live run's line count would be flaky
    by construction.
    """

    TRACE_LINES = [
        " Reference value :  4.83720e+00\n",
        " Reference value :  2.15000e-03\n",
        " Reference value :  9.99851e+02\n",
        " Reference value :  1.00000e-09\n",
    ]

    # Every line class the filter must preserve byte for byte: the title,
    # the temp/solver lines, every `Warning:`/`Error:` line, every `m_*`
    # line (`let`/`print` form and `meas` form alike) and `No. of Data
    # Rows`. Modelled on a committed corner log.
    KEPT_LINES = [
        "\n",
        "Note: No compatibility mode selected!\n",
        "\n",
        "Circuit: * cml-driver-eye @ tt_27c_3.30v_742p5mbps"
        " -- generated by sim/harness, do not edit\n",
        "\n",
        "Doing analysis at TEMP = 27.000000 and TNOM = 27.000000\n",
        "\n",
        "Using SPARSE 1.3 as Direct Linear Solver\n",
        "Warning: diode_nd2ps_06v0: IKR too small - model effect disabled!\n",
        "Error: unknown vector v(nonsense)\n",
        "m_trise  = 8.00000e-10 targ=6.10e-08 trig=6.02e-08\n",
        "m_swing_dc = 5.0449668753e-01\n",
        "No. of Data Rows : 1234\n",
        "Note: Simulation executed from .control section \n",
    ]

    def _fixture(self) -> tuple[str, str]:
        """A committed-log-shaped ngspice output, and the exact text that
        must survive it: the same kept lines, in the same order, with the
        trace lines gone and every other byte unchanged."""
        kept, trace = list(self.KEPT_LINES), list(self.TRACE_LINES)
        pieces = (
            kept[0:3]
            + trace[0:2]
            + kept[3:7]
            + [trace[2]]
            + kept[7:11]
            + [trace[3]]
            + kept[11:]
        )
        return "".join(pieces), "".join(kept)

    def test_trace_lines_are_dropped_and_the_rest_is_byte_identical(self):
        fixture, expected = self._fixture()
        self.assertEqual(runner_mod.filter_progress_trace(fixture), expected)

    def test_every_kept_line_survives_byte_for_byte(self):
        fixture, _ = self._fixture()
        filtered = runner_mod.filter_progress_trace(fixture)
        for line in self.KEPT_LINES:
            self.assertIn(line, filtered)

    def test_text_without_trace_lines_is_byte_identical(self):
        text = "".join(self.KEPT_LINES)
        self.assertEqual(runner_mod.filter_progress_trace(text), text)

    def test_a_line_merely_containing_the_phrase_survives(self):
        # Negative match: the anchor is the *whole line*, leading space
        # through end of line. A warning quoting the phrase, or the phrase
        # under any spacing/sign/number-shape variation, must come through
        # untouched -- this is what stops the filter widening silently.
        near_misses = [
            "Reference value :  1.00000e+00\n",  # no leading space
            " Reference value : 1.00000e+00\n",  # one space after the colon
            " Reference value :  1.00000e+00 \n",  # trailing space
            "Warning: last Reference value :  1.00000e+00 was negative\n",
            " Reference value :  -1.00000e+00\n",  # negative mantissa
            " Reference value :  1e+00\n",  # no fractional part
        ]
        text = "".join(near_misses)
        self.assertEqual(runner_mod.filter_progress_trace(text), text)

    def test_empty_text_passes_through(self):
        # A run whose ngspice output was empty wrote an empty log before
        # this filter existed too; the filter adds no new empty-log path
        # beyond the trace-only degenerate case documented on the helper.
        self.assertEqual(runner_mod.filter_progress_trace(""), "")

    def test_only_trace_lines_filters_to_empty(self):
        # Documented degenerate case: the evidence store's non-empty guard
        # rejects the result loudly at ingest, exactly as it rejects an
        # ngspice run that printed nothing at all.
        self.assertEqual(
            runner_mod.filter_progress_trace("".join(self.TRACE_LINES)), ""
        )

    def test_keep_true_returns_the_text_verbatim(self):
        fixture, _ = self._fixture()
        self.assertEqual(
            runner_mod.filter_progress_trace(fixture, keep=True), fixture
        )


class ProgressTraceOptionTests(unittest.TestCase):
    """Issue #317: the ``"reftrace=1"`` manifest ``options`` entry keeps the
    solver progress trace. It is consumed by ``_prepare_options`` -- never
    emitted, since ngspice has no directive for it -- exactly the way
    ``"noinit=0"`` is consumed for the node table (issue #305), so both
    escape hatches share the one mechanism: a manifest ``options`` entry.
    """

    def test_reftrace_entry_is_consumed_not_emitted(self):
        deck_opts, body_opts = both_options_lines(self, options=["reftrace=1"])
        for opts in (deck_opts, body_opts):
            self.assertEqual(opts, [".options noinit"])

    def test_reftrace_entry_is_whitespace_and_case_insensitive(self):
        deck_opts, body_opts = both_options_lines(self, options=[" RefTrace = 1 "])
        for opts in (deck_opts, body_opts):
            self.assertEqual(opts, [".options noinit"])

    def test_reftrace_composes_with_the_noinit_zero_hatch(self):
        deck_opts, body_opts = both_options_lines(self, options=["noinit=0", "reftrace=1"])
        for opts in (deck_opts, body_opts):
            self.assertEqual(opts, [])

    def test_reftrace_leaves_an_explicitly_worded_noinit_in_place(self):
        deck_opts, body_opts = both_options_lines(
            self, options=["reftrace=1", "NoInit", "gmin=1e-13"]
        )
        for opts in (deck_opts, body_opts):
            self.assertEqual(opts, [".options NoInit", ".options gmin=1e-13"])

    def test_a_consumed_entry_keeps_duplicates_order_and_the_default(self):
        deck_opts, body_opts = both_options_lines(
            self, options=["gmin=1e-13", " RefTrace = 1 ", "gmin=1e-13", "method=gear"]
        )
        for opts in (deck_opts, body_opts):
            self.assertEqual(
                opts,
                [
                    ".options gmin=1e-13",
                    ".options gmin=1e-13",
                    ".options method=gear",
                    ".options noinit",
                ],
            )

    def test_local_grid_classifies_options_once_and_matches_standalone_output(self):
        points = [make_point(temp_c=t) for t in (-40.0, 125.0)]
        pdk = fake_pdk()
        trace = " Reference value :  1.234e-09\n"
        measurement = "m_vout = 3.3\n"
        proc = subprocess.CompletedProcess([], 0, trace + measurement, "warning\n")
        for options, expected_log in (
            (["method=gear"], measurement + "\nwarning\n"),
            (["NoInit = 0", " REFTRACE = 1 "], proc.stdout + "\n" + proc.stderr),
        ):
            with self.subTest(options=options), mock.patch.object(
                runner_mod.subprocess, "run", return_value=proc
            ):
                tb = options_testbench(self, options=options)
                workdir = make_temp_dir(self)
                standalone = workdir / "standalone"
                runner_mod.run_point(tb, pdk, points[0], standalone)
                log = (standalone / f"{points[0].corner_id}.log").read_bytes()
                self.assertEqual(log, expected_log.encode())
                with mock.patch.object(
                    runner_mod, "_normalized_option", wraps=runner_mod._normalized_option
                ) as normalize:
                    results = runner_mod.run_grid(tb, pdk, points, workdir, jobs=2)
                self.assertEqual(normalize.call_args_list, [mock.call(o) for o in options])
                for result in results:
                    deck = runner_mod.compose_deck(tb, pdk, result.point)
                    self.assertEqual((workdir / result.deck).read_bytes(), deck.encode())
                    self.assertEqual((workdir / result.log).read_bytes(), log)


def _options_lines(text: str) -> list[str]:
    """The ``.options`` lines of a composer's output."""
    return [ln.strip() for ln in text.splitlines() if ln.strip().startswith(".options")]


def _method_lines(text: str) -> list[str]:
    """The ``.options method=`` lines of a composer's output."""
    return [ln for ln in _options_lines(text) if ln.startswith(".options method=")]


def _envelope_body(tb: tb_mod.Testbench) -> str:
    body, _ = envelope_mod.render_envelope(tb, tb.directory / "body.spice")
    return body


class SweptParameterTests(unittest.TestCase):
    def _assert_rejected(self, params, reason):
        tb, _ = dut_testbench(self, **SOLVER_METHOD_TRANSIENT, params=params)
        pdk, point = fake_pdk(), make_point(vdd=2.97, rate_mbps=742.5)
        for render, args, error in (
            (runner_mod.compose_deck, (pdk, point), ValueError),
            (batch_mod.compose_swept_body, (pdk, [point]), batch_mod.BatchError),
            (batch_mod.build_swept_request, (pdk, [point], "b.spice"), batch_mod.BatchError),
            (batch_mod.dry_run_swept_text, (pdk, [point]), batch_mod.BatchError),
            (_envelope_body, (), envelope_mod.EnvelopeError),
        ):
            with self.subTest(params=params, path=render.__name__):
                with self.assertRaises(error) as caught:
                    render(tb, *args)
                self.assertEqual(str(caught.exception), f"{tb.name}: manifest 'params' {reason}")

    def test_manifest_cannot_override_a_point_in_any_deck_or_request(self):
        for key in (
            "vdd_val", "rate_val", "temp_c", "VDD_VAL", "RaTe_VaL", " TEMP_C ", " rate_val ",
        ):
            name = key.strip().lower()
            self._assert_rejected({key: 3.3}, f"already defines the swept parameter {name!r}")

    def test_each_key_must_be_one_spice_identifier(self):
        # ngspice reads both vdd_val-extra and vdd_val.extra as vdd_val.
        for key in ("vdd_val-extra", "vdd_val.extra", "rate_val x", "iload\n", "1x", " "):
            self._assert_rejected({key: 3.2}, f"key {key!r} must be a single SPICE identifier")

    def test_values_cannot_add_assignments_or_directives(self):
        for value in (
            "10u VDD_VAL=3.2", "10u,rate_val = 270", "{2*rate_val} other=1",
            "10u\n.param temp_c=85", "10u\r.temp 85", "10u\n.temp 85", " ", ["10u"],
        ):
            self._assert_rejected(
                {"iload": value}, "entry 'iload' must contain one assignment on one line"
            )

    def test_two_spellings_of_one_name_are_rejected_in_either_order(self):
        # Issue #1997: ngspice ignores case and surrounding whitespace and
        # keeps the last assignment, so a key's position in the manifest
        # decided the deck's value while every corner label stayed the same.
        for first, second in (
            ("cmetal_outp", "CMETAL_OUTP"),
            ("CMETAL_OUTP", "cmetal_outp"),
            ("cmetal_outp", " Cmetal_OutP\t"),
        ):
            self._assert_rejected(
                {first: 5.6892834e-14, second: 2e-12},
                f"assigns 'cmetal_outp' twice: {first!r} and {second!r} "
                "(SPICE ignores case and surrounding whitespace)",
            )

    def test_a_repeated_swept_name_is_reported_as_swept(self):
        # The swept-parameter message is the one that names the fix.
        for first, second in (("vdd_val", " VDD_VAL "), ("TEMP_C", "temp_c")):
            name = first.strip().lower()
            self._assert_rejected(
                {first: 3.3, second: 3.6}, f"already defines the swept parameter {name!r}"
            )

    def test_manifest_cannot_redefine_the_nominal_supply_in_any_deck_or_request(self):
        # Issue #2106: the harness assigns vdd_nom first and ngspice keeps the
        # last assignment, so a manifest's 2.97 made vdd_val/vdd_nom read 1.0
        # at the 2.97 V rail, where the ratio to the 3.3 V nominal is 0.9.
        reason = (
            "already defines the nominal supply parameter 'vdd_nom' "
            "(set 'nominal_supply_v', or use another name for a separate reference)"
        )
        for params in (
            {"vdd_nom": 2.97},
            {" VDD_NOM ": 2.97},
            {"Vdd_Nom\t": "{vdd_val}"},
            # Two spellings are the one reserved name, not a bench's own repeat.
            {"vdd_nom": 3.3, "VDD_NOM": 2.97},
        ):
            self._assert_rejected(params, reason)

    def test_a_swept_name_is_reported_before_the_nominal_one(self):
        for params, name in (
            ({"vdd_nom": 2.97, "temp_c": 85}, "temp_c"),
            ({"VDD_NOM": 2.97, "temp_c": 85, " vdd_val ": 3.3}, "vdd_val"),
        ):
            self._assert_rejected(params, f"already defines the swept parameter {name!r}")

    def test_the_nominal_supply_is_assigned_once_beside_names_that_resemble_it(self):
        # Only a second assignment of the name is refused: a longer name is
        # another parameter to ngspice, and a value may read vdd_nom.
        params = {
            "VDD_NOM_EXTRA": 2.97, "my_vdd_nom": "{vdd_nom}", "rail_ratio": "{vdd_val/vdd_nom}",
        }
        tb, _ = dut_testbench(
            self, **SOLVER_METHOD_TRANSIENT, params=params, nominal_supply_v=3.0
        )
        pdk, point = fake_pdk(), make_point(vdd=2.7, rate_mbps=742.5)
        batch_mod.dry_run_swept_text(tb, pdk, [point])
        for body in (
            runner_mod.compose_deck(tb, pdk, point),
            batch_mod.compose_swept_body(tb, pdk, [point]),
            _envelope_body(tb),
        ):
            self.assertEqual(
                re.findall(r"(?im)^\.param\s+vdd_nom\s*=.*$", body), [".param vdd_nom=3.0"]
            )
            self.assertIn(
                ".param VDD_NOM_EXTRA=2.97\n"
                ".param my_vdd_nom={vdd_nom}\n"
                ".param rail_ratio={vdd_val/vdd_nom}\n",
                body,
            )

    def test_unrelated_params_keep_their_spelling_values_and_order(self):
        params = {
            " VDD_VAL_extra ": "10u", "Temp_C_Extra": 85, "my_rate_val": "{2*rate_val}",
            "load2": "{rate_val >= 270 ? 10u : 20u}",
        }
        tb, _ = dut_testbench(self, **SOLVER_METHOD_TRANSIENT, params=params)
        pdk, point = fake_pdk(), make_point(rate_mbps=742.5)
        batch_mod.dry_run_swept_text(tb, pdk, [point])
        for body in (
            runner_mod.compose_deck(tb, pdk, point),
            batch_mod.compose_swept_body(tb, pdk, [point]),
            _envelope_body(tb),
        ):
            self.assertIn(
                ".param  VDD_VAL_extra =10u\n"
                ".param Temp_C_Extra=85\n"
                ".param my_rate_val={2*rate_val}\n"
                ".param load2={rate_val >= 270 ? 10u : 20u}\n",
                body,
            )


class SolverMethodOptionTests(unittest.TestCase):
    """Issue #796: ``--solver-method`` opts a run into ngspice's ``trap`` or
    ``gear`` transient integration through the one shared
    ``_prepare_options``, so the local deck, the batch body and the envelope
    body cannot disagree on the method a deck asks for. Absent, nothing
    renders differently -- every bench's decks and the cited schematic
    envelopes stay byte-identical -- which is what lets a pre-/post-layout
    pair run matched without re-qualifying the signoff baseline (the issue's
    option (a)). The simulator probe uses a small PDK-free circuit.
    """

    def _bench(self, *, solver_method: str | None = None, **extra) -> tb_mod.Testbench:
        """A transient bench with a DUT, loaded through the real loader with
        ``--solver-method``'s value when one is given."""
        plain = dut_testbench(self, **{**SOLVER_METHOD_TRANSIENT, **extra})[0]
        if solver_method is None:
            return plain
        return tb_mod.load(plain.directory, solver_method=solver_method)

    def _all_paths(self, tb: tb_mod.Testbench) -> tuple[list[str], list[str], list[str]]:
        """``.options`` lines of the local deck, the batch body and the
        envelope body for the same testbench."""
        pdk, point = fake_pdk(), make_point(rate_mbps=742.5)
        return (
            _options_lines(runner_mod.compose_deck(tb, pdk, point)),
            _options_lines(batch_mod.compose_swept_body(tb, pdk, [point])),
            _options_lines(_envelope_body(tb)),
        )

    def test_absent_flag_renders_no_method_line_on_any_path(self):
        deck, body, envelope = self._all_paths(self._bench(options=["gmin=1e-13"]))
        expected = [".options gmin=1e-13", ".options reltol=1e-06", ".options noinit"]
        self.assertEqual((deck, body, envelope), (expected, expected, expected))

    def test_gear_is_emitted_exactly_once_on_all_three_paths(self):
        deck, body, envelope = self._all_paths(self._bench(solver_method="gear"))
        for path, opts in zip(("deck", "batch body", "envelope body"), (deck, body, envelope)):
            self.assertEqual(_method_lines("\n".join(opts)), [".options method=gear"], path)
            self.assertEqual(opts.count(".options method=gear"), 1, path)

    def test_trap_is_emitted_exactly_once_on_all_three_paths(self):
        for opts in self._all_paths(self._bench(solver_method="trap")):
            self.assertEqual(_method_lines("\n".join(opts)), [".options method=trap"])

    def test_the_method_line_follows_the_other_options(self):
        deck, body, envelope = self._all_paths(
            self._bench(solver_method="gear", options=["gmin=1e-13"])
        )
        expected = [
            ".options gmin=1e-13",
            ".options reltol=1e-06",
            ".options noinit",
            ".options method=gear",
        ]
        self.assertEqual((deck, body, envelope), (expected, expected, expected))

    def test_a_bench_wording_noinit_itself_keeps_its_wording_beside_the_method(self):
        deck, body, _ = self._all_paths(
            self._bench(solver_method="gear", options=["NoInit"])
        )
        for opts in (deck, body):
            self.assertEqual(opts, [".options NoInit", ".options reltol=1e-06", ".options method=gear"])

    def test_the_method_line_follows_both_includes_on_every_path(self):
        tb = self._bench(solver_method="gear")
        point, pdk = make_point(rate_mbps=742.5), fake_pdk()
        for text in (
            runner_mod.compose_deck(tb, pdk, point),
            batch_mod.compose_swept_body(tb, pdk, [point]),
            _envelope_body(tb),
        ):
            self.assertGreater(text.index(".options method=gear"), text.rindex(".include"))

    @unittest.skipUnless(shutil.which("ngspice"), "ngspice is needed to query the integrator")
    def test_ngspice_reports_the_recorded_method_on_every_path(self):
        point = make_point(rate_mbps=742.5)
        pdk = metadata_pdk(self)
        pdk.design_include.parent.mkdir(parents=True)
        pdk.design_include.write_text("* empty design include\n")
        pdk.model_lib.write_text("".join(
            f".lib {section}\n.endl {section}\n" for section in point.corner.sections
        ))
        analysis = "tran 1e-9 4e-9"
        for selected, options, dut_option, bench_option, expected in (
            ("gear", [], ".options method=trap", "", "gear"),
            ("trap", [], "", ".option method=gear", "trap"),
            (None, ["reltol=1e-5 method=trap", "method=gear method=trap"], "", "", "gear"),
            (None, ["method=gear", "method=trap reltol=1e-5"], "", "", "trap"),
            # An attached ``$`` belongs to its word; one that opens the entry
            # or follows whitespace or a comma starts a comment (#2242).
            (None, ["reltol=1e-5$ method=gear"], "", "", "gear"),
            (None, ['reltol="1e-5"$ method=gear'], "", "", "gear"),
            (None, ["reltol=1e-5 $ method=gear"], "", "", None),
            (None, ["reltol=1e-5,$ method=gear"], "", "", None),
            (None, ["reltol=1e-5\t$ method=gear"], "", "", None),
            (None, ["$ method=gear"], "", "", None),
            (None, ["method=gear$note"], "", "", None),
            (None, ["method=gear $note"], "", "", "gear"),
            (None, ["method=gear,$note"], "", "", "gear"),
            (None, ["method=gear\t$note"], "", "", "gear"),
            # ``;`` and ``//`` start a comment even when attached.
            (None, ["reltol=1e-5$;method=gear"], "", "", None),
            (None, ["reltol=1e-5$//method=gear"], "", "", None),
            # Markers inside double quotes, and a single-quoted expression.
            (None, ['reltol="1e-5 $ ; // x" method=gear'], "", "", "gear"),
            (None, ["reltol='2 * 500n' gmin=1e-13$ method=gear"], "", "", "gear"),
            (None, ["reltol='2 * 500n' gmin=1e-13 $ method=gear"], "", "", None),
        ):
            tb = self._bench(
                analyses=[analysis], transient={"tstep_s": 1e-9, "tstop_s": 4e-9},
                options=options, dut_body=dut_option + "\n",
            )
            tb.netlist.write_text(f"V1 in 0 1\nR1 in out 1k\nC1 out 0 1p\n{bench_option}\n")
            tb = tb_mod.load(tb.directory, solver_method=selected)
            self.assertEqual(tb.provenance().get("solver_method"), expected)
            local = runner_mod.compose_deck(tb, pdk, point)
            control = f".control\n{analysis}\noption\nquit\n.endc\n.end\n"
            for path, deck in (
                ("local", local.replace(".endc", "option\nquit\n.endc")),
                ("batch", batch_mod.compose_swept_body(tb, pdk, [point]) + control),
                ("envelope", _envelope_body(tb) + control),
            ):
                with self.subTest(path=path, selected=selected, options=options):
                    run = subprocess.run(
                        ["ngspice", "-n", "-b"], input=deck, text=True,
                        capture_output=True, cwd=tb.directory, timeout=10,
                    )
                    self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                    label = "GEAR" if expected == "gear" else "TRAPEZOIDAL"
                    self.assertRegex(run.stdout, rf"(?im)^\s*Integration Method\s*=\s*{label}\s*$")

    def test_the_method_line_precedes_the_control_block(self):
        deck = runner_mod.compose_deck(self._bench(solver_method="gear"), fake_pdk(), make_point(rate_mbps=742.5))
        lines = deck.splitlines()
        self.assertLess(lines.index(".options method=gear"), lines.index(".control"))

    def test_the_method_line_changes_nothing_else_in_the_deck_or_body(self):
        plain = self._bench()
        geared = dataclasses.replace(plain, solver_method="gear")
        pdk, point = fake_pdk(), make_point(rate_mbps=742.5)
        for compose, conditions in (
            (runner_mod.compose_deck, point),
            (batch_mod.compose_swept_body, [point]),
        ):
            with self.subTest(composer=compose.__module__):
                without = compose(plain, pdk, conditions).splitlines()
                with_method = compose(geared, pdk, conditions).splitlines()
                self.assertEqual(
                    [ln for ln in with_method if ln != ".options method=gear"], without
                )

    def test_an_unknown_method_is_refused_at_load(self):
        plain = self._bench()
        with self.assertRaises(ValueError) as refused:
            tb_mod.load(plain.directory, solver_method="euler")
        message = str(refused.exception)
        self.assertIn("--solver-method 'euler'", message)
        for accepted in ("trap", "gear"):
            self.assertIn(accepted, message)
        self.assertIn(str(plain.directory / tb_mod.MANIFEST_NAME), message)

    def test_the_cli_rejects_an_unknown_method(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as exit:
            cli_mod.build_parser().parse_args(["x", "--solver-method", "euler"])
        self.assertEqual(exit.exception.code, 2)
        self.assertIn("invalid choice", err.getvalue())

    def test_the_cli_hands_the_flag_to_the_loader(self):
        parser = cli_mod.build_parser()
        self.assertIsNone(parser.parse_args(["x"]).solver_method)
        self.assertEqual(
            parser.parse_args(["x", "--solver-method", "gear"]).solver_method, "gear"
        )
        seen = []

        def spy(directory, dut=None, solver_method=None):
            seen.append((dut, solver_method))
            # Stop the run at the loader: nothing past it is under test here,
            # and ``main`` turns this into a clean exit.
            raise report_mod.RecordExists("loader spy")

        directory = str(self._bench().directory)
        with (
            mock.patch.object(tb_mod, "load", side_effect=spy),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            cli_mod.main([directory, "--solver-method", "gear"])
            cli_mod.main([directory, "--dut", "other.spice", "--solver-method", "trap"])
            cli_mod.main([directory])
        self.assertEqual(seen, [(None, "gear"), ("other.spice", "trap"), (None, None)])

    def test_a_manifest_method_entry_conflicts_with_the_flag(self):
        # Strict: a bench that selects its method at the manifest layer, where
        # the whole-grid envelope sees it, is never overridden or duplicated
        # from the command line -- whatever value the flag carries.
        for options in (
            ["method=trap"], ["method=gear"], [" Method = Gear "],
            ["gmin=1e-13", "method trap"], ["reltol=1e-5 METHOD=trap abstol=1e-12"],
            ["reltol=1e-5$ method=gear"],
        ):
            with self.subTest(options=options):
                plain = self._bench(options=options)
                with self.assertRaises(ValueError) as refused:
                    tb_mod.load(plain.directory, solver_method="gear")
                message = str(refused.exception)
                self.assertIn("--solver-method 'gear'", message)
                self.assertIn(repr(options[-1]), message)
                self.assertIn("two .options method=", message)
                self.assertIn(str(plain.directory / tb_mod.MANIFEST_NAME), message)

    def test_a_conflict_on_a_directly_built_testbench_is_refused_before_any_point_runs(self):
        # ``load`` is the early gate; ``_prepare_options`` is the authoritative
        # one for a Testbench built directly, and both grids and all three
        # composers pass through it before a worker or a byte is produced.
        tb = dataclasses.replace(self._bench(options=["method=trap"]), solver_method="gear")
        pdk, point = fake_pdk(), make_point(rate_mbps=742.5)
        workdir = make_temp_dir(self)
        with (
            mock.patch.object(runner_mod, "_simulate_point") as simulate_point,
            mock.patch.object(batch_mod, "_exec_klt") as submit,
        ):
            for grid in (runner_mod.run_grid, batch_mod.run_swept):
                with self.subTest(grid=grid.__module__), self.assertRaises(ValueError):
                    grid(tb, pdk, [point], workdir)
            simulate_point.assert_not_called()
            submit.assert_not_called()
        # ``run_grid`` seeds the scratch ``.spiceinit`` before it prepares the
        # options (``write_local_ngspice_init``); no deck or log is ever written.
        self.assertEqual(sorted(workdir.glob("*.spice")), [])
        self.assertEqual(sorted(workdir.glob("*.log")), [])
        for compose, args in (
            (runner_mod.compose_deck, (pdk, point)),
            (batch_mod.compose_swept_body, (pdk, [point])),
            (envelope_mod.render_envelope, (tb.directory / "body.spice",)),
        ):
            with self.subTest(composer=compose.__module__), self.assertRaises(ValueError):
                compose(tb, *args)
        with mock.patch.object(runner_mod.subprocess, "run") as ngspice:
            with self.assertRaises(ValueError):
                runner_mod.run_point(tb, pdk, point, workdir / "point")
            ngspice.assert_not_called()

    def test_an_unknown_method_on_a_directly_built_testbench_is_refused_too(self):
        tb = dataclasses.replace(self._bench(), solver_method="euler")
        with self.assertRaises(ValueError):
            runner_mod.compose_deck(tb, fake_pdk(), make_point(rate_mbps=742.5))

    def test_the_flag_on_a_bench_that_runs_no_tran_analysis_is_refused(self):
        # The method selects a transient integrator; on an op/ac bench the
        # deck directive would do nothing and the record would never show it.
        plain = options_testbench(self)
        with self.assertRaises(ValueError) as refused:
            tb_mod.load(plain.directory, solver_method="gear")
        self.assertIn("no 'tran' analysis", str(refused.exception))
        dc_bench = dataclasses.replace(
            tb_mod.load(SIM_DIR / "esd-clamp-cv"), solver_method="gear"
        )
        with self.assertRaises(ValueError):
            runner_mod._prepare_options(dc_bench)

    def test_a_per_rate_tran_window_accepts_the_flag(self):
        plain = per_rate_testbench(self)
        tb = tb_mod.load(plain.directory, solver_method="gear")
        for rate in tb.rates_mbps:
            deck = runner_mod.compose_deck(tb, fake_pdk(), make_point(rate_mbps=rate))
            self.assertEqual(_method_lines(deck), [".options method=gear"])

    def test_the_effective_method_comes_from_the_flag_or_the_manifest(self):
        self.assertEqual(self._bench(solver_method="gear").effective_solver_method, "gear")
        self.assertEqual(self._bench(options=["Method = Gear "]).effective_solver_method, "gear")
        self.assertEqual(self._bench().effective_solver_method, "")

    def test_manifest_options_require_one_card_per_entry(self):
        with self.assertRaisesRegex(ValueError, r"tb\.json: 'options' must be a list"):
            self._bench(options="method=gear")
        for brk in ("\n", "\r", "\r\n"):
            entry = f"method=gear{brk}.options method=trap"
            with self.subTest(entry=entry):
                with self.assertRaises(ValueError) as caught:
                    self._bench(options=[entry])
                message = str(caught.exception)
                self.assertIn(f"tb.json: 'options[0]' entry {entry!r} holds a line break", message)
                self.assertFalse(tb_mod.has_line_break(message))

    def test_directly_built_bench_cannot_emit_a_hidden_option_card(self):
        tb = dataclasses.replace(
            self._bench(), options=("noinit", "method=gear\n.options method=trap")
        )
        with self.assertRaisesRegex(ValueError, r"options\[1\]"):
            runner_mod._prepare_options(tb)

    def test_manifest_method_follows_ngspice_option_precedence(self):
        for options, expected in (
            (["reltol=1e-5 method=gear"], "gear"),
            (["method=gear reltol=1e-5"], "gear"),
            (["method=trap", "method=gear"], "gear"),
            (["method=gear method=trap"], "gear"),
            (["method=gear\tmethod=trap"], "gear"),
            (["method=gear", "method=trap"], "trap"),
            (['reltol=1e-5, Method = "GEAR"'], "gear"),
            (["reltol=1e-5 ; method=gear", "xmethod=trap"], ""),
            (["reltol=1e-5$ method=gear"], "gear"),
            (["reltol=1e-5 $ method=gear"], ""),
            (["method=gear$note"], ""),
            (["method=gear $note"], "gear"),
        ):
            with self.subTest(options=options):
                self.assertEqual(self._bench(options=options).effective_solver_method, expected)

    def test_provenance_names_the_effective_method_only_when_one_is_in_effect(self):
        self.assertEqual(self._bench(solver_method="gear").provenance()["solver_method"], "gear")
        self.assertEqual(self._bench(options=["method=trap"]).provenance()["solver_method"], "trap")
        self.assertNotIn("solver_method", self._bench().provenance())
        # The flag adds one key and touches nothing else.
        plain = self._bench()
        geared = dataclasses.replace(plain, solver_method="gear")
        self.assertEqual(
            {k: v for k, v in geared.provenance().items() if k != "solver_method"},
            plain.provenance(),
        )

    def test_transient_settings_name_the_method_only_when_one_is_in_effect(self):
        transient = {"tstep_s": 2e-12, "tstop_s": 5e-9}

        def settings(testbench: dict) -> str:
            record = {"grid": {"rates_mbps": [742.5]}, "testbench": testbench}
            lines = report_mod._operating_point_lines(record)
            return [ln for ln in lines if ln.startswith("- **Transient settings**")][0]

        self.assertIn("method=gear", settings({"transient": transient, "solver_method": "gear"}))
        self.assertNotIn("method=", settings({"transient": transient}))
        # A solver setting, so it follows the tolerances -- before any
        # per-rate window or stimulus pattern, which are not solver settings.
        self.assertTrue(
            settings({"transient": transient, "solver_method": "gear"}).endswith(
                "vntol=n/a method=gear"
            )
        )
        self.assertIn(
            "vntol=n/a method=gear tstop-per-rate=",
            settings(
                {
                    "transient": {
                        **transient,
                        "tstop_s_by_rate": {"742.5": 5e-9},
                        "pattern": "prbs7",
                    },
                    "solver_method": "gear",
                }
            ),
        )


class LocalGridStartupTests(unittest.TestCase):
    """Issue #415: ``run_grid`` seeds the grid work directory's
    ``.spiceinit`` from ``pdk.GF180_NGSPICE_INIT`` before any ngspice child
    launches, so the local backend binds gf180mcu MOS model bins by width
    per finger on a host with no ``~/.spiceinit``. No PDK, no ngspice: the
    subprocess is a stub that records the startup file's contents at the
    moment ngspice would start, which is the only moment that matters --
    ngspice applies a working-directory ``.spiceinit`` before opening the
    deck, and a ``set`` inside the deck's ``.control`` block is too late
    for model binding.
    """

    _STARTUP_TEXT = "set wnflag=1\nset num_threads=1\n"

    def _tb(self) -> tb_mod.Testbench:
        return load_testbench(
            self,
            {"netlist": "frag.spice", "measure": {"swing": "v(a)"}, "analyses": ["op"]},
        )

    def _run_grid_with_stub_ngspice(self, workdir, *, points, jobs):
        startup_at_launch = []

        def fake_run(cmd, **kwargs):
            startup = Path(kwargs["cwd"]) / ".spiceinit"
            startup_at_launch.append(
                startup.read_text() if startup.is_file() else None
            )
            return subprocess.CompletedProcess(
                cmd, 0, stdout="m_swing = 6.9043645202e-01\n", stderr=""
            )

        with mock.patch.object(runner_mod.subprocess, "run", side_effect=fake_run):
            results = runner_mod.run_grid(
                self._tb(), fake_pdk(), points, Path(workdir), jobs=jobs
            )
        return results, startup_at_launch

    def test_ngspice_launches_with_the_pdk_startup_file_in_its_cwd(self):
        tmp = make_temp_dir(self)
        points = [make_point()]
        results, startup_at_launch = self._run_grid_with_stub_ngspice(
            tmp, points=points, jobs=1
        )
        self.assertEqual([r.status for r in results], ["ok"])
        self.assertEqual(startup_at_launch, [self._STARTUP_TEXT])

    def test_parallel_points_share_one_startup_file_and_leave_home_alone(self):
        tmp = make_temp_dir(self)
        home = make_temp_dir(self)
        points = [make_point(corner=name) for name in ("tt", "ss")]
        with mock.patch.dict(os.environ, {"HOME": str(home)}):
            results, startup_at_launch = self._run_grid_with_stub_ngspice(
                tmp, points=points, jobs=2
            )
        self.assertEqual([r.status for r in results], ["ok", "ok"])
        # Both parallel children saw the complete two-line startup in order,
        # never a truncated file -- run_grid writes it once, before the pool.
        self.assertEqual(startup_at_launch, [self._STARTUP_TEXT] * 2)
        # The host's home directory is never the lever: the startup file is
        # the grid work directory's, and nothing is written under $HOME.
        self.assertEqual(list(home.iterdir()), [])

    def test_a_grid_replaces_a_startup_file_already_in_its_work_directory(self):
        # The grid owns its work directory (issue #2181): what an earlier run
        # or an edit left there is not the startup its points launch with.
        tmp = make_temp_dir(self)
        (tmp / ".spiceinit").write_text("set num_threads=4\n")
        results, startup_at_launch = self._run_grid_with_stub_ngspice(
            tmp, points=[make_point()], jobs=1
        )
        self.assertEqual([r.status for r in results], ["ok"])
        self.assertEqual(startup_at_launch, [self._STARTUP_TEXT])


class StandalonePointStartupTests(unittest.TestCase):
    """Issue #2181: a standalone ``run_point`` gives a work directory that has
    no ``.spiceinit`` the PDK's, through the writer ``run_grid`` uses, before
    ngspice launches there -- and leaves one the caller put there as it is.

    A standalone point used to launch with whatever startup the host
    supplied: at tt, 27 C, 3.30 V the clamp C-V bench read 0 of its 12
    capacitances standalone and all 12 from the same deck in a one-point
    grid. No PDK, no ngspice: the subprocess is a stub that records the
    startup file in its working directory at the moment ngspice would start.
    """

    _STARTUP = b"set wnflag=1\nset num_threads=1\n"
    _TRANSCRIPT = "m_swing = 6.9043645202e-01\n"

    def setUp(self):
        self.tb = load_testbench(
            self,
            {"netlist": "frag.spice", "measure": {"swing": "v(a)"}, "analyses": ["op"]},
        )

    def _launch(self, run, outcome: str = "ok"):
        """Call ``run`` against a stub ngspice that answers with a complete
        transcript, or none (``"failed"``), or a timeout. Returns what
        ``run`` returned and the startup file each launch found in its
        working directory: its bytes, or ``None`` for no file there."""
        found = []

        def fake_run(cmd, **kwargs):
            startup = Path(kwargs["cwd"]) / ".spiceinit"
            found.append(startup.read_bytes() if startup.is_file() else None)
            if outcome == "timeout":
                raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
            stdout = "" if outcome == "failed" else self._TRANSCRIPT
            return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")

        with mock.patch.object(runner_mod.subprocess, "run", side_effect=fake_run):
            return run(), found

    def test_a_fresh_work_directory_holds_the_pdk_startup_file_at_launch(self):
        home = make_temp_dir(self)
        tmp = make_temp_dir(self)
        point = make_point()
        for label, workdir, log_dir in (
            ("shared", tmp / "shared", None),
            ("apart", tmp / "decks", tmp / "logs"),
            ("nested", tmp / "a" / "decks", tmp / "b" / "logs"),
        ):
            with self.subTest(logs=label), mock.patch.dict(os.environ, {"HOME": str(home)}):
                result, found = self._launch(
                    lambda: runner_mod.run_point(
                        self.tb, fake_pdk(), point, workdir, log_dir=log_dir
                    )
                )
                self.assertEqual(found, [self._STARTUP])
                self.assertEqual(result.status, "ok")
                self.assertTrue((workdir / result.deck).is_file())
                self.assertTrue(((log_dir or workdir) / result.log).is_file())
                # The startup file belongs to the launch directory alone.
                if log_dir is not None:
                    self.assertEqual([p.name for p in log_dir.iterdir()], [result.log])
        self.assertEqual(list(home.iterdir()), [])

    def test_a_standalone_point_launches_as_a_one_point_grid_does(self):
        tmp = make_temp_dir(self)
        point = make_point()
        launched = {}
        for label, run in (
            ("point", lambda d: runner_mod.run_point(self.tb, fake_pdk(), point, d)),
            ("grid", lambda d: runner_mod.run_grid(self.tb, fake_pdk(), [point], d)[0]),
        ):
            workdir = tmp / label
            result, found = self._launch(lambda: run(workdir))
            launched[label] = (
                found,
                (workdir / result.deck).read_bytes(),
                (workdir / result.log).read_bytes(),
                (result.status, result.measurements),
            )
        self.assertEqual(launched["point"], launched["grid"])
        self.assertEqual(launched["point"][0], [self._STARTUP])
        self.assertEqual(launched["point"][3], ("ok", {"swing": 0.69043645202}))

    def test_a_startup_file_already_in_the_work_directory_survives_every_outcome(self):
        point = make_point()
        outcomes = {
            "ok": ("ok", {"swing": 0.69043645202}),
            "failed": ("failed", {}),
            "timeout": ("error", {}),
        }
        for theirs in (b"set ngbehavior=hsa\nset num_threads=4\n", b""):
            for outcome, expected in outcomes.items():
                with self.subTest(theirs=theirs, outcome=outcome):
                    workdir = make_temp_dir(self)
                    (workdir / ".spiceinit").write_bytes(theirs)
                    result, found = self._launch(
                        lambda: runner_mod.run_point(
                            self.tb, fake_pdk(), point, workdir, timeout_s=5
                        ),
                        outcome,
                    )
                    self.assertEqual(found, [theirs])
                    self.assertEqual((workdir / ".spiceinit").read_bytes(), theirs)
                    self.assertEqual((result.status, result.measurements), expected)

    def test_a_dangling_link_at_the_startup_name_is_not_written_through(self):
        # Created exclusively: whatever holds the name is the caller's, and
        # nothing is ever written outside the work directory through it.
        workdir = make_temp_dir(self)
        elsewhere = make_temp_dir(self) / "target"
        (workdir / ".spiceinit").symlink_to(elsewhere)
        result, found = self._launch(
            lambda: runner_mod.run_point(self.tb, fake_pdk(), make_point(), workdir)
        )
        self.assertEqual((result.status, found), ("ok", [None]))
        self.assertTrue((workdir / ".spiceinit").is_symlink())
        self.assertFalse(elsewhere.exists())


class LocalGridEngineTests(unittest.TestCase):
    """Issue #2064: ``find_ngspice`` returns the executable it read the
    version from, as an absolute path, and a grid given that path launches it
    for every point from the scratch directory. No PDK, no ngspice: the
    engines are shell stubs (``shadowed_ngspice_engines``) or the subprocess
    is replaced.
    """

    def _tb(self) -> tb_mod.Testbench:
        return load_testbench(
            self,
            {"netlist": "frag.spice", "measure": {"vout": "v(a)"}, "analyses": ["op"]},
        )

    def _launches(self, run) -> list[tuple[str, Path]]:
        """The ``(executable, working directory)`` of each launch ``run`` makes."""
        launches = []

        def fake_run(cmd, **kwargs):
            launches.append((cmd[0], Path(kwargs["cwd"])))
            return subprocess.CompletedProcess(cmd, 0, stdout="m_vout = 1.0\n", stderr="")

        with mock.patch.object(runner_mod.subprocess, "run", side_effect=fake_run):
            run()
        return launches

    def test_the_probe_returns_the_absolute_executable_with_its_banner(self):
        engine = shadowed_ngspice_engines(self)
        self.assertEqual(shutil.which("ngspice"), os.path.join("first", "ngspice"))
        with recorded_ngspice_launches() as (lookups, launches):
            found = runner_mod.find_ngspice()
        self.assertEqual(found, engine)
        self.assertEqual((found.executable, found.version), engine)
        self.assertEqual((lookups, launches), (["ngspice"], [engine.executable]))

    def test_the_probe_leaves_a_symlinked_executable_unresolved(self):
        engine = shadowed_ngspice_engines(self)
        links = make_temp_dir(self)
        (links / "ngspice").symlink_to(engine.executable)
        with mock.patch.dict(os.environ, {"PATH": str(links)}):
            found = runner_mod.find_ngspice()
        self.assertEqual(found, runner_mod.Ngspice(str(links / "ngspice"), engine.version))

    def test_the_probe_reads_a_banner_without_a_version_tag_as_its_first_line(self):
        for stdout, version in (("custom build 1\nmore\n", "custom build 1"), ("", "unknown")):
            answer = subprocess.CompletedProcess([], 0, stdout=stdout, stderr="")
            with (
                self.subTest(stdout=stdout),
                mock.patch.object(runner_mod.shutil, "which", return_value="/opt/bin/ngspice"),
                mock.patch.object(runner_mod.subprocess, "run", return_value=answer) as run,
            ):
                self.assertEqual(
                    runner_mod.find_ngspice(), runner_mod.Ngspice("/opt/bin/ngspice", version)
                )
                self.assertEqual(run.call_args.args[0], ["/opt/bin/ngspice", "--version"])

    def test_the_probe_raises_before_any_launch_when_ngspice_is_missing(self):
        with (
            mock.patch.object(runner_mod.shutil, "which", return_value=None),
            mock.patch.object(runner_mod.subprocess, "run") as run,
            self.assertRaisesRegex(runner_mod.NgspiceMissing, "ngspice not found on PATH"),
        ):
            runner_mod.find_ngspice()
        run.assert_not_called()

    def test_every_parallel_point_launches_the_given_executable_from_scratch(self):
        workdir = make_temp_dir(self)
        engine = "/opt/ngspice-47/bin/ngspice"
        points = [make_point(corner=c, temp_c=t) for c in ("tt", "ss") for t in (-40.0, 125.0)]
        launches = self._launches(
            lambda: runner_mod.run_grid(
                self._tb(), fake_pdk(), points, workdir, jobs=2, ngspice=engine
            )
        )
        # The scratch directory stays the launch directory: it holds .spiceinit.
        self.assertEqual(launches, [(engine, workdir)] * len(points))
        self.assertTrue((workdir / ".spiceinit").is_file())

    def test_a_grid_runs_the_engine_the_probe_selected_not_the_next_on_path(self):
        """Real launches of the two stub engines, two points at a time."""
        engine = shadowed_ngspice_engines(self)
        workdir = make_temp_dir(self)
        points = [make_point(corner=name) for name in ("tt", "ss", "ff")]
        found = runner_mod.find_ngspice()
        with recorded_ngspice_launches() as (lookups, launches):
            results = runner_mod.run_grid(
                self._tb(), fake_pdk(), points, workdir, jobs=2, ngspice=found.executable
            )
        self.assertEqual((lookups, launches), ([], [engine.executable] * len(points)))
        self.assertEqual([r.measurements for r in results], [{"vout": SELECTED_VOUT}] * 3)
        # Control: the bare name, looked up from scratch, reaches the other
        # engine. This is the lookup a reporting run no longer repeats.
        [bare] = runner_mod.run_grid(self._tb(), fake_pdk(), points[:1], workdir)
        self.assertEqual(bare.measurements, {"vout": FALLBACK_VOUT})

    def test_standalone_callers_launch_the_bare_name(self):
        workdir = make_temp_dir(self)
        point = make_point()
        for label, run in (
            ("point", lambda: runner_mod.run_point(self._tb(), fake_pdk(), point, workdir)),
            ("grid", lambda: runner_mod.run_grid(self._tb(), fake_pdk(), [point], workdir)),
        ):
            with self.subTest(caller=label):
                self.assertEqual(self._launches(run), [("ngspice", workdir)])

    def test_a_given_executable_that_is_gone_is_the_missing_engine_error(self):
        workdir = make_temp_dir(self)
        gone = str(workdir / "removed" / "ngspice")
        with self.assertRaises(runner_mod.NgspiceMissing):
            runner_mod.run_grid(self._tb(), fake_pdk(), [make_point()], workdir, ngspice=gone)


class LocalPointResultTests(unittest.TestCase):
    """Issue #580: the local ``run_point`` builds one ``PointResult`` for
    every completed ngspice run, so the run metadata a record carries --
    parsed values, deck and log names, elapsed time -- never depends on the
    outcome; only the status, the missing list and the diagnostic message
    do. No PDK, no ngspice: the subprocess is a stub replaying a fixed
    transcript and exit code for each outcome a run can produce --
    complete measurements (exit zero or not), partial measurements (with or
    without an ngspice diagnostic) and a timeout.
    """

    _TIMEOUT_S = 5
    _VOUT = "m_vout = 6.9043645202e-01\n"
    _IDD_VIN = "m_idd = -1.2345678901e-03\nm_vin = 3.3\n"
    _COMPLETE = _VOUT + _IDD_VIN
    _ALL_MEASURED = {"vout": 0.69043645202, "idd": -0.0012345678901, "vin": 3.3}
    _ONLY_VOUT = {"vout": 0.69043645202}
    _REST_MISSING = ["idd", "vin"]

    def setUp(self):
        self.workdir = make_temp_dir(self)
        self.log_dir = self.workdir / "logs"
        self.point = make_point()
        self.tb = load_testbench(
            self,
            {
                "netlist": "frag.spice",
                "measure": {"vout": "v(out)", "idd": "-i(vdd)", "vin": "v(in)"},
                "analyses": ["op"],
            },
        )

    def _replay(self, *, stdout="", stderr="", returncode=0, timed_out=False):
        """``run_point`` on one point against a stubbed ngspice that answers
        with the given transcript and exit code, or times out. The log the
        point writes is checked against the transcript before the result is
        handed back: completed runs log their output verbatim, a timeout
        logs its one-line notice."""
        def fake_run(cmd, **kwargs):
            if timed_out:
                raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
            return subprocess.CompletedProcess(
                cmd, returncode, stdout=stdout, stderr=stderr
            )

        with mock.patch.object(runner_mod.subprocess, "run", side_effect=fake_run):
            result = runner_mod.run_point(
                self.tb,
                fake_pdk(),
                self.point,
                self.workdir,
                timeout_s=self._TIMEOUT_S,
                log_dir=self.log_dir,
            )
        self.assertGreaterEqual(result.seconds, 0.0)
        log = self.log_dir / f"{self.point.corner_id}.log"
        expected_log = (
            f"TIMEOUT after {self._TIMEOUT_S}s\n"
            if timed_out
            else stdout + "\n" + stderr
        )
        self.assertEqual(log.read_text(), expected_log)
        return result

    def _assert_result(self, result, *, status, measurements, missing, message):
        """Every field of ``result`` matches, the elapsed time aside: that
        is the stubbed run's own and is only bounded in ``_replay``."""
        expected = runner_mod.PointResult(
            point=self.point,
            status=status,
            measurements=measurements,
            missing=missing,
            deck=f"{self.point.corner_id}.spice",
            log=f"{self.point.corner_id}.log",
            message=message,
        )
        expected.seconds = result.seconds
        self.assertEqual(result, expected)

    def test_complete_measurements_with_exit_zero_are_ok(self):
        self._assert_result(
            self._replay(stdout=self._COMPLETE),
            status="ok",
            measurements=self._ALL_MEASURED,
            missing=[],
            message="",
        )

    def test_complete_measurements_with_a_nonzero_exit_are_still_ok(self):
        self._assert_result(
            self._replay(stdout=self._COMPLETE, returncode=1),
            status="ok",
            measurements=self._ALL_MEASURED,
            missing=[],
            message="",
        )

    def test_a_measurement_after_a_bare_form_feed_is_still_parsed(self):
        # The measurement reader keeps ``splitlines()`` semantics, like the
        # diagnostic reader below: it separates on more than ``\n``, so this
        # measurement is found after a form feed with no newline before it.
        self._assert_result(
            self._replay(
                stdout="m_vout = 6.9043645202e-01\x0cm_idd = -1.2345678901e-03\nm_vin = 3.3\n"
            ),
            status="ok",
            measurements=self._ALL_MEASURED,
            missing=[],
            message="",
        )

    def test_a_value_that_is_not_one_finite_number_is_a_missing_measurement(self):
        # Issue #1943: the value is the whole field, never a numeric prefix
        # of it. A complex pair -- an ``ac`` expression that kept both parts,
        # whose real part a prefix read would grade -- a truncated exponent
        # and an overflow to infinity each leave ``vout`` missing.
        for value in (
            "6.9043645202e-01,2.1484754900e-12",
            "6.9043645202e-01, 2.1484754900e-12",
            "1e-",
            "1e999",
            "-1e999",
        ):
            with self.subTest(value=value):
                self._assert_result(
                    self._replay(stdout=f"m_vout = {value}\n" + self._IDD_VIN),
                    status="failed",
                    measurements={"idd": -0.0012345678901, "vin": 3.3},
                    missing=["vout"],
                    message="ngspice exit 0, no measurements parsed",
                )

    def test_a_threshold_measurement_line_is_read_up_to_its_first_space(self):
        # ngspice's ``meas`` prints whitespace-separated ``targ=``/``trig=``
        # fields after the value; the value field ends at the first space.
        self._assert_result(
            self._replay(
                stdout=(
                    "m_vout              =  6.9043645202e-01"
                    " targ=  1.500000e-09 trig=  7.000000e-10\n"
                    + self._IDD_VIN
                )
            ),
            status="ok",
            measurements=self._ALL_MEASURED,
            missing=[],
            message="",
        )

    def test_the_last_valid_reading_of_a_name_is_the_one_kept(self):
        # A name printed again takes the later value; a later line that is
        # not a reading does not replace the valid one before it.
        self._assert_result(
            self._replay(
                stdout="m_vout = 1.0\n"
                + self._COMPLETE
                + "m_vout = 6.9043645202e-01,2.0\n"
                + "m_vout = 1e-\n"
            ),
            status="ok",
            measurements=self._ALL_MEASURED,
            missing=[],
            message="",
        )

    def test_partial_measurements_with_a_diagnostic_quote_its_first_line(self):
        self._assert_result(
            self._replay(
                stdout=self._VOUT,
                stderr=(
                    "Warning from checkvalid: vector i(vdd) is not available"
                    " or has zero length.\n"
                    'Error: RHS "-i(vdd)" invalid\n'
                    'Error: RHS "v(in)" invalid\n'
                ),
            ),
            status="failed",
            measurements=self._ONLY_VOUT,
            missing=self._REST_MISSING,
            message='Error: RHS "-i(vdd)" invalid',
        )

    def test_partial_measurements_with_a_diagnostic_after_a_bare_form_feed_quote_it(self):
        # ``splitlines()`` separates on more than ``\n``: the line scan finds
        # this diagnostic on its own, with no newline for an anchored prefix
        # match to sit after.
        self._assert_result(
            self._replay(
                stdout=self._VOUT,
                stderr='spice: before\x0cError: RHS "-i(vdd)" invalid',
            ),
            status="failed",
            measurements=self._ONLY_VOUT,
            missing=self._REST_MISSING,
            message='Error: RHS "-i(vdd)" invalid',
        )

    def test_partial_measurements_without_a_diagnostic_cite_the_exit_code(self):
        self._assert_result(
            self._replay(stdout=self._VOUT),
            status="failed",
            measurements=self._ONLY_VOUT,
            missing=self._REST_MISSING,
            message="ngspice exit 0, no measurements parsed",
        )

    def test_a_timeout_is_an_error_with_the_timeout_message(self):
        self._assert_result(
            self._replay(timed_out=True),
            status="error",
            measurements={},
            missing=[],
            message=f"ngspice timed out after {self._TIMEOUT_S}s",
        )


class LocalPointTranscriptTests(unittest.TestCase):
    """Issue #1723: the local ``run_point`` parses the text it writes to the
    log. The progress-trace filter's return value is the one transcript both
    the log write and the result -- readings, missing names, first ngspice
    error -- are taken from, so the parser never splits or scans a line the
    log does not hold, and the ``"reftrace=1"`` opt-out that keeps the trace
    in the log changes nothing the result says.

    Stubbed ngspice replaying fixture transcripts, never a live run (see
    ``ProgressTraceFilterTests``). Each transcript carries progress lines the
    filter drops, progress-like lines it must keep, a warning that quotes
    the progress phrase, and real errors.
    """

    _MEASURE = {"vout": "v(out)", "idd": "-i(vdd)", "vin": "v(in)"}
    _VOUT = "m_vout = 6.9043645202e-01\n"
    _IDD_VIN = "m_idd = -1.2345678901e-03\nm_vin = 3.3\n"
    _ALL_MEASURED = {"vout": 0.69043645202, "idd": -0.0012345678901, "vin": 3.3}
    _FIRST_ERROR = 'Error: RHS "-i(vdd)" invalid'
    # A progress line the log drops, anywhere in a transcript.
    _TRACE = " Reference value :  4.83720e+00\n"
    # The same, as the unterminated last line of the output.
    _TRACE_AT_EOF = " Reference value :  1.00000e-09"
    # Progress-like, but not the whole-line shape: each stays in the log.
    _NEGATIVE = " Reference value :  -1.00000e+00\n"
    _ONE_SPACE = " Reference value : 1.00000e+00\n"
    _QUOTING_WARNING = "Warning: last Reference value :  1.00000e+00 was negative\n"

    def _transcript(self, readings):
        """``(stdout, stderr, default log)`` for a run that printed
        ``readings``. The default log is spelled out from the pieces that
        stay, not computed with the filter under test."""
        stdout_kept = [
            "\nCircuit: * transcript fixture\n\n",
            self._VOUT,
            self._NEGATIVE,
            readings,
            "No. of Data Rows : 1234\n",
        ]
        stderr_kept = [
            self._QUOTING_WARNING,
            self._ONE_SPACE,
            self._FIRST_ERROR + "\n",
            'Error: RHS "v(in)" invalid\n',
        ]
        stdout = (
            stdout_kept[0]
            + self._TRACE * 2
            + "".join(stdout_kept[1:3])
            + self._TRACE
            + "".join(stdout_kept[3:])
        )
        stderr = (
            self._TRACE
            + "".join(stderr_kept[:2])
            + self._TRACE
            + "".join(stderr_kept[2:])
            + self._TRACE_AT_EOF
        )
        return stdout, stderr, "".join(stdout_kept) + "\n" + "".join(stderr_kept)

    def _run(self, stdout, stderr, options):
        """``run_point`` against a stubbed ngspice replaying the transcript;
        returns the result and the log text exactly as written."""
        tb = options_testbench(self, measure=self._MEASURE, options=options)
        point = make_point()
        workdir = make_temp_dir(self)
        proc = subprocess.CompletedProcess([], 0, stdout=stdout, stderr=stderr)
        with mock.patch.object(runner_mod.subprocess, "run", return_value=proc):
            result = runner_mod.run_point(tb, fake_pdk(), point, workdir)
        return result, (workdir / result.log).read_bytes().decode()

    def _assert_log_and_result(self, readings, *, status, measurements, missing, message):
        stdout, stderr, default_log = self._transcript(readings)
        for options, expected_log in (
            ([], default_log),
            (["reftrace=1"], stdout + "\n" + stderr),
        ):
            with self.subTest(options=options):
                result, log = self._run(stdout, stderr, options)
                self.assertEqual(log, expected_log)
                self.assertEqual(result.status, status)
                self.assertEqual(result.measurements, measurements)
                self.assertEqual(result.missing, missing)
                self.assertEqual(result.message, message)

    def test_a_complete_transcript_is_ok_whether_or_not_the_trace_is_kept(self):
        # Errors are in the transcript, but nothing is missing: no message.
        self._assert_log_and_result(
            self._IDD_VIN,
            status="ok",
            measurements=self._ALL_MEASURED,
            missing=[],
            message="",
        )

    def test_a_partial_transcript_quotes_the_first_real_error_either_way(self):
        # Not a progress line, a progress-like line or the warning quoting
        # the phrase, all of which come first: the first ``Error:`` line.
        self._assert_log_and_result(
            "",
            status="failed",
            measurements={"vout": 0.69043645202},
            missing=["idd", "vin"],
            message=self._FIRST_ERROR,
        )

    def test_the_result_is_parsed_from_the_text_the_log_holds(self):
        # Through the real filter the raw and the filtered text cannot
        # disagree -- a dropped line is never a reading or a diagnostic --
        # so a stand-in returning a different transcript is what shows which
        # one the parser reads.
        stdout, stderr, _ = self._transcript(self._IDD_VIN)
        written = "m_vin = 1.5\nError: only in the log text\n"
        for options, keep in (([], False), (["reftrace=1"], True)):
            with self.subTest(options=options), mock.patch.object(
                runner_mod, "filter_progress_trace", return_value=written
            ) as filtered:
                result, log = self._run(stdout, stderr, options)
                filtered.assert_called_once_with(stdout + "\n" + stderr, keep=keep)
                self.assertEqual(log, written)
                self.assertEqual(result.measurements, {"vin": 1.5})
                self.assertEqual(result.missing, ["vout", "idd"])
                self.assertEqual(result.message, "Error: only in the log text")


class LocalGridResultCollectionTests(unittest.TestCase):
    """Issue #518: the local ``run_grid`` accounts for each completed point
    one way, through the worker's return, so the list it hands back is in
    grid order whatever order the points finished in -- while ``on_result``
    still fires inside the worker that finished the point, so a later
    point's progress is not held behind an earlier, slower one. No PDK, no
    ngspice: the stubbed subprocess holds the grid's first point until the
    second point's callback has fired, which pins completion order opposite
    to grid order.
    """

    _OK_STDOUT = "m_vout = 6.9043645202e-01\n"

    def _run(self, workdir, *, points, jobs, fake_run, on_result):
        with mock.patch.object(runner_mod.subprocess, "run", side_effect=fake_run):
            return runner_mod.run_grid(
                options_testbench(self),
                fake_pdk(),
                points,
                workdir,
                jobs=jobs,
                timeout_s=5,
                on_result=on_result,
                log_dir=workdir / "logs",
            )

    def test_parallel_results_keep_grid_order_while_callbacks_follow_completion(self):
        points = [make_point(temp_c=t) for t in (-40.0, 27.0)]
        for jobs in (2, 8):
            with self.subTest(jobs=jobs):
                workdir = make_temp_dir(self)
                second_reported = threading.Event()
                worker = threading.local()
                callbacks = []

                def on_result(result):
                    self.assertEqual(result.point.corner_id, worker.corner_id)
                    callbacks.append(result)
                    if result.point == points[1]:
                        second_reported.set()

                def fake_run(cmd, **kwargs):
                    worker.corner_id = Path(cmd[-1]).stem
                    if worker.corner_id == points[0].corner_id:
                        self.assertTrue(second_reported.wait(timeout=10))
                        return subprocess.CompletedProcess(
                            cmd, 0, stdout=self._OK_STDOUT, stderr=""
                        )
                    raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

                results = self._run(
                    workdir, points=points, jobs=jobs,
                    fake_run=fake_run, on_result=on_result,
                )

                self.assertEqual([r.point for r in results], points)
                self.assertEqual([r.status for r in results], ["ok", "error"])
                self.assertIn("timed out after 5s", results[1].message)
                self.assertEqual(callbacks, list(reversed(results)))
                logs = workdir / "logs"
                self.assertIn(
                    "m_vout = 6.9043645202e-01",
                    (logs / f"{points[0].corner_id}.log").read_text(),
                )
                self.assertEqual(
                    (logs / f"{points[1].corner_id}.log").read_text(), "TIMEOUT after 5s\n"
                )
                self.assertEqual(
                    [r.log for r in results], [f"{p.corner_id}.log" for p in points]
                )

    def test_mixed_results_return_once_per_point_in_grid_order(self):
        points = [make_point(temp_c=t) for t in (-40.0, 27.0, 125.0)]

        def fake_run(cmd, **kwargs):
            corner = Path(cmd[-1]).stem
            if corner == points[1].corner_id:
                raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
            if corner == points[2].corner_id:
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="Error: failed")
            return subprocess.CompletedProcess(cmd, 0, stdout=self._OK_STDOUT, stderr="")

        for jobs in (0, 1, 2, 8):
            with self.subTest(jobs=jobs):
                callbacks = []
                results = self._run(
                    make_temp_dir(self),
                    points=points,
                    jobs=jobs,
                    fake_run=fake_run,
                    on_result=callbacks.append,
                )
                self.assertEqual([r.point for r in results], points)
                self.assertEqual([r.status for r in results], ["ok", "error", "failed"])
                if jobs <= 1:
                    self.assertEqual(callbacks, results)
                else:
                    self.assertCountEqual(callbacks, results)

    def test_none_callback_is_allowed(self):
        points = [make_point(temp_c=t) for t in (-40.0, 27.0)]

        def fake_run(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 0, stdout=self._OK_STDOUT, stderr="")

        for jobs in (1, 2):
            with self.subTest(jobs=jobs):
                results = self._run(
                    make_temp_dir(self), points=points, jobs=jobs,
                    fake_run=fake_run, on_result=None,
                )
                self.assertEqual([r.point for r in results], points)
                self.assertEqual([r.status for r in results], ["ok", "ok"])

    def test_empty_grid_never_calls_worker_or_callback(self):
        for jobs in (0, 1, 2, 8):
            with (
                self.subTest(jobs=jobs),
                mock.patch.object(runner_mod, "_simulate_point") as simulate_point,
            ):
                callback = mock.Mock()
                results = runner_mod.run_grid(
                    options_testbench(self), fake_pdk(), [], make_temp_dir(self),
                    jobs=jobs, on_result=callback,
                )
                self.assertEqual(results, [])
                simulate_point.assert_not_called()
                callback.assert_not_called()

    def test_empty_grid_prepares_no_commands_or_options(self):
        def fake_run(cmd, **kwargs):
            self.fail(f"ngspice launched for an empty grid: {cmd}")

        for jobs in (1, 2):
            with (
                self.subTest(jobs=jobs),
                counted_preparations() as prepared,
                mock.patch.object(runner_mod, "_prepare_options") as options,
            ):
                results = self._run(
                    make_temp_dir(self),
                    points=[],
                    jobs=jobs,
                    fake_run=fake_run,
                    on_result=None,
                )
                self.assertEqual(results, [])
                self.assertEqual(prepared.call_count, 0)
                options.assert_not_called()


def standalone_decks(tb, pdk, points) -> dict[str, str]:
    """Render each point independently for a byte-for-byte comparison with the grid."""
    return {p.corner_id: runner_mod.compose_deck(tb, pdk, p) for p in points}


@contextlib.contextmanager
def stubbed_ngspice(case, workdir, points, transcript, outcome=None):
    """Replace ngspice with a stub that opens the deck each launch names.

    The stub reads the deck at launch -- the command's last argument, taken
    relative to the launch's working directory as ngspice takes it -- and
    only then answers: with ``transcript``, except for the corner ids
    ``outcome`` maps to ``"failed"`` (no measurements) or ``"timeout"``. A
    deck that is not there is recorded as ``None`` rather than raised:
    ``run_point`` reads a ``FileNotFoundError`` from the launch as ngspice
    itself missing.

    Leaving the block checks the launches against ``points`` (issue #1917):
    one launch per point, each naming ``workdir/<corner-id>.spice``, in
    whatever order the workers got there, and each having read the text its
    saved deck still holds. Yields ``{corner-id: deck text at launch}``,
    filled by that check, for the caller to compare with
    ``standalone_decks``.
    """
    outcome = outcome or {}
    launched = []

    def fake_run(cmd, **kwargs):
        deck = Path(kwargs["cwd"]) / cmd[-1]
        launched.append((deck, deck.read_text() if deck.is_file() else None))
        if outcome.get(deck.stem) == "timeout":
            raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
        stdout = "" if outcome.get(deck.stem) == "failed" else transcript
        return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")

    decks = {}
    with mock.patch.object(runner_mod.subprocess, "run", side_effect=fake_run):
        yield decks
    # Named from ``workdir``, so a mismatch is short enough to be printed.
    case.assertCountEqual(
        [os.path.relpath(deck, workdir) for deck, _ in launched],
        [f"{p.corner_id}.spice" for p in points],
    )
    for deck, launched_text in launched:
        case.assertEqual(
            launched_text, deck.read_text(), f"{deck.name} changed after ngspice was launched on it"
        )
        decks[deck.stem] = launched_text


class LocalDirectoryPreparationTests(unittest.TestCase):
    """Issue #2181: ``run_point`` and ``run_grid`` create the work directory
    and a log directory that is not the work directory once each, before the
    simulation they share, and that simulation creates none.

    Every grid point used to create both again, on top of the startup
    writer's own creation of the work directory, and twice over where the
    decks and logs shared one: 181 directory creations for the 90-point eye
    grid. No PDK, no ngspice: the subprocess is a stub answering every point
    with a transcript, and ``Path.mkdir`` is recorded.
    """

    TRANSCRIPT = "m_vout = 1.0\n"

    def setUp(self):
        self.tb = options_testbench(self)
        self.points = [
            make_point(corner=c, temp_c=t) for c in ("tt", "ss") for t in (-40.0, 125.0)
        ]

    def _layouts(self):
        """Fresh ``(label, workdir, log_dir, created)`` cases: the ``log_dir``
        argument to pass, and the directories the run is to create, in order.
        Neither exists yet; their parent does (see ``recorded_mkdirs``)."""
        for label in ("default", "same", "apart"):
            root = make_temp_dir(self)
            workdir, logs = root / "work", root / "logs"
            if label == "apart":
                yield label, workdir, logs, [workdir, logs]
            else:
                yield label, workdir, None if label == "default" else root / "work", [workdir]

    def test_a_grid_creates_each_directory_and_the_startup_file_once(self):
        for jobs in (1, 2):
            for label, workdir, log_dir, created in self._layouts():
                with (
                    self.subTest(jobs=jobs, logs=label),
                    stubbed_ngspice(self, workdir, self.points, self.TRANSCRIPT),
                    mock.patch.object(
                        runner_mod,
                        "write_local_ngspice_init",
                        wraps=runner_mod.write_local_ngspice_init,
                    ) as seeded,
                    recorded_mkdirs() as made,
                ):
                    results = runner_mod.run_grid(
                        self.tb, fake_pdk(), self.points, workdir, jobs=jobs, log_dir=log_dir
                    )
                    self.assertEqual(made, created)
                    self.assertEqual(seeded.call_args_list, [mock.call(workdir)])
                    self.assertEqual([r.status for r in results], ["ok"] * len(self.points))
                    self.assertEqual(
                        sorted(p.name for p in created[-1].glob("*.log")),
                        sorted(r.log for r in results),
                    )

    def test_a_standalone_point_creates_each_directory_once(self):
        point = self.points[0]
        for label, workdir, log_dir, created in self._layouts():
            with (
                self.subTest(logs=label),
                stubbed_ngspice(self, workdir, [point], self.TRANSCRIPT),
                recorded_mkdirs() as made,
            ):
                result = runner_mod.run_point(
                    self.tb, fake_pdk(), point, workdir, log_dir=log_dir
                )
                self.assertEqual(made, created)
                self.assertEqual(result.status, "ok")
                self.assertTrue((created[-1] / result.log).is_file())

    def test_an_empty_grid_seeds_the_startup_file_and_creates_no_log_directory(self):
        for jobs in (1, 2):
            root = make_temp_dir(self)
            workdir, logs = root / "work", root / "logs"
            with (
                self.subTest(jobs=jobs),
                mock.patch.object(runner_mod.subprocess, "run") as ngspice,
                recorded_mkdirs() as made,
            ):
                results = runner_mod.run_grid(
                    self.tb, fake_pdk(), [], workdir, jobs=jobs, log_dir=logs
                )
                self.assertEqual(results, [])
                ngspice.assert_not_called()
                self.assertEqual(made, [workdir])
                self.assertEqual([p.name for p in root.iterdir()], ["work"])
                self.assertEqual([p.name for p in workdir.iterdir()], [".spiceinit"])
                self.assertEqual(
                    (workdir / ".spiceinit").read_text(), "set wnflag=1\nset num_threads=1\n"
                )

    def test_a_grid_refused_while_preparing_creates_no_log_directory(self):
        root = make_temp_dir(self)
        workdir, logs = root / "work", root / "logs"
        with (
            mock.patch.object(runner_mod, "_prepare_options", side_effect=ValueError("refused")),
            mock.patch.object(runner_mod.subprocess, "run") as ngspice,
            recorded_mkdirs() as made,
            self.assertRaisesRegex(ValueError, "refused"),
        ):
            runner_mod.run_grid(self.tb, fake_pdk(), self.points, workdir, log_dir=logs)
        ngspice.assert_not_called()
        self.assertEqual(made, [workdir])
        self.assertEqual([p.name for p in root.iterdir()], ["work"])
        self.assertEqual([p.name for p in workdir.iterdir()], [".spiceinit"])


class LocalGridCommandPreparationTests(unittest.TestCase):
    """Issue #656: the local ``run_grid`` prepares the ``.control`` commands
    that depend on the testbench alone -- the ``save`` line naming the
    vectors ``tb.measure`` reads, then every ``meas``/``let`` declaration
    followed by every ``print`` it needs -- once per grid, and every point's
    deck takes that preparation. Each deck still selects its own analysis
    lines by its rate, between the two shared sections. The grid used to
    scan and classify the same expressions for every point it composed a
    deck for: 5,040 classifications for the 90-point eye-realmux grid.
    ``compose_deck`` and ``run_point`` called standalone, handed no
    preparation, still make their own.

    No PDK, no ngspice: the subprocess is a stub answering every point with
    a complete transcript, and each deck it was handed is compared with what
    standalone ``compose_deck`` renders for the same point.
    """

    RAW_TRISE = "TRIG v(vdiff) VAL=-0.4 RISE=1 TARG v(vdiff) VAL=0.4 RISE=1"
    #: A complete transcript for the ``setUp`` bench.
    TRANSCRIPT = (
        "m_trise  = 8.00000e-10 targ=1.00000e-09 trig=2.00000e-10\n"
        "m_swing = 6.9043645202e-01\n"
        "m_icc = -1.2345678901e-03\n"
    )

    def setUp(self):
        # Raw and vector entries interleaved, so the shared section carries
        # a `meas`, `let`s and their `print`s and the save line several
        # vectors; the two rates map to different `.tran` windows, so the
        # analysis between the shared sections differs per point.
        self.tb = per_rate_testbench(
            self,
            measure={
                "trise": self.RAW_TRISE,
                "swing": "vecmax(v(outp))-vecmin(v(outn))",
                "icc": "i(vsens)",
            },
        )
        self.points = [
            make_point(rate_mbps=742.5, temp_c=-40.0),
            make_point(rate_mbps=270.0, temp_c=125.0),
        ]

    def test_grid_prepares_once_and_each_deck_matches_standalone_composition(self):
        expected = standalone_decks(self.tb, fake_pdk(), self.points)
        fast, slow = (p.corner_id for p in self.points)
        self.assertIn(f"  {SHORT_TRAN_LINE}", expected[fast].splitlines())
        self.assertIn(f"  {DEFAULT_TRAN_LINE}", expected[slow].splitlines())
        for jobs in (1, 2):
            with self.subTest(jobs=jobs):
                workdir = make_temp_dir(self)
                with (
                    stubbed_ngspice(self, workdir, self.points, self.TRANSCRIPT) as decks,
                    counted_preparations() as prepared,
                ):
                    results = runner_mod.run_grid(
                        self.tb, fake_pdk(), self.points, workdir, jobs=jobs
                    )
                self.assertEqual(prepared.call_count, 1)
                self.assertEqual([r.status for r in results], ["ok", "ok"])
                self.assertEqual(decks, expected)

    def test_grid_classifies_each_expression_once_across_all_its_points(self):
        workdir = make_temp_dir(self)
        with (
            stubbed_ngspice(self, workdir, self.points, self.TRANSCRIPT),
            mock.patch.object(
                runner_mod, "_is_raw_meas_expr", wraps=runner_mod._is_raw_meas_expr
            ) as classify,
        ):
            runner_mod.run_grid(self.tb, fake_pdk(), self.points, workdir, jobs=2)
        self.assertEqual(
            classify.call_args_list,
            [mock.call(expr) for expr in self.tb.measure.values()],
        )

    def test_standalone_point_and_composer_prepare_their_own_commands(self):
        point = self.points[0]
        workdir = make_temp_dir(self)
        with (
            stubbed_ngspice(self, workdir, [point], self.TRANSCRIPT) as decks,
            counted_preparations() as prepared,
        ):
            runner_mod.run_point(self.tb, fake_pdk(), point, workdir)
            deck = runner_mod.compose_deck(self.tb, fake_pdk(), point)
        self.assertEqual(prepared.call_count, 2)
        self.assertEqual(decks, {point.corner_id: deck})

    def test_prepared_commands_are_immutable_and_reproduce_the_standalone_decks(self):
        prepared = runner_mod._control_commands(self.tb)
        self.assertIsInstance(prepared.save, tuple)
        self.assertIsInstance(prepared.measure, tuple)
        expected = standalone_decks(self.tb, fake_pdk(), self.points)
        for point in self.points:
            with self.subTest(rate_mbps=point.rate_mbps):
                self.assertEqual(
                    runner_mod.compose_deck(self.tb, fake_pdk(), point, prepared),
                    expected[point.corner_id],
                )


class LocalGridPdkVersionTests(unittest.TestCase):
    """Issue #675: the local ``run_grid`` resolves the client PDK's version
    once, before any point's worker starts, and every deck takes that string
    for its ``pdk=`` provenance annotation. The grid used to read the PDK's
    ``SOURCES`` file for every point it composed a deck for, and twice per
    point when the file has no named ``open_pdks`` entry: 90 and 180 reads
    for the 90-point eye-mask grid. Nothing caches the string beyond the
    grid, so a later grid over the same ``Pdk`` observes a changed
    installation. ``compose_deck`` and ``run_point`` called standalone,
    handed no version, still read the current one themselves.

    No PDK, no ngspice: ``SOURCES`` is a file in a temporary directory and
    the subprocess is a stub answering every point with a complete
    transcript; each deck the grid launched is compared with what standalone
    ``compose_deck`` renders for the same point and ``Pdk``.
    """

    FORMATS = (
        ("named", NAMED_SOURCES, "9a8b7c6d", 1),
        ("legacy", LEGACY_SOURCES, "legacy-install-2024-08-11", 1),
        ("missing", None, "unknown", 0),
    )

    def setUp(self):
        # Both rates and a rateless point, so the decks differ in their
        # analysis line while sharing the one annotation.
        self.tb = per_rate_testbench(self)
        self.points = [
            make_point(temp_c=-40.0, rate_mbps=742.5),
            make_point(temp_c=27.0, rate_mbps=270.0),
            make_point(temp_c=125.0),
        ]
        # A complete transcript for that bench.
        self.transcript = "".join(f"m_{name} = 1.0\n" for name in self.tb.measure)

    def counted_grid_run(self, pdk, jobs: int) -> tuple[list, dict[str, str], list]:
        """Run the ``setUp`` grid over ``pdk``; returns the results, the
        decks launched and the ``SOURCES`` reads made."""
        workdir = make_temp_dir(self)
        with (
            stubbed_ngspice(self, workdir, self.points, self.transcript) as decks,
            counted_sources_reads() as reads,
        ):
            results = runner_mod.run_grid(self.tb, pdk, self.points, workdir, jobs=jobs)
        return results, decks, reads

    def assert_grid_output(self, pdk, version: str, *, reads: int):
        """Serial and parallel workers alike: the grid makes ``reads``
        ``SOURCES`` reads, and every deck it launched is byte-identical to
        its standalone rendering and carries ``version``."""
        expected = standalone_decks(self.tb, pdk, self.points)
        for jobs in (1, 2):
            with self.subTest(jobs=jobs):
                results, decks, seen = self.counted_grid_run(pdk, jobs)
                self.assertEqual(len(seen), reads)
                self.assertEqual([r.status for r in results], ["ok"] * len(self.points))
                self.assertEqual(decks, expected)
                for deck in decks.values():
                    self.assertIn(f"  pdk=gf180mcuD@{version}", deck)

    def test_grid_reads_once_and_each_deck_matches_standalone_composition(self):
        for name, sources, version, reads in self.FORMATS:
            with self.subTest(sources=name):
                self.assert_grid_output(metadata_pdk(self, sources), version, reads=reads)

    def test_standalone_point_and_composer_read_the_current_version_themselves(self):
        pdk = metadata_pdk(self, NAMED_SOURCES)
        point = self.points[0]
        workdir = make_temp_dir(self)
        with (
            stubbed_ngspice(self, workdir, [point], self.transcript) as decks,
            counted_sources_reads() as reads,
        ):
            result = runner_mod.run_point(self.tb, pdk, point, workdir)
            deck = runner_mod.compose_deck(self.tb, pdk, point)
        self.assertEqual(result.status, "ok")
        self.assertEqual(len(reads), 2)
        self.assertEqual(decks, {point.corner_id: deck})
        self.assertIn("  pdk=gf180mcuD@9a8b7c6d", deck)

    def test_empty_grid_reads_no_metadata(self):
        pdk = metadata_pdk(self, NAMED_SOURCES)
        workdir = make_temp_dir(self)
        with (
            stubbed_ngspice(self, workdir, [], self.transcript),
            counted_sources_reads() as reads,
        ):
            results = runner_mod.run_grid(self.tb, pdk, [], workdir, jobs=2)
        self.assertEqual(results, [])
        self.assertEqual(reads, [])

    def test_later_grid_observes_a_changed_sources_file(self):
        pdk = metadata_pdk(self, NAMED_SOURCES)
        _, first, reads = self.counted_grid_run(pdk, jobs=2)
        self.assertEqual(len(reads), 1)
        (pdk.path / "SOURCES").write_text(LEGACY_SOURCES)
        _, second, reads = self.counted_grid_run(pdk, jobs=2)
        # Read again for the new grid, which now carries the changed version.
        self.assertEqual(len(reads), 1)
        self.assertEqual(second, standalone_decks(self.tb, pdk, self.points))
        for deck in second.values():
            self.assertIn("  pdk=gf180mcuD@legacy-install-2024-08-11", deck)
        self.assertNotEqual(second, first)
        (pdk.path / "SOURCES").unlink()
        _, third, reads = self.counted_grid_run(pdk, jobs=2)
        self.assertEqual(reads, [])
        for deck in third.values():
            self.assertIn("  pdk=gf180mcuD@unknown", deck)


class LocalGridDutPreparationTests(unittest.TestCase):
    """Issue #710: the local ``run_grid`` reads and hashes the DUT once,
    before any point's worker starts, and every deck takes the provenance
    comment and include rendered from that read -- alongside the control
    commands, option lines and PDK version the grid already shares. The grid
    used to read and hash the same DUT file for every point it composed a
    deck for: 90 reads of the post-layout extracted DUT for the 90-point eye
    grid. Nothing caches the preparation beyond the grid, so a later grid
    over the same ``Testbench`` observes an edited DUT. ``compose_deck`` and
    ``run_point`` called standalone, handed no preparation, still read the
    current DUT themselves.

    Because ngspice opens the included file by path, each result carries the
    digest its deck cited (``PointResult.dut_sha256``) whatever the point's
    outcome, and a publication refuses to record when the DUT no longer
    hashes to it (``CliInputDriftTests``).

    No PDK, no ngspice: the DUT is a file in a temporary directory, the
    subprocess is a stub answering every point with a transcript, and each
    deck the grid launched is compared with what standalone ``compose_deck``
    renders for the same point.
    """

    #: A complete transcript for the ``setUp`` bench.
    TRANSCRIPT = "m_vout = 1.0\n"

    def setUp(self):
        self.tb, self.dut = dut_testbench(self)
        self.points = [
            make_point(temp_c=-40.0),
            make_point(temp_c=27.0),
            make_point(temp_c=125.0),
        ]

    def counted_grid_run(self, jobs: int, outcome=None) -> tuple[list, dict[str, str], list]:
        """Run the ``setUp`` grid, every point answered with a complete
        transcript except the corner ids ``outcome`` maps to ``"failed"``
        (no measurements) or ``"timeout"``; returns the results, the decks
        launched and the DUT reads made."""
        workdir = make_temp_dir(self)
        with (
            stubbed_ngspice(self, workdir, self.points, self.TRANSCRIPT, outcome) as decks,
            counted_byte_reads(self.dut) as reads,
        ):
            results = runner_mod.run_grid(
                self.tb, fake_pdk(), self.points, workdir, jobs=jobs, timeout_s=5
            )
        return results, decks, reads

    def test_grid_reads_the_dut_once_and_each_deck_matches_standalone_composition(self):
        expected = standalone_decks(self.tb, fake_pdk(), self.points)
        digest = hashlib.sha256(self.dut.read_bytes()).hexdigest()
        for jobs in (1, 2):
            with self.subTest(jobs=jobs):
                results, decks, reads = self.counted_grid_run(jobs)
                self.assertEqual(len(reads), 1)
                self.assertEqual([r.status for r in results], ["ok"] * len(self.points))
                self.assertEqual(decks, expected)
                self.assertEqual([r.dut_sha256 for r in results], [digest] * len(self.points))
                for deck in decks.values():
                    self.assertIn(f"* provenance: schematic  sha256 {digest}", deck)
                    self.assertIn(f'.include "{self.dut}"', deck)

    def test_relative_workdir_launches_the_generated_deck(self):
        # Repeating the workdir from the child's cwd can silently select a
        # stale deck while the result cites the intended DUT (issue #2191).
        root = make_temp_dir(self)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(root)
        pdk = fake_pdk()
        for jobs in (None, 1, 2):
            points = self.points[:1] if jobs is None else self.points
            expected = standalone_decks(self.tb, pdk, points)
            for stale in (False, True):
                with self.subTest(jobs=jobs, stale=stale):
                    workdir = Path(f"eye {jobs} {'stale' if stale else 'fresh'}")
                    if stale:
                        nested = workdir / workdir
                        nested.mkdir(parents=True)
                        for point in points:
                            (nested / f"{point.corner_id}.spice").write_text("* stale deck\n")
                    with stubbed_ngspice(self, workdir, points, self.TRANSCRIPT) as decks:
                        if jobs is None:
                            runner_mod.run_point(self.tb, pdk, points[0], workdir)
                        else:
                            runner_mod.run_grid(self.tb, pdk, points, workdir, jobs=jobs)
                    self.assertEqual(decks, expected)

    def test_every_point_is_handed_the_grids_one_preparation(self):
        handed = []
        simulate_point = runner_mod._simulate_point

        def spy(tb, pdk, point, workdir, *args, dut, **kwargs):
            handed.append(dut)
            return simulate_point(tb, pdk, point, workdir, *args, dut=dut, **kwargs)

        workdir = make_temp_dir(self)
        with (
            stubbed_ngspice(self, workdir, self.points, self.TRANSCRIPT),
            mock.patch.object(runner_mod, "_simulate_point", side_effect=spy),
        ):
            results = runner_mod.run_grid(self.tb, fake_pdk(), self.points, workdir, jobs=2)
        self.assertEqual([r.status for r in results], ["ok"] * len(self.points))
        self.assertEqual(len(handed), len(self.points))
        for dut in handed[1:]:
            self.assertIs(dut, handed[0])
        digest = hashlib.sha256(self.dut.read_bytes()).hexdigest()
        self.assertEqual(
            handed[0],
            runner_mod.PreparedDut(
                (
                    f"* provenance: schematic  sha256 {digest}",
                    f'.include "{self.dut}"',
                ),
                digest,
            ),
        )

    def test_every_result_carries_the_digest_its_deck_cited_whatever_its_outcome(self):
        outcome = {self.points[1].corner_id: "failed", self.points[2].corner_id: "timeout"}
        digest = hashlib.sha256(self.dut.read_bytes()).hexdigest()
        results, decks, _ = self.counted_grid_run(jobs=2, outcome=outcome)
        self.assertEqual([r.status for r in results], ["ok", "failed", "error"])
        self.assertEqual([r.dut_sha256 for r in results], [digest] * len(self.points))
        for deck in decks.values():
            self.assertIn(f"* provenance: schematic  sha256 {digest}", deck)
        # The stamp is the publication's check, not part of the record: the
        # testbench provenance carries the DUT digest once.
        for result in results:
            self.assertNotIn("dut_sha256", result.as_dict())

    def test_standalone_point_and_composer_read_the_current_dut_themselves(self):
        point = self.points[0]
        workdir = make_temp_dir(self)
        with (
            stubbed_ngspice(self, workdir, [point], self.TRANSCRIPT) as decks,
            counted_byte_reads(self.dut) as reads,
        ):
            result = runner_mod.run_point(self.tb, fake_pdk(), point, workdir)
            deck = runner_mod.compose_deck(self.tb, fake_pdk(), point)
        self.assertEqual(result.status, "ok")
        self.assertEqual(len(reads), 2)
        self.assertEqual(result.dut_sha256, hashlib.sha256(self.dut.read_bytes()).hexdigest())
        self.assertEqual(decks, {point.corner_id: deck})

    def test_a_testbench_without_a_dut_reads_nothing_and_cites_nothing(self):
        self.tb = options_testbench(self)
        results, decks, reads = self.counted_grid_run(jobs=2)
        self.assertEqual(reads, [])
        self.assertEqual([r.status for r in results], ["ok"] * len(self.points))
        self.assertEqual([r.dut_sha256 for r in results], [""] * len(self.points))
        self.assertEqual(decks, standalone_decks(self.tb, fake_pdk(), self.points))
        for deck in decks.values():
            self.assertNotIn("provenance:", deck)
            self.assertNotIn("device under test", deck)

    def test_empty_grid_reads_no_dut(self):
        workdir = make_temp_dir(self)
        with (
            stubbed_ngspice(self, workdir, [], self.TRANSCRIPT),
            counted_byte_reads(self.dut) as reads,
        ):
            results = runner_mod.run_grid(self.tb, fake_pdk(), [], workdir, jobs=2)
        self.assertEqual(results, [])
        self.assertEqual(reads, [])

    def test_later_grid_observes_changed_dut_bytes(self):
        original = hashlib.sha256(self.dut.read_bytes()).hexdigest()
        _, first, reads = self.counted_grid_run(jobs=2)
        self.assertEqual(len(reads), 1)
        self.dut.write_bytes(b".subckt dut_under_test\r\n* edited\r\n.ends\r\n")
        results, second, reads = self.counted_grid_run(jobs=2)
        # Read again for the new grid, which now cites the edited bytes.
        self.assertEqual(len(reads), 1)
        edited = hashlib.sha256(self.dut.read_bytes()).hexdigest()
        self.assertNotEqual(edited, original)
        self.assertEqual(second, standalone_decks(self.tb, fake_pdk(), self.points))
        for deck in second.values():
            self.assertIn(f"* provenance: schematic  sha256 {edited}", deck)
        self.assertEqual({r.dut_sha256 for r in results}, {edited})
        self.assertNotEqual(second, first)

    def test_later_grid_rejects_a_dut_temperature_before_launch(self):
        self.counted_grid_run(jobs=2)
        self.dut.write_text(".subckt dut_under_test\n.ends\n.temp 27\n")
        with self.assertRaises(ValueError) as loaded:
            tb_mod.load(self.tb.directory)
        self.assertIn(str(self.dut), str(loaded.exception))
        self.assertIn("line 3: .temp 27", str(loaded.exception))
        for jobs in (1, 2):
            with self.subTest(jobs=jobs):
                workdir = make_temp_dir(self)
                with (
                    stubbed_ngspice(self, workdir, [], self.TRANSCRIPT),
                    counted_byte_reads(self.dut) as reads,
                    self.assertRaises(ValueError) as refused,
                ):
                    runner_mod.run_grid(self.tb, fake_pdk(), self.points, workdir, jobs=jobs)
                self.assertEqual(reads, [self.dut])
                self.assertEqual(str(refused.exception), str(loaded.exception))

    def test_prepared_lines_preserve_an_extracted_duts_class_path_and_digest(self):
        """The tracked post-layout pad-ring DUT renders exactly as before the
        grid shared it: the ``extracted`` class read off its ``layout/``
        path, the repo-relative include and the digest of its bytes. A
        standalone deck consumes that same preparation's lines directly."""
        dut = SIM_DIR.parent / "layout" / "sim" / "gf180_tmds_pad_ring_assembly_dut.spice"
        tb = dataclasses.replace(self.tb, dut=dut)
        prepared = runner_mod._prepare_dut(tb)
        digest = hashlib.sha256(dut.read_bytes()).hexdigest()
        self.assertEqual(
            prepared,
            runner_mod.PreparedDut(
                (
                    f"* provenance: extracted  sha256 {digest}",
                    f'.include "{dut}"',
                ),
                digest,
            ),
        )
        deck = runner_mod.compose_deck(tb, fake_pdk(), self.points[0])
        for line in prepared.lines:
            self.assertIn(line, deck.splitlines())
        self.assertIsInstance(prepared.lines, tuple)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            prepared.sha256 = "0" * 64


if __name__ == "__main__":
    unittest.main()
