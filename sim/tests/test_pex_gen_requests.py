"""PEX request measurement-translation tests -- no PDK, no ngspice required.

    python3 -m unittest sim.tests.test_pex_gen_requests -v

Pins ``sim/pex/gen_requests.py::_graded_measurements``'s emission
contract (issue #382): raw ``.meas`` cards first, ``PARAM`` cards after the
raw cards they read, ``expr`` entries in dependency-respecting order, the
``xvhi.tail`` -> ``xvhi.xcore.tail`` wrapper-node rewrite holding for every
emitted form that can carry a node reference, and the rejection of a
measurement whose dependencies span both a ``.meas`` card result and an
expression result -- readable in neither ``klt sim`` form (the issue #371
fixture finding). The generated files are not committed (issue #979), so
no older copy exists to compare a translator regression against; these tests
pin the semantics directly, on synthetic benches shaped like the real
manifests' raw TRIG/TARG cards, PARAM formulas and expr chains. Also pins
the analysis a request sends (issue #530): it is the one line the request's
rate selects, split by the batch backend's parser, and a bench that selects
two lines is refused by name before any file is written. And the process
corners (issue #627): resolved with the rest of its grid, and that
one grid feeding both outputs -- a body's header count is the length
of the list its request serializes -- while the resolver's default,
ordering, deduplication and unknown-name error reach the generated set
unchanged. And the swept form (issue #838): one request over one body per
bench, sweeping supply and rate with a zipped ``corners.params`` axis --
one per rate for a bench with per-rate transient windows -- covering the
harness's mandated grid exactly once, each request naming its own body,
carrying its rates' analysis and sending each named corner's own ordered
model sections (issue #1938). And the option block (issue #694): prepared
per bench -- the shared option builder's lines with the manifest's own
``reltol`` settings removed, and only those: a setting sharing a card with
one keeps its place (issue #1939) -- and handed to every body's renderer,
which reads no options itself. And the DUT adapter block (issue #739):
prepared after the DUT header is validated, and handed to every body's
renderer, which renders no wrapper itself. And the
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
by name. And the wrapper (issue #695): a body that lost its ``vvdd_rail``
card, or carries it twice, fails the structural checks by name, and the block
each body inlines is the shared renderer's four cards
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
from _harness_fixtures import grid_of, make_temp_dir  # noqa: E402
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


class AnalysisSelectionTests(unittest.TestCase):
    """Issue #530: a request's analysis is the one line its rate selects,
    split by the batch backend's parser (``harness.request_inputs._parse_analysis``).

    The generator used to keep ``analyses_for_rate(rate)[0]`` and drop the
    rest, so a bench edit that the batch backend rejects by name reached the
    pex requests as a silently dropped analysis, which nothing downstream
    noticed.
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

    def test_two_analysis_bench_is_rejected_by_name_before_writing(self):
        tb = self._eye_bench_with_appended_op()
        self.assertEqual(len(tb.analyses), 2)
        message = _assert_rejected_before_writing(self, tb, SystemExit)
        self.assertIn(self.EYE, message)
        self.assertIn("exactly one analysis", message)

    def test_check_mode_rejects_the_same_bench(self):
        """``--check`` (CI's structural check, ``.github/scripts/lint.sh``)
        refuses it too: with the second analysis dropped it used to PASS on
        this bench."""
        tb = self._eye_bench_with_appended_op()
        with _patched_loader(self.EYE, tb), contextlib.redirect_stdout(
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
        """Check models, key order, batch settings and SPICE tolerance
        for each generated pair so a single bad rate fails by filename."""
        misleading_env = {
            "GF180_PDK_PATH": "/tmp/wrong-pdk/gf180mcuC",
            "PDK_ROOT": "/tmp/wrong-pdk",
            "PDK": "gf180mcuC",
        }
        with mock.patch.dict(os.environ, misleading_env), mock.patch.object(
            pdk_mod, "find_pdk", side_effect=AssertionError("must stay offline")
        ):
            generated = gen.generate_all()
        requests = {
            path: json.loads(text)
            for path, text in generated.items()
            if path.suffix == ".json"
        }
        self.assertEqual(len(requests), 3)
        for path, request in requests.items():
            with self.subTest(path.name):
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
                self.assertEqual(
                    list(request["models"]), ["pdk", "lib", "param_file"]
                )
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
                self.assertEqual(
                    list(request["options"]),
                    ["timeout_s", "keep_artifacts", "ngspice_init"],
                )
                self.assertEqual(
                    list(request["batch"].items()),
                    [
                        ("capacity_wait_s", batch_mod.CAPACITY_WAIT_S),
                        ("max_units_per_job", 11),
                    ],
                )
                body_path = path.parent / request["netlist"]
                self.assertEqual(body_path.stem, path.stem)
                body = generated[body_path]
                self.assertTrue(
                    body.startswith(f"* {path.stem} -- "),
                    f"{body_path.name} header must match its filename",
                )
                self.assertEqual(
                    [
                        line for line in _emitted_options(body)
                        if re.search(r"\breltol\s*=", line, re.IGNORECASE)
                    ],
                    [".options reltol=1e-3"],
                )
        eye = requests[gen.REQUESTS_DIR / "cml-driver-eye.json"]
        self.assertEqual(eye["corners"]["temperature_c"], [-40.0, 27.0, 125.0])


class FragmentReadTests(unittest.TestCase):
    """Issue #587 / issue #689: a bench's netlist fragment is read by the
    shared loader, which validates it, and that validated text -- never a
    later read -- is what every body of the bench is rendered from.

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

    def test_bodies_carry_the_validated_text_not_a_later_read(self):
        """Issue #689: a forbidden directive a later read of a fragment would
        return -- an edit landing after the loader's validation read -- never
        reaches a body. Every read of a fragment beyond the first returns the
        fragment with ``.end`` appended, text the loader would reject but the
        generator's structural checks would accept, and every generated file
        and no generated file may carry it."""
        fragments = {tb_mod.load(SIM_DIR / slug).netlist for slug in gen.BENCHES}
        validated_reads: list[Path] = []
        real_read_text, real_read_bytes = Path.read_text, Path.read_bytes

        def edited_after_first_read(path, data, edit):
            if path in fragments:
                if path in validated_reads:
                    return data + edit
                validated_reads.append(path)
            return data

        def read_text(self, *args, **kwargs):
            text = real_read_text(self, *args, **kwargs)
            return edited_after_first_read(self, text, "\n.end\n")

        def read_bytes(self):
            return edited_after_first_read(self, real_read_bytes(self), b"\n.end\n")

        with (
            mock.patch.object(Path, "read_text", autospec=True, side_effect=read_text),
            mock.patch.object(Path, "read_bytes", autospec=True, side_effect=read_bytes),
        ):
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
            with self.assertRaises(SystemExit) as cli:
                gen.main(["--check"])
            self.assertEqual(str(cli.exception), str(ctx.exception))
        self.assertIn(str(fragment), str(ctx.exception))
        self.assertIn("netlist fragments must not contain", str(ctx.exception))
        self.assertIn(f"line {lineno}: .end", str(ctx.exception))

    def test_renderer_inlines_the_loaded_bench_fragment(self):
        """The bench's stored text renders with one trailing newline even
        when its netlist path does not exist."""
        tb = tb_mod.load(SIM_DIR / "cml-driver-eye")
        tb.netlist = Path("/nonexistent/fragment.spice")
        tb.netlist_text = "X1 in out 0 0 nch W=1 L=0.15\n\n\n"
        body = gen._compose_body(
            tb,
            corners_mod.resolve_grid(tb),
            "gf180_tmds_pad_ring_assembly.spice",
            "unit-stem",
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


def _assert_rejected_before_writing(
    case: unittest.TestCase, eye: tb_mod.Testbench, error: type[BaseException]
) -> str:
    """Return the rejection message after checking for partial writes.

    Generate both slices of the real mask bench first so the empty directory
    check catches a generator that writes each slice as it goes.
    """
    out_dir = make_temp_dir(case)
    with _patched_loader(eye.name, eye), mock.patch.multiple(
        gen, BENCHES=("cml-driver-eye-mask", eye.name), REQUESTS_DIR=out_dir
    ), contextlib.redirect_stdout(io.StringIO()):
        with case.assertRaises(error) as ctx:
            gen.main([])
    case.assertEqual(list(out_dir.iterdir()), [])
    return str(ctx.exception)


def _of_bench(path: Path, slug: str) -> bool:
    """Whether a generated file belongs to the ``slug`` bench: its stem is
    the bench's slug, or that slug and a ``_<rate>mbps`` slice suffix. A
    plain prefix test would hand ``cml-driver-eye`` the mask bench's files."""
    return path.stem == slug or path.stem.startswith(f"{slug}_")


def _generate_for(slug: str, tb: tb_mod.Testbench):
    """``generate_all`` for the ``slug`` bench alone, ``tb`` standing in for
    it: every file that generation produces, in generation order, and each
    request as a ``(body text, parsed request)`` pair. Nothing is filtered
    out afterwards, so a file the bench should not produce reaches the
    caller's assertions."""
    with _patched_loader(slug, tb), mock.patch.object(gen, "BENCHES", (slug,)):
        files = gen.generate_all()
    pairs = []
    for path, text in files.items():
        if path.suffix == ".json":
            request = json.loads(text)
            pairs.append((files[gen.REQUESTS_DIR / request["netlist"]], request))
    return files, pairs


class CornerResolutionTests(unittest.TestCase):
    """Issue #627: a request's process corners are resolved with the rest
    of its grid, and that one grid feeds both outputs -- its corner count
    is the SPICE header's, and the shared request builder serializes the
    same list.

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

    #: (label, declared names). The bench's set name, its explicit
    #: members, an empty selection (the resolver's default) and a repeated
    #: one (deduplicated, declared order kept) all resolve to the bench's own
    #: list.
    DEFAULT_EQUIVALENT = (
        ("set name", ("mos",)),
        ("explicit members", ("tt", "ff", "ss", "fs", "sf")),
        ("empty selection", ()),
        ("repeated names", ("mos", "tt", "mos")),
    )
    #: Selections that resolve to something other than the bench's own list: a
    #: subset, a declared order that is neither sorted nor the set's own,
    #: and a set adding passive skews.
    OTHER_SELECTIONS = (
        ("subset", ("ss", "tt")),
        ("declared order kept", ("ss", "ff")),
        ("full set", ("full",)),
    )

    def test_body_header_counts_the_grid_it_is_given(self):
        """The renderer never interprets the manifest: it counts the grid its
        caller resolved."""
        tb = tb_mod.load(SIM_DIR / self.EYE)
        grid = corners_mod.resolve_grid(tb, corners=["ss", "tt"])
        with mock.patch.object(
            gen, "resolve_envelope_grid", side_effect=AssertionError("renderer resolved a grid")
        ):
            body = gen._compose_body(
                tb,
                grid,
                "gf180_tmds_pad_ring_assembly.spice",
                "unit-stem",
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
            "resolve_envelope_grid",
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
        """For whatever a bench declares, it generates the two files a
        default ``generate_all()`` gives it and no others, and the header
        count and the request's corner list both equal what
        ``resolve_corners`` makes of it.

        An empty selection takes the resolver's default and a repeated one
        is deduplicated: like the set name and its explicit members, they
        resolve to the bench's own list, so both files match the default
        ones byte for byte."""
        default = gen.generate_all()
        eye_paths = {path for path in default if _of_bench(path, self.EYE)}
        self.assertEqual(len(eye_paths), 2)
        for label, selection in self.DEFAULT_EQUIVALENT + self.OTHER_SELECTIONS:
            with self.subTest(selection=label):
                expected = [
                    corner.name
                    for corner in corners_mod.resolve_corners(list(selection))
                ]
                tb = tb_mod.load(SIM_DIR / self.EYE)
                tb.corners = selection
                files, pairs = _generate_for(self.EYE, tb)
                self.assertEqual(set(files), eye_paths)
                self.assertEqual(len(pairs), 1)
                for body, request in pairs:
                    stem = request["netlist"]
                    self.assertEqual(
                        [corner["name"] for corner in request["corners"]["process"]],
                        expected,
                        stem,
                    )
                    self.assertEqual(_header_corner_count(body), len(expected), stem)
                if (label, selection) in self.DEFAULT_EQUIVALENT:
                    for path in sorted(eye_paths):
                        self.assertEqual(default[path], files[path], path.name)

    def test_unknown_corner_name_is_the_resolvers_error_before_writing(self):
        """The resolver's ``KeyError`` surfaces unwrapped."""
        tb = tb_mod.load(SIM_DIR / self.EYE)
        tb.corners = ("tt", "no_such_corner")
        message = _assert_rejected_before_writing(self, tb, KeyError)
        with self.assertRaises(KeyError) as oracle:
            corners_mod.resolve_corners(["tt", "no_such_corner"])
        self.assertEqual(message, str(oracle.exception))
        self.assertIn("'no_such_corner'", message)


def _emitted_options(body: str) -> list[str]:
    """Every ``.options`` line a body carries, in order."""
    return [
        line for line in body.splitlines() if line.lower().startswith(".options")
    ]


class OptionPreparationTests(unittest.TestCase):
    """Issue #694: a bench's option lines -- the shared option builder's
    rendering of its manifest options and transient tolerances with the
    manifest's own ``reltol`` settings removed -- are prepared per bench
    and handed to the renderer of every body of that bench, which reads no
    options itself.

    The renderer used to walk the loaded bench's options and tolerances for
    every body (12 preparations across ``generate_all``, 6 per bench), so
    each one repeated the same normalization, formatting and filtering
    for lines that depend on the bench alone. The shared builder, the
    option order and the PEX ``reltol`` override are unchanged.

    Issue #1939: the removal is of the ``reltol`` option, not of the card
    that names it. The filter used to drop any card starting with
    ``.options reltol``, so a manifest entry ``reltol=1e-5 method=gear``
    lost its integration method in every body (ngspice ran trapezoidal where
    the harness records Gear) and ``method=gear reltol=1e-5`` kept a second
    tolerance. The entry is now scanned by the harness's own option scan.
    """

    EYE = "cml-driver-eye"
    MASK = "cml-driver-eye-mask"

    #: One manifest ``options`` entry, the card every body carries for it
    #: (``None``: no card at all) and the integration method the harness
    #: reads from the entry.
    SHARED_CARDS = (
        # Either order of the two settings on one card.
        ("reltol=1e-5 method=gear", ".options method=gear", "gear"),
        ("method=gear reltol=1e-5", ".options method=gear", "gear"),
        # A quoted value, spaces around ``=`` and a comma between options.
        ('RelTol = 1e-5, Method = "GEAR"', '.options Method = "GEAR"', "gear"),
        # A commented-out method selects nothing, and the card left with no
        # option is not emitted.
        ("reltol=1e-5 ; method=gear", None, ""),
        # Neighboring settings keep their card order on either side.
        ("gmin=1e-13 reltol=1e-5", ".options gmin=1e-13", ""),
        ("gmin=1e-13 reltol=1e-5 method=gear", ".options gmin=1e-13 method=gear", "gear"),
        # A card naming no ``reltol`` is emitted exactly as written.
        (
            "gmin = 1e-13 ,  Method=Gear ; damped",
            ".options gmin = 1e-13 ,  Method=Gear ; damped",
            "gear",
        ),
        # Issue #2242: ``$`` starts a comment only at the start of the entry
        # or after whitespace or a comma. An attached one is part of its word.
        ("reltol=1e-5$ method=gear", ".options method=gear", "gear"),
        ('reltol="1e-5"$ method=gear', ".options method=gear", "gear"),
        ("reltol=1e-5 $ method=gear", None, ""),
        ("reltol=1e-5,$ method=gear", None, ""),
        ("reltol=1e-5\t$ method=gear", None, ""),
        ("reltol=1e-5 method=gear$note", ".options method=gear$note", ""),
        ("reltol=1e-5 method=gear $note", ".options method=gear", "gear"),
        ("method=gear$note", ".options method=gear$note", ""),
        ("method=gear $note", ".options method=gear $note", "gear"),
        # A quoted value is one word, whatever spaces or markers it holds.
        ('reltol="1e-5 $ ; // x" method=gear', ".options method=gear", "gear"),
        (
            "reltol='2 * 500n' gmin=1e-13$ method=gear",
            ".options gmin=1e-13$ method=gear",
            "gear",
        ),
        ("reltol='2 * 500n' gmin=1e-13 $ method=gear", ".options gmin=1e-13", ""),
    )

    def _bodies_with_options(self, slug: str, options: tuple[str, ...]):
        """The ``slug`` bench loaded with ``options`` as its manifest
        options, and each body generated from it as ``(name, option lines)``."""
        tb = tb_mod.load(SIM_DIR / slug)
        tb.options = options
        _files, pairs = _generate_for(slug, tb)
        return tb, [
            (request["netlist"], _emitted_options(body)) for body, request in pairs
        ]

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
                given,
                _wrapper_lines(),
            )
        self.assertEqual(
            _emitted_options(body), [*given, f".options reltol={gen.PEX_RELTOL}"]
        )

    def test_pex_override_does_not_mask_an_invalid_manifest_reltol(self):
        sim_dir = make_temp_dir(self)
        bench = sim_dir / self.EYE / "testbench"
        shutil.copytree(SIM_DIR / self.EYE / "testbench", bench)
        manifest = bench / tb_mod.MANIFEST_NAME
        data = json.loads(manifest.read_text())
        data["transient"]["reltol"] = True
        manifest.write_text(json.dumps(data))

        out_dir = sim_dir / "requests"
        with mock.patch.multiple(gen, BENCHES=(self.EYE,), SIM_DIR=sim_dir):
            for flags in ((), ("--check",)):
                with self.subTest(flags=flags):
                    with self.assertRaises(SystemExit) as ctx:
                        gen.main([*flags, "--outdir", str(out_dir)])
                    self.assertIn(f"{manifest}: 'transient.reltol'", str(ctx.exception))
                    self.assertFalse(out_dir.exists())

    def test_explicit_options_and_manifest_reltol_flow_through_to_every_body(self):
        """A bench declaring manifest options and its own ``reltol``: every
        body carries the explicit option verbatim and first, the tolerances
        the shared builder renders, and the PEX ``reltol`` in place of the
        manifest's -- and the two harness-level entries it consumes
        (``NoInit = 0`` keeps the node table, so no ``noinit`` line;
        ``REFTRACE = 1`` is never a directive) reach no body. The mask
        bench, so both of its per-rate bodies are checked."""
        tb = tb_mod.load(SIM_DIR / self.MASK)
        tb.options = ("method=gear", "NoInit = 0", "REFTRACE = 1")
        tb.transient = {**tb.transient, "reltol": 4e-4}
        _files, pairs = _generate_for(self.MASK, tb)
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

    def test_a_quoted_transient_reltol_leaves_nothing_in_any_body(self):
        """A ``transient.reltol`` string is emitted as ``reltol='2 * 500n'``.
        The whole value goes with the setting, so each body is the one the
        shipped manifest gives (issue #2242)."""
        for slug in (self.EYE, self.MASK):
            _tb, plain = self._bodies_with_options(slug, ())
            tb = tb_mod.load(SIM_DIR / slug)
            tb.transient = {**tb.transient, "reltol": "2 * 500n"}
            _files, pairs = _generate_for(slug, tb)
            with self.subTest(bench=slug):
                self.assertEqual(
                    [(req["netlist"], _emitted_options(body)) for body, req in pairs],
                    plain,
                )

    def test_a_setting_sharing_a_card_with_reltol_reaches_every_body(self):
        """Issue #1939: each entry of ``SHARED_CARDS`` adds exactly its own
        card, less the ``reltol`` setting, ahead of the lines the bench
        emits without it -- on the eye body and both mask rates. The PEX
        tolerance stays the only one a body assigns, and the harness's
        method reader selects the same method from the emitted cards as
        from the manifest entry."""
        bodies = 0
        for slug in (self.EYE, self.MASK):
            _plain_tb, plain = self._bodies_with_options(slug, ())
            for entry, card, method in self.SHARED_CARDS:
                tb, emitted = self._bodies_with_options(slug, (entry,))
                self.assertEqual(tb.effective_solver_method, method)
                self.assertEqual(len(emitted), len(plain))
                for (name, lines), (plain_name, plain_lines) in zip(emitted, plain):
                    with self.subTest(entry=entry, body=name):
                        bodies += 1
                        self.assertEqual(name, plain_name)
                        self.assertEqual(
                            lines, [*([card] if card else []), *plain_lines]
                        )
                        self.assertEqual(
                            [
                                line for line in lines
                                if re.search(r"\breltol\s*=", line, re.IGNORECASE)
                            ],
                            [f".options reltol={gen.PEX_RELTOL}"],
                        )
                        _named, emitted_method = tb_mod._manifest_method(
                            line.partition(" ")[2] for line in lines
                        )
                        self.assertEqual(emitted_method, method)
        self.assertEqual(bodies, 3 * len(self.SHARED_CARDS))


