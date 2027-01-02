"""The batch backend's shared machinery -- a stand-in ``klt sim`` answers requests.

    python3 -m unittest sim.tests.test_batch_backend -v

No PDK, ngspice, AWS or network is used. A batch record leg has one form
(issue #910): one swept ``klt sim`` request per analysis the grid runs.
``test_batch_swept.py`` runs that leg end to end against a script stub that
expands requests the way ``klt sim`` does; this file covers what every
request and record rests on -- the grid preflight, the body and request
builders, measurement translation, the one ``klt sim`` command line and its
failure diagnosis, the exact-once assembly, and the request layout the
Monte Carlo and PEX callers share. Where a leg has to run to show it, ``klt
sim`` is replaced in process by :func:`swept_submit`, which answers each
request with one ``pass`` report expanding its ``corners`` the way ``klt
sim`` does, every corner echoing the identity it ran.
"""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import io
import json
import re
import shlex
import subprocess
import sys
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
    LEGACY_SOURCES,
    NAMED_SOURCES,
    PASTE_DIRECTORIES,
    PASTE_SHELLS,
    SHORT_TRAN_LINE,
    counted_byte_reads,
    counted_sources_reads,
    dut_testbench,
    fake_pdk,
    grid_of,
    logged_commands,
    make_point,
    make_temp_dir,
    metadata_pdk,
    pasted_argv,
    per_rate_testbench,
    transient_testbench,
)
from harness import batch as batch_mod  # noqa: E402
from harness import cli as cli_mod  # noqa: E402
from harness import corners as corners_mod  # noqa: E402
from harness import klt_envelope as envelope_mod  # noqa: E402
from harness import request_inputs as request_inputs_mod  # noqa: E402
from harness import runner as runner_mod  # noqa: E402
from harness import testbench as tb_mod  # noqa: E402

BATCH_FAULT = "batch backend failed: launch template eda-batch-runner does not exist"


_MC_MEAS = [{"name": "swing_dc", "expr": "v(outn)-v(outp)"}]


def _mc_request(**kw) -> dict:
    return batch_mod.build_mc_request(
        fake_pdk(),
        [corners_mod.CORNERS["ff"]],
        "b.spice",
        measurements=_MC_MEAS,
        temp_c=27.0,
        **kw,
    )


def _result(point, status="error", message="x") -> runner_mod.PointResult:
    """A harness result for ``point`` with no measurements, as a corner
    that did not answer comes back."""
    return runner_mod.PointResult(point=point, status=status, message=message, backend="batch")


def _expected_dut_digest(dut: Path) -> str:
    """The digest a result or provenance line should cite for ``dut``."""
    return hashlib.sha256(dut.read_bytes()).hexdigest()


def _expanded(request: dict, errored: int = 0) -> list[dict]:
    """The corner entries ``klt sim`` expands one swept ``request`` to:
    ``corners.process`` x ``temperature_c`` x ``params``, zipped
    ``(supply, rate)`` rows, each echoing the identity it ran and answering
    every request measurement. The first ``errored`` entries are ``error``
    corners instead: no measurement and one diagnostic, as a unit whose
    ngspice run aborted comes back."""
    corners = request["corners"]
    params = corners.get("params") or {}
    rows = [dict(zip(params, row)) for row in zip(*params.values())] if params else [{}]
    names = [m["name"] for m in request["measurements"]]
    entries = []
    for process in corners["process"]:
        for temp in corners["temperature_c"]:
            for row in rows:
                identity = {**row, "temp_c": temp}
                entries.append({
                    "corner_id": "params:".join(f"{k}={v}" for k, v in identity.items()),
                    "process": process["name"], "temperature_c": temp, "params": identity,
                    "status": "pass", "runtime_s": 1.5, "diagnostics": [],
                    "measurements": [{"name": n, "value": 1.0, "status": "pass"} for n in names],
                })
    for entry in entries[:errored]:
        entry.update(
            status="error", measurements=[],
            diagnostics=[{"code": "engine_failed", "message": "unknown subcircuit"}],
        )
    return entries


@contextlib.contextmanager
def parsed_lists():
    """Collect the analysis lists ``batch._parse_analysis`` is given inside
    the block, in call order."""
    seen = []
    parse = batch_mod._parse_analysis

    def spy(bench, analyses):
        seen.append(analyses)
        return parse(bench, analyses)

    with mock.patch.object(batch_mod, "_parse_analysis", spy):
        yield seen


@contextlib.contextmanager
def swept_submit(errored: int = 0):
    """Replace ``klt sim`` with a canned report answering each swept request
    with every corner it expands to -- the first ``errored`` of each as an
    ``error`` corner (:func:`_expanded`) -- and yields the requests seen."""
    seen = []

    def fake_exec(request_path, out_dir, *, resume=False, klt=None):
        request = json.loads(Path(request_path).read_text())
        seen.append(request)
        entries = _expanded(request, errored)
        status = "error" if any(e["status"] == "error" for e in entries) else "pass"
        report = {
            "status": status,
            "corners": entries,
            "environment": {"engine_version": "46", "remote": {"job_id": "job-x"}},
        }
        return subprocess.CompletedProcess([], 0 if status == "pass" else 4, json.dumps(report), ""), ""

    with mock.patch.object(batch_mod, "_exec_klt", side_effect=fake_exec):
        yield seen


class GridPreflightParseTests(unittest.TestCase):
    """Issue #584: the grid preflight parses the default analysis and each
    distinct rate's analysis once, not once per point.

    A point's analysis is selected by its rate alone (``analyses_for_rate``),
    so every temperature, process and supply point of one rate repeats the
    same parse. The validation set and its order: the rates come from the
    grid in first-seen order, rateless points included, and an override the
    grid does not select is never read.
    ``SLOW_TRAN_LINE`` is a second per-rate window, valid for 270.0 Mbps and
    distinct from the default line, so the parser's inputs tell the three
    rates apart.

    Issue #665 keeps what those parses produced. The preflight used to reduce
    them to a kind set and drop the arguments, and each request parsed its
    rate's line again: 93 parses for the 90-point eye-mask grid, in each
    path. It now returns each rate's ``(kind, args)`` keyed by the rate that
    selects it, beside the shared measurements, and the swept leg groups its
    requests by these entries. The default is still parsed once, for
    validation; only a rate's own parse is handed out, and a rateless
    point's rate ``None`` is the rate that selects the default line.

    Issue #718 keeps the default's parse for every rate that selects the
    default lines -- a rateless point, an unmapped rate, an override whose
    text is the default's own -- instead of handing the parser that same
    list again (two such fallbacks needed three calls). The comparison is by
    value, so identical text reuses the tuple the default validation already
    produced; a window with different text is still parsed once, and the
    default is still parsed first, for validation, whatever the grid holds.
    """

    SLOW_TRAN_LINE = "tran 2e-12 20e-9 0 40e-12"

    def parsed(
        self, tb: tb_mod.Testbench, points: list[corners_mod.PvtPoint]
    ) -> list[tuple[str, ...]]:
        """Run the preflight on ``points``; the analysis lists the parser
        was given, in call order."""
        with parsed_lists() as seen:
            batch_mod._preflight(tb, points)
        return seen

    def mixed_kind_tb(self) -> tb_mod.Testbench:
        """The per-rate fixture with 742.5 Mbps mapped to an ``op`` line.

        No manifest can declare it: ``validate_transient`` insists every
        per-rate window is a ``tran`` line. So it is derived in memory.
        """
        return dataclasses.replace(per_rate_testbench(self), analyses_by_rate={742.5: "op"})

    def test_each_distinct_rate_is_parsed_once_in_first_seen_order(self):
        tb = per_rate_testbench(
            self, analyses_by_rate={"742.5": SHORT_TRAN_LINE, "270.0": self.SLOW_TRAN_LINE}
        )
        grid = [
            make_point(temp_c=temp, rate_mbps=rate)
            for temp in (-40.0, 27.0, 125.0)
            for rate in (742.5, None, 270.0)
        ]
        # The rateless points select the default's own lines, so the default
        # is parsed once and only the two overrides add a parse.
        self.assertEqual(
            self.parsed(tb, grid), [tb.analyses, (SHORT_TRAN_LINE,), (self.SLOW_TRAN_LINE,)]
        )

    def test_each_rate_is_handed_the_analysis_its_own_line_parsed_to(self):
        tb = per_rate_testbench(
            self, analyses_by_rate={"742.5": SHORT_TRAN_LINE, "270.0": self.SLOW_TRAN_LINE}
        )
        grid = [
            make_point(temp_c=temp, rate_mbps=rate)
            for temp in (-40.0, 27.0)
            for rate in (742.5, None, 270.0, 742.5)
        ]
        prepared = batch_mod._preflight(tb, grid)
        # Keyed by the rate alone, in first-seen order; the rateless points
        # take the default line's parse.
        self.assertEqual(
            dict(prepared.analyses),
            {
                742.5: ("tran", "2e-12 5e-9"),
                None: ("tran", "2e-12 20e-9"),
                270.0: ("tran", "2e-12 20e-9 0 40e-12"),
            },
        )
        self.assertEqual(list(prepared.analyses), [742.5, None, 270.0])

    def test_committed_eye_mask_grid_parses_the_default_and_the_one_distinct_window(self):
        tb = tb_mod.load(SIM_DIR / "cml-driver-eye-mask")
        grid = grid_of(tb)
        rates = dict.fromkeys(p.rate_mbps for p in grid)
        self.assertEqual(list(rates), [742.5, 270.0])
        self.assertGreater(len(grid), len(rates))
        # The 270.0 Mbps window is an explicit override whose text is the
        # default's own, so it reuses the default's parse; only 742.5 Mbps,
        # whose window differs, adds one.
        self.assertEqual(tb.analyses_for_rate(270.0), tb.analyses)
        self.assertNotEqual(tb.analyses_for_rate(742.5), tb.analyses)
        self.assertEqual(self.parsed(tb, grid), [tb.analyses, tb.analyses_for_rate(742.5)])
        self.assertEqual(
            dict(batch_mod._preflight(tb, grid).analyses),
            {
                742.5: ("tran", "20e-12 205e-9 0 40e-12"),
                270.0: ("tran", "20e-12 560e-9 0 40e-12"),
            },
        )

    def test_override_with_the_default_text_takes_the_default_parse(self):
        # Compared by value: the committed eye-mask 270.0 Mbps window is an
        # explicit override equal to the default text, so its rate-keyed
        # entry is the very tuple the default validation parsed -- the same
        # object a rateless point's ``None`` rate is handed -- while the
        # 742.5 Mbps window, which differs, keeps a parse of its own.
        tb = tb_mod.load(SIM_DIR / "cml-driver-eye-mask")
        self.assertEqual(tb.analyses_for_rate(270.0), tb.analyses)
        self.assertEqual(
            self.parsed(
                tb,
                [
                    make_point(rate_mbps=742.5),
                    make_point(rate_mbps=270.0),
                    make_point(),
                ],
            ),
            [tb.analyses, tb.analyses_for_rate(742.5)],
        )
        prepared = batch_mod._preflight(
            tb, [make_point(rate_mbps=742.5), make_point(rate_mbps=270.0), make_point()]
        )
        self.assertEqual(
            dict(prepared.analyses),
            {
                742.5: ("tran", "20e-12 205e-9 0 40e-12"),
                270.0: ("tran", "20e-12 560e-9 0 40e-12"),
                None: ("tran", "20e-12 560e-9 0 40e-12"),
            },
        )
        self.assertIs(prepared.analyses[270.0], prepared.analyses[None])
        self.assertIsNot(prepared.analyses[742.5], prepared.analyses[None])

    def test_empty_grid_parses_the_default_once(self):
        tb = per_rate_testbench(self, measure={"x": "TRIG v(x) val=1 rise=1"})
        self.assertEqual(self.parsed(tb, []), [tb.analyses])
        prepared = batch_mod._preflight(tb, [])
        # No rate to hand an analysis to, but the rendering is still validated
        # for the default's kind.
        self.assertEqual(dict(prepared.analyses), {})
        self.assertEqual(
            prepared.measurements,
            ({"name": "x", "spice": ".meas tran x TRIG v(x) val=1 rise=1"},),
        )

    def test_selected_mixed_kind_override_is_refused_by_preview_and_submission(self):
        tb = self.mixed_kind_tb()
        grid = [make_point(rate_mbps=742.5), make_point(rate_mbps=270.0)]
        with self.assertRaises(batch_mod.BatchError) as caught:
            batch_mod.dry_run_swept_text(tb, fake_pdk(), grid)
        self.assertIn("must run one analysis kind across all its points", str(caught.exception))
        self.assertIn("got ['op', 'tran']", str(caught.exception))
        with mock.patch.object(batch_mod, "_exec_klt") as submit:
            self.assertRaises(
                batch_mod.BatchError, batch_mod.run_swept, tb, fake_pdk(), grid, make_temp_dir(self)
            )
        submit.assert_not_called()

    def test_override_outside_the_selected_grid_is_never_parsed(self):
        tb = self.mixed_kind_tb()
        grid = [make_point(temp_c=temp, rate_mbps=270.0) for temp in (-40.0, 27.0, 125.0)]
        grid.append(make_point())
        # One parse serves both default fallbacks -- the unmapped 270.0 and
        # the rateless point -- which took one each before.
        self.assertEqual(self.parsed(tb, grid), [tb.analyses])
        # The ``op`` override at 742.5 is never parsed, so it is not prepared.
        prepared = batch_mod._preflight(tb, grid)
        self.assertEqual(
            dict(prepared.analyses),
            {270.0: ("tran", "2e-12 20e-9"), None: ("tran", "2e-12 20e-9")},
        )
        self.assertIs(prepared.analyses[270.0], prepared.analyses[None])


