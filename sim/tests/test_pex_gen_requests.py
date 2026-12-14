"""PEX request measurement-translation tests -- no PDK, no ngspice required.

    python3 -m unittest sim.tests.test_pex_gen_requests -v

Pins ``sim/pex/gen_requests.py::_translate_measurements``'s emission
contract (issue #382): raw ``.meas`` cards first, ``PARAM`` cards after the
raw cards they read, ``expr`` entries in dependency-respecting order, the
``xvhi.tail`` -> ``xvhi.xcore.tail`` wrapper-node rewrite holding for every
emitted form that can carry a node reference, and the rejection of a
measurement whose dependencies span both a ``.meas`` card result and an
expression result -- readable in neither ``klt sim`` form (the issue #371
fixture finding). ``--check`` byte-compares generated files, so it catches
a translator regression only once someone regenerates them; these tests
pin the semantics directly, on synthetic benches shaped like the real
manifests' raw TRIG/TARG cards, PARAM formulas and expr chains. Also pins
the analysis a request sends (issue #530): it is the one line the request's
rate selects, split by the batch backend's parser, and a bench that selects
two lines is refused by name before any file is written. Also pins the
translator's dependency handling (issue #591): the round-based ``expr``
emission order, an unknown reference and a dependency cycle refused by
name, and each non-raw measurement's references parsed exactly once for
all three passes.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

SIM_DIR = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
for _dir in (SIM_DIR, TESTS_DIR):
    if str(_dir) not in sys.path:
        sys.path.insert(0, str(_dir))
PEX_DIR = SIM_DIR / "pex"
if str(PEX_DIR) not in sys.path:
    sys.path.insert(0, str(PEX_DIR))

import gen_requests as gen  # noqa: E402
from _harness_fixtures import make_temp_dir  # noqa: E402
from harness import batch as batch_mod  # noqa: E402
from harness import pdk as pdk_mod  # noqa: E402
from harness import testbench as tb_mod  # noqa: E402


def _tb(measure: dict[str, str]) -> SimpleNamespace:
    """A minimal bench stand-in: the translator reads ``name`` + ``measure``."""
    return SimpleNamespace(name="unit-bench", measure=measure)


RAW_UI = "TRIG v(inref) VAL=0 FALL=1 TARG v(inref) VAL=0 RISE=1"
RAW_TRISE = "TRIG v(vd_c0) VAL=-0.4 RISE=1 TARG v(vd_c0) VAL=0.4 RISE=1"


class EmissionOrderTests(unittest.TestCase):
    """Raw cards, then PARAM cards, then dependency-ordered expr entries."""

    def test_forms_and_order(self):
        entries = gen._translate_measurements(_tb({
            "ui_ref": RAW_UI,
            "trise_c0": RAW_TRISE,
            # PARAM form: every m_ dep is a raw card result (the shape of
            # the real benches' trise_ui_*/dj_ui_* formulas).
            "trise_ui_c0": "m_trise_c0/m_ui_ref",
            # Declared BEFORE the entries it depends on, so the
            # topological pass has to reorder around it.
            "eyeh_max_c0": "max(m_height_c0_0, m_height_c0_1)",
            "height_c0_0": "vecmin(v(vd_c0))",
            "height_c0_1": "vecmax(v(vd_c0))",
        }))
        # Raw cards first in declared order; the PARAM card after the raw
        # cards it reads (ui_ref, trise_c0); expr entries last, in
        # dependency-respecting (topological, stable) order.
        self.assertEqual(
            [entry["name"] for entry in entries],
            [
                "ui_ref",
                "trise_c0",
                "trise_ui_c0",
                "height_c0_0",
                "height_c0_1",
                "eyeh_max_c0",
            ],
        )
        self.assertEqual(entries[0]["spice"], f".meas tran ui_ref {RAW_UI}")
        self.assertEqual(entries[1]["spice"], f".meas tran trise_c0 {RAW_TRISE}")
        self.assertEqual(
            entries[2]["spice"],
            ".meas tran trise_ui_c0 PARAM='trise_c0/ui_ref'",
        )
        self.assertEqual(
            entries[3]["expr"],
            "vecmin(v(vd_c0))",
        )
        self.assertEqual(
            entries[5]["expr"],
            "max(height_c0_0, height_c0_1)",
        )

    def test_declared_order_that_satisfies_dependencies_is_kept(self):
        # All three are admitted in one round, and a formula may reference
        # a name admitted earlier in the same round, so an order that
        # already works is emitted exactly as declared.
        entries = gen._translate_measurements(_tb({
            "amplitude": "vecmax(v(outp))",
            "height": "m_amplitude*2",
            "vcm": "vecmin(v(outp))",
        }))
        self.assertEqual(
            [entry["name"] for entry in entries],
            ["amplitude", "height", "vcm"],
        )

    def test_deferred_formula_follows_the_round_that_admitted_its_input(self):
        # The pass works in rounds over the still-deferred names, in
        # declared order: swing and vcm are admitted together, and margin
        # -- which missed that round -- follows both, although vcm is
        # declared after it.
        entries = gen._translate_measurements(_tb({
            "margin": "m_swing*0.3",
            "swing": "vecmax(v(outp))",
            "vcm": "vecmin(v(outp))",
        }))
        self.assertEqual(
            [entry["name"] for entry in entries], ["swing", "vcm", "margin"]
        )

    def test_reversed_declaration_chain_emits_inputs_first(self):
        # A chain declared back to front: each round admits only the next
        # input, so a deferred formula is re-visited on every round until
        # its inputs are emitted.
        entries = gen._translate_measurements(_tb({
            "margin": "m_height*0.3",
            "height": "m_amplitude*2",
            "amplitude": "vecmax(v(outp))",
        }))
        self.assertEqual(
            [entry["name"] for entry in entries],
            ["amplitude", "height", "margin"],
        )
        self.assertEqual(
            [entry["expr"] for entry in entries],
            ["vecmax(v(outp))", "amplitude*2", "height*0.3"],
        )

    def test_no_measurement_lost_or_renamed(self):
        measures = {
            "ui_ref": RAW_UI,
            "trise_c0": RAW_TRISE,
            "trise_ui_c0": "m_trise_c0/m_ui_ref",
            "vgs_sw_max": "vecmax((v(inp)-v(xvhi.tail))*v(win))",
            "eyeh_max_c0": "max(m_height_c0_0, m_height_c0_1)",
            "height_c0_0": "vecmin(v(vd_c0))",
            "height_c0_1": "vecmax(v(vd_c0))",
        }
        entries = gen._translate_measurements(_tb(measures))
        self.assertEqual(
            sorted(entry["name"] for entry in entries), sorted(measures)
        )


class NodeRewriteTests(unittest.TestCase):
    """The wrapper node rewrite holds for every form that can carry a node
    reference -- the residual assertion runs over raw and PARAM entries
    too, not just expr entries."""

    def test_rewrite_applied_to_expr_and_param_entries(self):
        entries = gen._translate_measurements(_tb({
            "ui_ref": RAW_UI,
            "vds_tail_max": "vecmax(v(xvhi.tail)*v(win))",  # expr form
            "scaled": "m_ui_ref*v(xvhi.tail)",               # PARAM form
        }))
        by_name = {entry["name"]: entry for entry in entries}
        self.assertEqual(
            by_name["vds_tail_max"]["expr"],
            "vecmax(v(xvhi.xcore.tail)*v(win))",
        )
        self.assertEqual(
            by_name["scaled"]["spice"],
            ".meas tran scaled PARAM='ui_ref*v(xvhi.xcore.tail)'",
        )
        for entry in entries:
            text = entry["spice"] if "spice" in entry else entry["expr"]
            self.assertNotIn(
                "xvhi.tail", text, f"un-rewritten node in {entry['name']!r}"
            )

    def test_raw_card_referencing_wrapper_node_rejected(self):
        # Raw cards are emitted verbatim, so a card probing a wrapper-
        # hidden node cannot be fixed by the translator: generation fails
        # here instead of emitting a card that dies on an unknown node at
        # run time.
        with self.assertRaises(SystemExit) as ctx:
            gen._translate_measurements(_tb({
                "ui_ref": RAW_UI,
                "tail_rise": (
                    "TRIG v(xvhi.tail) VAL=0 FALL=1"
                    " TARG v(xvhi.tail) VAL=0 RISE=1"
                ),
            }))
        self.assertIn("node rewrite", str(ctx.exception))
        self.assertIn("tail_rise", str(ctx.exception))

    def test_uppercase_node_spelling_rewritten_in_expr_and_param(self):
        # SPICE node names are case-insensitive: the hidden node spelled
        # in uppercase is the same node and must be rewritten too.
        entries = gen._translate_measurements(_tb({
            "ui_ref": RAW_UI,
            "vds_tail_max": "vecmax(v(XVHI.TAIL)*v(win))",  # expr form
            "scaled": "m_ui_ref*v(XVHI.TAIL)",               # PARAM form
        }))
        by_name = {entry["name"]: entry for entry in entries}
        self.assertEqual(
            by_name["vds_tail_max"]["expr"],
            "vecmax(v(xvhi.xcore.tail)*v(win))",
        )
        self.assertEqual(
            by_name["scaled"]["spice"],
            ".meas tran scaled PARAM='ui_ref*v(xvhi.xcore.tail)'",
        )

    def test_uppercase_raw_card_rejected(self):
        with self.assertRaises(SystemExit) as ctx:
            gen._translate_measurements(_tb({
                "tail_rise": (
                    "TRIG v(XVHI.TAIL) VAL=0.5 RISE=1"
                    " TARG v(XVHI.TAIL) VAL=0.5 FALL=1"
                ),
            }))
        self.assertIn("tail_rise", str(ctx.exception))

    def test_longer_hierarchical_name_not_matched(self):
        # xxvhi.tail is a different instance's node: a verbatim raw card
        # probing it is preserved, and an expr probing it is not rewritten.
        raw = "TRIG v(xxvhi.tail) VAL=0.5 RISE=1 TARG v(xxvhi.tail) VAL=0.5 FALL=1"
        entries = gen._translate_measurements(_tb({
            "tail_w": raw,
            "other": "vecmax(v(xxvhi.tail)) + vecmax(v(xvhi.tail))",
        }))
        by_name = {entry["name"]: entry for entry in entries}
        self.assertEqual(by_name["tail_w"]["spice"], f".meas tran tail_w {raw}")
        self.assertEqual(
            by_name["other"]["expr"],
            "vecmax(v(xxvhi.tail)) + vecmax(v(xvhi.xcore.tail))",
        )


class MixedDependencyRejectionTests(unittest.TestCase):
    """A dependency spanning a ``.meas`` card result and an expression
    result is readable in neither ``klt sim`` form (the issue #371 fixture
    finding: a later control-block expression could read neither spelling
    of a card result) and must fail at generation time."""

    def test_raw_and_expr_deps_rejected(self):
        with self.assertRaises(SystemExit) as ctx:
            gen._translate_measurements(_tb({
                "ui_ref": RAW_UI,
                "height_c0_0": "vecmin(v(vd_c0))",
                "bad": "m_ui_ref*m_height_c0_0",
            }))
        self.assertIn("bad", str(ctx.exception))
        self.assertIn("ui_ref", str(ctx.exception))
        self.assertIn("#371", str(ctx.exception))
        self.assertIn("cannot be expressed in either", str(ctx.exception))

    def test_param_and_expr_deps_rejected(self):
        # trise_ui_c0 lands in PARAM form; an expr reading BOTH it and an
        # expr result is the same unreadable-vector failure.
        with self.assertRaises(SystemExit) as ctx:
            gen._translate_measurements(_tb({
                "ui_ref": RAW_UI,
                "trise_c0": RAW_TRISE,
                "trise_ui_c0": "m_trise_c0/m_ui_ref",  # -> PARAM form
                "height_c0_0": "vecmin(v(vd_c0))",
                "bad": "m_trise_ui_c0*m_height_c0_0",
            }))
        self.assertIn("bad", str(ctx.exception))
        self.assertIn("trise_ui_c0", str(ctx.exception))
        self.assertIn("cannot be expressed in either", str(ctx.exception))

    def test_expr_depending_only_on_param_result_rejected(self):
        # PARAM-form names are removed from the expr set before the
        # topological pass, so an expr reading ONLY a PARAM card's result
        # used to pass silently as an expr entry reading an unknown
        # vector. An expr left in expr form must have all its deps among
        # expr-form names.
        with self.assertRaises(SystemExit) as ctx:
            gen._translate_measurements(_tb({
                "ui_ref": RAW_UI,
                "trise_c0": RAW_TRISE,
                "trise_ui_c0": "m_trise_c0/m_ui_ref",  # -> PARAM form
                "bad": "m_trise_ui_c0*2",
            }))
        self.assertIn("bad", str(ctx.exception))
        self.assertIn("trise_ui_c0", str(ctx.exception))
        self.assertIn("cannot be expressed in either", str(ctx.exception))


class DependencyRejectionTests(unittest.TestCase):
    """The two dependency diagnostics no other test here reaches: a
    reference to a name the bench never declares, and a dependency cycle
    among the expressions left in ``expr`` form."""

    def test_unknown_reference_rejected(self):
        with self.assertRaises(SystemExit) as ctx:
            gen._translate_measurements(_tb({
                "ui_ref": RAW_UI,
                "trise_ui_c0": "m_trise_c0/m_ui_ref",  # trise_c0 never declared
            }))
        self.assertIn("trise_ui_c0", str(ctx.exception))
        self.assertIn("unknown measurement(s) ['trise_c0']", str(ctx.exception))

    def test_dependency_cycle_rejected(self):
        with self.assertRaises(SystemExit) as ctx:
            gen._translate_measurements(_tb({
                "a": "m_b*2",
                "b": "m_a + 1",
            }))
        self.assertIn(
            "cyclic measurement dependencies among ['a', 'b']", str(ctx.exception)
        )

    def test_self_reference_rejected_as_a_cycle(self):
        with self.assertRaises(SystemExit) as ctx:
            gen._translate_measurements(_tb({"a": "m_a*2"}))
        self.assertIn(
            "cyclic measurement dependencies among ['a']", str(ctx.exception)
        )


class DependencyParseTests(unittest.TestCase):
    """Issue #591: each non-raw measurement's ``m_`` references are parsed
    once, and that one dependency map feeds PARAM selection, the
    unreadable-result check and the topological pass. The translator used
    to re-scan every formula in each of those passes and again on every
    round that deferred it."""

    def test_references_parsed_once_per_measurement(self):
        benches = [_tb({
            "margin": "m_height*0.3",
            "height": "m_amplitude*2",
            "amplitude": "vecmax(v(outp))",
        })]
        benches += [tb_mod.load(SIM_DIR / slug) for slug in gen.BENCHES]
        for tb in benches:
            with self.subTest(bench=tb.name):
                non_raw = sum(
                    1 for expr in tb.measure.values()
                    if not gen._is_raw_meas_expr(expr)
                )
                with mock.patch.object(gen, "_m_refs", wraps=gen._m_refs) as spy:
                    gen._translate_measurements(tb)
                self.assertEqual(spy.call_count, non_raw)


class AnalysisSelectionTests(unittest.TestCase):
    """Issue #530: a request's analysis is the one line its rate selects,
    split by the batch backend's parser (``harness.batch._parse_analysis``).

    The generator used to keep ``analyses_for_rate(rate)[0]`` and drop the
    rest, so a bench edit that the batch backend rejects by name reached the
    pex requests as a silently dropped analysis -- and ``--check``, which
    only byte-compares, passed once the files were regenerated.
    """

    EYE = "cml-driver-eye"

    def _eye_bench_with_appended_op(self) -> tb_mod.Testbench:
        """A temporary copy of the eye bench whose default ``analyses`` has
        ``op`` appended, loaded by the real loader -- which accepts the two
        lines."""
        bench_dir = make_temp_dir(self) / self.EYE
        testbench_dir = bench_dir / "testbench"
        shutil.copytree(SIM_DIR / self.EYE / "testbench", testbench_dir)
        manifest_path = testbench_dir / tb_mod.MANIFEST_NAME
        manifest = json.loads(manifest_path.read_text())
        manifest["analyses"] = [*manifest["analyses"], "op"]
        manifest_path.write_text(json.dumps(manifest))
        return tb_mod.load(bench_dir)

    def _patched_bench(self, tb: tb_mod.Testbench):
        """``load_testbench`` stand-in: ``tb`` for the eye bench, the real
        loader for every other bench."""
        real_load = gen.load_testbench

        def load(directory):
            if Path(directory).name == self.EYE:
                return tb
            return real_load(directory)

        return mock.patch.object(gen, "load_testbench", side_effect=load)

    def test_two_analysis_bench_is_rejected_by_name_before_writing(self):
        """Nothing reaches the output tree. The valid bench is generated
        first (``BENCHES`` reversed here), so an empty tree also rules out a
        generator that wrote each bench as it went."""
        tb = self._eye_bench_with_appended_op()
        self.assertEqual(len(tb.analyses), 2)
        out_dir = make_temp_dir(self) / "requests"
        out_dir.mkdir()
        with self._patched_bench(tb), mock.patch.multiple(
            gen,
            BENCHES=("cml-driver-eye-mask", self.EYE),
            REPO_ROOT=out_dir.parent,
            REQUESTS_DIR=out_dir,
            BODIES_DIR=out_dir / "bodies",
        ), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                gen.main([])
        self.assertIn(self.EYE, str(ctx.exception))
        self.assertIn("exactly one analysis", str(ctx.exception))
        self.assertEqual(list(out_dir.iterdir()), [])

    def test_check_mode_rejects_the_same_bench(self):
        """``--check`` (CI's freshness check, ``.github/scripts/lint.sh``)
        byte-compares against the committed files: with the second analysis
        dropped it used to PASS on this bench."""
        tb = self._eye_bench_with_appended_op()
        with self._patched_bench(tb), contextlib.redirect_stdout(
            io.StringIO()
        ), self.assertRaises(SystemExit) as ctx:
            gen.main(["--check"])
        self.assertIn(self.EYE, str(ctx.exception))
        self.assertIn("exactly one analysis", str(ctx.exception))


class SharedBuilderTests(unittest.TestCase):
    """Issue #536: PEX request envelopes come from ``harness.batch.build_mc_request``
    rather than a parallel dict literal, while staying offline with pinned
    model paths and byte-identical JSON key order."""

    def test_request_uses_shared_builder_and_inherits_harness_defaults(self):
        tb = tb_mod.load(SIM_DIR / "cml-driver-eye")
        with mock.patch.object(batch_mod, "CAPACITY_WAIT_S", 900), mock.patch.object(
            gen, "build_mc_request", wraps=batch_mod.build_mc_request
        ) as spy:
            request = gen._build_request(
                tb,
                tb.rates_mbps[0],
                [],
                "bodies/cml-driver-eye_3.3v_742.5mbps.spice",
            )
        spy.assert_called_once()
        self.assertEqual(request["batch"]["capacity_wait_s"], 900)
        self.assertEqual(request["batch"]["max_units_per_job"], gen.MAX_UNITS_PER_JOB)
        self.assertEqual(request["netlist"], "bodies/cml-driver-eye_3.3v_742.5mbps.spice")

    def test_offline_generation_pins_models_and_key_order(self):
        tb = tb_mod.load(SIM_DIR / "cml-driver-eye")
        misleading_env = {
            "GF180_PDK_PATH": "/tmp/wrong-pdk/gf180mcuC",
            "PDK_ROOT": "/tmp/wrong-pdk",
            "PDK": "gf180mcuC",
        }
        with mock.patch.dict(os.environ, misleading_env), mock.patch.object(
            pdk_mod, "find_pdk", side_effect=AssertionError("must stay offline")
        ):
            request = gen._build_request(tb, tb.rates_mbps[0], [], "bodies/test.spice")
            generated = gen.generate_all()
        self.assertEqual(
            list(request),
            [
                "netlist",
                "engine",
                "backend",
                "models",
                "corners",
                "analysis",
                "measurements",
                "options",
                "batch",
            ],
        )
        self.assertEqual(list(request["models"]), ["pdk", "lib", "param_file"])
        self.assertEqual(
            request["models"],
            {
                "pdk": "gf180mcuD",
                "lib": "libs.tech/ngspice/sm141064.ngspice",
                "param_file": "libs.tech/ngspice/design.ngspice",
            },
        )
        self.assertEqual(list(request["corners"]), ["process", "temperature_c"])
        self.assertEqual(request["corners"]["temperature_c"], [-40.0, 27.0, 125.0])
        self.assertEqual(
            list(request["options"]), ["timeout_s", "keep_artifacts", "ngspice_init"]
        )
        self.assertEqual(
            list(request["batch"]), ["capacity_wait_s", "max_units_per_job"]
        )
        json_files = {p: text for p, text in generated.items() if p.suffix == ".json"}
        self.assertEqual(len(json_files), 12)
        for path, text in json_files.items():
            self.assertEqual(path.read_text(), text, f"{path.name} drifted")
            body_path = path.parent / json.loads(text)["netlist"]
            self.assertEqual(body_path.stem, path.stem)
            self.assertTrue(
                generated[body_path].startswith(f"* {path.stem} -- "),
                f"{body_path.name} header must match its filename",
            )


class RealManifestSmokeTests(unittest.TestCase):
    """The guards reject nothing in today's bench manifests: both benches
    still translate, with every declared measurement present exactly once
    under its own name (issue #382 verified no measurement mixes forms), and
    each rate still selects exactly one analysis through the shared parser."""

    def test_both_benches_translate_every_measure(self):
        for slug in gen.BENCHES:
            with self.subTest(slug=slug):
                tb = tb_mod.load(SIM_DIR / slug)
                entries = gen._translate_measurements(tb)
                self.assertEqual(
                    sorted(entry["name"] for entry in entries),
                    sorted(tb.measure),
                )

    def test_every_request_sends_its_rates_own_single_analysis(self):
        for slug in gen.BENCHES:
            tb = tb_mod.load(SIM_DIR / slug)
            for rate in tb.rates_mbps:
                with self.subTest(slug=slug, rate=rate):
                    kind, args = batch_mod._parse_analysis(
                        tb, tb.analyses_for_rate(rate)
                    )
                    request = gen._build_request(tb, rate, [], "bodies/test.spice")
                    self.assertEqual(
                        request["analysis"], {"kind": kind, "args": args}
                    )


if __name__ == "__main__":
    unittest.main()