class AssemblyReadTests(unittest.TestCase):
    """The PEX assembly is a separate DUT from the one the eye manifests name."""

    HEADER = f".subckt {gen.DUT_SUBCKT} {' '.join(gen.EXPECTED_PINS)}"
    CLAMP = "D3 OUTP VDD diode_pd2nw_06v0 area=40p pj=120u"

    def setUp(self):
        root = make_temp_dir(self)
        self.dut = root / "assembly.spice"
        self.out = root / "requests"

    def _generate(self, *args):
        with mock.patch.object(gen, "DUT_FILE", self.dut), contextlib.redirect_stdout(io.StringIO()):
            return gen.main(["--outdir", str(self.out), *args])

    def _assert_rejected(self, source: str, problem: str):
        for args in (("--check",), ()):
            with self.subTest(args=args):
                with self.assertRaises(SystemExit) as ctx:
                    self._generate(*args)
                self.assertIn(source, str(ctx.exception))
                self.assertIn(problem, str(ctx.exception))
                self.assertFalse(self.out.exists())

    def test_wrapped_rails_generate_the_same_requests_and_bodies(self):
        self.dut.write_text(f"{self.HEADER}\n.ends\n")
        with mock.patch.object(gen, "DUT_FILE", self.dut):
            expected = gen.generate_all(self.out)

        wrapped = self.HEADER.replace(" VDD VSS", "\n+ VDD VSS")
        self.dut.write_text(f"{wrapped}\n.ends\n")
        self.assertEqual(self._generate("--check"), 0)
        self.assertFalse(self.out.exists())
        self.assertEqual(self._generate(), 0)
        for path, text in expected.items():
            self.assertEqual(path.read_bytes(), text.encode(), path.name)

    def test_bad_assembly_pins_and_stray_continuations_are_rejected_before_writing(self):
        extra = f".SUBCKT pins {gen.EXPECTED_PINS + ['TAIL']}"
        swapped = [*gen.EXPECTED_PINS[:-2], "VSS", "VDD"]
        for header, problem in (
            (f"{self.HEADER} TAIL", extra),
            (f"{self.HEADER}\n+ TAIL", extra),
            (f"{self.HEADER}\n* comment\n+ TAIL", extra),
            (self.HEADER.replace(" VDD VSS", "\n+ VSS VDD"), f".SUBCKT pins {swapped}"),
            (f"+ TAIL\n{self.HEADER}", "continuation line with no card to continue"),
        ):
            with self.subTest(header=header):
                self.dut.write_text(f"{header}\n.ends\n")
                self._assert_rejected(self.dut.name, problem)

    def test_bad_assembly_is_rejected_with_its_line_before_writing(self):
        # ngspice drops a lone CR, making D3 part of the comment.
        hidden = f"* VDD-side clamp\r{self.CLAMP}"
        library = '.LiBx "models.spice" tt'
        for card, problem in (
            (hidden, f"line 2: {hidden!r}"),
            (library, f"line 2: {library}"),
        ):
            with self.subTest(card=card):
                self.dut.write_bytes(f"{self.HEADER}\n{card}\n.ends\n".encode())
                self._assert_rejected(str(self.dut), problem)

    def test_crlf_assembly_with_subordinate_include_is_allowed(self):
        text = f'.include "sub.spice"\n{self.HEADER}\n* VDD-side clamp\n{self.CLAMP}\n.ends\n'
        self.dut.write_bytes(text.replace("\n", "\r\n").encode())
        with mock.patch.object(gen, "_dut_pins", wraps=gen._dut_pins) as pins:
            self.assertEqual(self._generate("--check"), 0)
            pins.assert_called_once_with(text)
        self.assertFalse(self.out.exists())
        self.assertEqual(self._generate(), 0)
        self.assertEqual(len(list(self.out.glob("*.json"))), 3)
        self.assertEqual(len(list((self.out / "bodies").glob("*.spice"))), 3)