EYE_DERIVED = frozenset({"dj_ui_c0", "dj_ui_c1", "dj_ui_c2", "dj_ui_cmis"})
"""The eye bench's derived measurements: formulas whose ``m_`` references
are all raw ``TRIG``/``TARG`` card results, so each is a ``.meas ... PARAM``
card rather than a control-block expression (which cannot read a card).

The UI-normalised ``trise_ui_*``/``tfall_ui_*`` were six more of these until
issue #827: they now read the level-relative transition time and the UI
between the same two edges' reference crossings, both expressions (a card's
``VAL=`` cannot take a measured level), so they are ``expr`` entries."""

#: The eye bench's row-5 ratios, each over two expression results.
EYE_ROW5 = {
    f"t{edge}_ui_{pad}": f"t{edge}_{pad}/ui_tr"
    for pad in ("c0", "c1", "c2")
    for edge in ("rise", "fall")
}

#: The eye bench's ``dj_ui_<pad>`` formula over the raw ``spa_*``/``spb_*``
#: card results, with its ``m_`` prefixes stripped as a ``PARAM`` card reads
#: them; ``{0}`` is the pad suffix (``c0``, ``c1``, ``c2``, ``cmis``).
DJ_FORMULA = (
    "(max(max(spa_{0}-spa_in,spb_{0}-spb_in),0)"
    "-min(min(spa_{0}-spa_in,spb_{0}-spb_in),0))/ui_ref"
)


def _card(entry: dict) -> tuple[str, str]:
    """``(name, text)`` of one measurement entry -- its card or expression
    -- without the ``limits`` tagged onto it."""
    return entry["name"], entry.get("spice") if "spice" in entry else entry["expr"]


def _forms(measurements: list[dict]) -> tuple[list[dict], list[dict], list[dict]]:
    """``(raw cards, PARAM cards, exprs)`` of a measurements list, in order."""
    spice = [m for m in measurements if "spice" in m]
    return (
        [m for m in spice if " PARAM='" not in m["spice"]],
        [m for m in spice if " PARAM='" in m["spice"]],
        [m for m in measurements if "expr" in m],
    )


class MeasurementTranslationTests(unittest.TestCase):
    """Issue #406: a batch request's measurements come from the shared
    translator -- ``harness.request_inputs.translate_measurements`` then
    ``tag_measurements`` -- so they take the three forms ``klt sim`` can
    evaluate (raw ``.meas`` cards, ``PARAM`` cards over raw-card results,
    dependency-ordered ``expr`` entries) and each carries the ``limits`` of
    its ``checks`` entry. ``batch._measurements`` is the builders' one
    measurements step itself (``request_inputs.request_measurements``, issue
    #1960), so the translator and tagger are observed in that module.

    ``batch._measurements`` used to emit every non-``TRIG`` entry as an
    ``expr``. A control-block expression cannot read a ``.meas`` card's
    result, so the eye bench's UI-normalised formulas over card results
    (``dj_ui_*``, ``EYE_DERIVED``; then also ``trise_ui_*``/``tfall_ui_*``)
    produced no value at any point (10 of 52 errors), and with no ``limits``
    a completed spec failure came back ungraded.
    """

    def setUp(self):
        self.eye = tb_mod.load(SIM_DIR / "cml-driver-eye")
        self.point = make_point(rate_mbps=742.5)

    def measurements(self, tb=None, point=None) -> list[dict]:
        """The measurements of a standalone swept request over one point:
        handed no prepared rendering, it renders its own."""
        return batch_mod.build_swept_request(
            tb or self.eye, fake_pdk(), [point or self.point], "b.spice"
        )["measurements"]

    def test_eye_request_carries_raw_then_param_then_expr_forms(self):
        measurements = self.measurements()
        raw, params, exprs = _forms(measurements)
        names = [m["name"] for m in measurements]
        self.assertCountEqual(names, list(self.eye.measure))
        self.assertEqual(len(names), len(set(names)), "no name renamed or duplicated")
        self.assertEqual(measurements, raw + params + exprs)
        self.assertEqual((len(raw), len(params), len(exprs)), (17, 4, 80))
        self.assertEqual(
            _card(raw[0]),
            ("ui_ref", ".meas tran ui_ref TRIG v(inref) VAL=0 FALL=1 TARG v(inref) VAL=0 RISE=1"),
        )
        self.assertNotIn("limits", raw[0])
        self.assertEqual({p["name"] for p in params}, set(EYE_DERIVED))
        self.assertEqual(
            sorted(_card(p) for p in params),
            sorted(
                (name, f".meas tran {name} PARAM='{formula}'")
                for name, formula in (
                    ("dj_ui_c0", DJ_FORMULA.format("c0")), ("dj_ui_c1", DJ_FORMULA.format("c1")),
                    ("dj_ui_c2", DJ_FORMULA.format("c2")), ("dj_ui_cmis", DJ_FORMULA.format("cmis")),
                )
            ),
        )
        self.assertEqual({e["name"] for e in exprs},
                         set(self.eye.measure) - {m["name"] for m in raw} - EYE_DERIVED)
        self.assertIn(
            ("swing_c0", "vecmax(v(outp_c0)*v(winc))-vecmin(v(outp_c0)+10*(1-v(winc)))"),
            [(_card(e)) for e in exprs],
        )
        position = {e["name"]: i for i, e in enumerate(exprs)}
        for name, formula in EYE_ROW5.items():
            self.assertIn((name, formula), [(_card(e)) for e in exprs])
            for operand in formula.split("/"):
                self.assertLess(position[operand], position[name], f"{name} before its input {operand}")
        for entry in measurements:
            text = entry.get("spice") or entry["expr"]
            self.assertIsNone(re.search(r"\bm_[A-Za-z_]", text), entry["name"])

    def test_eye_mask_expressions_reference_bare_names_after_dependencies(self):
        """The eye-mask chains ``one_min_*``/``zero_max_*`` -> ``height_*`` ->
        ``eyeh_max_*`` and ``one_min_*``/``zero_max_*`` -> ``eyemask_margin_*``
        are ``expr`` over ``expr``: bare names, every input emitted first. The
        margin reads the per-bin rails directly, never a per-bin height, so one
        window's box keeps a single vertical position across its whole width."""
        tb = tb_mod.load(SIM_DIR / "cml-driver-eye-mask")
        measurements = self.measurements(tb)
        self.assertCountEqual([m["name"] for m in measurements], list(tb.measure))
        position = {m["name"]: i for i, m in enumerate(measurements)}
        exprs = {m["name"]: m["expr"] for m in measurements if "expr" in m}
        self.assertEqual(_forms(measurements)[1], [], "no PARAM cards on this bench")
        self.assertEqual(len(exprs), 78)
        self.assertEqual({e["name"] for e in _forms(measurements)[0]}, {"ui_ref"})
        leaves = {n for n in exprs if n.startswith(("one_min_", "zero_max_"))}
        heights = {n for n in exprs if n.startswith("height_")}
        chains = {n for n in exprs if n.startswith(("eyeh_max_", "eyemask_margin_"))}
        self.assertEqual((len(leaves), len(heights), len(chains)), (48, 24, 6))
        name_ref = re.compile(r"\b(one_min|zero_max|height)_(c[0-2])_(\d)\b")
        for name, expr in exprs.items():
            self.assertIsNone(re.search(r"\bm_", expr), name)
            refs = set(name_ref.findall(expr))
            if name in leaves:
                self.assertEqual(refs, set(), name)
            elif name in heights:
                _, load, bin_ = name.split("_")
                self.assertEqual(refs, {("one_min", load, bin_), ("zero_max", load, bin_)}, name)
            elif name in chains:
                prefix = "height" if name.startswith("eyeh_max_") else "one_min"
                kinds = {prefix} if prefix == "height" else {"one_min", "zero_max"}
                self.assertEqual({kind for kind, _, _ in refs}, kinds, name)
                self.assertEqual(len(refs), 8 * len(kinds), name)
            else:
                self.fail(f"unexpected eye-mask expr {name}")
            for ref in refs:
                self.assertLess(position["_".join(ref)], position[name], f"{name} before its input {ref}")
        self.assertEqual(exprs["height_c0_3"], "one_min_c0_3-zero_max_c0_3")
        self.assertEqual(
            exprs["eyemask_margin_c0"],
            "max(max((min(min(min(min(min(one_min_c0_0,one_min_c0_1),one_min_c0_2),one_min_c0_3),one_min_c0_4),"
            "one_min_c0_5)-max(max(max(max(max(zero_max_c0_0,zero_max_c0_1),zero_max_c0_2),zero_max_c0_3),"
            "zero_max_c0_4),zero_max_c0_5)),(min(min(min(min(min(one_min_c0_1,one_min_c0_2),one_min_c0_3),"
            "one_min_c0_4),one_min_c0_5),one_min_c0_6)-max(max(max(max(max(zero_max_c0_1,zero_max_c0_2),"
            "zero_max_c0_3),zero_max_c0_4),zero_max_c0_5),zero_max_c0_6))),(min(min(min(min(min("
            "one_min_c0_2,one_min_c0_3),one_min_c0_4),one_min_c0_5),one_min_c0_6),one_min_c0_7)-"
            "max(max(max(max(max(zero_max_c0_2,zero_max_c0_3),zero_max_c0_4),zero_max_c0_5),"
            "zero_max_c0_6),zero_max_c0_7)))",
        )

    def test_limits_come_from_min_max_checks_only(self):
        measurements = self.measurements()
        by_name = {m["name"]: m for m in measurements}
        self.assertEqual(by_name["swing_c0"]["limits"], {"min": 0.4, "max": 0.6})
        self.assertEqual(by_name["dj_ui_c0"]["limits"], {"max": 0.15})
        self.assertEqual(by_name["trise_ui_c0"]["limits"], {"min": 0.0, "max": 0.2})
        self.assertEqual(by_name["xbrk_c0"]["limits"], {"min": 0.0, "max": 2.1e-11})
        self.assertEqual(by_name["lvspan_c0"]["limits"], {"max": 1e-3})
        self.assertEqual(by_name["itail_dc"]["limits"], {"min": 8e-3, "max": 12e-3})
        self.assertNotIn("limits", by_name["ui_ref"])
        self.assertNotIn("limits", by_name["vpp_c0"])
        limited = {n for n, m in by_name.items() if "limits" in m}
        self.assertEqual(
            limited,
            {n for n, c in self.eye.checks.items() if c.get("min") is not None or c.get("max") is not None},
        )
        self.assertEqual(len(limited), 30)
        self.assertEqual({n for n in self.eye.checks} - limited, {"ui_ref", "ui_tr"})
        for entry in measurements:
            self.assertTrue(set(entry) <= {"name", "spice", "expr", "limits"}, entry)
            self.assertNotIn("spec_row", entry)

    def test_measurements_delegate_to_the_shared_translator_and_tagger(self):
        self.assertIs(batch_mod._measurements, request_inputs_mod.request_measurements)
        expected = envelope_mod.translate_measurements(self.eye, kind="tran")
        with (
            mock.patch.object(
                request_inputs_mod, "_check_shape", wraps=request_inputs_mod._check_shape
            ) as check_shape,
            mock.patch.object(
                request_inputs_mod,
                "translate_measurements",
                wraps=request_inputs_mod.translate_measurements,
            ) as translate,
            mock.patch.object(
                request_inputs_mod, "tag_measurements", wraps=request_inputs_mod.tag_measurements
            ) as tag,
        ):
            measurements = batch_mod._measurements(self.eye, "tran")
        self.assertEqual(
            [call.args[1:] for call in check_shape.call_args_list], list(self.eye.measure.items())
        )
        # No node rewrites and no ``spec_row`` tags: those are the PEX
        # generator's and the envelope's.
        translate.assert_called_once_with(self.eye, node_rewrites=(), kind="tran")
        tag.assert_called_once_with(expected, self.eye, None)
        self.assertEqual(measurements, envelope_mod.tag_measurements(expected, self.eye))

    def test_grid_prepares_the_translation_once_and_shares_it(self):
        """Once per grid path, and the same rendering the standalone request
        builds: the submission and the preview agree with it request for
        request."""
        grid = grid_of(self.eye, corners=["tt", "ff"], temperatures_c=[-40.0, 27.0])
        workdir = make_temp_dir(self) / "work"
        with (
            swept_submit() as submitted,
            mock.patch.object(
                request_inputs_mod,
                "translate_measurements",
                wraps=request_inputs_mod.translate_measurements,
            ) as translate,
        ):
            results = batch_mod.run_swept(self.eye, fake_pdk(), grid, workdir, jobs=2)
            text = batch_mod.dry_run_swept_text(self.eye, fake_pdk(), grid)[0]
        self.assertEqual([r.status for r in results], ["ok"] * len(grid))
        self.assertEqual(translate.call_count, 2)
        self.assertEqual(
            [c.kwargs for c in translate.call_args_list],
            [{"node_rewrites": (), "kind": "tran"}] * 2,
        )
        standalone = self.measurements()
        self.assertEqual(len(standalone), len(self.eye.measure))
        for request in submitted:
            self.assertEqual(request["measurements"], standalone)
        for chunk in text.split("# request ")[1:]:
            self.assertEqual(json.loads(chunk.split("\n", 1)[1])["measurements"], standalone)

    def test_standalone_request_cards_use_the_selected_kind(self):
        """A standalone request renders for the kind its own point selected:
        the default's for a rateless point, the override's for a mapped rate
        -- here an ``op`` override, which a grid mixing the two would refuse
        (``GridPreflightParseTests``)."""
        tb = dataclasses.replace(
            per_rate_testbench(
                self, measure={"x": "TRIG v(x) val=1 rise=1", "y": "m_x*2"}, checks={"y": {"max": 5.0}}
            ),
            analyses_by_rate={742.5: "op"},
        )
        rateless, fast = [make_point()], [make_point(rate_mbps=742.5)]
        self.assertEqual(
            batch_mod.build_swept_request(tb, fake_pdk(), rateless, "b.spice")["measurements"],
            [
                {"name": "x", "spice": ".meas tran x TRIG v(x) val=1 rise=1"},
                {"name": "y", "spice": ".meas tran y PARAM='x*2'", "limits": {"max": 5.0}},
            ],
        )
        self.assertEqual(
            batch_mod.build_swept_request(tb, fake_pdk(), fast, "b.spice")["measurements"],
            [
                {"name": "x", "spice": ".meas op x TRIG v(x) val=1 rise=1"},
                {"name": "y", "spice": ".meas op y PARAM='x*2'", "limits": {"max": 5.0}},
            ],
        )
        self.assertEqual(
            batch_mod.build_swept_request(tb, fake_pdk(), fast, "b.spice")["analysis"],
            {"kind": "op", "args": ""},
        )

    def test_untranslatable_dependencies_fail_request_generation(self):
        """The translator's own refusals -- an unknown ``m_`` reference, a
        dependency cycle, an expression left in ``expr`` form that depends on
        a ``.meas`` card result, a check naming no measurement -- are
        ``BatchError``s here too: a standalone request, the preview and the
        submission all raise before anything is submitted."""
        grid = [make_point(rate_mbps=742.5), make_point(rate_mbps=270.0)]
        for case, measure, checks, message in (
            ("unknown reference", {"x": "v(x)", "y": "m_nothing*x"}, {}, "references unknown"),
            ("cycle", {"x": "m_y+1", "y": "m_x+1"}, {}, "cyclic measurement dependencies"),
            ("unreadable mixed", {"x": "TRIG v(x) val=1 rise=1", "h": "vecmin(v(x))", "bad": "m_x*m_h"}, {},
             "a control-block expression cannot read"),
            ("check names no measurement", {"x": "v(x)"}, {"nope": {"max": 1.0}}, "names no measurement"),
        ):
            with self.subTest(case=case):
                tb = dataclasses.replace(per_rate_testbench(self), measure=measure, checks=checks)
                with self.assertRaisesRegex(batch_mod.BatchError, message):
                    batch_mod.build_swept_request(tb, fake_pdk(), grid[:1], "b.spice")
                with self.assertRaisesRegex(batch_mod.BatchError, message):
                    batch_mod.dry_run_swept_text(tb, fake_pdk(), grid)
                with (
                    mock.patch.object(batch_mod, "_exec_klt") as submit,
                    self.assertRaisesRegex(batch_mod.BatchError, message),
                ):
                    batch_mod.run_swept(tb, fake_pdk(), grid, make_temp_dir(self))
                submit.assert_not_called()

    def test_batch_shape_guards_still_precede_translation(self):
        """The batch leg's shape checks -- a valid ``klt sim`` name, a
        one-line expression (no line feed and no carriage return), raw
        entries and ``PARAM`` formulas included -- run on every entry before
        the translator is consulted, and name the bench."""
        raw = "TRIG v(x) val=1 rise=1"
        for measure, message in (
            ({"9bad": "v(x)"}, "measurement name '9bad' is not a valid klt sim name"),
            ({"9raw": raw}, "measurement name '9raw' is not a valid klt sim name"),
            ({"x": raw, "9par": "m_x*2"}, "measurement name '9par' is not a valid klt sim name"),
            # ``$`` would let a trailing line feed through; the whole name is matched.
            ({"x\n": "v(x)"}, "is not a valid klt sim name"),
            ({"x": "TRIG v(x) val=1 rise=1\nTARG v(x) val=0"}, "'x': expression must be one line"),
            ({"x": "TRIG v(x) val=1 rise=1\rTARG v(x) val=0"}, "'x': expression must be one line"),
            ({"x": raw, "y": "m_x\n*2"}, "'y': expression must be one line"),
            ({"x": "v(x)\n+v(y)"}, "'x': expression must be one line"),
            ({"x": "v(x)\r+v(y)"}, "'x': expression must be one line"),
            ({"x": "v(x)\r\n+v(y)"}, "'x': expression must be one line"),
        ):
            with self.subTest(measure=measure):
                tb = dataclasses.replace(per_rate_testbench(self), measure=measure)
                with (
                    mock.patch.object(request_inputs_mod, "translate_measurements") as translate,
                    self.assertRaises(batch_mod.BatchError) as refused,
                ):
                    batch_mod._measurements(tb, "tran")
                translate.assert_not_called()
                self.assertTrue(str(refused.exception).startswith(f"{tb.name}: "))
                self.assertIn(message, str(refused.exception))

    def test_both_modules_import_in_either_order(self):
        """``klt_envelope`` imports from ``batch``; whichever a caller
        imports first must work."""
        for order in (
            "harness.batch, harness.klt_envelope",
            "harness.klt_envelope, harness.batch",
        ):
            with self.subTest(order=order):
                self._run_isolated(f"import {order}")

    def test_a_batch_preview_loads_no_envelope_module(self):
        """The request inputs both builders share live below both, so building
        a batch request must not load the envelope renderer and verifier
        (issue #1501)."""
        self._run_isolated(
            "from harness import batch\n"
            "from harness.corners import resolve_grid\n"
            "from harness.pdk import PINNED_PDK\n"
            "from harness.testbench import load\n"
            f"tb = load({str(SIM_DIR / 'cml-driver-eye-mask')!r})\n"
            "batch.dry_run_swept_text(tb, PINNED_PDK, list(resolve_grid(tb).points))\n"
            "assert 'harness.klt_envelope' not in sys.modules"
        )

    def _run_isolated(self, statements: str) -> None:
        """Run ``statements`` in a fresh interpreter, with ``harness`` importable."""
        script = f"import sys; sys.path.insert(0, {str(SIM_DIR)!r})\n{statements}"
        proc = subprocess.run(
            [sys.executable, "-c", script], capture_output=True, text=True, check=False
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)


