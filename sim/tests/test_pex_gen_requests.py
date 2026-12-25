"""PEX request measurement-translation tests -- no PDK, no ngspice required.

    python3 -m unittest sim.tests.test_pex_gen_requests -v

Pins ``sim/pex/gen_requests.py::_graded_measurements``'s emission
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
two lines is refused by name before any file is written. And the process
corners (issue #627): resolved once per request, with the rest of its grid,
and that one grid feeding both outputs -- a body's header count is the
length of the list its request serializes -- while the resolver's default,
ordering, deduplication and unknown-name error reach the generated set
unchanged. And the swept form (issue #838): one request over one body per
bench, sweeping supply and rate with a zipped ``corners.params`` axis --
one per rate for a bench with per-rate transient windows -- covering the
harness's mandated grid exactly once, each request naming its own body and
carrying its rates' analysis. And the option block (issue #694): prepared
once per bench -- the shared option builder's lines with the manifest's own
``reltol`` filtered out -- and handed to every body's renderer, which reads
no options itself. And the DUT adapter block (issue #739): prepared once
per generation, after the DUT header is validated, and handed to every
body's renderer, which renders no wrapper itself -- one shared-renderer
call per ``generate_all``. And the
limits (issue #847): every request carries its source bench's per-point
``min``/``max`` as its measurements' ``limits`` -- the shared tagger's, so a
post-layout swing outside the ratified window can no longer be reported as
passing -- added to the node-rewritten translation and nothing else, with
the grid-level and diagnostic measures left ungraded. That combined helper
is the generator's only measurement entry point (issue #871): the
translation alone is the shared translator's, reached with the generator's
own node rewrites wherever a test needs the ungraded entries to compare
against.

Also pins the translator's dependency handling (issue #591): the round-based
``expr`` emission order, an unknown reference and a dependency cycle refused
by name, and each non-raw measurement's references parsed exactly once for
all three passes. And the wrapper (issue #695): a body that lost its
``vvdd_rail`` card, or carries it twice, fails the structural checks by name,
and the block each body inlines is the shared renderer's four cards
(``layout/scripts/pad_ring_wrapper.py``) under this generator's own comments.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shutil
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

SIM_DIR = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
SCRIPTS_DIR = SIM_DIR.parent / "layout" / "scripts"
for _dir in (SIM_DIR, TESTS_DIR, SCRIPTS_DIR):
    if str(_dir) not in sys.path:
        sys.path.insert(0, str(_dir))
PEX_DIR = SIM_DIR / "pex"
if str(PEX_DIR) not in sys.path:
    sys.path.insert(0, str(PEX_DIR))

import gen_requests as gen  # noqa: E402
from _harness_fixtures import make_temp_dir  # noqa: E402
from harness import batch as batch_mod  # noqa: E402
from harness import corners as corners_mod  # noqa: E402
from harness import klt_envelope as envelope_mod  # noqa: E402
from harness import pdk as pdk_mod  # noqa: E402
from harness import testbench as tb_mod  # noqa: E402
from pad_ring_wrapper import wrapper_cards  # noqa: E402


def _tb(measure: dict[str, str]) -> SimpleNamespace:
    """A minimal bench stand-in for the translation-shaped tests: the
    translator reads ``name`` + ``measure``; ``checks`` is empty, so the
    grading step the generator's combined helper applies on top tags no
    ``limits`` and the entries stay the bare translation."""
    return SimpleNamespace(name="unit-bench", measure=measure, checks={})


RAW_UI = "TRIG v(inref) VAL=0 FALL=1 TARG v(inref) VAL=0 RISE=1"
RAW_TRISE = "TRIG v(vd_c0) VAL=-0.4 RISE=1 TARG v(vd_c0) VAL=0.4 RISE=1"

_HEADER_CORNER_COUNT_RE = re.compile(
    r"^\* swept grid   : (\d+) process corners x", re.MULTILINE
)
_DEFAULTS_RE = re.compile(
    r"^\* defaults     : vdd_val=([\d.]+) V  rate_val=([\d.]+) Mbps/lane",
    re.MULTILINE,
)


#: The body name handed to ``_build_request`` by callers that write no body.
UNIT_BODY = "bodies/unit-stem.spice"


def _wrapper_lines() -> tuple[str, ...]:
    """The DUT adapter block as ``generate_all`` prepares it, for renderer
    callers that do not exercise the wrapper."""
    return tuple(gen._wrapper_block())


class EmissionOrderTests(unittest.TestCase):
    """Raw cards, then PARAM cards, then dependency-ordered expr entries."""

    def test_forms_and_order(self):
        entries = gen._graded_measurements(_tb({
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
        entries = gen._graded_measurements(_tb({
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
        entries = gen._graded_measurements(_tb({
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
        entries = gen._graded_measurements(_tb({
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
        entries = gen._graded_measurements(_tb(measures))
        self.assertEqual(
            sorted(entry["name"] for entry in entries), sorted(measures)
        )


class NodeRewriteTests(unittest.TestCase):
    """The wrapper node rewrite holds for every form that can carry a node
    reference -- the residual assertion runs over raw and PARAM entries
    too, not just expr entries."""

    def test_rewrite_applied_to_expr_and_param_entries(self):
        entries = gen._graded_measurements(_tb({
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
            gen._graded_measurements(_tb({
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
        entries = gen._graded_measurements(_tb({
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
            gen._graded_measurements(_tb({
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
        entries = gen._graded_measurements(_tb({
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
            gen._graded_measurements(_tb({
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
            gen._graded_measurements(_tb({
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
            gen._graded_measurements(_tb({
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
            gen._graded_measurements(_tb({
                "ui_ref": RAW_UI,
                "trise_ui_c0": "m_trise_c0/m_ui_ref",  # trise_c0 never declared
            }))
        self.assertIn("trise_ui_c0", str(ctx.exception))
        self.assertIn("unknown measurement(s) ['trise_c0']", str(ctx.exception))

    def test_dependency_cycle_rejected(self):
        with self.assertRaises(SystemExit) as ctx:
            gen._graded_measurements(_tb({
                "a": "m_b*2",
                "b": "m_a + 1",
            }))
        self.assertIn(
            "cyclic measurement dependencies among ['a', 'b']", str(ctx.exception)
        )

    def test_self_reference_rejected_as_a_cycle(self):
        with self.assertRaises(SystemExit) as ctx:
            gen._graded_measurements(_tb({"a": "m_a*2"}))
        self.assertIn(
            "cyclic measurement dependencies among ['a']", str(ctx.exception)
        )

    def test_cycle_found_after_an_admitted_round_names_only_the_deferred(self):
        with self.assertRaises(SystemExit) as ctx:
            gen._graded_measurements(_tb({
                "z": "m_y*2",
                "amplitude": "vecmax(v(outp))",
                "y": "m_z + m_amplitude",
            }))
        self.assertIn(
            "cyclic measurement dependencies among ['z', 'y']", str(ctx.exception)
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
                    if not envelope_mod._is_raw_meas_expr(expr)
                )
                with mock.patch.object(
                    envelope_mod, "measurement_refs", wraps=envelope_mod.measurement_refs
                ) as spy:
                    gen._graded_measurements(tb)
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
    """Issue #536: PEX requests come from ``harness.batch.build_mc_request``
    rather than a parallel dict literal, while staying offline with pinned
    model paths and byte-identical JSON key order."""

    def test_request_uses_shared_builder_and_inherits_harness_defaults(self):
        tb = tb_mod.load(SIM_DIR / "cml-driver-eye")
        with mock.patch.object(batch_mod, "CAPACITY_WAIT_S", 900), mock.patch.object(
            gen, "build_mc_request", wraps=batch_mod.build_mc_request
        ) as spy:
            request = gen._build_request(
                tb, corners_mod.resolve_grid(tb), UNIT_BODY, []
            )
        spy.assert_called_once()
        # issue #804: the PEX generator builds against ``harness.pdk``'s one
        # offline stand-in, the item 5 envelope's and the yield writer's too
        self.assertIs(spy.call_args.args[0], pdk_mod.PINNED_PDK)
        self.assertEqual(request["batch"]["capacity_wait_s"], 900)
        self.assertEqual(request["batch"]["max_units_per_job"], gen.MAX_UNITS_PER_JOB)
        # The builder is handed the body's name itself: one request per
        # body, so nothing is bound afterwards (issue #838).
        self.assertEqual(spy.call_args.args[2], UNIT_BODY)
        self.assertEqual(request["netlist"], UNIT_BODY)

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
            request = gen._build_request(
                tb, corners_mod.resolve_grid(tb), UNIT_BODY, []
            )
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
        self.assertEqual(
            list(request["corners"]), ["process", "temperature_c", "params"]
        )
        self.assertEqual(request["corners"]["temperature_c"], [-40.0, 27.0, 125.0])
        self.assertEqual(
            list(request["options"]), ["timeout_s", "keep_artifacts", "ngspice_init"]
        )
        self.assertEqual(
            list(request["batch"]), ["capacity_wait_s", "max_units_per_job"]
        )
        json_files = {p: text for p, text in generated.items() if p.suffix == ".json"}
        self.assertEqual(len(json_files), 3)
        for path, text in json_files.items():
            self.assertEqual(path.read_text(), text, f"{path.name} drifted")
            self.assertEqual(list(json.loads(text)), list(request), path.name)
            body_path = path.parent / json.loads(text)["netlist"]
            self.assertEqual(body_path.stem, path.stem)
            self.assertTrue(
                generated[body_path].startswith(f"* {path.stem} -- "),
                f"{body_path.name} header must match its filename",
            )


class FragmentReadTests(unittest.TestCase):
    """Issue #587 / issue #689: a bench's netlist fragment is read once per
    bench -- by the shared loader, which validates it -- and that validated
    text is what every body of the bench is rendered from.

    The renderer used to open and trim ``tb.netlist`` for every body, so an
    edit to the fragment during generation could leave two bodies of one
    bench with different stimulus text inlined (#587 made that one rendering
    read beside the loader's validation read, two per bench where there were
    seven). The generator then re-read the fragment after the loader had
    validated it, and its structural checks cover only the DUT include and
    pin order, so an edit landing between those two reads -- an appended
    ``.end`` -- reached every body unchecked. The loader now keeps the text
    it validated (``Testbench.netlist_text``) and the generator renders
    that: one read per bench, the loader's."""

    EYE = "cml-driver-eye"

    def test_fragment_read_once_per_bench(self):
        reads: list[Path] = []
        real_read_text = Path.read_text

        def spy(self, *args, **kwargs):
            reads.append(self)
            return real_read_text(self, *args, **kwargs)

        with mock.patch.object(Path, "read_text", autospec=True, side_effect=spy):
            files = gen.generate_all()
        self.assertEqual(len(files), 6)
        for slug in gen.BENCHES:
            with self.subTest(slug=slug):
                fragment = tb_mod.load(SIM_DIR / slug).netlist
                # The shared loader's validation read
                # (harness.testbench.validate_netlist) is the only one: the
                # generator renders the text that read validated.
                self.assertEqual(reads.count(fragment), 1)

    def test_bodies_carry_the_validated_text_not_a_later_read(self):
        """Issue #689: a forbidden directive a later read of a fragment would
        return -- an edit landing after the loader's validation read -- never
        reaches a body. Every read of a fragment beyond the first returns the
        fragment with ``.end`` appended, text the loader would reject but the
        generator's structural checks would accept, and every generated file
        must still be the committed one, byte for byte."""
        fragments = {tb_mod.load(SIM_DIR / slug).netlist for slug in gen.BENCHES}
        validated_reads: list[Path] = []
        real_read_text = Path.read_text

        def read_text(self, *args, **kwargs):
            text = real_read_text(self, *args, **kwargs)
            if self in fragments:
                if self in validated_reads:
                    return text + "\n.end\n"
                validated_reads.append(self)
            return text

        with mock.patch.object(Path, "read_text", autospec=True, side_effect=read_text):
            files = gen.generate_all()
        self.assertCountEqual(validated_reads, fragments)
        self.assertEqual(len([path for path in files if path.suffix == ".spice"]), 3)
        for path, text in files.items():
            injected = [
                line.strip()
                for line in text.splitlines()
                if line.strip().lower() == ".end"
            ]
            self.assertEqual(
                injected, [], f"{path.name} carries a directive the loader never saw"
            )
            self.assertEqual(path.read_text(), text, path.name)

    def test_forbidden_directive_in_the_validated_read_is_rejected(self):
        """The loader's check still governs the one read the generator
        renders: a fragment that carries ``.end`` when it is read is refused
        by the loader's own diagnostic -- fragment, line and directive --
        before any body is composed."""
        bench_dir = make_temp_dir(self) / self.EYE
        shutil.copytree(SIM_DIR / self.EYE / "testbench", bench_dir / "testbench")
        fragment = tb_mod.load(bench_dir).netlist
        fragment.write_text(fragment.read_text() + "\n.end\n")
        lineno = len(fragment.read_text().splitlines())
        with mock.patch.multiple(gen, BENCHES=(self.EYE,), SIM_DIR=bench_dir.parent):
            with self.assertRaises(ValueError) as ctx:
                gen.generate_all()
        self.assertIn(str(fragment), str(ctx.exception))
        self.assertIn("netlist fragments must not contain", str(ctx.exception))
        self.assertIn(f"line {lineno}: .end", str(ctx.exception))

    def test_renderer_inlines_the_text_it_is_given(self):
        """``_compose_body`` assembles from the text its caller passed and
        never opens ``tb.netlist`` itself: a fragment that does not exist on
        disk still renders, trailing newlines are trimmed as before, and the
        body ends with exactly one newline."""
        tb = tb_mod.load(SIM_DIR / "cml-driver-eye")
        tb.netlist = Path("/nonexistent/fragment.spice")
        body = gen._compose_body(
            tb,
            corners_mod.resolve_grid(tb),
            "gf180_tmds_pad_ring_assembly.spice",
            "unit-stem",
            "X1 in out 0 0 nch W=1 L=0.15\n\n\n",
            (".options noinit",),
            _wrapper_lines(),
        )
        marker = (
            f"* ---- {tb.name} netlist fragment, inlined verbatim --------------"
        )
        self.assertEqual(body.split(marker, 1)[1], "\nX1 in out 0 0 nch W=1 L=0.15\n")