class WrapperPreparationTests(unittest.TestCase):
    """Issue #739: the shared DUT adapter block is prepared after the DUT
    header's pin order is validated, and that one tuple is handed to every
    body's renderer, which renders no wrapper itself.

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

    def test_dut_pins_selects_first_matching_assembly_header(self):
        dut = f"""* .SUBCKT {gen.DUT_SUBCKT} commented
.SUBCKT another_cell foreign
.ends
  .SuBcKt {gen.DUT_SUBCKT.upper()} OutP   InN
.ends
.subckt {gen.DUT_SUBCKT} later
.ends
"""
        self.assertEqual(gen._dut_pins(dut), ["OutP", "InN"])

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
        include."""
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
                (".options noinit",),
                given,
            )
        lines = body.splitlines()
        include = lines.index('.include "gf180_tmds_pad_ring_assembly.spice"')
        self.assertEqual(lines[include + 1 : include + 1 + len(given)], list(given))


class FixedPathResolutionTests(unittest.TestCase):
    """Issue #638: each body's own include target is resolved beside the body
    and compared against the schematic DUT ``generate_all`` resolved before
    the bench loop, so a missing, wrong or duplicated swap point keeps
    failing generation with the same message.

    The include spelling used to be derived inside the loop and the checker
    re-resolved the DUT per body: 24 DUT + 12 body-directory resolutions for
    12 bodies."""

    def test_include_swap_point_faults_still_fail_generation(self):
        """The renderer is handed the shared spelling but emits a body whose
        single DUT include is missing, wrong or duplicated."""
        real_compose = gen._compose_body

        def without_include(*args):
            body = real_compose(*args)
            kept = [
                line for line in body.splitlines() if not line.startswith(".include ")
            ]
            return "\n".join(kept) + "\n"

        def wrong_include(*args):
            tb, grid, _dut_rel, *rest = args
            return real_compose(tb, grid, "elsewhere.spice", *rest)

        def extra_include(token):
            return lambda *args: real_compose(*args) + f'  {token} "pad-load.spice"\n'

        def swap_point(token):
            return lambda *args: real_compose(*args).replace("\n.include ", f"\n{token} ", 1)

        faults = (
            ("missing", without_include, "0 .include/.inc lines"),
            (
                "wrong",
                wrong_include,
                "include target elsewhere.spice does not resolve to"
                " gf180_tmds_pad_ring_assembly.spice",
            ),
            ("extra", extra_include(".include"), "2 .include/.inc lines"),
            ("abbreviated extra", extra_include(".InCl"), "2 .include/.inc lines"),
            ("BOM-prefixed extra", extra_include("\ufeff.incl"), "2 .include/.inc lines"),
            ("split extra", extra_include(".in\rc"), "carriage return outside a CRLF"),
            ("unsupported swap point", swap_point(".incl"), "expected .include or .inc"),
            ("BOM-prefixed swap point", swap_point("\ufeff.include"), "expected .include or .inc"),
        )
        for fault, compose, message in faults:
            with self.subTest(fault=fault), mock.patch.object(
                gen, "_compose_body", side_effect=compose
            ), self.assertRaisesRegex(SystemExit, re.escape(message)):
                gen.generate_all()

    def test_short_dut_include_and_commented_example_are_allowed(self):
        real_compose = gen._compose_body

        def short_include(*args):
            return real_compose(*args).replace(
                "\n.include ", '\n* .incl "example.spice"\n  .InC\t', 1
            )

        with mock.patch.object(gen, "_compose_body", side_effect=short_include):
            gen.generate_all()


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