def _deck_shared_lines(deck: str) -> list[str]:
    """The directives of a full local deck that the batch body must also carry.

    Drops exactly what ``batch.build_swept_request`` turns into request
    fields instead of body text -- the ``.lib`` process sections, ``.temp``,
    and the whole ``.control``/``.endc``/``.end`` measurement block -- plus
    the deck's comments, section banners and blank lines. What is left is
    the shared circuit definition, which must match the swept body line for line.
    """
    out: list[str] = []
    in_control = False
    for line in deck.splitlines():
        if in_control:
            if line == ".end":
                in_control = False
            continue
        if line == ".control":
            in_control = True
            continue
        if not line.strip() or line.startswith("*"):
            continue
        if line.startswith(".lib ") or line.startswith(".temp"):
            continue
        out.append(line)
    return out


def _body_shared_lines(body: str) -> list[str]:
    """The swept body's circuit directives, in order."""
    return [
        line
        for line in body.splitlines()
        if line.strip() and not line.startswith("*")
    ]


def _provenance_lines(text: str) -> list[str]:
    """The ``* provenance:`` comment lines of a composer's output.

    ``_deck_shared_lines`` and ``_body_shared_lines`` strip every comment, so
    the provenance line ``runner._prepare_dut`` renders above the DUT
    ``.include`` never reaches that comparison -- a wrong ``sha256`` or
    provenance class on either side would go unnoticed. This is its dedicated
    check: the two composers must emit the identical provenance list, one
    line for a bench with a DUT and none for a bench without one.
    """
    return [
        line for line in text.splitlines() if line.startswith("* provenance:")
    ]


class SharedCompositionTests(unittest.TestCase):
    """The two composers must never drift apart (issue #308).

    At each point, compare the local deck with a one-point sweep from
    ``batch.compose_swept_body``. If one gains a directive the other does not,
    a batch record and a local record of the same bench stop describing the
    same circuit -- and nothing would announce it: both paths would still run,
    still measure, and still write a well-formed record. These tests are that
    alarm. Both composers now assemble the shared directives from one set of
    helpers in ``runner``, so a directive added in the right place reaches
    both; adding one to a single composer instead fails here. The DUT
    provenance comment is compared separately by ``_provenance_lines`` --
    the directive comparison strips comments, so it cannot see that line.

    The sweep over every bench prepares what a grid shares once per bench,
    as ``runner.run_grid`` and ``batch.run_swept`` do: the measurement
    commands for the local deck, and the DUT once for each side. The two
    sides never share one DUT preparation -- the provenance comparison would
    then compare a line with itself.
    """

    def _benches(self):
        for directory in tb_mod.discover(SIM_DIR):
            yield tb_mod.load(directory)

    def test_every_bench_and_point_agrees_on_shared_directives(self):
        pdk = fake_pdk()
        benches = list(self._benches())
        self.assertGreaterEqual(len(benches), 2, "expected several benches to check")
        checked = 0
        for tb in benches:
            # Each side reads and hashes the DUT through its own module's
            # reference, so a composer that came to prepare it differently
            # still fails the provenance comparison below.
            commands = runner_mod._control_commands(tb)
            deck_dut = runner_mod._prepare_dut(tb)
            body_dut = batch_mod._prepare_dut(tb)
            for point in grid_of(tb):
                deck = runner_mod.compose_deck(
                    tb, pdk, point, commands=commands, dut=deck_dut
                )
                body = batch_mod.compose_swept_body(tb, pdk, [point], dut=body_dut)
                self.assertEqual(
                    _deck_shared_lines(deck),
                    _body_shared_lines(body),
                    f"{tb.name} @ {point.corner_id}: the local deck and the "
                    f"batch body disagree on the shared circuit definition",
                )
                deck_provenance = _provenance_lines(deck)
                body_provenance = _provenance_lines(body)
                self.assertEqual(
                    deck_provenance,
                    body_provenance,
                    f"{tb.name} @ {point.corner_id}: the local deck and the "
                    f"batch body disagree on the DUT provenance comment",
                )
                # A renamed prefix would empty both sides and let the
                # comparison above pass vacuously, so the count itself is
                # pinned: one line for a bench with a DUT, none without.
                expected_provenance = 1 if tb.dut is not None else 0
                self.assertEqual(
                    len(deck_provenance),
                    expected_provenance,
                    f"{tb.name} @ {point.corner_id}: expected "
                    f"{expected_provenance} provenance comment on the deck -- "
                    f"_provenance_lines no longer matches what _prepare_dut "
                    f"renders",
                )
                self.assertEqual(
                    len(body_provenance),
                    expected_provenance,
                    f"{tb.name} @ {point.corner_id}: expected "
                    f"{expected_provenance} provenance comment on the batch "
                    f"body -- _provenance_lines no longer matches what "
                    f"_prepare_dut renders",
                )
                checked += 1
        self.assertGreater(checked, 0)

    def test_coverage_spans_dut_and_rate_axis_variants(self):
        """The check above is only a guard if it sees every shape of bench."""
        shapes = {
            (tb.dut is not None, bool(tb.rates_mbps)) for tb in self._benches()
        }
        self.assertIn((True, True), shapes, "no bench with a DUT and a rate axis")
        self.assertIn((False, False), shapes, "no bench without a DUT or rate axis")

    def test_a_directive_added_to_only_one_composer_is_caught(self):
        """The guard fails when the two composers are made to disagree.

        Without this, a guard that silently stopped comparing anything would
        still pass. Injecting a divergence into one composer's shared helper
        must break the comparison.
        """
        tb = tb_mod.load(SIM_DIR / "esd-clamp-cv")
        point = grid_of(tb)[0]
        pdk = fake_pdk()
        real = runner_mod._param_lines

        with mock.patch.object(
            runner_mod,
            "_param_lines",
            lambda t, **kw: real(t, **kw) + [".param extra=1"],
        ):
            # Only compose_deck reads the patched helper. The batch module
            # imported its own reference to the original.
            deck = runner_mod.compose_deck(tb, pdk, point)
            body = batch_mod.compose_swept_body(tb, pdk, [point])
        self.assertNotEqual(_deck_shared_lines(deck), _body_shared_lines(body))

    def test_a_provenance_divergence_is_caught(self):
        """The provenance check fails when the composers' DUT comments drift.

        Give the local deck a tampered provenance comment and let the
        one-point sweep read the DUT. The include and all other directives
        must still match. Altering the rendered comment also checks that
        the comparison recognizes its format (issue #340).
        """
        tb = tb_mod.load(SIM_DIR / "cml-driver-eye")
        point = grid_of(tb)[0]
        pdk = fake_pdk()
        prepared = runner_mod._prepare_dut(tb)
        self.assertTrue(prepared.lines, "the bench must have a DUT to diverge")
        tampered = runner_mod.PreparedDut(
            (prepared.lines[0].replace("sha256 ", "sha256 bogus"), *prepared.lines[1:]),
            prepared.sha256,
        )

        deck = runner_mod.compose_deck(tb, pdk, point, dut=tampered)
        body = batch_mod.compose_swept_body(tb, pdk, [point])
        self.assertEqual(
            _deck_shared_lines(deck),
            _body_shared_lines(body),
            "the directive comparison strips comments, so it must stay "
            "green on a comment-only divergence",
        )
        self.assertNotEqual(_provenance_lines(deck), _provenance_lines(body))