def _header_corner_count(body: str) -> int:
    """The ``N`` in a body's ``* corner grid  : N process corners x`` line."""
    match = _HEADER_CORNER_COUNT_RE.search(body)
    if match is None:
        raise AssertionError("body carries no corner-grid header line")
    return int(match.group(1))


def _patched_loader(slug: str, tb: tb_mod.Testbench):
    """``load_testbench`` stand-in: ``tb`` for the ``slug`` bench, the real
    loader for every other bench."""
    real_load = gen.load_testbench

    def load(directory):
        return tb if Path(directory).name == slug else real_load(directory)

    return mock.patch.object(gen, "load_testbench", side_effect=load)


def _of_bench(path: Path, slug: str) -> bool:
    """Whether a generated file belongs to the ``slug`` bench: its stem is
    the bench's name, or that name and a ``_<rate>mbps`` slice suffix. A
    plain prefix test would hand ``cml-driver-eye`` the mask bench's files."""
    return path.stem == slug or path.stem.startswith(f"{slug}_")


def _generate_for(slug: str, tb: tb_mod.Testbench):
    """``generate_all`` with ``tb`` standing in for the ``slug`` bench: that
    bench's generated files in generation order, and each of its requests
    as a ``(body text, parsed request)`` pair."""
    with _patched_loader(slug, tb):
        files = gen.generate_all()
    files = {path: text for path, text in files.items() if _of_bench(path, slug)}
    pairs = []
    for path, text in files.items():
        if path.suffix == ".json":
            request = json.loads(text)
            pairs.append((files[gen.REQUESTS_DIR / request["netlist"]], request))
    return files, pairs