def _units(request: dict) -> list[corners_mod.PvtPoint]:
    """A request's units as harness points, comparable with ``grid_of``'s,
    in ``klt sim``'s documented expansion order: process, then temperature,
    then the zipped ``corners.params`` row.

    A point carries its process as the harness's named corner, so a process
    entry stands for that corner only once its ``sections`` -- the ordered
    model sections the request actually sends -- are checked to be that
    corner's (issue #1938). Compared by name alone, a request sending
    another corner's diode section under ``ss`` still equals the grid. The
    check is the harness's ``corners.request_corners``, the reader
    ``run_envelope.py verify`` holds a saved request to (issue #2107); the
    expansion below stays this module's own."""
    corners = request["corners"]
    try:
        processes = corners_mod.request_corners(corners["process"])
        rows = corners_mod.request_param_rows(corners["params"], "vdd_val", "rate_val")
    except corners_mod.RequestCornerError as exc:
        raise AssertionError(f"request over {request['netlist']}: {exc}") from exc
    return [
        corners_mod.PvtPoint(corner=corner, temp_c=temp, vdd=vdd, rate_mbps=rate)
        for corner in processes
        for temp in corners["temperature_c"]
        for vdd, rate in rows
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

    #: The generated set: the eye bench's whole grid in one request, and the
    #: mask bench -- whose transient window differs by rate -- one per rate.
    STEMS = {
        EYE: ["cml-driver-eye"],
        MASK: ["cml-driver-eye-mask_742.5mbps", "cml-driver-eye-mask_270mbps"],
    }
    #: Each request's zipped axis: supply outer, rate inner.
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
        """Six files in all, request before body, in bench and rate order."""
        files = gen.generate_all()
        expected = []
        for slug in gen.BENCHES:
            for stem in self.STEMS[slug]:
                expected += [
                    gen.REQUESTS_DIR / f"{stem}.json",
                    (gen.REQUESTS_DIR / "bodies") / f"{stem}.spice",
                ]
        self.assertEqual(list(files), expected)

    def test_a_manifest_display_name_names_no_file(self):
        """Issue #1987: a pair's stem is its bench's experiment slug, never
        the manifest's optional ``name``.

        Keyed by the name, an eye bench named like the mask bench's 270 Mbps
        slice lost its whole request: the mask pair generated after it took
        its place in the returned dictionary, both having passed their
        checks, so generation succeeded with 90 of the 180 units gone. A
        name nothing else used kept all six files, but under names #230's
        command does not pass, each body citing a source directory that
        does not exist. Both benches are enabled in both cases: a collision
        takes two.

        The name is still the label on a body's fragment marker, and that
        is all it is: every request is the shipped set's byte for byte, and
        a body differs from its shipped copy in that one line alone."""
        shipped = gen.generate_all()
        pairs = [
            (
                slug,
                stem,
                gen.REQUESTS_DIR / f"{stem}.json",
                (gen.REQUESTS_DIR / "bodies") / f"{stem}.spice",
            )
            for slug in gen.BENCHES
            for stem in self.STEMS[slug]
        ]
        expected_paths = [path for *_, request, body in pairs for path in (request, body)]
        source = "* source bench : sim/{}/testbench (manifest + netlist fragment)"
        inlined = " netlist fragment, inlined verbatim --------------"
        marker = "* ---- {}" + inlined
        cases = (
            ("named like a mask slice", self.EYE, "cml-driver-eye-mask_270mbps"),
            ("renamed mask", self.MASK, "eye-mask"),
        )
        for label, renamed, name in cases:
            with self.subTest(case=label):
                tb = tb_mod.load(SIM_DIR / renamed)
                self.assertEqual((tb.name, tb.experiment), (renamed, renamed))
                tb.name = name
                with _patched_loader(renamed, tb):
                    files = gen.generate_all()
                self.assertEqual(list(files), expected_paths)
                units = 0
                for slug, stem, request_path, body_path in pairs:
                    shown = name if slug == renamed else slug
                    self.assertEqual(files[request_path], shipped[request_path], stem)
                    request = json.loads(files[request_path])
                    self.assertEqual(request["netlist"], f"bodies/{stem}.spice")
                    self.assertEqual(request["corners"]["params"], self.PARAMS[stem])
                    units += len(_units(request))
                    body = files[body_path]
                    lines = body.splitlines()
                    self.assertTrue(lines[0].startswith(f"* {stem} -- "), lines[0])
                    self.assertEqual(
                        [line for line in lines if line.startswith("* source bench")],
                        [source.format(slug)],
                    )
                    self.assertEqual(
                        [line for line in lines if line.endswith(inlined)],
                        [marker.format(shown)],
                    )
                    self.assertEqual(
                        body,
                        shipped[body_path].replace(
                            marker.format(slug), marker.format(shown)
                        ),
                        stem,
                    )
                self.assertEqual(units, 180)

    def test_colliding_rate_suffixes_are_rejected_before_writing(self):
        """Both 270 and 270.0001 format as 270 in a per-rate filename."""
        tb = tb_mod.load(SIM_DIR / self.MASK)
        tb.rates_mbps += (270.0001,)
        with _patched_loader(self.MASK, tb):
            for flags in ([], ["--check"]):
                with self.subTest(flags=flags):
                    out_dir = make_temp_dir(self)
                    with self.assertRaises(SystemExit) as ctx:
                        gen.main(["--outdir", str(out_dir), *flags])
                    message = str(ctx.exception)
                    self.assertIn("cml-driver-eye-mask_270mbps.json", message)
                    self.assertIn("270.0001", message)
                    self.assertEqual(list(out_dir.iterdir()), [])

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

    def test_request_naming_another_bench_body_fails_before_writing(self):
        build_request = gen._build_request
        expected = "bodies/cml-driver-eye-mask_742.5mbps.spice"
        wrong = "bodies/cml-driver-eye.spice"

        def misdirect(tb, grid, body_rel, measurements):
            request = build_request(tb, grid, body_rel, measurements)
            if body_rel == expected:
                request["netlist"] = wrong
            return request

        with mock.patch.object(gen, "_build_request", misdirect):
            for flags in ([], ["--check"]):
                with self.subTest(flags=flags):
                    out_dir = make_temp_dir(self) / "run"
                    with self.assertRaises(SystemExit) as ctx:
                        gen.main([*flags, "--outdir", str(out_dir)])
                    self.assertIn(expected, str(ctx.exception))
                    self.assertIn(wrong, str(ctx.exception))
                    self.assertFalse(out_dir.exists())

    def test_requests_cover_the_mandated_grid_exactly_once(self):
        """Each bench's requests expand to its harness grid, every point
        once: 90 units per bench, 180 in all -- what the 12 per-point
        requests covered. A whole-grid request also expands in the harness's
        own order. Each request sends the one analysis the manifest selects
        for every rate it sweeps (issue #530) and, under each process name,
        that harness corner's model sections (issue #1938); its body's header
        states the number of units it expands to."""
        files = gen.generate_all()
        total = 0
        for slug in gen.BENCHES:
            tb = tb_mod.load(SIM_DIR / slug)
            expected = grid_of(tb)
            units = []
            for stem in self.STEMS[slug]:
                request = json.loads(files[gen.REQUESTS_DIR / f"{stem}.json"])
                for rate in sorted(set(request["corners"]["params"]["rate_val"])):
                    with self.subTest(request=stem, rate=rate):
                        self.assertEqual(
                            request["analysis"], _rates_analysis(tb, rate)
                        )
                expansion = _units(request)
                with self.subTest(request=stem):
                    body = files[(gen.REQUESTS_DIR / "bodies") / f"{stem}.spice"]
                    self.assertIn(f"= {len(expansion)} units", body)
                units += expansion
            with self.subTest(slug=slug):
                self.assertEqual(len(units), 90)
                self.assertEqual(len(set(units)), len(units))
                self.assertCountEqual(units, expected)
                if len(self.STEMS[slug]) == 1:
                    self.assertEqual(units, expected)
            total += len(units)
        self.assertEqual(total, 180)

    def test_repeated_pair_is_refused_before_expanding_the_request(self):
        stem = "cml-driver-eye-mask_270mbps"
        request = json.loads(gen.generate_all()[gen.REQUESTS_DIR / f"{stem}.json"])
        for column in request["corners"]["params"].values():
            column.append(column[1])
        with self.assertRaises(AssertionError) as ctx:
            _units(request)
        self.assertIn(f"bodies/{stem}.spice", str(ctx.exception))
        self.assertIn("corners.params row 4 repeats row 2", str(ctx.exception))

    def test_sections_of_another_corner_are_reported_by_request_and_corner(self):
        """A process entry is more than its name: the typical diode section
        under ``ss`` puts nine of a request's units on the wrong diode model
        while every point still carries the grid's names. The expansion
        refuses any ``sections`` but the named harness corner's, in order,
        and says which request and which corner (issue #1938)."""
        stem = "cml-driver-eye-mask_270mbps"
        text = gen.generate_all()[gen.REQUESTS_DIR / f"{stem}.json"]
        slow = list(corners_mod.CORNERS["ss"].sections)
        cases = {
            "typical diode": {
                "sections": [s.replace("diode_ss", "diode_typical") for s in slow]
            },
            "all typical": {"sections": list(corners_mod.CORNERS["tt"].sections)},
            "reversed": {"sections": slow[::-1]},
            "omitted": {},
        }
        for label, sent in cases.items():
            with self.subTest(sections=label):
                request = json.loads(text)
                processes = request["corners"]["process"]
                index = [process["name"] for process in processes].index("ss")
                processes[index] = {"name": "ss", **sent}
                with self.assertRaises(AssertionError) as ctx:
                    _units(request)
                self.assertIn(f"bodies/{stem}.spice", str(ctx.exception))
                self.assertIn("corner 'ss'", str(ctx.exception))

    def test_swept_parameters_are_the_bodys_top_level_defaults(self):
        """``klt sim`` refuses a ``corners.params`` name no top-level
        ``.param`` declares. Each body declares both exactly once, at the
        nominal supply and its request's first swept rate, and its header
        states the same two defaults."""
        files = gen.generate_all()
        for slug in gen.BENCHES:
            tb = tb_mod.load(SIM_DIR / slug)
            for stem in self.STEMS[slug]:
                with self.subTest(request=stem):
                    request = json.loads(files[gen.REQUESTS_DIR / f"{stem}.json"])
                    body = files[(gen.REQUESTS_DIR / "bodies") / f"{stem}.spice"]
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

    def test_duplicate_sweep_defaults_are_rejected_before_writing(self):
        for key in ("vdd_val", " VDD_VAL ", "rate_val", "RaTe_VaL"):
            with self.subTest(key=key):
                tb = tb_mod.load(SIM_DIR / self.EYE)
                tb.params[key] = 3.3
                message = _assert_rejected_before_writing(self, tb, SystemExit)
                name = key.strip().lower()
                self.assertIn(f"already defines the swept parameter {name!r}", message)

    def test_a_second_nominal_supply_is_rejected_before_writing(self):
        """Issue #2106: every body declares ``vdd_nom`` from the manifest's
        ``nominal_supply_v``, and a ``params`` entry would assign it again.
        A longer name, or a value that reads it, still renders."""
        for key in ("vdd_nom", " VDD_NOM "):
            with self.subTest(key=key):
                tb = tb_mod.load(SIM_DIR / self.EYE)
                tb.params[key] = 2.97
                message = _assert_rejected_before_writing(self, tb, SystemExit)
                self.assertIn("already defines the nominal supply parameter 'vdd_nom'", message)
        tb = tb_mod.load(SIM_DIR / self.EYE)
        tb.params = {**tb.params, "vdd_nom_extra": "{vdd_nom/2}"}
        files, _ = _generate_for(self.EYE, tb)
        [body] = [text for path, text in files.items() if path.suffix == ".spice"]
        self.assertEqual(
            re.findall(r"(?im)^\.param\s+vdd_nom\s*=.*$", body),
            [f".param vdd_nom={tb.nominal_supply_v!r}"],
        )
        self.assertIn(".param vdd_nom_extra={vdd_nom/2}", body.splitlines())

    def test_ambiguous_params_are_rejected_before_writing(self):
        for params in ({"vdd_val-extra": 3.2}, {"iload": "10u VDD_VAL=3.2"}):
            with self.subTest(params=params):
                tb = tb_mod.load(SIM_DIR / self.EYE)
                tb.params.update(params)
                message = _assert_rejected_before_writing(self, tb, SystemExit)
                self.assertIn("manifest 'params'", message)

    def test_two_spellings_of_one_param_are_rejected_before_writing(self):
        """Issue #1997: ngspice keeps the last assignment of a name, so a
        second spelling set the body's value by its position in the manifest."""
        for first, second in (("iload", "ILOAD"), (" ILOAD ", "iload")):
            with self.subTest(keys=(first, second)):
                tb = tb_mod.load(SIM_DIR / self.EYE)
                tb.params.update({first: "10u", second: "20u"})
                message = _assert_rejected_before_writing(self, tb, SystemExit)
                self.assertIn(f"assigns 'iload' twice: {first!r} and {second!r}", message)

    def test_a_manifest_temperature_param_is_left_out_of_the_body(self):
        """Temperature is the request's axis, so a ``temp_c`` the manifest
        declares is omitted. A parameter with the same prefix still renders."""
        tb = tb_mod.load(SIM_DIR / self.EYE)
        tb.params = {**tb.params, "temp_c": 85, " TEMP_C ": 42, "temp_c_extra": 1}
        files, _ = _generate_for(self.EYE, tb)
        [body] = [text for path, text in files.items() if path.suffix == ".spice"]
        lines = body.splitlines()
        self.assertNotRegex(body, r"(?im)^\.param\s+temp_c\s*=")
        self.assertIn(".param temp_c_extra=1", lines)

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
        self.assertEqual(len(pairs), len(tb.rates_mbps))
        for rate, (body, request) in zip(tb.rates_mbps, pairs):
            with self.subTest(rate=rate):
                self.assertEqual(request["analysis"], _rates_analysis(tb, rate))
                self.assertEqual(
                    request["corners"]["params"],
                    {"vdd_val": supplies, "rate_val": [rate] * len(supplies)},
                )
                self.assertEqual(_body_defaults(body), (tb.nominal_supply_v, rate))
        self.assertCountEqual(
            [unit for _body, request in pairs for unit in _units(request)],
            grid_of(tb),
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
        self.assertEqual(_units(request), grid_of(tb))


class GradedLimitsTests(unittest.TestCase):
    """Issue #847: a request's measurements carry the ``limits`` of their
    source bench's ``checks`` entries -- the same per-point ``min``/``max``
    ``harness.request_inputs.tag_measurements`` puts on the item 5 envelopes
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

    def test_every_request_preserves_translation_and_adds_only_limits(self):
        """Each request carries every declared measurement exactly once,
        in the translator's order and with the PEX wrapper node rewrites.
        Only per-point bounds appear as ``limits``. The ``spec_row`` tags
        belong to item 5 envelopes alone."""
        files = gen.generate_all()
        for slug in gen.BENCHES:
            tb = tb_mod.load(SIM_DIR / slug)
            translated = envelope_mod.translate_measurements(
                tb, node_rewrites=gen.NODE_REWRITES
            )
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
                with self.subTest(request=path.name):
                    measurements = json.loads(text)["measurements"]
                    self.assertCountEqual(
                        [m["name"] for m in measurements], tb.measure
                    )
                    self.assertEqual(
                        {
                            m["name"]: m["limits"]
                            for m in measurements
                            if "limits" in m
                        },
                        bounded,
                    )
                    for m in measurements:
                        self.assertNotIn("spec_row", m, m["name"])
                    self.assertEqual(
                        [
                            {k: v for k, v in m.items() if k != "limits"}
                            for m in measurements
                        ],
                        translated,
                    )

    def test_graded_probes_and_ungraded_diagnostics(self):
        """Pin the graded eye expressions, wrapper probe and PARAM card.
        Diagnostic measures and ``ui_ref``'s cross-corner ``min_spread_pct``
        have no per-unit limits."""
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
        message = _assert_rejected_before_writing(self, tb, SystemExit)
        self.assertIn(self.EYE, message)
        self.assertIn("no_such_measure", message)


class NonNumericLimitTests(unittest.TestCase):
    """Issue #2038: a check limit that is not a number is refused by the
    shared loader, and the generator reports the loader's own line before
    any file is written. Unrefused, an out-of-range ``1e999`` reached the
    requests as ``"max": Infinity`` -- not JSON, and a bound nothing can
    exceed -- and a boolean as ``"max": true``."""

    EYE = "cml-driver-eye"
    MEASURE = "dj_ui_c2"

    def _generate(self, limit, *flags: str):
        """``main`` over a copy of the eye bench alone whose ``dj_ui_c2``
        maximum is ``limit``: the manifest edited, the output folder, and
        the exit code or the ``SystemExit`` raised."""
        sim_dir = make_temp_dir(self)
        bench = sim_dir / self.EYE / "testbench"
        shutil.copytree(SIM_DIR / self.EYE / "testbench", bench)
        manifest = bench / tb_mod.MANIFEST_NAME
        data = json.loads(manifest.read_text())
        self.assertEqual(data["checks"][self.MEASURE]["max"], 0.15)
        data["checks"][self.MEASURE]["max"] = limit
        manifest.write_text(json.dumps(data))
        out_dir = make_temp_dir(self) / "run"
        with (
            mock.patch.multiple(gen, BENCHES=(self.EYE,), SIM_DIR=sim_dir),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            try:
                outcome = gen.main([*flags, "--outdir", str(out_dir)])
            except SystemExit as exc:
                outcome = exc
        return manifest, out_dir, outcome

    def test_a_numeric_limit_reaches_the_request_as_written(self):
        for limit in (0.15, 0, 5e-324):
            with self.subTest(limit=limit):
                _, out_dir, outcome = self._generate(limit)
                self.assertEqual(outcome, 0)
                (request_path,) = sorted(out_dir.glob("*.json"))
                request = json.loads(request_path.read_text())
                (entry,) = [m for m in request["measurements"] if m["name"] == self.MEASURE]
                self.assertEqual(entry["limits"], {"max": limit})
                self.assertIs(type(entry["limits"]["max"]), type(limit))

    def test_a_limit_that_is_not_a_number_is_refused_before_writing(self):
        for limit, read_as in (
            (True, "the boolean true"),
            (False, "the boolean false"),
            ("0.15", "a string"),
            (float("inf"), "inf"),
            (float("nan"), "nan"),
            (10**400, "an integer too large for a float"),
        ):
            for flags in ((), ("--check",)):
                with self.subTest(limit=repr(limit)[:8], flags=flags):
                    manifest, out_dir, outcome = self._generate(limit, *flags)
                    self.assertIsInstance(outcome, SystemExit)
                    self.assertEqual(
                        str(outcome),
                        f"{manifest}: check {self.MEASURE!r} limit 'max' must be a finite "
                        f"number, or null to leave it unset, not {read_as}",
                    )
                    self.assertFalse(out_dir.exists())

    def test_the_boundary_catches_the_refusal_alone(self):
        """``generate_all`` still raises the loader's ``ValueError``; only
        ``main`` turns the refusal into the generator's one-line exit, and
        any other ``ValueError`` keeps its traceback."""
        with (
            mock.patch.object(gen, "generate_all", side_effect=ValueError("a defect")),
            self.assertRaisesRegex(ValueError, "^a defect$"),
        ):
            gen.main(["--check"])
        refused = tb_mod.ManifestRefused("tb.json: refused")
        with (
            mock.patch.object(gen, "generate_all", side_effect=refused),
            self.assertRaises(SystemExit) as ctx,
        ):
            gen.main(["--check"])
        self.assertEqual(str(ctx.exception), "tb.json: refused")


class UnusableExpressionTests(unittest.TestCase):
    """Issue #1960: the generator takes its measurements from the request
    builders' one step (``harness.request_inputs.request_measurements``),
    so an ``expr`` entry ``klt sim`` would refuse at submission -- a name
    that is not a vector name, a line feed or a carriage return in the
    expression -- fails generation by name before any file is written, and
    fails CI's structural check.

    The generator used to call the translator and the tagger itself and
    skipped the batch builder's checks: ``--check`` passed and all six
    files were written around an entry the pinned ``klt sim`` rejected.
    """

    EYE = "cml-driver-eye"

    UNUSABLE = (
        ({"9bad": "vecmax(v(outp_c0))"}, "measurement name '9bad' is not a valid klt sim name"),
        ({"linebreak": "vecmax(v(outp_c0))\n+1"}, "measurement 'linebreak': expression must be one line"),
        ({"cr": "vecmax(v(outp_c0))\r+1"}, "measurement 'cr': expression must be one line"),
    )

    def _eye_with(self, extra: dict[str, str]) -> tb_mod.Testbench:
        tb = tb_mod.load(SIM_DIR / self.EYE)
        tb.measure = {**tb.measure, **extra}
        return tb

    def test_an_unusable_expression_is_rejected_before_writing(self):
        for extra, expected in self.UNUSABLE:
            with self.subTest(extra=extra):
                message = _assert_rejected_before_writing(self, self._eye_with(extra), SystemExit)
                self.assertEqual(message, f"{self.EYE}: {expected}")

    def test_check_mode_rejects_the_same_bench(self):
        """``--check`` is what CI runs (``.github/scripts/lint.sh``)."""
        for extra, expected in self.UNUSABLE:
            with self.subTest(extra=extra):
                with _patched_loader(self.EYE, self._eye_with(extra)), contextlib.redirect_stdout(
                    io.StringIO()
                ) as out, self.assertRaises(SystemExit) as ctx:
                    gen.main(["--check"])
                self.assertEqual(str(ctx.exception), f"{self.EYE}: {expected}")
                self.assertEqual(out.getvalue(), "")

    def test_the_expression_is_checked_after_the_wrapper_rewrite(self):
        """The rules are read off the entry as emitted, so a line break this
        generator's own node rewrites brought in is a ``SystemExit`` too."""
        bench = _tb({"a": "vecmax(v(xvhi.tail))"})
        self.assertEqual(
            gen._graded_measurements(bench), [{"name": "a", "expr": "vecmax(v(xvhi.xcore.tail))"}]
        )
        with mock.patch.object(gen, "NODE_REWRITES", (("xvhi.tail", "xvhi.xcore\n.tail"),)):
            with self.assertRaisesRegex(
                SystemExit, "^unit-bench: measurement 'a': expression must be one line$"
            ):
                gen._graded_measurements(bench)

    def test_cards_klt_sim_accepts_still_generate(self):
        """A continued raw card and digit-leading raw and ``PARAM`` names
        are accepted by ``klt sim``; every request of the bench carries
        them as declared."""
        continued = "TRIG v(inref) VAL=0 FALL=1\n+ TARG v(inref) VAL=0 RISE=1"
        _files, pairs = _generate_for(
            self.EYE, self._eye_with({"9raw": continued, "9par": "m_ui_ref*2"})
        )
        self.assertEqual(len(pairs), 1)
        for _body, request in pairs:
            by_name = {entry["name"]: entry for entry in request["measurements"]}
            self.assertEqual(
                by_name["9raw"], {"name": "9raw", "spice": f".meas tran 9raw {continued}"}
            )
            self.assertEqual(
                by_name["9par"], {"name": "9par", "spice": ".meas tran 9par PARAM='ui_ref*2'"}
            )


class OutputLocationTests(unittest.TestCase):
    """Issue #979: the requests are generated when there is a run to make, not
    committed, so nothing on disk is compared against them."""

    def test_default_output_is_the_ignored_scratch_area(self):
        self.assertEqual(gen.REQUESTS_DIR, SIM_DIR / ".work" / "pex")

    def test_saved_runs_are_beside_the_generator(self):
        self.assertEqual(gen.RUNS_DIR, SIM_DIR / "pex" / "runs")

    def test_outdir_takes_the_files_and_the_include_follows_it(self):
        out_dir = make_temp_dir(self) / "a" / "run"
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(gen.main(["--outdir", str(out_dir)]), 0)
        requests = sorted(out_dir.glob("*.json"))
        self.assertEqual(len(requests), 3)
        for path in requests:
            body = out_dir / json.loads(path.read_text())["netlist"]
            (include,) = [
                line
                for line in body.read_text().splitlines()
                if line.startswith(".include ")
            ]
            target = include.split(None, 1)[1].strip('"')
            self.assertEqual(
                (body.parent / target).resolve(), gen.DUT_FILE.resolve()
            )

    def test_check_mode_writes_nothing(self):
        out_dir = make_temp_dir(self) / "run"
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(gen.main(["--check", "--outdir", str(out_dir)]), 0)
        self.assertFalse(out_dir.exists())


def _tree(directory: Path) -> dict[str, str | None]:
    """Everything under ``directory``: each file's text by relative path,
    and ``None`` for a folder."""
    return {
        path.relative_to(directory).as_posix(): None if path.is_dir() else path.read_text()
        for path in sorted(directory.rglob("*"))
    }


class SavedRunTests(unittest.TestCase):
    """Issue #2052: a saved run folder -- a direct child of ``runs/`` -- is
    written by exactly one generation. The run command selects the mask
    requests with a glob, so a second generation into the same folder, after
    a rate was removed, left that rate's request where the glob still found
    it: 225 units per leg for the intended 180. The scratch default and any
    other ``--outdir`` stay reusable."""

    #: The request of a rate the mask bench no longer declares.
    STALE = "cml-driver-eye-mask_300mbps.json"

    def setUp(self):
        # Not created here: the first claim has to make the parent too.
        self.runs = make_temp_dir(self) / "pex" / "runs"
        patcher = mock.patch.object(gen, "RUNS_DIR", self.runs)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _main(self, *argv: str):
        """``main``'s exit code, or the ``SystemExit`` it raised."""
        with contextlib.redirect_stdout(io.StringIO()):
            try:
                return gen.main(list(argv))
            except SystemExit as exc:
                return exc

    def _selected_units(self, run: Path) -> int:
        """The units per leg of the documented run command: every request
        its two arguments select in ``run``, the second one a glob."""
        return sum(
            len(_units(json.loads(path.read_text())))
            for pattern in ("cml-driver-eye.json", "cml-driver-eye-mask_*.json")
            for path in run.glob(pattern)
        )

    def test_a_saved_run_id_is_written_once(self):
        """The second generation into one ID exits nonzero with the folder
        untouched, so the documented ``&&`` chain stops before ``klt pex``
        can select the earlier generation's extra rate."""
        run = self.runs / "20270101T000000Z-abc1234"
        self.assertEqual(self._main("--check", "--outdir", str(run)), 0)
        self.assertFalse(self.runs.exists(), "--check claimed an ID")

        self.assertEqual(self._main("--outdir", str(run)), 0)
        written = _tree(run)
        self.assertEqual(
            written,
            {
                "bodies": None,
                **{
                    path.relative_to(run).as_posix(): text
                    for path, text in gen.generate_all(run).items()
                },
            },
        )
        self.assertEqual(self._selected_units(run), 180)

        # An earlier generation's removed rate, and a body a rewrite would
        # put back.
        (run / self.STALE).write_text((run / "cml-driver-eye-mask_270mbps.json").read_text())
        (run / "bodies" / "cml-driver-eye.spice").write_text("* edited\n")
        before = _tree(run)
        self.assertEqual(self._selected_units(run), 225)

        outcome = self._main("--outdir", str(run))
        self.assertIsInstance(outcome, SystemExit)
        self.assertIn(f"{run} already exists", str(outcome.code))
        self.assertIn("sim/pex/runs/<record-id>/", str(outcome.code))
        self.assertEqual(_tree(run), before)

        # The structural check stays read-only and needs no free ID.
        self.assertEqual(self._main("--check", "--outdir", str(run)), 0)
        self.assertEqual(_tree(run), before)

        # A fresh ID is the retry: the intended three requests and no more.
        fresh = self.runs / "20270101T000001Z-abc1234"
        self.assertEqual(self._main("--outdir", str(fresh)), 0)
        self.assertEqual(_tree(fresh), written)
        self.assertEqual(self._selected_units(fresh), 180)

    def test_a_competing_writer_is_refused_at_the_claim(self):
        """Two generations given one ID: the folder's creation is itself the
        test, so the one that loses it writes nothing. The competitor here
        takes the ID at the last moment -- after anything the generator
        could have looked at first, immediately before its own creation."""
        run = self.runs / "20270101T000000Z-abc1234"
        real_mkdir = Path.mkdir
        taken = []

        def mkdir(path, *args, **kwargs):
            if path.resolve() == run and not taken:
                taken.append(path)
                real_mkdir(run, parents=True)
                (run / "theirs.json").write_text("theirs\n")
            return real_mkdir(path, *args, **kwargs)

        with mock.patch.object(Path, "mkdir", autospec=True, side_effect=mkdir):
            outcome = self._main("--outdir", str(run))
        self.assertEqual(len(taken), 1)
        self.assertIsInstance(outcome, SystemExit)
        self.assertIn(f"{run} already exists", str(outcome.code))
        self.assertEqual(_tree(run), {"theirs.json": "theirs\n"})

    def test_a_partial_write_keeps_its_id_reserved(self):
        """A write that fails part-way leaves the claim in place: a second
        generation must not complete a folder it did not start."""
        run = self.runs / "20270101T000000Z-abc1234"
        real_write = Path.write_text
        written = []

        def write_text(path, *args, **kwargs):
            if written:
                raise OSError("disk full")
            written.append(path)
            return real_write(path, *args, **kwargs)

        with mock.patch.object(Path, "write_text", autospec=True, side_effect=write_text):
            with self.assertRaises(OSError), contextlib.redirect_stdout(io.StringIO()):
                gen.main(["--outdir", str(run)])
        partial = _tree(run)
        self.assertEqual(len(partial), 2, partial)
        self.assertIsNone(partial["bodies"])

        outcome = self._main("--outdir", str(run))
        self.assertIsInstance(outcome, SystemExit)
        self.assertEqual(_tree(run), partial)

    def test_scratch_and_custom_folders_are_rewritten_in_place(self):
        """Only a saved run is single-use. The scratch default and a custom
        folder take a second generation: the files it names are rewritten
        and anything else is left alone."""
        root = make_temp_dir(self)
        scratch = root / "work" / "pex"
        custom = root / "custom"
        custom.mkdir()
        for out_dir, argv in (
            (scratch, ()),
            (custom, ("--outdir", str(custom))),
        ):
            with self.subTest(out_dir=out_dir), mock.patch.object(gen, "REQUESTS_DIR", scratch):
                expected = {
                    path.relative_to(out_dir).as_posix(): text
                    for path, text in gen.generate_all(out_dir).items()
                }
                self.assertEqual(self._main(*argv), 0)
                first = {name: text for name, text in _tree(out_dir).items() if name in expected}
                self.assertEqual(first, expected)

                (out_dir / "cml-driver-eye.json").write_text("{}\n")
                (out_dir / "bodies" / "cml-driver-eye.spice").unlink()
                (out_dir / "notes.txt").write_text("kept\n")
                self.assertEqual(self._main(*argv), 0)
                second = _tree(out_dir)
                self.assertEqual(second.pop("notes.txt"), "kept\n")
                self.assertEqual(
                    {name: text for name, text in second.items() if name in expected}, expected
                )

    def test_only_a_direct_child_of_the_runs_folder_is_a_saved_run(self):
        """However the folder is spelled. Nothing is created by asking."""
        root = make_temp_dir(self)
        self.runs.mkdir(parents=True)
        run = self.runs / "id"
        (root / "elsewhere").mkdir()
        (self.runs / "linked").symlink_to(root / "elsewhere", target_is_directory=True)
        (self.runs / "sibling").symlink_to("id", target_is_directory=True)
        (root / "alias").symlink_to(run, target_is_directory=True)
        (root / "chain").symlink_to(self.runs / "sibling", target_is_directory=True)
        (root / "chain-out").symlink_to(self.runs / "linked", target_is_directory=True)
        for out_dir, expected in (
            (run, run),
            # Left as spelled: the filesystem decides whether it exists.
            (self.runs / "other" / ".." / "id", self.runs / "other" / ".." / "id"),
            # A symlink into the runs folder lands its files in a run.
            (root / "alias", run),
            # An entry of the runs folder is taken, wherever it points, and
            # however it is reached.
            (self.runs / "linked", self.runs / "linked"),
            (self.runs / "sibling", self.runs / "sibling"),
            (root / "chain", self.runs / "sibling"),
            (root / "chain-out", self.runs / "linked"),
            (self.runs, None),
            (self.runs / "..", None),
            (run / "bodies", None),
            (run / "..", None),
            (self.runs.parent / "runs-old" / "id", None),
            (root / "elsewhere", None),
            (root / "work" / "pex", None),
        ):
            with self.subTest(out_dir=out_dir):
                self.assertEqual(gen._saved_run(out_dir), expected)
        self.assertEqual(
            sorted(path.name for path in self.runs.iterdir()), ["linked", "sibling"]
        )

    def test_a_linked_id_does_not_claim_the_sibling_it_points_at(self):
        """An entry of the runs folder is an ID already taken, also when it
        is a symlink to a sibling that does not exist yet: following it would
        write the files under an ID nobody asked for. A path outside the
        runs folder that leads to that entry is refused the same way."""
        self.runs.mkdir(parents=True)
        taken = self.runs / "20270101T000000Z-abc1234"
        sibling = self.runs / "20270101T000001Z-abc1234"
        taken.symlink_to(sibling.name, target_is_directory=True)
        outside = make_temp_dir(self) / "outside"
        outside.symlink_to(taken, target_is_directory=True)
        for out_dir in (taken, outside):
            with self.subTest(out_dir=out_dir):
                outcome = self._main("--outdir", str(out_dir))
                self.assertIsInstance(outcome, SystemExit)
                self.assertIn(f"{out_dir} already exists", str(outcome.code))
                self.assertEqual(list(self.runs.iterdir()), [taken])
                self.assertEqual(os.readlink(taken), sibling.name)

        # The sibling was not used up: its own name still claims it.
        self.assertEqual(self._main("--outdir", str(sibling)), 0)
        self.assertEqual(self._selected_units(sibling), 180)

    def test_a_link_from_outside_claims_the_run_it_names_once(self):
        """A symlink elsewhere to a free ID writes that run, and the ID is
        then taken under both names."""
        self.runs.mkdir(parents=True)
        run = self.runs / "20270101T000000Z-abc1234"
        outside = make_temp_dir(self) / "outside"
        outside.symlink_to(run, target_is_directory=True)
        self.assertEqual(self._main("--outdir", str(outside)), 0)
        self.assertEqual(self._selected_units(run), 180)
        before = _tree(run)
        for out_dir in (outside, run):
            with self.subTest(out_dir=out_dir):
                outcome = self._main("--outdir", str(out_dir))
                self.assertIsInstance(outcome, SystemExit)
                self.assertIn(f"{out_dir} already exists", str(outcome.code))
                self.assertEqual(_tree(run), before)

    def test_a_missing_folder_before_dotdot_takes_no_id(self):
        """The filesystem cannot step through a folder that is not there,
        so no file could be written through such a path. It is refused at the
        claim, which leaves the ID free for the retry that names it
        directly."""
        run = self.runs / "20270101T000000Z-abc1234"
        root = make_temp_dir(self)
        outside = root / "outside"
        outside.symlink_to(self.runs / "other" / ".." / run.name, target_is_directory=True)
        for out_dir in (
            self.runs / "other" / ".." / run.name,
            run / "bodies" / "..",
            outside,
        ):
            with self.subTest(out_dir=out_dir):
                outcome = self._main("--outdir", str(out_dir))
                self.assertIsInstance(outcome, SystemExit)
                self.assertIn(f"{out_dir} passes through a folder", str(outcome.code))
                self.assertEqual(list(self.runs.iterdir()), [])
        self.assertEqual(self._main("--outdir", str(run)), 0)
        self.assertEqual(self._selected_units(run), 180)

        # With the folder there, the same spelling is an ordinary one.
        (self.runs / "other").mkdir()
        fresh = self.runs / "other" / ".." / "20270101T000001Z-abc1234"
        self.assertEqual(self._main("--outdir", str(fresh)), 0)
        self.assertEqual(self._selected_units(fresh), 180)

    def test_a_relative_outdir_under_the_runs_folder_is_claimed(self):
        """The documented command names the run relative to the repository
        root; the claim and the refusal follow the folder, not its spelling."""
        self.runs.mkdir(parents=True)
        relative = Path(os.path.relpath(self.runs / "id", Path.cwd()))
        self.assertFalse(relative.is_absolute())
        self.assertEqual(self._main("--outdir", str(relative)), 0)
        self.assertEqual(self._selected_units(self.runs / "id"), 180)
        outcome = self._main("--outdir", str(relative))
        self.assertIsInstance(outcome, SystemExit)
        self.assertIn(f"{relative} already exists", str(outcome.code))


if __name__ == "__main__":
    unittest.main()