class McRequestTests(unittest.TestCase):
    """``build_mc_request`` -- the Monte Carlo request the mismatch bench submits."""

    def test_monte_carlo_request_pins_sequential_seeds(self):
        request = _mc_request(n=30, seed=20260815)
        self.assertEqual(request["backend"], "batch")
        self.assertEqual(request["batch"]["capacity_wait_s"], 600)
        self.assertEqual(request["analysis"], {"kind": "op", "args": ""})
        self.assertEqual(
            request["monte_carlo"],
            {"n": 30, "seed": 20260815, "vary": "mismatch",
             "seed_mode": "sequential", "seed_scope": "point"},
        )
        self.assertEqual([c["name"] for c in request["corners"]["process"]], ["ff"])

    def test_ngspice_init_is_carried_into_options(self):
        self.assertNotIn("ngspice_init", _mc_request(n=3, seed=1)["options"])
        request = _mc_request(n=3, seed=1, ngspice_init=("set ngbehavior=hsa",))
        self.assertEqual(request["options"]["ngspice_init"], ["set ngbehavior=hsa"])

    def test_deterministic_request_has_no_monte_carlo(self):
        self.assertNotIn("monte_carlo", _mc_request(n=None))

    def test_local_single_unit_request_carries_no_batch_block(self):
        request = _mc_request(n=1, seed=7, backend="local")
        self.assertEqual(request["backend"], "local")
        self.assertNotIn("batch", request)

    def test_temperatures_c_sweeps_multiple_temperatures(self):
        request = batch_mod.build_mc_request(
            fake_pdk(),
            [corners_mod.CORNERS["tt"], corners_mod.CORNERS["ss"]],
            "b.spice",
            measurements=_MC_MEAS,
            temperatures_c=(-40, 27, 125),
        )
        self.assertEqual(request["corners"]["temperature_c"], [-40.0, 27.0, 125.0])
        self.assertTrue(all(isinstance(t, float) for t in request["corners"]["temperature_c"]))

    def test_temperature_argument_validation(self):
        zero_temp = batch_mod.build_mc_request(
            fake_pdk(), [corners_mod.CORNERS["tt"]], "b.spice",
            measurements=_MC_MEAS, temp_c=0.0,
        )
        self.assertEqual(zero_temp["corners"]["temperature_c"], [0.0])
        with self.assertRaises(ValueError):
            batch_mod.build_mc_request(
                fake_pdk(), [corners_mod.CORNERS["tt"]], "b.spice",
                measurements=_MC_MEAS,
            )
        with self.assertRaises(ValueError):
            batch_mod.build_mc_request(
                fake_pdk(), [corners_mod.CORNERS["tt"]], "b.spice",
                measurements=_MC_MEAS, temp_c=27.0, temperatures_c=(27.0,),
            )
        with self.assertRaises(ValueError):
            batch_mod.build_mc_request(
                fake_pdk(), [corners_mod.CORNERS["tt"]], "b.spice",
                measurements=_MC_MEAS, temperatures_c=(),
            )
        with self.assertRaises(TypeError):
            batch_mod.build_mc_request(
                fake_pdk(), [corners_mod.CORNERS["tt"]], "b.spice",
                measurements=_MC_MEAS, temperatures_c="27",
            )

    def test_param_file_extends_models_in_order(self):
        self.assertNotIn("param_file", _mc_request()["models"])
        rel_req = _mc_request(param_file="libs.tech/ngspice/design.ngspice")
        self.assertEqual(
            list(rel_req["models"]), ["pdk", "lib", "param_file"]
        )
        self.assertEqual(
            rel_req["models"]["param_file"], "libs.tech/ngspice/design.ngspice"
        )
        pdk = fake_pdk()
        abs_req = _mc_request(param_file=pdk.design_include)
        self.assertEqual(
            abs_req["models"]["param_file"], "libs.tech/ngspice/design.ngspice"
        )
        with self.assertRaises(ValueError):
            _mc_request(param_file="")

    def test_max_units_per_job_extends_batch_block_only(self):
        self.assertNotIn("max_units_per_job", _mc_request()["batch"])
        batch_req = _mc_request(max_units_per_job=11)
        self.assertEqual(
            list(batch_req["batch"]), ["capacity_wait_s", "max_units_per_job"]
        )
        self.assertEqual(
            batch_req["batch"], {"capacity_wait_s": 600, "max_units_per_job": 11}
        )
        local_req = _mc_request(backend="local", max_units_per_job=11)
        self.assertNotIn("batch", local_req)
        for bad in (0, -3, True):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                _mc_request(max_units_per_job=bad)

    def test_corner_coverage_decodes_numbers_and_lists_missing_names(self):
        """The shared coverage rule (issue #782): only numbers are values,
        and the expected names without one come back in the caller's order."""
        corner = {"measurements": [
            {"name": "a", "value": 1}, {"name": "b", "value": None}, {"name": "c", "value": True},
            {"name": "d"}, {"name": "e", "value": "2"}, {"name": "extra", "value": 3},
            {"name": "a", "value": 4}, {"name": "a", "value": None},
        ]}
        values, missing = batch_mod.corner_coverage(corner, ["e", "c", "a", "d", "f", "b"])
        self.assertEqual(values, {"a": 4.0, "extra": 3.0})
        self.assertEqual([type(v) for v in values.values()], [float, float])
        self.assertEqual(missing, ["e", "c", "d", "f", "b"])
        for empty in ({}, {"measurements": None}, {"measurements": []}):
            self.assertEqual(batch_mod.corner_coverage(empty, ["a"]), ({}, ["a"]))

    def test_corner_coverage_skips_a_number_that_is_not_finite(self):
        """The manifest loader's number rule (issue #1937): NaN, an infinity
        and an integer too large for a float are skipped like a null -- the
        last finite reading under a name stands, and the names left without
        one come back in the caller's order."""
        inf, nan = float("inf"), float("nan")
        corner = {"measurements": [
            {"name": "a", "value": 1}, {"name": "a", "value": 4}, {"name": "a", "value": inf},
            {"name": "b", "value": inf}, {"name": "c", "value": -inf}, {"name": "d", "value": nan},
            {"name": "e", "value": 10**400}, {"name": "f", "value": 1.5e308},
            {"name": "g", "value": 2**1023}, {"name": "h", "value": 2**1024},
        ]}
        values, missing = batch_mod.corner_coverage(corner, ["h", "e", "g", "c", "a", "d", "f", "b"])
        self.assertEqual(values, {"a": 4.0, "f": 1.5e308, "g": float(2**1023)})
        self.assertEqual([type(v) for v in values.values()], [float, float, float])
        self.assertEqual(missing, ["h", "e", "c", "d", "b"])

    def test_diagnostic_summary_keeps_three_and_prefers_the_message(self):
        """The shared formatter (issue #782): at most three diagnostics, each
        its message or, when that is empty or absent, its code."""
        diagnostics = [
            {"code": "E1", "message": "first"},
            {"code": "E2"},
            {"code": "E3", "message": ""},
            {"code": "E4", "message": "fourth"},
        ]
        self.assertEqual(batch_mod.diagnostic_summary({"diagnostics": diagnostics}), "first; E2; E3")
        for corner in ({}, {"diagnostics": None}, {"diagnostics": []}):
            self.assertEqual(batch_mod.diagnostic_summary(corner), "")