def _generate_for_corners(slug: str, corners: tuple[str, ...]):
    """``generate_all`` with the ``slug`` bench's declared corner names
    replaced by ``corners``."""
    tb = tb_mod.load(SIM_DIR / slug)
    tb.corners = corners
    return _generate_for(slug, tb)


class CornerResolutionTests(unittest.TestCase):
    """Issue #627: a request's process corners are resolved once, with the
    rest of its grid, and that one grid feeds both outputs -- its corner
    count is the SPICE header's, and the shared request builder serializes
    the same list.

    The body and request builders each used to expand and deduplicate the
    manifest's corner names at every supply/rate pair (24 resolver calls
    across ``generate_all``, 12 per bench), so the header count agreed with
    the request's corner list only because two separate calls returned the
    same thing. Since issue #838 there is one request per bench or rate
    slice, and its grid -- ``harness.corners.resolve_grid``'s, which calls
    the same corner resolver -- is resolved once for both renderers. The
    resolver itself is untouched; these tests pin that its default,
    ordering, deduplication and unknown-name error reach the generated set
    unchanged.
    """

    EYE = "cml-driver-eye"

    #: (label, declared names). The committed set name, its explicit
    #: members, an empty selection (the resolver's default) and a repeated
    #: one (deduplicated, declared order kept) all resolve to the committed
    #: list.
    DEFAULT_EQUIVALENT = (
        ("set name", ("mos",)),
        ("explicit members", ("tt", "ff", "ss", "fs", "sf")),
        ("empty selection", ()),
        ("repeated names", ("mos", "tt", "mos")),
    )
    #: Selections that resolve to something other than the committed list: a
    #: subset, a declared order that is neither sorted nor the set's own,
    #: and a set adding passive skews.
    OTHER_SELECTIONS = (
        ("subset", ("ss", "tt")),
        ("declared order kept", ("ss", "ff")),
        ("full set", ("full",)),
    )

    def test_grid_resolved_once_per_request_and_handed_to_both_renderers(self):
        """One ``resolve_grid`` call per request -- the bench's whole grid,
        or one rate of a bench with per-rate windows -- and the grid it
        returns is the object both the request builder and the body renderer
        receive."""
        resolved: list[corners_mod.ResolvedGrid] = []
        real_resolve = gen.resolve_grid

        def resolve(tb, **overrides):
            resolved.append(real_resolve(tb, **overrides))
            return resolved[-1]

        with mock.patch.object(
            gen, "resolve_grid", side_effect=resolve
        ) as spy, mock.patch.object(
            gen, "_build_request", wraps=gen._build_request
        ) as build, mock.patch.object(
            gen, "_compose_body", wraps=gen._compose_body
        ) as compose:
            files = gen.generate_all()
        self.assertEqual(len(files), 6)
        expected = []
        for slug in gen.BENCHES:
            tb = tb_mod.load(SIM_DIR / slug)
            slices = [[rate] for rate in tb.rates_mbps] if tb.analyses_by_rate else [None]
            expected += [(tb.name, rates) for rates in slices]
        self.assertEqual(
            [
                (call.args[0].name, call.kwargs["rates_mbps"])
                for call in spy.call_args_list
            ],
            expected,
        )
        self.assertEqual(len(resolved), 3)
        for grid, built, composed in zip(
            resolved, build.call_args_list, compose.call_args_list, strict=True
        ):
            self.assertIs(built.args[1], grid)
            self.assertIs(composed.args[1], grid)

    def test_body_header_counts_the_grid_it_is_given(self):
        """The renderer never interprets the manifest: it counts the grid its
        caller resolved."""
        tb = tb_mod.load(SIM_DIR / self.EYE)
        grid = corners_mod.resolve_grid(tb, corners=["ss", "tt"])
        with mock.patch.object(
            gen, "resolve_grid", side_effect=AssertionError("renderer resolved a grid")
        ):
            body = gen._compose_body(
                tb,
                grid,
                "gf180_tmds_pad_ring_assembly.spice",
                "unit-stem",
                "X1 in out 0 0 nch W=1 L=0.15\n",
                (".options noinit",),
                _wrapper_lines(),
            )
        self.assertEqual(_header_corner_count(body), 2)
        self.assertIn(
            "2 process corners x 3 temperatures x 3 supplies x 2 rates = 36 units",
            body,
        )

    def test_request_builder_passes_the_same_list_through(self):
        """The shared builder receives the grid's corner list itself -- the
        object, not a second resolution or a copy."""
        tb = tb_mod.load(SIM_DIR / self.EYE)
        grid = corners_mod.resolve_grid(tb, corners=["ss", "tt"])
        with mock.patch.object(
            gen,
            "resolve_grid",
            side_effect=AssertionError("request builder resolved a grid"),
        ), mock.patch.object(
            gen, "build_mc_request", wraps=batch_mod.build_mc_request
        ) as spy:
            request = gen._build_request(tb, grid, UNIT_BODY, [])
        self.assertIs(spy.call_args.args[1], grid.corners)
        self.assertEqual(
            [corner["name"] for corner in request["corners"]["process"]], ["ss", "tt"]
        )

    def test_every_request_agrees_with_the_shared_resolver(self):
        """For whatever a bench declares, the header count and the request's
        corner list both equal what ``resolve_corners`` makes of it."""
        for label, selection in self.DEFAULT_EQUIVALENT + self.OTHER_SELECTIONS:
            with self.subTest(selection=label):
                expected = [
                    corner.name
                    for corner in corners_mod.resolve_corners(list(selection))
                ]
                _files, pairs = _generate_for_corners(self.EYE, selection)
                self.assertEqual(len(pairs), 1)
                for body, request in pairs:
                    stem = request["netlist"]
                    self.assertEqual(
                        [corner["name"] for corner in request["corners"]["process"]],
                        expected,
                        stem,
                    )
                    self.assertEqual(_header_corner_count(body), len(expected), stem)

    def test_default_equivalent_selections_reproduce_the_committed_files(self):
        """An empty selection takes the resolver's default and a repeated one
        is deduplicated: like the set name and its explicit members, they
        resolve to the committed list, so every generated byte of the bench
        matches what is committed."""
        for label, selection in self.DEFAULT_EQUIVALENT:
            with self.subTest(selection=label):
                files, _pairs = _generate_for_corners(self.EYE, selection)
                self.assertEqual(len(files), 2)
                for path, text in sorted(files.items()):
                    self.assertEqual(path.read_text(), text, path.name)

    def test_unknown_corner_name_is_the_resolvers_error_before_writing(self):
        """The resolver's ``KeyError`` surfaces unwrapped, and nothing reaches
        the output tree -- the valid bench is generated first (``BENCHES``
        reversed here), so an empty tree also rules out a generator that
        wrote each bench as it went."""
        tb = tb_mod.load(SIM_DIR / self.EYE)
        tb.corners = ("tt", "no_such_corner")
        out_dir = make_temp_dir(self) / "requests"
        out_dir.mkdir()
        with _patched_loader(self.EYE, tb), mock.patch.multiple(
            gen,
            BENCHES=("cml-driver-eye-mask", self.EYE),
            REPO_ROOT=out_dir.parent,
            REQUESTS_DIR=out_dir,
            BODIES_DIR=out_dir / "bodies",
        ), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(KeyError) as ctx:
                gen.main([])
        with self.assertRaises(KeyError) as oracle:
            corners_mod.resolve_corners(["tt", "no_such_corner"])
        self.assertEqual(str(ctx.exception), str(oracle.exception))
        self.assertIn("'no_such_corner'", str(ctx.exception))
        self.assertEqual(list(out_dir.iterdir()), [])


def _emitted_options(body: str) -> list[str]:
    """Every ``.options`` line a body carries, in order."""
    return [
        line for line in body.splitlines() if line.lower().startswith(".options")
    ]


class OptionPreparationTests(unittest.TestCase):
    """Issue #694: a bench's option lines -- the shared option builder's
    rendering of its manifest options and transient tolerances with the
    manifest's own ``reltol`` line filtered out -- are prepared once per
    bench and handed to the renderer of every body of that bench.

    The renderer used to walk the loaded bench's options and tolerances for
    every body (12 preparations across ``generate_all``, 6 per bench), so
    each one repeated the same normalization, formatting and filtering
    for lines that depend on the bench alone. The shared builder, the
    filter, the option order and the PEX ``reltol`` override are unchanged.
    """

    EYE = "cml-driver-eye"
    MASK = "cml-driver-eye-mask"

    def test_options_prepared_once_per_bench(self):
        """One shared-builder call per bench, carrying the loaded testbench
        the generator renders."""
        loaded: list[tb_mod.Testbench] = []
        real_load = gen.load_testbench

        def load(directory):
            tb = real_load(directory)
            loaded.append(tb)
            return tb

        with mock.patch.object(
            gen, "load_testbench", side_effect=load
        ), mock.patch.object(
            gen, "_prepare_options", wraps=gen._prepare_options
        ) as spy:
            files = gen.generate_all()
        self.assertEqual(len(files), 6)
        self.assertEqual(spy.call_count, len(loaded))
        for tb, call in zip(loaded, spy.call_args_list):
            self.assertIs(call.args[0], tb)

    def test_renderer_emits_the_option_lines_it_is_given(self):
        """The renderer reads no options: it appends the lines its caller
        filtered, in that order, with the PEX ``reltol`` override after
        them."""
        tb = tb_mod.load(SIM_DIR / self.EYE)
        given = (".options method=gear", ".options abstol=1e-12")
        with mock.patch.object(
            gen,
            "_prepare_options",
            side_effect=AssertionError("renderer prepared options"),
        ):
            body = gen._compose_body(
                tb,
                corners_mod.resolve_grid(tb),
                "gf180_tmds_pad_ring_assembly.spice",
                "unit-stem",
                "X1 in out 0 0 nch W=1 L=0.15\n",
                given,
                _wrapper_lines(),
            )
        self.assertEqual(
            _emitted_options(body), [*given, f".options reltol={gen.PEX_RELTOL}"]
        )

    def test_explicit_options_and_manifest_reltol_flow_through_once_per_bench(self):
        """A bench declaring manifest options and its own ``reltol``: every
        body carries the explicit option verbatim and first, the tolerances
        the shared builder renders, and the PEX ``reltol`` in place of the
        manifest's -- and the two harness-level entries it consumes
        (``NoInit = 0`` keeps the node table, so no ``noinit`` line;
        ``REFTRACE = 1`` is never a directive) reach no body -- all from one
        preparation of that bench across the whole generator. The mask
        bench, whose two per-rate bodies share that one preparation."""
        tb = tb_mod.load(SIM_DIR / self.MASK)
        tb.options = ("method=gear", "NoInit = 0", "REFTRACE = 1")
        tb.transient = {**tb.transient, "reltol": 4e-4}
        with mock.patch.object(
            gen, "_prepare_options", wraps=gen._prepare_options
        ) as spy:
            _files, pairs = _generate_for(self.MASK, tb)
        self.assertEqual(spy.call_count, len(gen.BENCHES))
        mask_calls = [call for call in spy.call_args_list if call.args[0] is tb]
        self.assertEqual(len(mask_calls), 1)
        expected = [
            ".options method=gear",
            ".options abstol=1e-09",
            ".options vntol=1e-06",
            f".options reltol={gen.PEX_RELTOL}",
        ]
        self.assertEqual(len(pairs), 2)
        for body, request in pairs:
            with self.subTest(body=request["netlist"]):
                self.assertEqual(_emitted_options(body), expected)