class KltSubmitTests(unittest.TestCase):
    """The ``klt sim`` command line, swept retries and failure diagnostics.
    ``subprocess.run`` is stubbed; no klt, PDK or network is used.
    """

    REPORT = {"status": "pass", "corners": []}
    CAPACITY_STDERR = '{"error": {"code": "batch_no_capacity", "message": "fleet is full"}}'

    def setUp(self):
        tmp = make_temp_dir(self)
        self.klt = str(tmp / "klt-stub")
        self.request_path = tmp / "tt_27c_3.30v.request.json"
        self.request_path.write_text(json.dumps(self.REPORT))
        self.out_dir = tmp / "tt_27c_3.30v.out"
        self.cmd = [self.klt, "sim", str(self.request_path), "--backend", "batch",
                    "--wait-for-capacity", "600", "--format", "json", "-o", str(self.out_dir)]

    def test_the_printed_command_is_the_submitted_one_quoted_for_a_shell(self):
        """Issue #2063: the command a signoff writer prints is pasted into a
        shell, so every argument of it is quoted -- the flags are still
        ``sim_command``'s, and a path with nothing to quote prints bare."""
        request, report, out_dir = "env/[7] a.request.json", Path("env/$b.json"), Path("work/it's")
        command, outputs = batch_mod.printed_sim_command(request, report, out_dir)
        self.assertEqual(shlex.split(command), batch_mod.sim_command("klt", request))
        self.assertEqual(shlex.split(outputs), ["--report-out", "env/$b.json", "-o", "work/it's"])
        self.assertEqual(
            batch_mod.printed_sim_command("env/id.request.json", "env/id.json", "work/id"),
            (
                "klt sim env/id.request.json --backend batch --wait-for-capacity 600 --format json",
                "--report-out env/id.json -o work/id",
            ),
        )

    def submit(self, stdout, stderr, code=1):
        proc = subprocess.CompletedProcess(self.cmd, code, stdout=stdout, stderr=stderr)
        with mock.patch("subprocess.run", return_value=proc):
            return batch_mod._submit_swept(self.request_path, self.out_dir, self.klt)

    def diagnosis(self, code, stderr):
        """``_no_json_message`` for a run that exited ``code`` with empty
        stdout and ``stderr``."""
        submission = self.submit("", stderr, code)
        return batch_mod._no_json_message(submission.attempts[-1][1], submission.error)

    def test_submit_waits_for_capacity_and_returns_process_and_transcript(self):
        proc = subprocess.CompletedProcess(
            self.cmd, 0, stdout=json.dumps(self.REPORT), stderr="warn"
        )
        with mock.patch("subprocess.run", return_value=proc) as run:
            got, transcript = batch_mod._exec_klt(self.request_path, self.out_dir, klt=self.klt)
        self.assertIs(got, proc)
        run.assert_called_once_with(self.cmd, capture_output=True, text=True, check=False)
        self.assertEqual(
            transcript,
            f"$ {shlex.join(self.cmd)}\nexit=0\n--- stdout ---\n{json.dumps(self.REPORT)}\n"
            "--- stderr ---\nwarn\n",
        )

    def test_the_returned_command_line_reaches_a_shell_as_the_arguments_launched(self):
        """Issue #2101: the ``$ `` line of a transcript is copied into a
        shell, so it is the launched argument list quoted. Joined with bare
        spaces, a directory named ``eye[1]`` was a pattern that took the
        request and the output directory of the leg in ``eye1`` beside it,
        and a space in a path made one argument two."""
        base = make_temp_dir(self)
        for name, neighbour in PASTE_DIRECTORIES:
            directory = base / name
            directory.mkdir()
            klt = str(directory / "klt-stub")
            request_path, out_dir = directory / "swept.request.json", directory / "swept.out"
            if neighbour:
                # What the leg beside this one leaves for the pattern to find.
                (base / neighbour / out_dir.name).mkdir(parents=True)
                for taken in (klt, request_path):
                    (base / neighbour / Path(taken).name).write_text("the neighbour's\n")
            for resume in (False, True):
                with self.subTest(directory=name, resume=resume):
                    with mock.patch(
                        "subprocess.run",
                        side_effect=lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, "{}", ""),
                    ) as run:
                        proc, transcript = batch_mod._exec_klt(request_path, out_dir, klt=klt, resume=resume)
                    [launched] = [call.args[0] for call in run.call_args_list]
                    self.assertEqual(
                        launched,
                        [klt, "sim", str(request_path), "--backend", "batch", "--wait-for-capacity", "600",
                         "--format", "json", "-o", str(out_dir)] + (["--resume"] if resume else []),
                    )
                    line, rest = transcript.split("\n", 1)
                    self.assertEqual(rest, "exit=0\n--- stdout ---\n{}\n--- stderr ---\n\n")
                    [command] = logged_commands(transcript)
                    self.assertEqual(line, f"$ {command}")
                    for shell in PASTE_SHELLS:
                        self.assertEqual(pasted_argv(shell, command, base), launched, shell)
                    # The text both log writers keep for the same submit.
                    self.assertEqual(batch_mod._attempt_transcript([("", proc)], include_stdout=True), transcript)
                    self.assertEqual(
                        batch_mod._attempt_transcript([("", proc)]), f"{line}\nexit=0\n--- stderr ---\n\n"
                    )

    def test_a_command_given_as_text_or_not_at_all_is_logged_as_it_was(self):
        """Only an argument list is quoted. A process launched from one
        string ran shell text already, and one that names no command logs
        an empty line; arguments that are not strings are quoted as their
        text."""
        for args, line in (
            (["klt", "sim", Path("a b/r.json"), 600], "klt sim 'a b/r.json' 600"),
            (("klt", "sim", "eye[1]"), "klt sim 'eye[1]'"),
            (["klt", "sim", "plain/r.json", "--resume"], "klt sim plain/r.json --resume"),
            ("klt sim 'a b' $HOME", "klt sim 'a b' $HOME"),
            ([], ""), ((), ""), ("", ""), (None, ""),
        ):
            with self.subTest(args=args):
                proc = subprocess.CompletedProcess(args, 2, "out", "err")
                self.assertEqual(batch_mod._command_line(proc), line)
                self.assertEqual(
                    batch_mod._attempt_transcript([("=== again ===\n", proc)], include_stdout=True),
                    f"=== again ===\n$ {line}\nexit=2\n--- stdout ---\nout\n--- stderr ---\nerr\n",
                )

    def test_a_coded_capacity_envelope_with_no_report_is_a_refusal(self):
        """The exit-1 error envelope klt prints when the fleet refused the
        launch, with nothing on stdout (issue #899): each capacity code is
        matched on the code, never on the message."""
        for code in ("batch_no_capacity", "batch_concurrency_cap"):
            with self.subTest(code=code):
                error = {"command": "sim", "message": BATCH_FAULT, "code": code}
                stderr = "klt sim: waiting for capacity\n" + json.dumps(
                    {"schema_version": 1, "error": error}, indent=2
                ) + "\n"
                self.assertEqual(self.submit("", stderr).refusal, code)
                # Whitespace-only stdout qualifies at any exit status.
                submission = self.submit(" \t\n", stderr, code=0)
                self.assertEqual(submission.refusal, code)
                self.assertEqual(submission.resubmits, batch_mod.CAPACITY_RESUBMITS)

    def test_no_other_outcome_is_a_refusal(self):
        """A bare stderr line that only mentions capacity, an uncoded or
        differently coded envelope, and silence all end the request."""
        uncoded = json.dumps({"schema_version": 1, "error": {"message": BATCH_FAULT}}, indent=2)
        other = json.dumps(
            {"schema_version": 1, "error": {"message": BATCH_FAULT, "code": "batch_submit_failed"}},
            indent=2,
        )
        for case, stdout, stderr in (
            ("bare capacity line", "", "batch_no_capacity: fleet is full\n"),
            ("uncoded envelope", "", uncoded + "\n"),
            ("other code", "", other + "\n"),
            ("silent", "", ""),
        ):
            with self.subTest(case=case):
                submission = self.submit(stdout, stderr)
                self.assertEqual(submission.refusal, "")
                self.assertEqual(submission.resubmits, 0)

    def test_invalid_stdout_preserves_the_capacity_diagnostic_without_a_retry(self):
        for stdout in ("malformed", "[]"):
            with self.subTest(stdout=stdout):
                submission = self.submit(stdout, self.CAPACITY_STDERR)
                self.assertIsNone(submission.report)
                self.assertEqual(submission.refusal, "")
                self.assertEqual(submission.resubmits, 0)
                self.assertEqual(
                    batch_mod._no_json_message(submission.attempts[-1][1], submission.error),
                    "klt sim exit 1, no JSON report: [batch_no_capacity] fleet is full",
                )

    def test_a_report_skips_the_stderr_decoder_even_with_a_capacity_code(self):
        with mock.patch.object(batch_mod, "_stderr_error", wraps=batch_mod._stderr_error) as decode:
            submission = self.submit(json.dumps(self.REPORT), self.CAPACITY_STDERR)
        decode.assert_not_called()
        self.assertEqual(submission.report, self.REPORT)
        self.assertEqual(submission.refusal, "")
        self.assertEqual(submission.resubmits, 0)

    def test_no_json_report_names_the_last_stderr_line(self):
        # The diagnosis is the exit status plus the last stderr line -- the
        # line a ``batch_no_capacity`` refusal lands on -- or ``no output``
        # when klt said nothing at all.
        for stderr, expected in (
            ("noise\nbatch_no_capacity: fleet is full\n", "batch_no_capacity: fleet is full"),
            ("", "no output"),
        ):
            with self.subTest(stderr=stderr):
                self.assertEqual(
                    self.diagnosis(4, stderr), f"klt sim exit 4, no JSON report: {expected}"
                )

    def test_no_json_report_names_the_json_error_envelopes_message(self):
        envelope = {"schema_version": 1, "error": {"command": "sim", "message": BATCH_FAULT}}
        for prefix in ("", 'INFO submitting job\nINFO {"attempt": 1}\n'):
            with self.subTest(prefix=prefix):
                stderr = prefix + json.dumps(envelope, indent=2) + "\n"
                self.assertEqual(
                    self.diagnosis(1, stderr), f"klt sim exit 1, no JSON report: {BATCH_FAULT}"
                )

    def test_no_json_report_names_the_json_error_envelopes_code_and_message(self):
        # klt classifies a fault in ``error.code`` beside the prose, and the
        # record carries both: a capacity refusal and a provisioning failure
        # stay tellable apart by code alone (issue #807).
        for code, recorded in (
            ("batch_submit_failed", "batch_submit_failed"),
            ("batch_no_capacity", "batch_no_capacity"),
            ("  batch_submit_failed  ", "batch_submit_failed"),
        ):
            for prefix in ("", 'INFO submitting job\nINFO {"attempt": 1}\n'):
                with self.subTest(code=code, prefix=prefix):
                    error = {"command": "sim", "message": BATCH_FAULT, "code": code}
                    envelope = json.dumps({"schema_version": 1, "error": error}, indent=2)
                    self.assertEqual(
                        self.diagnosis(1, prefix + envelope + "\n"),
                        f"klt sim exit 1, no JSON report: [{recorded}] {BATCH_FAULT}",
                    )

    def test_a_blank_or_non_string_code_keeps_the_message_only_diagnosis(self):
        # Only a nonempty string ``error.code`` is a classification; anything
        # else records exactly what an envelope without a code records.
        for code in (..., "", "   ", 5, None):
            with self.subTest(code=code):
                error = {"command": "sim", "message": BATCH_FAULT}
                if code is not ...:
                    error["code"] = code
                envelope = json.dumps({"schema_version": 1, "error": error}, indent=2)
                self.assertEqual(
                    self.diagnosis(1, envelope + "\n"),
                    f"klt sim exit 1, no JSON report: {BATCH_FAULT}",
                )

    def test_stderr_json_without_an_error_message_keeps_the_last_line_diagnosis(self):
        for stderr, expected in (
            ('noise\n{"error": {"message": "cut off\n', '{"error": {"message": "cut off'),
            ('warn\n{"error": {"code": "E_BATCH"}}\n', '{"error": {"code": "E_BATCH"}}'),
            ('{"error": {"message": "  "}}\n', '{"error": {"message": "  "}}'),
            ('{"error": "batch backend failed"}\n', '{"error": "batch backend failed"}'),
        ):
            with self.subTest(stderr=stderr):
                self.assertEqual(
                    self.diagnosis(1, stderr), f"klt sim exit 1, no JSON report: {expected}"
                )

    def test_only_the_final_top_level_stderr_diagnostic_supplies_the_reason(self):
        retry = '{"error": {"message": "retrying subnet lookup"}}'
        capacity = "batch_no_capacity: fleet is full"
        malformed = '{"error": {"message": "cut off"'
        nested = json.dumps({"attempt": json.loads(retry)}, indent=2)
        terminal = json.dumps({"error": {"message": BATCH_FAULT}}, indent=2)
        for stderr, expected in (
            (f"{retry}\n{capacity}", capacity),
            (f"{retry}\n{terminal}", BATCH_FAULT),
            (f"{retry}\n{malformed}", malformed),
            (nested, "}"),
            (f'{{"attempt":\n{retry}', retry),
            (f"INFO last retry: {retry}", f"INFO last retry: {retry}"),
        ):
            with self.subTest(stderr=stderr):
                self.assertEqual(
                    self.diagnosis(1, stderr + "\n"), f"klt sim exit 1, no JSON report: {expected}"
                )


class EngineVersionTests(unittest.TestCase):
    """The record's engine line has one rendering rule (issue #381); the
    per-report field read is ``engine_version_from_report`` (issue #578)."""

    MIXED = ("ngspice-48", "47", "46", "47", "", "ngspice-46")

    @staticmethod
    def _results(versions):
        return [
            runner_mod.PointResult(point=make_point(), status="ok", engine_version=v)
            for v in versions
        ]

    def test_reads_a_reports_version(self):
        self.assertEqual(
            batch_mod.engine_version_from_report({"environment": {"engine_version": "47"}}), "47"
        )
        self.assertEqual(
            batch_mod.engine_version_from_report({"environment": {"engine_version": "ngspice-48"}}),
            "ngspice-48",
        )

    def test_absent_null_and_empty_fields_read_as_empty(self):
        reports = (
            {},
            {"environment": None},
            {"environment": {}},
            {"environment": {"engine_version": None}},
            {"environment": {"engine_version": ""}},
        )
        for report in reports:
            with self.subTest(report=report):
                self.assertEqual(batch_mod.engine_version_from_report(report), "")

    def test_mixed_versions_are_sorted_and_deduplicated_before_prefixing(self):
        expected = "ngspice-46, ngspice-47, ngspice-46, ngspice-48"
        self.assertEqual(batch_mod.engine_summary(self._results(self.MIXED)), expected)

    def test_unreported_when_no_point_reports_a_version(self):
        self.assertEqual(
            batch_mod.engine_summary(self._results(("", ""))), "unreported (batch)"
        )
        self.assertEqual(batch_mod.engine_summary([]), "unreported (batch)")


class JobIdTests(unittest.TestCase):
    """The job id of a ``klt sim`` receipt is read through the one
    ``job_ids_from_report`` reader (issue #660), so a receipt layout change
    is one edit."""

    def test_reads_the_receipts_job_id(self):
        self.assertEqual(
            batch_mod.job_ids_from_report({"environment": {"remote": {"job_id": "job-a"}}}), ["job-a"]
        )

    def test_numeric_job_id_reads_as_a_string(self):
        self.assertEqual(
            batch_mod.job_ids_from_report({"environment": {"remote": {"job_id": 20261214001}}}),
            ["20261214001"],
        )

    def test_absent_and_null_fields_read_as_empty(self):
        reports = (
            {},
            {"environment": None},
            {"environment": {}},
            {"environment": {"remote": None}},
            {"environment": {"remote": {}}},
            {"environment": {"remote": {"job_id": None}}},
            {"environment": {"remote": {"job_id": ""}}},
        )
        for report in reports:
            with self.subTest(report=report):
                self.assertEqual(batch_mod.job_ids_from_report(report), [])

    def test_job_ids_roll_up_for_a_split_run_and_fall_back_to_the_one_job(self):
        """A split run's receipt names every fleet job in ``job_ids``; an
        unsplit run names its one ``job_id``; a falsy id is no job; an empty
        roll-up still takes precedence over a flat id."""
        self.assertEqual(
            batch_mod.job_ids_from_report({"environment": {"remote": {"job_ids": ["a", 0, None, "b"], "job_id": "z"}}}),
            ["a", "b"],
        )
        self.assertEqual(
            batch_mod.job_ids_from_report({"environment": {"remote": {"job_ids": [], "job_id": "z"}}}), []
        )

    def test_fleet_receipts_skip_a_shard_that_never_returned(self):
        self.assertEqual(
            batch_mod.fleet_receipts({"environment": {"remote": {"fleet": [{"job_id": "a"}, None, "x", {"job_id": "b"}]}}}),
            [{"job_id": "a"}, {"job_id": "b"}],
        )
        self.assertEqual(
            batch_mod.fleet_receipts({"environment": {"remote": {"job_id": "z"}}}), [{"job_id": "z"}]
        )
        self.assertEqual(batch_mod.fleet_receipts({"environment": {"remote": {}}}), [])


class ReceiptStagingTests(unittest.TestCase):
    """``_models_staged_from_receipt``: the one reader of the worker's staging
    state, for the record's "Model inputs" line (issue #1027's territory):
    ``True``/``False`` per the receipt, and anything else -- an older
    receipt, a missing, null or non-boolean field, an unavailable worker
    environment -- is ``None`` (unknown), never a guess."""

    def test_the_workers_staging_state_is_read_from_its_receipt(self):
        for staged, expected in ((True, True), (False, False)):
            with self.subTest(staged=staged):
                receipt = {"job_id": "j", "worker_environment": {"pdk": {"models_staged": staged}}}
                self.assertIs(batch_mod._models_staged_from_receipt(receipt), expected)

    def test_missing_or_unavailable_worker_metadata_stays_unknown(self):
        # Not-yet-nested path, null worker_environment, absent or null field,
        # a non-boolean, a block that is not a mapping: all unknown.
        receipts = (
            {}, {"pdk": {"models_staged": True}}, {"worker_environment": None},
            {"worker_environment": {}}, {"worker_environment": {"pdk": {}}},
            {"worker_environment": {"pdk": None}},
            {"worker_environment": {"pdk": {"models_staged": None}}},
            {"worker_environment": {"pdk": {"models_staged": "true"}}},
            {"worker_environment": {"pdk": {"models_staged": 1}}},
            {"worker_environment": "unavailable"},
            {"worker_environment": {"pdk": "unavailable"}},
            {"worker_environment": [{"pdk": {"models_staged": True}}]},
            {"worker_environment": {"pdk": [{"models_staged": True}]}},
        )
        for receipt in receipts:
            with self.subTest(receipt=receipt):
                self.assertIsNone(batch_mod._models_staged_from_receipt(receipt))


class WorkerPdkTests(unittest.TestCase):
    """``worker_pdk``: the one walk to a receipt's ``worker_environment.pdk``
    block, shared by the record's staging reader and ``verify``'s stamp
    summary (issue #2147). A receipt without a mapping there reads as ``{}``,
    so neither reader has to guard the path itself."""

    def test_the_pdk_mapping_is_returned_as_the_receipt_holds_it(self):
        pdk = {"stamp_text": "stamp-a", "models_staged": True, "variant": "gf180mcuD"}
        receipt = {"job_id": "j", "worker_environment": {"pdk": pdk}}
        self.assertIs(batch_mod.worker_pdk(receipt), pdk)
        empty = {}
        self.assertIs(batch_mod.worker_pdk({"worker_environment": {"pdk": empty}}), empty)

    def test_a_receipt_without_a_pdk_mapping_reads_as_empty(self):
        receipts = (
            {}, {"pdk": {"stamp_text": "stamp-a"}}, {"worker_environment": None},
            {"worker_environment": {}}, {"worker_environment": {"pdk": None}},
            {"worker_environment": "unavailable"}, {"worker_environment": 0},
            {"worker_environment": [{"pdk": {"stamp_text": "stamp-a"}}]},
            {"worker_environment": {"pdk": "unavailable"}},
            {"worker_environment": {"pdk": 7}},
            {"worker_environment": {"pdk": [{"stamp_text": "stamp-a"}]}},
        )
        for receipt in receipts:
            with self.subTest(receipt=receipt):
                self.assertEqual(batch_mod.worker_pdk(receipt), {})


class AssemblyTests(unittest.TestCase):
    """The record path's exact-once rule over a returned grid (issues #786,
    #910): ``assemble`` and ``grid_coverage`` hold a report to the grid
    before anything becomes a record."""

    def setUp(self):
        self.points = [make_point(temp_c=t) for t in (-40.0, 27.0, 125.0)]

    def test_assemble_rejects_missing_duplicate_unexpected(self):
        ok = [_result(p) for p in self.points]
        batch_mod.assemble(self.points, ok)
        with self.assertRaisesRegex(batch_mod.BatchError, "missing point"):
            batch_mod.assemble(self.points, ok[:2])
        with self.assertRaisesRegex(batch_mod.BatchError, "duplicate point"):
            batch_mod.assemble(self.points, ok + ok[:1])
        with self.assertRaisesRegex(batch_mod.BatchError, "unexpected point"):
            batch_mod.assemble(self.points[:2], ok)

    def test_assemble_returns_results_in_grid_order(self):
        ok = [_result(p) for p in self.points]
        out = batch_mod.assemble(self.points, list(reversed(ok)))
        self.assertEqual(len(out), len(ok))
        for got, want in zip(out, ok):
            self.assertIs(got, want)

    def test_distinct_points_sharing_a_log_name_still_count_as_duplicates(self):
        points = [make_point(vdd=v) for v in (2.97, 2.974)]
        self.assertEqual(points[0].corner_id, points[1].corner_id)
        with self.assertRaisesRegex(batch_mod.BatchError, "duplicate point"):
            batch_mod.assemble(points, [_result(p) for p in points])

    def test_assemble_reports_all_problems_in_diagnostic_order(self):
        a, b, c = (p.corner_id for p in self.points)
        _, rb, rc = (_result(p) for p in self.points)
        stray = [_result(make_point(corner=k)) for k in ("ff", "sf")]
        x, y = (r.point.corner_id for r in stray)
        for name, results, problems in (
            ("stray first, two points twice", [stray[0], rc, rc, rb, rb],
             f"missing point {a}; duplicate point {b} (x2); duplicate point {c} (x2); "
             f"unexpected point {x}"),
            ("three copies, two strays", [stray[1], rb, rc, rb, stray[0], rb, stray[0]],
             f"missing point {a}; duplicate point {b} (x3); "
             f"unexpected point {y}; unexpected point {x}; unexpected point {x}"),
        ):
            with self.subTest(case=name):
                with self.assertRaises(batch_mod.BatchError) as caught:
                    batch_mod.assemble(self.points, results)
                self.assertEqual(
                    str(caught.exception), "batch grid not fully accounted for: " + problems
                )

    def test_grid_coverage_is_the_one_exact_once_rule_for_returned_grids(self):
        # Batch PVT and the signoff envelope both count returned ids through
        # this helper (issue #786): mismatches come back in grid order with
        # their entry counts, unexpected ids in arrival order keeping their
        # repeats, and the grid-ordered results only once the grid is whole.
        a, b, c = (p.corner_id for p in self.points)
        ra, rb, rc = (_result(p) for p in self.points)
        rx = _result(make_point(corner="ff"))
        x = rx.point.corner_id

        whole = batch_mod.grid_coverage(self.points, [rc, ra, rb])
        self.assertEqual((whole.mismatches, whole.unexpected), ((), ()))
        self.assertEqual([r.point.corner_id for r in whole.ordered], [a, b, c])
        self.assertIs(whole.ordered[1], rb)

        part = batch_mod.grid_coverage(self.points, [rb, rx, rc, rb, rx])
        self.assertEqual(part.mismatches, ((a, 0), (b, 2)))
        self.assertEqual(part.unexpected, (x, x))
        self.assertEqual(part.ordered, ())


class BatchCliFlagTests(unittest.TestCase):
    """The batch-only flags at the CLI: the preview is the swept request(s),
    ``--stage-models`` reaches every one of them, and the local default is
    unchanged."""

    def _preview(self, tb: tb_mod.Testbench, *extra: str) -> tuple[str, str]:
        """The real CLI's ``--backend batch --dry-run`` on ``tb``'s own
        directory: the PDK lookup stubbed, ``subprocess.run`` mocked so a
        submit would show, and the scratch directory kept out of the repo.
        Returns ``(stdout, stderr)``."""
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("subprocess.run") as run, mock.patch.object(
            cli_mod, "find_pdk", return_value=fake_pdk()
        ), mock.patch.object(cli_mod, "WORK_DIR", make_temp_dir(self)), contextlib.redirect_stdout(
            out
        ), contextlib.redirect_stderr(err):
            code = cli_mod.main([str(tb.directory), "--backend", "batch", "--dry-run", *extra])
        self.assertEqual(code, cli_mod.EXIT_OK, err.getvalue())
        run.assert_not_called()
        self.assertIn("nothing submitted", err.getvalue())
        return out.getvalue(), err.getvalue()

    def test_local_backend_rejects_batch_flags_before_pdk_lookup(self):
        for flags, rejected in (
            (["--dry-run"], "--dry-run"),
            (["--stage-models"], "--stage-models"),
            (["--stage-models", "--dry-run"], "--dry-run"),
        ):
            with self.subTest(flags=flags):
                with (
                    mock.patch.object(cli_mod, "find_pdk") as find_pdk,
                    contextlib.redirect_stderr(io.StringIO()) as err,
                ):
                    code = cli_mod.main(["esd-clamp-cv", *flags])
                find_pdk.assert_not_called()
                self.assertEqual(code, cli_mod.EXIT_ENVIRONMENT)
                self.assertEqual(
                    err.getvalue().strip(), f"error: {rejected} is only meaningful with --backend batch"
                )

    def test_local_default_unchanged(self):
        args = cli_mod.build_parser().parse_args(["esd-clamp-cv"])
        self.assertEqual(args.backend, "local")
        point = make_point()
        d = runner_mod.PointResult(point=point, status="ok").as_dict()
        self.assertNotIn("backend", d)
        self.assertNotIn("batch_job_id", d)
        self.assertNotIn("models_staged", d)

    def test_the_default_preview_is_the_swept_requests_and_stages_no_models(self):
        tb = per_rate_testbench(self)
        with mock.patch.object(
                request_inputs_mod,
                "translate_measurements",
                wraps=request_inputs_mod.translate_measurements,
            ) as translate:
            text, err = self._preview(tb)
        # Both documents and the summary's count come from one rendering.
        translate.assert_called_once()
        grid = grid_of(tb)
        # The printed documents are exactly what the submission would write,
        # byte for byte, and name no staging option.
        self.assertEqual(
            text,
            batch_mod.dry_run_swept_text(
                tb, fake_pdk(), grid, max_concurrent_jobs=batch_mod.MAX_IN_FLIGHT
            )[0],
        )
        self.assertNotIn("stage_model_inputs", text)
        self.assertEqual(text.count("# request "), 2)
        self.assertIn(f"# 2 request(s) over {len(grid)} point(s); nothing submitted", err)

    def test_stage_models_prints_the_option_on_every_request(self):
        tb = per_rate_testbench(self)
        text, _ = self._preview(tb, "--stage-models")
        chunks = text.split("# request ")[1:]
        self.assertEqual(len(chunks), 2)
        for chunk in chunks:
            request = json.loads(chunk.split("\n", 1)[1])
            self.assertIs(request["options"]["stage_model_inputs"], True)

    def test_a_single_point_probe_previews_as_one_valid_request(self):
        """The README's fleet probe -- one process corner, temperature and
        supply -- is a one-unit swept request over the bench's default
        analysis, and the preview prints it whole."""
        tb = tb_mod.load(SIM_DIR / "esd-clamp-cv")
        text, err = self._preview(
            tb, "--corners", "tt", "--temps", "27", "--supply", "3.30", "--supply-tol", "0"
        )
        points = grid_of(
            tb, corners=["tt"], temperatures_c=[27.0], nominal_supply_v=3.30, supply_tolerance=0
        )
        [point] = points
        self.assertEqual((point.corner.name, point.temp_c, point.vdd), ("tt", 27.0, 3.3))
        self.assertEqual(text.count("# request "), 1)
        heading, _, document = text.partition("\n")
        self.assertEqual(heading, "# request swept: 1 unit(s), analysis ac lin 1 100meg 100meg")
        request = json.loads(document)
        self.assertEqual(request["netlist"], "swept.body.spice")
        self.assertEqual([c["name"] for c in request["corners"]["process"]], ["tt"])
        self.assertEqual(request["corners"]["temperature_c"], [27.0])
        self.assertEqual(request["corners"]["params"], {"vdd_val": [3.3]})
        self.assertEqual(request["corners"]["temperature_param"], "temp_c")
        self.assertEqual(request["analysis"], {"kind": "ac", "args": "lin 1 100meg 100meg"})
        self.assertEqual([m["name"] for m in request["measurements"]], list(tb.measure))
        self.assertEqual(request["backend"], "batch")
        self.assertEqual(request["batch"]["job_ceiling_check"], "split")
        self.assertIn("# 1 request(s) over 1 point(s); nothing submitted", err)


class DryRunPreflightTests(unittest.TestCase):
    """Issue #504: the ``--dry-run`` preview runs the submission's grid
    preflight.

    A bench whose default ``analyses`` lists two lines while its selected
    rate maps to one per-rate window used to preview cleanly -- the request
    builder read only the selected rate's line -- and then fail on
    submission, whose preflight also reads the default list. Both modes now
    reject it before any request is printed or submitted, and a valid
    two-rate preview still prints each rate's own window.
    """

    def _cli(self, tb: tb_mod.Testbench, *extra: str):
        """The real CLI on ``tb``'s own directory: the PDK lookup stubbed,
        the scratch directory kept out of the repo and the submitter
        replaced by a mock, so a grid that slipped past the preflight would
        show up as a submit call. Returns ``(code, stdout, stderr,
        submit_mock)``."""
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(
            cli_mod, "find_pdk", return_value=fake_pdk()
        ), mock.patch.object(cli_mod, "WORK_DIR", make_temp_dir(self)), mock.patch.object(
            batch_mod, "_exec_klt"
        ) as submit, contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli_mod.main(
                [str(tb.directory), "--backend", "batch", "--no-write", "--quiet", *extra]
            )
        return code, out.getvalue(), err.getvalue(), submit

    def test_preview_rejects_a_two_analysis_default_before_printing_requests(self):
        tb = per_rate_testbench(self, analyses=[DEFAULT_TRAN_LINE, "op"])
        code, out, err, submit = self._cli(tb, "--dry-run", "--rates", "742.5")
        self.assertEqual(code, cli_mod.EXIT_ENVIRONMENT)
        self.assertIn("exactly one analysis", err)
        self.assertNotIn("# request ", out)
        submit.assert_not_called()

    def test_submission_rejects_the_same_grid_before_submitting(self):
        tb = per_rate_testbench(self, analyses=[DEFAULT_TRAN_LINE, "op"])
        code, out, err, submit = self._cli(tb, "--rates", "742.5")
        self.assertEqual(code, cli_mod.EXIT_SIM_ERROR)
        self.assertIn("exactly one analysis", err)
        self.assertNotIn("# request ", out)
        submit.assert_not_called()

    def test_valid_two_rate_preview_emits_each_rate_window(self):
        tb = per_rate_testbench(self)
        code, out, _, submit = self._cli(tb, "--dry-run", "--corners", "tt", "--temps", "27")
        self.assertEqual(code, cli_mod.EXIT_OK)
        grid = grid_of(tb, corners=["tt"], temperatures_c=[27.0])
        # The preflight changed nothing about what a valid preview prints.
        self.assertEqual(
            out,
            batch_mod.dry_run_swept_text(
                tb, fake_pdk(), grid, max_concurrent_jobs=batch_mod.MAX_IN_FLIGHT
            )[0],
        )
        chunks = out.split("# request ")[1:]
        self.assertEqual(len(chunks), 2)
        seen_rates = set()
        for chunk in chunks:
            request = json.loads(chunk.split("\n", 1)[1])
            rate = request["corners"]["params"]["rate_val"][0]
            line = SHORT_TRAN_LINE if rate == 742.5 else DEFAULT_TRAN_LINE
            kind, args = line.split(None, 1)
            self.assertEqual(request["analysis"], {"kind": kind, "args": args})
            seen_rates.add(rate)
        self.assertEqual(seen_rates, {742.5, 270.0})
        submit.assert_not_called()