class WrapperPreparationTests(unittest.TestCase):
    """Issue #739: the shared DUT adapter block is prepared once per
    generation -- after the DUT header's pin order is validated -- and that
    one tuple is handed to every body's renderer.

    The renderer used to build the block for every body, handing the DUT's
    relative path to a helper that never read it: 12 shared-renderer calls
    across ``generate_all`` for one fixed block, each body repeating the
    same comments and four cards. ``generate_all`` now prepares the block
    once, beside the include spelling, and the renderer renders no wrapper
    itself. The shared renderer, the block, the relative path on the body's
    DUT include and the per-body structural checks are unchanged; the
    standalone extracted DUT still renders its own block from its own pin
    sequence.
    """

    EYE = "cml-driver-eye"

    def test_shared_renderer_called_once_per_generation(self):
        """One ``wrapper_cards`` call per ``generate_all``, on the fixed
        seven-pin order, for all six files."""
        with mock.patch.object(
            gen, "wrapper_cards", wraps=gen.wrapper_cards
        ) as spy:
            files = gen.generate_all()
        self.assertEqual(len(files), 6)
        self.assertEqual(spy.call_count, 1)
        self.assertEqual(list(spy.call_args.args[0]), gen.EXPECTED_PINS)

    def test_block_prepared_after_the_dut_header_is_validated(self):
        """A DUT header whose pin order is a same-count permutation fails
        generation before the adapter is rendered."""
        permuted = ["INN", "IBIAS", "INP", "OUTN", "OUTP", "VDD", "VSS"]
        bad = make_temp_dir(self) / "bad_dut.spice"
        bad.write_text(f".subckt {gen.DUT_SUBCKT} {' '.join(permuted)}\n.ends\n")
        with mock.patch.object(
            gen, "DUT_FILE", bad
        ), mock.patch.object(
            gen,
            "wrapper_cards",
            side_effect=AssertionError("adapter rendered for an invalid DUT header"),
        ), self.assertRaises(SystemExit) as ctx:
            gen.generate_all()
        self.assertIn(
            f".SUBCKT pins {permuted} != expected {gen.EXPECTED_PINS}",
            str(ctx.exception),
        )

    def test_every_body_carries_the_prepared_block_once(self):
        """All three bodies carry the one block -- the comments, then the
        shared renderer's four cards -- exactly once, right after the DUT
        include, and are the committed bodies byte for byte."""
        block = gen._wrapper_block()
        files = gen.generate_all()
        bodies = {path: text for path, text in files.items() if path.suffix == ".spice"}
        self.assertEqual(len(bodies), 3)
        for path, text in bodies.items():
            with self.subTest(body=path.name):
                lines = text.splitlines()
                starts = [i for i, line in enumerate(lines) if line == block[0]]
                self.assertEqual(len(starts), 1)
                self.assertTrue(lines[starts[0] - 1].startswith(".include"))
                self.assertEqual(lines[starts[0] : starts[0] + len(block)], block)
                self.assertEqual(path.read_text(), text)

    def test_renderer_emits_the_wrapper_lines_it_is_given(self):
        """The renderer renders no wrapper itself: the lines its caller
        prepared follow the single DUT include, in that order."""
        tb = tb_mod.load(SIM_DIR / self.EYE)
        given = ("* wrapper sentinel", ".subckt sentinel a b", ".ends")
        refused = AssertionError("renderer rendered the wrapper")
        with mock.patch.object(
            gen, "_wrapper_block", side_effect=refused
        ), mock.patch.object(
            gen, "wrapper_cards", side_effect=refused
        ):
            body = gen._compose_body(
                tb,
                corners_mod.resolve_grid(tb),
                "gf180_tmds_pad_ring_assembly.spice",
                "unit-stem",
                "X1 in out 0 0 nch W=1 L=0.15\n",
                (".options noinit",),
                given,
            )
        lines = body.splitlines()
        include = lines.index('.include "gf180_tmds_pad_ring_assembly.spice"')
        self.assertEqual(lines[include + 1 : include + 1 + len(given)], list(given))


class FixedPathResolutionTests(unittest.TestCase):
    """Issue #638: the schematic DUT and the body directory are resolved once
    per generation, in ``generate_all`` before the bench loop, and the
    structural checker compares each body's include against that one
    resolved DUT path.

    The include spelling used to be derived inside the loop and the checker
    re-resolved the DUT per body: 24 DUT + 12 body-directory resolutions for
    12 bodies. Each body's own include target is still resolved beside the
    body, so a missing, wrong or duplicated swap point keeps failing
    generation with the same message."""

    def test_fixed_dut_and_bodies_dir_resolve_once_per_generation(self):
        resolves: list[Path] = []
        real_resolve = Path.resolve

        def spy(self, *args, **kwargs):
            resolves.append(self)
            return real_resolve(self, *args, **kwargs)

        with mock.patch.object(Path, "resolve", autospec=True, side_effect=spy):
            files = gen.generate_all()
        self.assertEqual(resolves.count(gen.DUT_FILE), 1)
        self.assertEqual(resolves.count(gen.BODIES_DIR), 1)
        bodies = [path for path in files if path.suffix == ".spice"]
        per_body = [
            path
            for path in resolves
            if path != gen.DUT_FILE
            and path != gen.BODIES_DIR
            and real_resolve(path) == real_resolve(gen.DUT_FILE)
        ]
        self.assertEqual(len(per_body), len(bodies))

    def test_include_swap_point_faults_still_fail_generation(self):
        """The renderer is handed the shared spelling but emits a body whose
        single DUT include is missing, wrong or duplicated."""
        real_compose = gen._compose_body

        def without_include(*args):
            body = real_compose(*args)
            kept = [
                line for line in body.splitlines() if not gen._INCLUDE_RE.match(line)
            ]
            return "\n".join(kept) + "\n"

        def wrong_include(*args):
            tb, grid, _dut_rel, *rest = args
            return real_compose(tb, grid, "elsewhere.spice", *rest)

        def extra_include(*args):
            return real_compose(*args) + '.include "elsewhere.spice"\n'

        faults = (
            ("missing", without_include, "0 .include/.inc lines"),
            (
                "wrong",
                wrong_include,
                "include target elsewhere.spice does not resolve to"
                " gf180_tmds_pad_ring_assembly.spice",
            ),
            ("extra", extra_include, "2 .include/.inc lines"),
        )
        for fault, compose, message in faults:
            with self.subTest(fault=fault), mock.patch.object(
                gen, "_compose_body", side_effect=compose
            ), self.assertRaises(SystemExit) as ctx:
                gen.generate_all()
            self.assertIn(message, str(ctx.exception))