class GridPreparationTests(unittest.TestCase):
    """What one leg prepares once and shares across its requests and bodies.

    Issues #610, #665, #718 and #690: the preflight's one measurements
    rendering and each rate's one parsed analysis reach every request, and
    the preview prints the very documents the submission writes. Issues #675
    and #710: the leg's PDK version and DUT preparation are read once, after
    the preflight and before any body is composed, and nothing caches them
    beyond the leg. Issue #796: ``--solver-method`` rides in the one circuit
    body of a request. No PDK, no klt: ``SOURCES`` and the DUT are files in a
    temporary directory and the submit is the in-process canned report.

    Only the tests that call :meth:`eye_mask` read the committed
    ``cml-driver-eye-mask``: 90 points over two rates, whose 270.0 Mbps
    window repeats the default's text, so the grid renders once and parses
    the default and the one window that differs. Every other test builds its
    own bench and does not depend on that one loading.
    """

    def eye_mask(self, **overrides):
        """A fresh load of the committed ``cml-driver-eye-mask`` and its
        grid under ``overrides`` (the whole grid when there are none)."""
        tb = tb_mod.load(SIM_DIR / "cml-driver-eye-mask")
        return tb, grid_of(tb, **overrides)

    @contextlib.contextmanager
    def rendered_kinds(self):
        """Record the analysis kind of every measurement rendering made
        inside the block."""
        seen = []
        render = batch_mod._measurements

        def spy(tb, kind):
            seen.append(kind)
            return render(tb, kind)

        with mock.patch.object(batch_mod, "_measurements", spy):
            yield seen

    def groups(self, tb, points):
        return batch_mod._analysis_groups(points, batch_mod._preflight(tb, points).analyses)

    def test_the_preview_renders_once_and_parses_the_default_and_one_window(self):
        tb, grid = self.eye_mask()
        self.assertEqual(len(grid), 90)
        self.assertEqual(list(dict.fromkeys(p.rate_mbps for p in grid)), [742.5, 270.0])
        with (
            self.rendered_kinds() as seen,
            parsed_lists() as parsed,
            mock.patch.object(batch_mod, "_prepare_options") as options,
            mock.patch.object(batch_mod, "compose_swept_body") as compose,
        ):
            text = batch_mod.dry_run_swept_text(tb, fake_pdk(), grid, stage_model_inputs=True)[0]
        options.assert_not_called()
        compose.assert_not_called()
        self.assertEqual(seen, ["tran"])
        # The preflight's default and the one window that differs from it
        # (the 270.0 Mbps override repeats the default text, issue #718);
        # the 90 points parse nothing themselves (93 before), and each rate
        # still gets its own window's request.
        self.assertEqual(parsed, [tb.analyses, tb.analyses_for_rate(742.5)])
        self.assertEqual(text.count("# request "), 2)

    def test_the_submission_renders_once_and_writes_the_previews_documents(self):
        """The preview composes nothing, so its ``netlist`` names are a
        promise; the submission keeps it, file for file, and each request
        file holds exactly the preview's own document (the CLI previews with
        the same job bound the leg submits with)."""
        tb, grid = self.eye_mask()
        text = batch_mod.dry_run_swept_text(
            tb, fake_pdk(), grid, stage_model_inputs=True, max_concurrent_jobs=batch_mod.MAX_IN_FLIGHT
        )[0]
        workdir = make_temp_dir(self) / "work"
        with (
            swept_submit() as submitted,
            self.rendered_kinds() as seen,
            parsed_lists() as parsed,
            mock.patch.object(batch_mod, "swept_axes", wraps=batch_mod.swept_axes) as validated,
        ):
            results = batch_mod.run_swept(tb, fake_pdk(), grid, workdir, stage_model_inputs=True)
        # Each submitted group is validated once, for its body and request both.
        self.assertEqual(
            [c.args for c in validated.call_args_list],
            [(group,) for _, group in self.groups(tb, grid)],
        )
        self.assertEqual(seen, ["tran"])
        self.assertEqual(parsed, [tb.analyses, tb.analyses_for_rate(742.5)])
        self.assertEqual([r.status for r in results], ["ok"] * len(grid))
        groups = {analysis: group for analysis, group in self.groups(tb, grid)}
        documents = {}
        for chunk in text.split("# request ")[1:]:
            heading, _, document = chunk.partition("\n")
            documents[heading.split(":", 1)[0].split()[-1]] = document
        self.assertEqual(sorted(documents), ["swept-1", "swept-2"])
        self.assertEqual(len(submitted), 2)
        for request in submitted:
            # A bare basename that resolves, beside the request, to the body
            # composed for the request's points.
            netlist = request["netlist"]
            self.assertEqual(Path(netlist).name, netlist)
            stem = netlist[: -len(".body.spice")]
            self.assertEqual((workdir / f"{stem}.request.json").read_text(), documents[stem])
            self.assertEqual(json.loads(documents[stem]), request)
            written = workdir / netlist
            self.assertTrue(written.is_file(), f"{netlist} missing beside its request")
            analysis = (request["analysis"]["kind"], request["analysis"]["args"])
            self.assertEqual(
                written.read_text(), batch_mod.compose_swept_body(tb, fake_pdk(), groups[analysis])
            )

    def test_each_request_takes_the_shared_measurements_and_its_rates_own_analysis(self):
        tb = per_rate_testbench(self)
        points = grid_of(tb, corners=["tt"], temperatures_c=[27.0])
        prepared = batch_mod._preflight(tb, points)
        groups = batch_mod._analysis_groups(points, prepared.analyses)
        requests = [
            batch_mod.build_swept_request(
                tb, fake_pdk(), group, "b.spice", measurements=prepared.measurements, analysis=analysis
            )
            for analysis, group in groups
        ]
        self.assertEqual(
            [r["analysis"]["args"] for r in requests], ["2e-12 5e-9", "2e-12 20e-9"]
        )
        self.assertEqual(
            dict(prepared.analyses),
            {742.5: ("tran", "2e-12 5e-9"), 270.0: ("tran", "2e-12 20e-9")},
        )
        self.assertEqual(prepared.measurements, tuple(batch_mod._measurements(tb, "tran")))
        self.assertEqual([r["measurements"] for r in requests], [list(prepared.measurements)] * 2)

    def test_prepared_inputs_are_read_only_and_local_to_one_leg(self):
        tb = per_rate_testbench(self)
        points = grid_of(tb, corners=["tt", "ff"], temperatures_c=[-40.0, 27.0])
        preflight = batch_mod._preflight
        build_request = batch_mod.build_swept_request
        prepared = before = None
        requests = []
        handed = []

        def capture_preflight(tb, points):
            nonlocal prepared, before
            prepared = preflight(tb, points)
            before = (prepared.measurements, dict(prepared.analyses))
            return prepared

        def capture_request(tb, pdk, group, body_name, *args, measurements, analysis, **kwargs):
            self.assertIs(measurements, prepared.measurements)
            self.assertIs(analysis, prepared.analyses[group[0].rate_mbps])
            handed.append(analysis)
            request = build_request(
                tb, pdk, group, body_name, *args, measurements=measurements, analysis=analysis, **kwargs
            )
            requests.append(request)
            return request

        with (
            swept_submit(),
            mock.patch.object(batch_mod, "_preflight", capture_preflight),
            mock.patch.object(batch_mod, "build_swept_request", capture_request),
        ):
            batch_mod.run_swept(tb, fake_pdk(), points, make_temp_dir(self) / "work")
        self.assertEqual((prepared.measurements, dict(prepared.analyses)), before)
        self.assertEqual(len(requests), 2)
        # Each request carries its own list copy of the shared rendering ...
        self.assertEqual([r["measurements"] for r in requests], [list(prepared.measurements)] * 2)
        self.assertEqual(len({id(r["measurements"]) for r in requests}), len(requests))
        # ... but the preflight's own parsed analyses, one per rate, not a
        # parse per request or per point.
        self.assertEqual(len({id(a) for a in handed}), 2)
        self.assertEqual(set(map(id, handed)), {id(a) for a in prepared.analyses.values()})
        # And nothing a request could rebind: a frozen result, a tuple
        # rendering and a read-only rate map.
        with self.assertRaises(dataclasses.FrozenInstanceError):
            prepared.measurements = ()
        with self.assertRaises(TypeError):
            prepared.analyses[742.5] = ("op", "")
        # Built per grid, never cached: the next grid gets its own.
        other = batch_mod._preflight(tb, [make_point(corner="tt", temp_c=27.0, rate_mbps=270.0)])
        self.assertIsNot(other, prepared)
        self.assertEqual(dict(other.analyses), {270.0: ("tran", "2e-12 20e-9")})
        self.assertEqual((prepared.measurements, dict(prepared.analyses)), before)

    def test_grid_paths_still_refuse_inexpressible_measurements(self):
        grid = [make_point(rate_mbps=742.5), make_point(rate_mbps=270.0)]
        for case, measure, message in (
            ("invalid name", {"9bad": "v(x)"}, "not a valid klt sim name"),
            ("multiline expression", {"x": "v(x)\n+v(y)"}, "must be one line"),
            ("carriage return", {"x": "v(x)\r+v(y)"}, "must be one line"),
            ("continued raw card", {"x": "TRIG v(x) val=1 rise=1\n+ TARG v(x) val=0 fall=1"},
             "must be one line"),
        ):
            with self.subTest(case=case):
                tb = dataclasses.replace(per_rate_testbench(self), measure=measure)
                with self.assertRaisesRegex(batch_mod.BatchError, message):
                    batch_mod.build_swept_request(tb, fake_pdk(), grid[:1], "b.spice")
                with self.assertRaisesRegex(batch_mod.BatchError, message):
                    batch_mod.dry_run_swept_text(tb, fake_pdk(), grid)
                with mock.patch.object(batch_mod, "_exec_klt") as submit:
                    with self.assertRaisesRegex(batch_mod.BatchError, message):
                        batch_mod.run_swept(tb, fake_pdk(), grid, make_temp_dir(self))
                submit.assert_not_called()

    def test_a_leg_classifies_its_options_once_however_many_requests_it_writes(self):
        """Two rate windows, so two bodies: the option lines are classified
        once per leg (issue #710's shared preparation), and each body is what
        the standalone composer renders from that one preparation."""
        for options in (("method=gear",), ("NoInit = 0", " REFTRACE = 1 ")):
            with self.subTest(options=options):
                tb = dataclasses.replace(per_rate_testbench(self), options=options)
                points = grid_of(tb, corners=["tt"], temperatures_c=[27.0])
                workdir = make_temp_dir(self) / "work"
                with (
                    mock.patch.object(
                        runner_mod, "_normalized_option", wraps=runner_mod._normalized_option
                    ) as normalize,
                    swept_submit(),
                ):
                    results = batch_mod.run_swept(tb, fake_pdk(), points, workdir)
                self.assertEqual(normalize.call_args_list, [mock.call(o) for o in options])
                self.assertEqual([r.status for r in results], ["ok"] * len(points))
                prepared = runner_mod._prepare_options(tb)
                self.assertEqual(
                    sorted(p.name for p in workdir.glob("*.body.spice")),
                    ["swept-1.body.spice", "swept-2.body.spice"],
                )
                for analysis, group in self.groups(tb, points):
                    stem = "swept-1" if analysis[1] == "2e-12 5e-9" else "swept-2"
                    self.assertEqual(
                        (workdir / f"{stem}.body.spice").read_text(),
                        batch_mod.compose_swept_body(tb, fake_pdk(), group, options=prepared),
                    )

    TRANSIENT = {
        "rates_mbps": [742.5],
        "transient": {"tstep_s": 2e-12, "tstop_s": 5e-9},
        "analyses": [SHORT_TRAN_LINE],
    }

    def solver_leg(self, solver_method: str | None):
        plain, _ = dut_testbench(self, **self.TRANSIENT)
        tb = tb_mod.load(plain.directory, solver_method=solver_method) if solver_method else plain
        points = grid_of(tb, temperatures_c=[-40.0, 125.0])
        workdir = make_temp_dir(self) / "work"
        with swept_submit() as requests:
            results = batch_mod.run_swept(tb, fake_pdk(), points, workdir)
        self.assertEqual([r.status for r in results], ["ok"] * len(points))
        return tb, points, workdir, requests

    def test_the_solver_method_rides_in_the_written_body_once_and_no_request_does(self):
        """Issue #796: ``--solver-method`` reaches the body through the
        leg's one ``_prepare_options``; the request carries no method,
        because it rides in the body."""
        tb, points, workdir, requests = self.solver_leg("gear")
        body = (workdir / "swept.body.spice").read_text()
        self.assertEqual(
            [ln for ln in body.splitlines() if ln.startswith(".options method=")],
            [".options method=gear"],
        )
        self.assertEqual(body, batch_mod.compose_swept_body(tb, fake_pdk(), points))
        self.assertEqual(len(requests), 1)
        self.assertNotIn("method", json.dumps(requests[0]))

    def test_a_flag_free_leg_writes_no_method_line(self):
        _, _, workdir, _ = self.solver_leg(None)
        body = (workdir / "swept.body.spice").read_text()
        self.assertNotIn(".options method=", body)
        self.assertIn(".options noinit", body)

    FORMATS = (
        ("named", NAMED_SOURCES, "9a8b7c6d", 1),
        ("legacy", LEGACY_SOURCES, "legacy-install-2024-08-11", 1),
        ("missing", None, "unknown", 0),
    )

    def test_a_leg_reads_the_pdk_version_once_and_every_body_carries_it(self):
        """Two rate windows, so two bodies: still one read of ``SOURCES``
        per leg (issue #675), after the preflight and before any body is
        composed."""
        tb = per_rate_testbench(self)
        points = grid_of(tb, corners=["tt"], temperatures_c=[27.0])
        [(_, fast_group), (_, slow_group)] = self.groups(tb, points)
        for name, sources, version, reads in self.FORMATS:
            with self.subTest(sources=name):
                pdk = metadata_pdk(self, sources)
                workdir = make_temp_dir(self) / "work"
                with swept_submit(), counted_sources_reads() as seen:
                    results = batch_mod.run_swept(tb, pdk, points, workdir)
                self.assertEqual(len(seen), reads)
                self.assertEqual([r.status for r in results], ["ok"] * len(points))
                for stem, group in (("swept-1", fast_group), ("swept-2", slow_group)):
                    body = (workdir / f"{stem}.body.spice").read_text()
                    self.assertEqual(body, batch_mod.compose_swept_body(tb, pdk, group))
                    self.assertIn(f"  pdk=gf180mcuD@{version}: the defaults\n", body)

    def test_standalone_body_reads_the_current_pdk_version_once(self):
        tb = transient_testbench(self)
        pdk = metadata_pdk(self, NAMED_SOURCES)
        points = grid_of(tb, corners=["tt"], temperatures_c=[27.0])
        [(_, group)] = self.groups(tb, points)
        with counted_sources_reads() as reads:
            body = batch_mod.compose_swept_body(tb, pdk, group)
        self.assertEqual(len(reads), 1)
        self.assertIn("  pdk=gf180mcuD@9a8b7c6d: the defaults\n", body)

    def test_the_preview_needs_no_version_lookup(self):
        pdk = metadata_pdk(self, NAMED_SOURCES)
        tb, grid = self.eye_mask()
        with counted_sources_reads() as reads:
            text = batch_mod.dry_run_swept_text(tb, pdk, grid)[0]
        self.assertEqual(reads, [])
        self.assertEqual(text.count("# request "), 2)
        self.assertNotIn("pdk=gf180mcuD@", text)

    def test_an_empty_leg_reads_no_metadata_no_dut_and_prepares_nothing(self):
        pdk = metadata_pdk(self, NAMED_SOURCES)
        tb, dut = dut_testbench(self)
        with (
            swept_submit() as submitted,
            counted_sources_reads() as reads,
            counted_byte_reads(dut) as dut_reads,
            mock.patch.object(batch_mod, "_prepare_options") as options,
        ):
            self.assertEqual(batch_mod.run_swept(tb, pdk, [], make_temp_dir(self) / "work"), [])
        self.assertEqual((reads, dut_reads, submitted), ([], [], []))
        options.assert_not_called()

    def test_a_later_leg_observes_a_changed_sources_file(self):
        pdk = metadata_pdk(self, NAMED_SOURCES)
        tb, points = self.eye_mask(corners=["tt"], temperatures_c=[27.0])

        def leg(expect_reads: int) -> dict[str, str]:
            workdir = make_temp_dir(self) / "work"
            with swept_submit(), counted_sources_reads() as reads:
                batch_mod.run_swept(tb, pdk, points, workdir)
            self.assertEqual(len(reads), expect_reads)
            return {p.name: p.read_text() for p in workdir.glob("*.body.spice")}

        first = leg(1)
        (pdk.path / "SOURCES").write_text(LEGACY_SOURCES)
        # Read again for the new leg, which now carries the changed version.
        second = leg(1)
        for body in second.values():
            self.assertIn("  pdk=gf180mcuD@legacy-install-2024-08-11: the defaults\n", body)
        self.assertNotEqual(second, first)
        (pdk.path / "SOURCES").unlink()
        third = leg(0)
        for body in third.values():
            self.assertIn("  pdk=gf180mcuD@unknown: the defaults\n", body)

    def test_a_leg_reads_the_dut_once_and_every_result_carries_its_digest(self):
        """Issue #710: one read and hash of the DUT per leg, before any body
        is composed; each body takes the provenance comment and include
        rendered from that read, and each result the digest it cited."""
        tb, dut = dut_testbench(self)
        points = grid_of(tb, temperatures_c=[-40.0, 27.0, 125.0])
        digest = _expected_dut_digest(dut)
        workdir = make_temp_dir(self) / "work"
        with swept_submit(), counted_byte_reads(dut) as reads:
            results = batch_mod.run_swept(tb, fake_pdk(), points, workdir)
        self.assertEqual(len(reads), 1)
        self.assertEqual([r.status for r in results], ["ok"] * len(points))
        self.assertEqual([r.dut_sha256 for r in results], [digest] * len(points))
        body = (workdir / "swept.body.spice").read_text()
        self.assertEqual(body, batch_mod.compose_swept_body(tb, fake_pdk(), points))
        self.assertIn(f"* provenance: schematic  sha256 {digest}", body)
        self.assertIn(f'.include "{dut}"', body)

    def test_every_result_carries_the_digest_whatever_its_corner_outcome(self):
        """A leg with an errored corner still returns its results, and the
        error point carries the digest the body cited like the passing
        ones; no result serialises the digest into the record."""
        tb, dut = dut_testbench(self)
        points = grid_of(tb, temperatures_c=[-40.0, 27.0, 125.0])
        digest = _expected_dut_digest(dut)
        workdir = make_temp_dir(self) / "work"
        with swept_submit(errored=1), counted_byte_reads(dut) as reads:
            results = batch_mod.run_swept(tb, fake_pdk(), points, workdir)
        self.assertEqual(len(reads), 1)
        self.assertEqual([r.status for r in results], ["error"] + ["ok"] * (len(points) - 1))
        self.assertEqual(results[0].missing, list(tb.measure))
        self.assertEqual({r.dut_sha256 for r in results}, {digest})
        for result in results:
            self.assertNotIn("dut_sha256", result.as_dict())

    def test_standalone_body_reads_the_current_dut_once(self):
        tb, dut = dut_testbench(self)
        points = grid_of(tb, temperatures_c=[27.0])
        with counted_byte_reads(dut) as reads:
            body = batch_mod.compose_swept_body(tb, fake_pdk(), points)
        self.assertEqual(len(reads), 1)
        digest = _expected_dut_digest(dut)
        self.assertEqual(_provenance_lines(body), [f"* provenance: schematic  sha256 {digest}"])

    def test_the_preview_needs_no_dut_read(self):
        tb, dut = dut_testbench(self)
        points = grid_of(tb, temperatures_c=[27.0])
        with counted_byte_reads(dut) as reads:
            text = batch_mod.dry_run_swept_text(tb, fake_pdk(), points)[0]
        self.assertEqual(reads, [])
        self.assertEqual(text.count("# request "), 1)
        self.assertNotIn("provenance:", text)
        self.assertNotIn(str(dut), text)

    def test_a_bench_without_a_dut_reads_nothing_and_cites_nothing(self):
        tb = per_rate_testbench(self)
        never = make_temp_dir(self) / "never-read.spice"
        points = grid_of(tb, corners=["tt"], temperatures_c=[27.0])
        with swept_submit(), counted_byte_reads(never) as reads:
            results = batch_mod.run_swept(tb, fake_pdk(), points, make_temp_dir(self) / "work")
        self.assertEqual(reads, [])
        self.assertEqual([r.status for r in results], ["ok"] * len(points))
        self.assertEqual([r.dut_sha256 for r in results], [""] * len(points))

    def test_a_later_leg_observes_changed_dut_bytes(self):
        tb, dut = dut_testbench(self)
        temperatures = [27.0, -40.0]
        points = grid_of(tb, temperatures_c=temperatures)
        original = _expected_dut_digest(dut)

        def leg():
            workdir = make_temp_dir(self) / "work"
            with swept_submit(), counted_byte_reads(dut) as reads:
                results = batch_mod.run_swept(tb, fake_pdk(), points, workdir)
            self.assertEqual(len(reads), 1)
            self.assertEqual(list(dict.fromkeys(r.point.temp_c for r in results)), temperatures)
            return results, (workdir / "swept.body.spice").read_text()

        results, first = leg()
        self.assertEqual({r.dut_sha256 for r in results}, {original})
        dut.write_bytes(b".subckt dut_under_test\r\n* edited\r\n.ends\r\n")
        results, second = leg()
        # Read again for the new leg, which now cites the edited bytes.
        edited = _expected_dut_digest(dut)
        self.assertNotEqual(edited, original)
        self.assertIn(f"* provenance: schematic  sha256 {edited}", second)
        self.assertEqual({r.dut_sha256 for r in results}, {edited})
        self.assertEqual(second, batch_mod.compose_swept_body(tb, fake_pdk(), points))
        self.assertNotEqual(second, first)

    def test_a_later_leg_rejects_a_dut_temperature_before_submission(self):
        tb, dut = dut_testbench(self)
        points = grid_of(tb, temperatures_c=[-40.0, 27.0])
        with swept_submit():
            batch_mod.run_swept(tb, fake_pdk(), points, make_temp_dir(self))
        dut.write_text(".subckt dut_under_test\n.ends\n.temp 27\n")
        with self.assertRaises(ValueError) as loaded:
            tb_mod.load(tb.directory)
        with (
            swept_submit() as submitted,
            counted_byte_reads(dut) as reads,
            self.assertRaises(ValueError) as refused,
        ):
            batch_mod.run_swept(tb, fake_pdk(), points, make_temp_dir(self))
        self.assertEqual(submitted, [])
        self.assertEqual(reads, [dut])
        self.assertEqual(str(refused.exception), str(loaded.exception))

    def test_the_request_layout_and_option_keys_match_the_monte_carlo_request(self):
        """One request builder serves the record leg and the Monte Carlo
        campaign, so a swept request's options block and a Monte Carlo
        request's carrying the same two optional keys list them in the same
        order -- the drift that made two builders need lockstep edits. The
        swept document's whole key order is pinned too: it is what
        ``--dry-run`` prints, byte for byte."""
        tb = transient_testbench(self)
        points = grid_of(tb, corners=["tt"], temperatures_c=[27.0])
        swept = batch_mod.build_swept_request(
            tb, fake_pdk(), points, "b.spice", stage_model_inputs=True
        )
        self.assertEqual(
            list(swept),
            ["netlist", "engine", "backend", "models", "corners", "analysis",
             "measurements", "options", "batch"],
        )
        self.assertEqual(
            list(swept["options"]),
            ["timeout_s", "keep_artifacts", "ngspice_init", "stage_model_inputs"],
        )
        mc = _mc_request(
            n=3, seed=1, ngspice_init=("set ngbehavior=hsa",), stage_model_inputs=True
        )
        self.assertEqual(list(mc["options"]), list(swept["options"]))

    def test_stage_model_inputs_is_off_by_default_and_a_local_run_never_stages(self):
        self.assertNotIn("stage_model_inputs", _mc_request(n=3, seed=1)["options"])
        self.assertIs(_mc_request(n=3, seed=1, stage_model_inputs=True)["options"]["stage_model_inputs"], True)
        # A local single-unit request never stages: it already runs this
        # host's own models.
        local = _mc_request(n=1, seed=7, backend="local", stage_model_inputs=True)
        self.assertNotIn("stage_model_inputs", local["options"])


if __name__ == "__main__":
    unittest.main()