class VddRailSourceTests(unittest.TestCase):
    """Issue #695: the wrapper's ideal ``vvdd_rail`` source is part of the
    ``klt pex`` body contract the structural checks assert, and the wrapper a
    body inlines is the one shared renderer's.

    The checks used to cover only the include target and the positional
    ``xcore`` card, so a body that had lost its VDD rail source -- the
    assembly's VDD ring floating on both legs -- passed ``--check`` and every
    test; only the standalone DUT suite pinned its own rail connection. The
    four cards are now rendered once for both callers by
    ``layout/scripts/pad_ring_wrapper.py``.
    """

    VDD_RAIL = "vvdd_rail VDD 0 dc {vdd_val}"

    def _generate_with_bodies(self, transform):
        """``generate_all`` with every composed body passed through
        ``transform`` -- the renderer is handed the shared spelling but
        emits a body whose wrapper is faulty."""
        real_compose = gen._compose_body

        def compose(*args):
            return transform(real_compose(*args))

        with mock.patch.object(gen, "_compose_body", side_effect=compose):
            return gen.generate_all()

    def test_body_that_lost_the_vdd_rail_source_is_rejected(self):
        """The issue's in-memory probe: ``vvdd_rail`` dropped from every
        body, which every structural check used to accept."""
        def drop(body):
            return "".join(
                line + "\n"
                for line in body.splitlines()
                if not line.lower().startswith("vvdd_rail ")
            )

        with self.assertRaises(SystemExit) as ctx:
            self._generate_with_bodies(drop)
        self.assertIn(f"0 `{self.VDD_RAIL}` cards", str(ctx.exception))

    def test_body_with_a_second_vdd_rail_source_is_rejected(self):
        def duplicate(body):
            return body.replace(self.VDD_RAIL, f"{self.VDD_RAIL}\n{self.VDD_RAIL}")

        with self.assertRaises(SystemExit) as ctx:
            self._generate_with_bodies(duplicate)
        self.assertIn(f"2 `{self.VDD_RAIL}` cards", str(ctx.exception))

    def test_wrapper_block_inlines_the_shared_renderers_cards(self):
        """The adapter block beside the DUT include ends with the shared
        renderer's four cards in the fixed seven-pin order, under comments
        only -- so a wrapper change lands once, for this generator and the
        standalone DUT alike."""
        block = gen._wrapper_block()
        cards = wrapper_cards(gen.EXPECTED_PINS)
        self.assertEqual(block[-len(cards):], cards)
        self.assertTrue(all(line.startswith("*") for line in block[: -len(cards)]))


def _body_defaults(body: str) -> tuple[float, float]:
    """The ``(vdd, rate)`` defaults a body declares, from its ``* defaults``
    header line."""
    match = _DEFAULTS_RE.search(body)
    if match is None:
        raise AssertionError("body carries no defaults header line")
    return float(match.group(1)), float(match.group(2))


def _rates_analysis(tb: tb_mod.Testbench, rate: float) -> dict:
    """The ``analysis`` a request at ``rate`` must carry: that rate's one
    line, split by the batch backend's parser."""
    kind, args = batch_mod._parse_analysis(tb, tb.analyses_for_rate(rate))
    return {"kind": kind, "args": args}


def _units(request: dict) -> list[tuple[str, float, float, float]]:
    """A request's units as ``(process, temperature, supply, rate)``, in
    ``klt sim``'s documented expansion order: process, then temperature,
    then the zipped ``corners.params`` row."""
    corners = request["corners"]
    params = corners["params"]
    rows = list(zip(params["vdd_val"], params["rate_val"], strict=True))
    return [
        (process["name"], temp, vdd, rate)
        for process in corners["process"]
        for temp in corners["temperature_c"]
        for vdd, rate in rows
    ]


def _harness_points(tb: tb_mod.Testbench) -> list[tuple[str, float, float, float]]:
    """The bench's mandated grid as the same tuples, in harness order."""
    return [
        (point.corner.name, point.temp_c, point.vdd, point.rate_mbps)
        for point in corners_mod.resolve_grid(tb).points
    ]


class SweptRequestTests(unittest.TestCase):
    """Issue #838: one request and one body per bench, the request sweeping
    supply and rate over that body with a zipped ``corners.params`` axis --
    or one per rate for a bench that declares per-rate transient windows,
    since a request carries one analysis.

    The generator used to write one request and one body per (supply, rate)
    point -- 12 of each for two benches, six bodies per bench differing in
    four lines -- on the ground that an ``alterparam`` + ``reset`` could not
    re-time the benches' PWL stimuli. It does (the item 5 envelopes sweep
    the same pairs over one body, and ``ui_ref`` follows the rate), so the
    same 180 units come from three requests."""

    EYE = "cml-driver-eye"
    MASK = "cml-driver-eye-mask"

    #: The committed set: the eye bench's whole grid in one request, and the
    #: mask bench -- whose transient window differs by rate -- one per rate.
    STEMS = {
        EYE: ["cml-driver-eye"],
        MASK: ["cml-driver-eye-mask_742.5mbps", "cml-driver-eye-mask_270mbps"],
    }
    #: Each committed request's zipped axis: supply outer, rate inner.
    PARAMS = {
        "cml-driver-eye": {
            "vdd_val": [2.97, 2.97, 3.3, 3.3, 3.63, 3.63],
            "rate_val": [742.5, 270.0, 742.5, 270.0, 742.5, 270.0],
        },
        "cml-driver-eye-mask_742.5mbps": {
            "vdd_val": [2.97, 3.3, 3.63],
            "rate_val": [742.5, 742.5, 742.5],
        },
        "cml-driver-eye-mask_270mbps": {
            "vdd_val": [2.97, 3.3, 3.63],
            "rate_val": [270.0, 270.0, 270.0],
        },
    }

    def test_one_request_and_body_per_bench_or_rate_slice(self):
        """Six files in all, request before body, in bench and rate order --
        the order they are committed in -- and each is the committed file."""
        files = gen.generate_all()
        expected = []
        for slug in gen.BENCHES:
            for stem in self.STEMS[slug]:
                expected += [
                    gen.REQUESTS_DIR / f"{stem}.json",
                    gen.BODIES_DIR / f"{stem}.spice",
                ]
        self.assertEqual(list(files), expected)
        for path, text in files.items():
            self.assertEqual(path.read_text(), text, path.name)

    def test_each_request_sweeps_supply_and_rate_over_its_own_body(self):
        """Every request names the body generated beside it and carries the
        zipped (supply, rate) axis after the process and temperature axes.
        No ``temperature_param``: the bodies declare no ``temp_c``, and
        ``klt sim`` emits ``.temp`` per unit."""
        files = gen.generate_all()
        for stem, params in self.PARAMS.items():
            with self.subTest(request=stem):
                request = json.loads(files[gen.REQUESTS_DIR / f"{stem}.json"])
                self.assertEqual(request["netlist"], f"bodies/{stem}.spice")
                self.assertEqual(
                    list(request["corners"]), ["process", "temperature_c", "params"]
                )
                self.assertEqual(request["corners"]["params"], params)

    def test_requests_cover_the_mandated_grid_exactly_once(self):
        """Each bench's requests expand to its harness grid, every point
        once: 90 units per bench, 180 in all -- what the 12 per-point
        requests covered. A whole-grid request also expands in the harness's
        own order."""
        files = gen.generate_all()
        total = 0
        for slug in gen.BENCHES:
            tb = tb_mod.load(SIM_DIR / slug)
            expected = _harness_points(tb)
            per_request = [
                _units(json.loads(files[gen.REQUESTS_DIR / f"{stem}.json"]))
                for stem in self.STEMS[slug]
            ]
            units = [unit for request in per_request for unit in request]
            with self.subTest(slug=slug):
                self.assertEqual(len(units), 90)
                self.assertEqual(len(set(units)), len(units))
                self.assertCountEqual(units, expected)
                if len(per_request) == 1:
                    self.assertEqual(units, expected)
            total += len(units)
        self.assertEqual(total, 180)

    def test_swept_parameters_are_the_bodys_top_level_defaults(self):
        """``klt sim`` refuses a ``corners.params`` name no top-level
        ``.param`` declares. Each body declares both exactly once, at the
        nominal supply and its request's first swept rate, and its header
        states the grid its request sweeps."""
        files = gen.generate_all()
        for slug in gen.BENCHES:
            tb = tb_mod.load(SIM_DIR / slug)
            for stem in self.STEMS[slug]:
                with self.subTest(request=stem):
                    request = json.loads(files[gen.REQUESTS_DIR / f"{stem}.json"])
                    body = files[gen.BODIES_DIR / f"{stem}.spice"]
                    lines = body.splitlines()
                    first_rate = request["corners"]["params"]["rate_val"][0]
                    for name, default in (
                        ("vdd_val", tb.nominal_supply_v),
                        ("rate_val", first_rate),
                    ):
                        declared = [
                            line for line in lines if line.startswith(f".param {name}=")
                        ]
                        self.assertEqual(declared, [f".param {name}={default!r}"])
                    self.assertEqual(
                        _body_defaults(body), (tb.nominal_supply_v, first_rate)
                    )
                    self.assertFalse(
                        [line for line in lines if line.startswith(".param temp_c=")]
                    )
                    self.assertIn(f"= {len(_units(request))} units", body)

    def test_builder_called_once_per_request_with_its_analysis(self):
        """One shared-builder call per request: the eye bench's one line,
        then each mask rate's own window, as the batch backend's parser
        splits them."""
        expected = []
        for slug in gen.BENCHES:
            tb = tb_mod.load(SIM_DIR / slug)
            rates = tb.rates_mbps if tb.analyses_by_rate else tb.rates_mbps[:1]
            expected += [
                batch_mod._parse_analysis(tb, tb.analyses_for_rate(rate))
                for rate in rates
            ]
        with mock.patch.object(
            gen, "build_mc_request", wraps=batch_mod.build_mc_request
        ) as spy:
            files = gen.generate_all()
        self.assertEqual(len(files), 6)
        self.assertEqual(spy.call_count, 3)
        self.assertEqual(
            [call.kwargs["analysis"] for call in spy.call_args_list], expected
        )

    def test_per_rate_windows_split_a_bench_into_one_request_per_rate(self):
        """A bench whose rates select different transient windows gets one
        request per rate: each sends its own window, sweeps the three rails
        at that rate alone, and defaults its body to that rate."""
        tb = tb_mod.load(SIM_DIR / self.EYE)
        tb.analyses_by_rate = {
            742.5: "tran 10e-12 61e-9 0 20e-12",
            270.0: "tran 10e-12 240e-9 0 20e-12",
        }
        files, pairs = _generate_for(self.EYE, tb)
        self.assertEqual(
            [path.name for path in files],
            [
                "cml-driver-eye_742.5mbps.json",
                "cml-driver-eye_742.5mbps.spice",
                "cml-driver-eye_270mbps.json",
                "cml-driver-eye_270mbps.spice",
            ],
        )
        supplies = corners_mod.supply_points(tb.nominal_supply_v, tb.supply_tolerance)
        for rate, (body, request) in zip(tb.rates_mbps, pairs, strict=True):
            with self.subTest(rate=rate):
                self.assertEqual(request["analysis"], _rates_analysis(tb, rate))
                self.assertEqual(
                    request["corners"]["params"],
                    {"vdd_val": supplies, "rate_val": [rate] * len(supplies)},
                )
                self.assertEqual(_body_defaults(body), (tb.nominal_supply_v, rate))
        self.assertCountEqual(
            [unit for _body, request in pairs for unit in _units(request)],
            _harness_points(tb),
        )

    def test_bench_without_per_rate_windows_sweeps_its_rates_in_one_request(self):
        """The inverse: with the mask bench's per-rate windows removed, its
        whole grid is one request over one body, in harness order."""
        tb = tb_mod.load(SIM_DIR / self.MASK)
        tb.analyses_by_rate = {}
        files, pairs = _generate_for(self.MASK, tb)
        self.assertEqual(
            [path.name for path in files],
            ["cml-driver-eye-mask.json", "cml-driver-eye-mask.spice"],
        )
        ((_body, request),) = pairs
        self.assertEqual(request["analysis"], _rates_analysis(tb, tb.rates_mbps[0]))
        self.assertEqual(_units(request), _harness_points(tb))


class GradedLimitsTests(unittest.TestCase):
    """Issue #847: a request's measurements carry the ``limits`` of their
    source bench's ``checks`` entries -- the same per-point ``min``/``max``
    ``harness.klt_envelope.tag_measurements`` puts on the item 5 envelopes
    and the per-point batch path -- so ``klt sim``, and so each ``klt pex``
    leg, grades a completed measurement outside its window as a failed limit
    instead of reporting it as a pass.

    The generator used to call the translator alone, which renders every
    measurement ungraded: a post-layout ``swing_c0`` above DR-0002's
    ratified 600 mV ceiling came back ``pass`` with exit 0 (the issue's
    one-corner 65 ohm negative control)."""

    EYE = "cml-driver-eye"
    MASK = "cml-driver-eye-mask"

    #: How many measurements each bench bounds: the eye bench's 30 ``min``/
    #: ``max`` checks and the mask bench's three ``eyemask_margin_*``.
    LIMITED = {EYE: 30, MASK: 3}
    #: How many requests each bench has: the eye bench's whole grid in one,
    #: the mask bench one per rate.
    REQUESTS = {EYE: 1, MASK: 2}

    def test_every_bench_bound_is_a_limit_in_every_committed_request(self):
        """Each bench's requests, as committed: every ``checks`` entry
        with a ``min`` or a ``max`` is its measurement's ``limits`` exactly,
        nothing else carries one, and the regenerated set is what is on
        disk."""
        files = gen.generate_all()
        for slug in gen.BENCHES:
            tb = tb_mod.load(SIM_DIR / slug)
            bounded = {
                name: envelope_mod.limits_of(check)
                for name, check in tb.checks.items()
                if envelope_mod.limits_of(check) is not None
            }
            self.assertEqual(len(bounded), self.LIMITED[slug], slug)
            requests = [
                (path, text)
                for path, text in files.items()
                if path.suffix == ".json" and _of_bench(path, slug)
            ]
            self.assertEqual(len(requests), self.REQUESTS[slug], slug)
            for path, text in requests:
                self.assertEqual(path.read_text(), text, path.name)
                measurements = json.loads(text)["measurements"]
                self.assertEqual(len(measurements), len(tb.measure), path.name)
                self.assertEqual(
                    {m["name"]: m["limits"] for m in measurements if "limits" in m},
                    bounded,
                    path.name,
                )

    def test_limits_are_added_to_the_translation_and_nothing_else(self):
        """The graded entries are the node-rewritten translation with
        ``limits`` added and nothing else: the same names in the same order
        and the same ``spice``/``expr`` form, the wrapper rewrite still
        holding on a bounded row-8 probe, and no ``spec_row`` (those grade an
        item 5 envelope, not a pex leg). The ungraded side is the shared
        translator called directly with the generator's own rewrites: since
        issue #871 the generator offers no ungraded helper, so this is also
        the one place pinning that its combined helper passes exactly
        ``NODE_REWRITES`` through."""
        for slug in gen.BENCHES:
            tb = tb_mod.load(SIM_DIR / slug)
            with self.subTest(slug=slug):
                plain = envelope_mod.translate_measurements(
                    tb, node_rewrites=gen.NODE_REWRITES
                )
                graded = gen._graded_measurements(tb)
                self.assertEqual(
                    [entry["name"] for entry in graded],
                    [entry["name"] for entry in plain],
                )
                for plain_entry, graded_entry in zip(plain, graded):
                    self.assertEqual(
                        {
                            key: value
                            for key, value in graded_entry.items()
                            if key != "limits"
                        },
                        plain_entry,
                        graded_entry["name"],
                    )
                    self.assertNotIn("spec_row", graded_entry, graded_entry["name"])
        eye = {
            entry["name"]: entry
            for entry in gen._graded_measurements(tb_mod.load(SIM_DIR / self.EYE))
        }
        self.assertEqual(
            eye["swing_c0"],
            {
                "name": "swing_c0",
                "expr": "vecmax(v(outp_c0)*v(winc))-vecmin(v(outp_c0)+10*(1-v(winc)))",
                "limits": {"min": 0.4, "max": 0.6},
            },
        )
        self.assertEqual(
            eye["vds_tail_max"]["expr"], "vecmax(v(xvhi.xcore.tail)*v(win))"
        )
        self.assertEqual(eye["vds_tail_max"]["limits"], {"max": 3.63})
        self.assertEqual(
            eye["dj_ui_c0"]["spice"],
            ".meas tran dj_ui_c0 PARAM='(max(max(spa_c0-spa_in,spb_c0-spb_in),0)"
            "-min(min(spa_c0-spa_in,spb_c0-spb_in),0))/ui_ref'",
        )
        self.assertEqual(eye["dj_ui_c0"]["limits"], {"max": 0.15})

    def test_diagnostic_and_grid_level_checks_stay_ungraded(self):
        """``ui_ref``'s ``min_spread_pct`` compares corners with each other
        and has no per-unit meaning; the diagnostic measures declare no check
        at all. Neither takes a limit: both are reported only, their meaning
        on the pex legs unchanged."""
        eye = {
            entry["name"]: entry
            for entry in gen._graded_measurements(tb_mod.load(SIM_DIR / self.EYE))
        }
        for name in (
            "ui_ref",
            "spa_in",
            "trise_c0",
            "vpp_c0",
            "swing_avcclo",
            "vcm_avcchi",
            "swing_dc",
            "ioff_dc",
            "icell_dc",
            "ro_leg",
        ):
            self.assertNotIn("limits", eye[name], name)
        mask = {
            entry["name"]: entry
            for entry in gen._graded_measurements(tb_mod.load(SIM_DIR / self.MASK))
        }
        for name in ("ui_ref", "height_c0_0", "eyeh_max_c0"):
            self.assertNotIn("limits", mask[name], name)
        self.assertEqual(mask["eyemask_margin_c2"]["limits"], {"min": 0.2})

    def test_check_naming_no_measurement_fails_generation_before_writing(self):
        """A ``checks`` entry that names no translated measurement would
        silently drop a bound from every request, so the shared tagger
        refuses it; the generator surfaces that as its own ``SystemExit``,
        naming the bench and the check, before any file is written."""
        tb = tb_mod.load(SIM_DIR / self.EYE)
        tb.checks = {**tb.checks, "no_such_measure": {"max": 1.0}}
        out_dir = make_temp_dir(self) / "requests"
        out_dir.mkdir()
        with _patched_loader(self.EYE, tb), mock.patch.multiple(
            gen,
            BENCHES=(self.MASK, self.EYE),
            REPO_ROOT=out_dir.parent,
            REQUESTS_DIR=out_dir,
            BODIES_DIR=out_dir / "bodies",
        ), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                gen.main([])
        self.assertIn(self.EYE, str(ctx.exception))
        self.assertIn("no_such_measure", str(ctx.exception))
        self.assertEqual(list(out_dir.iterdir()), [])

    def test_check_mode_fails_on_a_committed_request_that_lost_a_limit(self):
        """``--check`` (the lint's freshness gate) reports a committed
        request stripped of its limits as stale, so the bounds cannot be
        hand-removed without a regeneration."""
        committed = {
            path for path, text in gen.generate_all().items() if path.suffix == ".json"
        }
        real_read_text = Path.read_text

        def read_text(self, *args, **kwargs):
            text = real_read_text(self, *args, **kwargs)
            if self in committed:
                request = json.loads(text)
                for measurement in request["measurements"]:
                    measurement.pop("limits", None)
                return json.dumps(request, indent=2) + "\n"
            return text

        with mock.patch.object(Path, "read_text", autospec=True, side_effect=read_text):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                status = gen.main(["--check"])
        self.assertEqual(status, 1)
        self.assertEqual(out.getvalue().count("STALE:"), len(committed))


class RealManifestSmokeTests(unittest.TestCase):
    """The guards reject nothing in today's bench manifests: both benches
    still translate, with every declared measurement present exactly once
    under its own name (issue #382 verified no measurement mixes forms), and
    each rate still selects exactly one analysis through the shared parser."""

    def test_both_benches_translate_every_measure(self):
        for slug in gen.BENCHES:
            with self.subTest(slug=slug):
                tb = tb_mod.load(SIM_DIR / slug)
                entries = gen._graded_measurements(tb)
                self.assertEqual(
                    sorted(entry["name"] for entry in entries),
                    sorted(tb.measure),
                )

    def test_every_request_sends_its_rates_own_single_analysis(self):
        for slug in gen.BENCHES:
            tb = tb_mod.load(SIM_DIR / slug)
            for rate in tb.rates_mbps:
                with self.subTest(slug=slug, rate=rate):
                    request = gen._build_request(
                        tb,
                        corners_mod.resolve_grid(tb, rates_mbps=[rate]),
                        UNIT_BODY,
                        [],
                    )
                    self.assertEqual(request["analysis"], _rates_analysis(tb, rate))


if __name__ == "__main__":
    unittest.main()
