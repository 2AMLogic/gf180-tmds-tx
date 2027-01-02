"""Whole-grid ``klt sim`` envelope request tests -- no PDK, no ngspice, no fleet.

    python3 -m unittest sim.tests.test_klt_envelope -v

Pins ``harness.klt_envelope`` and ``sim/run_envelope.py`` (issue #229): how a
bench manifest's ``measure``/``checks`` become ``klt sim`` measurements with
limits and ``spec_row`` tags, the request document -- built through the
shared ``batch.build_mc_request`` (issue #780) over the corners axis
resolved through the shared ``corners.resolve_grid``, so an envelope grades
the grid the corner runner runs (issue #769) -- the per-rate transient
window, and what ``grid_problems`` accepts as a passing whole-grid report
(synthetic reports shaped like ``klt sim``'s). The last class turns the
committed evidence into a contract: every envelope ``signoff/manifest.json``
cites for item 5 (analog) must regenerate byte for byte from its bench and
must still pass ``grid_problems``, so a bench edit or a failing report
breaks the build until a fresh envelope is minted and cited. Each citation
is read as the file the manifest names (issue #1904). For both whole grids
and rate slices, ``verify`` checks the saved request against the bench's
effective analysis (issues #2098 and #2033) and ordered measurements
(issue #2065). The tests pass the commands printed by ``write`` to real
shells and check that the arguments still name the record just written
(issue #2063).
A report must also show that its run read the bench's own DUT and fragment:
``include_problems`` and ``verify`` are held to the include closure of every
archived report, doctored in memory (issue #2100).
A report names each corner's process and none of the model sections that
ran, so ``verify`` also holds a saved request to the bench's process
corners, each with its own sections (issue #2107).
The rows ``verify`` prints and ``klt signoff`` counts come from the report's
summaries, so each graded check must be summarised once under its own limits
and row tag (issue #2194): ``summaries_mismatch`` and ``verify`` are held to
summaries retagged, repeated and dropped in memory.
The ``verify`` tests that doctor a manifest, report or request in memory
serve it to text and binary ``Path`` reads alike and count both, so a read
``verify`` must not make is caught however the file is opened (issue #2213).
"""

from __future__ import annotations

import contextlib
import copy
import errno
import hashlib
import io
import itertools
import json
import os
import shutil
import sys
import unittest
from collections import Counter
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
SIM_DIR = REPO / "sim"
TESTS_DIR = Path(__file__).resolve().parent
for _dir in (SIM_DIR, TESTS_DIR):
    if str(_dir) not in sys.path:
        sys.path.insert(0, str(_dir))

from _harness_fixtures import (  # noqa: E402
    PASTE_SHELLS,
    REPEATED_STATUSES,
    RecordIdAllocationMixin,
    assert_envelope_regenerates,
    counted_byte_reads,
    dut_testbench,
    load_script,
    make_temp_dir,
    options_testbench,
    pasted_argv,
    recorded_closure,
    repeat_corner_status,
    run_cli,
    section_edits,
    transient_testbench,
    with_process_entry,
)
from harness import batch as batch_mod  # noqa: E402
from harness import klt_envelope as klt  # noqa: E402
from harness import pdk as pdk_mod  # noqa: E402
from harness import request_inputs  # noqa: E402
from harness import testbench as tb_mod  # noqa: E402
from harness.batch import include_problems  # noqa: E402
from harness.corners import CORNERS, RequestCornerError, resolve_grid  # noqa: E402
from harness.report import evaluate_results  # noqa: E402
from harness.testbench import load as load_tb, validate_transient  # noqa: E402

BENCHES = (
    "cml-driver-eye",
    "cml-driver-eye-mask",
    "cml-driver-eye-realmux",
    "tmds-final-mux-eye",
)
#: Every checked-in manifest; the shared-grid tests compare the envelope
#: against ``resolve_grid`` over all of them, the rateless ones included.
ALL_BENCHES = BENCHES + (
    "esd-clamp-cv",
    "esd-diode-clamp-cv",
    "pad-clamp-sink-powered",
    "pad-cap-budget",
    "smoke-cml-pair",
)

run_envelope = load_script(SIM_DIR / "run_envelope.py", "run_envelope_under_test")


#: Measured unit intervals: each carries a ``min_spread_pct`` check that only
#: a rate axis that reached the deck can satisfy.
UI_MEASURES = ("ui_ref", "ui_tr")

#: JSON number literals that ``json`` decodes to a value no limit can be
#: compared with: both infinities (an out-of-range literal), NaN, and an
#: integer too large for a float.
UNUSABLE_NUMBERS = ("1e999", "-1e999", "NaN", "1" + "0" * 400)


def _default_reading(limits: dict | None) -> float:
    """A synthetic in-limit reading for a measurement with per-corner
    ``limits``: the midpoint of a two-sided bound, safely inside a one-sided
    one, ``1.0`` unchecked."""
    low, high = (limits or {}).get("min"), (limits or {}).get("max")
    if low is not None and high is not None:
        return (low + high) / 2
    if low is not None:
        return low * 1.01
    if high is not None:
        return high * 0.99
    return 1.0


#: The closure's first entry, the body, which no check reads.
BODY_ENTRY = {"path": "sim/exp/envelopes/r.body.spice", "scope": "repo", "sha256": "0" * 64}


def _synthetic_report(tb, rate=None, *, status="pass", readings=None):
    """A report shaped like ``klt sim``'s for ``tb``'s grid (or rate slice),
    every measurement passing. The UI tracks the rate (so the spread checks
    on ``ui_ref`` and on ``ui_tr``, the UI the row-5 ratios are normalised
    by, hold); everything else reads :func:`_default_reading`, which
    ``readings`` -- a fixed value per measurement name -- replaces at every
    corner, the UI included. Each summary carries its check's limits and,
    as ``klt sim`` echoes it from the request, the bench's row tag."""
    tags = run_envelope.spec_row_tags(tb)
    summary = [
        {"name": name, "status": "pass", "limits": klt.limits_of(tb.checks.get(name) or {})}
        | ({"spec_row": tags[name]} if name in tags else {})
        for name in tb.measure
    ]
    fixed = {m["name"]: _default_reading(m["limits"]) for m in summary}
    readings = readings or {}
    corners = []
    for point in klt.resolve_envelope_grid(tb, rate).points:
        params = {"vdd_val": point.vdd, "temp_c": point.temp_c}
        if point.rate_mbps is not None:
            params["rate_val"] = point.rate_mbps
        values = dict(fixed)
        if point.rate_mbps:
            values.update((name, 1e-6 / point.rate_mbps) for name in UI_MEASURES)
        values.update(readings)
        corners.append(
            {
                "corner_id": f"{point.corner.name}/{point.corner_id}",
                "process": point.corner.name,
                "temperature_c": point.temp_c,
                "params": params,
                "status": "pass",
                "runtime_s": 0.5,
                "measurements": [
                    {"name": name, "value": values[name], "status": "pass"}
                    for name in tb.measure
                ],
            }
        )
    return {
        "schema_version": 2,
        "environment": {"netlist_closure": [BODY_ENTRY, *recorded_closure(tb.dut, tb.netlist)]},
        "status": status,
        "corner_count": len(corners),
        "passed": len(corners),
        "failed": 0,
        "errored": 0,
        "corners": corners,
        "measurements": summary,
    }


def _grid_axes(grid):
    """A resolved grid as the request's ``corners`` block serializes it:
    process bundles and temperatures in axis order, and the (supply, rate)
    points zipped supply-outer, rate-inner."""
    rates = grid.rates_mbps if grid.rates_mbps is not None else [None]
    return (
        [{"name": c.name, "sections": list(c.sections)} for c in grid.corners],
        list(grid.temperatures_c),
        list(itertools.product(grid.supplies, rates)),
    )


def _block_axes(block):
    """``_grid_axes``'s triple, read back off a request's ``corners`` block."""
    params = block["params"]
    rates = params.get("rate_val", [None] * len(params["vdd_val"]))
    return (
        block["process"],
        list(block["temperature_c"]),
        list(zip(params["vdd_val"], rates)),
    )


def _render(tb, rate=None, *, spec_rows=None):
    body_path = tb.experiment_dir / "envelopes" / "b.spice"
    return klt.render_envelope(
        tb, body_path, rate=rate, spec_rows=spec_rows
    )


def _verification_request(tb):
    """The whole-grid request ``write`` would save beside synthetic report r."""
    body_path = tb.experiment_dir / "envelopes" / "r.body.spice"
    _, request = klt.render_envelope(tb, body_path, spec_rows=run_envelope.spec_row_tags(tb))
    return request


def _grid_variations(tb):
    """``(label, bench)`` pairs spanning the resolver's axis handling: the
    manifest as declared, every axis reordered, a zero supply tolerance (one
    rail), and rails that coincide after rounding."""
    yield "declared", tb
    yield "reordered", replace(
        tb,
        corners=("sf", "tt", "mos"),
        temperatures_c=tuple(reversed(tb.temperatures_c)),
        rates_mbps=tuple(reversed(tb.rates_mbps)),
    )
    yield "zero tolerance", replace(tb, supply_tolerance=0.0)
    yield "coinciding rails", replace(tb, supply_tolerance=1e-7)


_ALL_TB_BY_NAME = {slug: load_tb(SIM_DIR / slug) for slug in ALL_BENCHES}
_TB_BY_NAME = {slug: _ALL_TB_BY_NAME[slug] for slug in BENCHES}


def _bench_in(root: Path, slug: str):
    """The bench ``slug`` with its ``experiment_dir`` under ``root``, so the
    envelope commands write and read there; the manifest's absolute DUT /
    netlist paths still resolve to the real checkout. A copy of the bench
    loaded above, which it shares every other field with: read it, never
    mutate it."""
    return replace(_TB_BY_NAME[slug], directory=root / "sim" / slug / "testbench")


class TagAndLimitTests(unittest.TestCase):
    def test_limits_of_keeps_only_per_corner_bounds(self):
        self.assertEqual(klt.limits_of({"min": 0.4, "max": 0.6}), {"min": 0.4, "max": 0.6})
        self.assertEqual(klt.limits_of({"max": 0.15, "description": "x"}), {"max": 0.15})
        self.assertEqual(klt.limits_of({"min_spread_pct": 50.0}), None)
        self.assertEqual(klt.limits_of({}), None)

    def test_limits_of_projects_the_selection_the_loader_validated(self):
        """Issue #2038: the projection takes the point limits from
        ``configured_limits`` -- the values ``validate_checks`` held to the
        number rule -- so zero is a bound and only ``null`` leaves one out."""
        self.assertEqual(klt.limits_of({"min": 0, "max": None}), {"min": 0})
        self.assertEqual(klt.limits_of({"min": None, "max": 0.0}), {"max": 0.0})
        self.assertEqual(klt.limits_of({"min": None, "max": None, "max_spread_pct": 0}), None)
        check = {"max": 0.15, "min_spread_pct": 50.0, "description": "x"}
        with mock.patch.object(
            request_inputs, "configured_limits", wraps=request_inputs.configured_limits
        ) as selected:
            self.assertEqual(klt.limits_of(check), {"max": 0.15})
        selected.assert_called_once_with(check, request_inputs.POINT_CHECKS)

    def test_every_check_gets_its_limits_and_every_map_check_its_row(self):
        tb = _TB_BY_NAME["cml-driver-eye"]
        entries = klt.tag_measurements(klt.translate_measurements(tb), tb, run_envelope.spec_row_tags(tb))
        by_name = {e["name"]: e for e in entries}
        self.assertEqual(sorted(e["name"] for e in entries), sorted(tb.measure))
        for name, check in tb.checks.items():
            self.assertEqual(by_name[name].get("limits"), klt.limits_of(check), name)
        self.assertEqual(by_name["swing_c2"]["spec_row"], "1")
        self.assertEqual(by_name["vcm_c0"]["spec_row"], "2")
        self.assertEqual(by_name["dj_ui_cmis"]["spec_row"], "4")
        self.assertEqual(by_name["trise_ui_c2"]["spec_row"], "5")
        self.assertEqual(by_name["vds_tail_max"]["spec_row"], "8")
        self.assertEqual(by_name["itail_dc"]["spec_row"], "9")
        # ui_ref's only check is grid-level: reported, never graded, untagged
        self.assertNotIn("limits", by_name["ui_ref"])
        self.assertNotIn("spec_row", by_name["ui_ref"])
        for name in ("vpp_c0", "ro_leg", "swing_avcclo"):
            self.assertNotIn("limits", by_name[name])

    def test_spec_row_tags_are_per_bench(self):
        mask = run_envelope.spec_row_tags(_TB_BY_NAME["cml-driver-eye-mask"])
        self.assertEqual(mask, {"eyemask_margin_c0": "6", "eyemask_margin_c1": "6", "eyemask_margin_c2": "6"})
        mux = run_envelope.spec_row_tags(_TB_BY_NAME["tmds-final-mux-eye"])
        self.assertEqual(sorted(mux), ["vds_mt_max", "vds_mu_max", "vgs_mu_max"])
        self.assertEqual(set(mux.values()), {"8"})
        for slug, tags in ((s, run_envelope.spec_row_tags(t)) for s, t in _TB_BY_NAME.items()):
            unknown = sorted(set(tags) - set(t for t in _TB_BY_NAME[slug].measure))
            self.assertEqual(unknown, [], slug)

    def test_tag_on_unchecked_or_unknown_measurement_refused(self):
        tb = _TB_BY_NAME["cml-driver-eye"]
        entries = klt.translate_measurements(tb)
        with self.assertRaises(klt.EnvelopeError):
            klt.tag_measurements(entries, tb, {"vpp_c0": "1"})  # no limits: grades nothing
        with self.assertRaises(klt.EnvelopeError):
            klt.tag_measurements(entries, tb, {"no_such_measure": "1"})

    def test_unknown_check_name_reported_before_a_malformed_check(self):
        tb = _TB_BY_NAME["cml-driver-eye"]
        entries = klt.translate_measurements(tb)
        name = entries[0]["name"]
        tb = replace(tb, checks={name: 2e-12, "typo": {"max": 2e-12}})
        with self.assertRaisesRegex(klt.EnvelopeError, "'typo' names no measurement"):
            klt.tag_measurements(entries, tb)

    def test_only_declared_checks_are_projected_and_each_once(self):
        tb = _TB_BY_NAME["cml-driver-eye"]
        entries = klt.translate_measurements(tb)
        name = next(n for n, c in tb.checks.items() if klt.limits_of(c))
        self.assertTrue(any(e["name"] not in tb.checks for e in entries))
        with mock.patch.object(request_inputs, "limits_of", wraps=klt.limits_of) as projected:
            klt.tag_measurements(entries, tb, {name: "1"})
        self.assertEqual(projected.call_count, len(tb.checks))


class ParameterSliceTests(unittest.TestCase):
    def test_rateless_request_must_use_the_declared_sweep_columns(self):
        tb = _ALL_TB_BY_NAME["pad-cap-budget"]
        grid = klt.resolve_envelope_grid(tb)
        _, request = _render(tb)
        self.assertEqual(klt.process_problems(request, tb, grid, "r"), [])
        params = request["corners"]["params"]
        params["rate_val"] = params.pop("vdd_val")
        self.assertEqual(
            klt.process_problems(request, tb, grid, "r"),
            [
                "r: the saved request's corners.params: missing column 'vdd_val'",
                "r: the saved request's corners.params: unexpected column 'rate_val'",
            ],
        )

    def test_removed_singleton_sweep_cannot_pass_as_the_default_grid(self):
        tb = _ALL_TB_BY_NAME["pad-cap-budget"]
        swept = replace(tb, envelope_sweeps={"cmetal_outp": (1e-15,)})
        report = _synthetic_report(swept)
        for corner in report["corners"]:
            corner["params"]["cmetal_outp"] = 1e-15
        self.assertEqual(klt.grid_problems([(None, report)], swept), [])

        first = report["corners"][0]["corner_id"]
        self.assertEqual(
            klt.grid_problems([(None, report)], tb),
            [f"undeclared swept parameters at {first}: ['cmetal_outp']"],
        )

    def test_one_corner_cannot_override_ordinary_deck_defaults(self):
        tb = _ALL_TB_BY_NAME["pad-cap-budget"]
        report = _synthetic_report(tb)
        corner = report["corners"][-1]
        corner["params"].update(cmetal_outp=1e-15, cmetal_outn=2e-15)
        self.assertEqual(
            klt.grid_problems([(None, report)], tb),
            [f"undeclared swept parameters at {corner['corner_id']}: ['cmetal_outn', 'cmetal_outp']"],
        )

    def test_row_checks_are_the_batch_readers_with_the_bench_sweeps_declared(self):
        # Issue #2113: one row rule for both readers. The record reader
        # admits the harness's own names; only the envelope adds its axes.
        self.assertIs(klt.checked_corners, batch_mod.checked_corners)
        tb = load_tb(SIM_DIR / "cml-driver-duty-eye")
        self.assertEqual(list(tb.envelope_sweeps), ["duty_pct"])
        report = _synthetic_report(replace(tb, corners=("tt",), temperatures_c=(27,), supply_tolerance=0))
        rows = []
        for duty in tb.envelope_sweeps["duty_pct"]:
            rows.append({**report["corners"][0], "params": {**report["corners"][0]["params"], "duty_pct": duty}})
        with mock.patch.object(klt, "checked_corners", wraps=klt.checked_corners) as checked:
            slices = list(klt._parameter_slices(rows, tb))
        checked.assert_called_once_with(rows, declared=tb.envelope_sweeps, error=klt.EnvelopeError)
        self.assertEqual([label for label, _ in slices], [f"duty_pct={d}: " for d in (50, 45, 55, 44.375)])
        for (_, entries), row in zip(slices, rows):
            self.assertEqual(len(entries), 1)
            self.assertIs(entries[0], row)
        # The same rows are no reply to a request that swept no duty.
        with self.assertRaisesRegex(batch_mod.BatchError, r"undeclared swept parameters at .*\['duty_pct'\]$") as caught:
            batch_mod.swept_results({"corners": rows}, tb)
        self.assertIs(type(caught.exception), batch_mod.BatchError)

    def test_malformed_corner_data_is_reported_before_grouping(self):
        tb = load_tb(SIM_DIR / "cml-driver-duty-eye")
        for corners, problem in (
            (42, "report corners must be an array"),
            ([None], "report corner must be an object"),
            (
                [{"corner_id": "tt/unit-0", "params": ["duty_pct"]}],
                "expected a params object at tt/unit-0",
            ),
        ):
            with self.subTest(corners=corners):
                report = {"status": "pass", "corners": corners}
                self.assertEqual(klt.grid_problems([(None, report)], tb), [problem])


class DutySweepTests(unittest.TestCase):
    def test_one_missing_combination_leaves_every_individual_axis_intact(self):
        tb = load_tb(SIM_DIR / "cml-driver-duty-eye")
        _, request = _render(tb)
        for column in request["corners"]["params"].values():
            value = column.pop(0)
            self.assertIn(value, column)
        self.assertEqual(
            klt.process_problems(request, tb, klt.resolve_envelope_grid(tb), "r"),
            [("r: the saved request's corners.params: missing row"
              " (vdd_val=2.97, rate_val=270.0, duty_pct=50)")],
        )

    def test_each_duty_has_every_supply_at_270_mbps(self):
        tb = load_tb(SIM_DIR / "cml-driver-duty-eye")
        _, request = _render(tb)
        corners = request["corners"]
        params = corners["params"]
        expected = itertools.product((2.97, 3.3, 3.63), (270,), (50, 45, 55, 44.375))
        self.assertEqual(list(zip(params["vdd_val"], params["rate_val"], params["duty_pct"])),
                         list(expected))
        self.assertEqual(len(corners["process"]) * len(corners["temperature_c"])
                         * len(params["duty_pct"]), 180)

    def _single_point_per_duty(self):
        tb = load_tb(SIM_DIR / "cml-driver-duty-eye")
        tb = replace(tb, corners=("tt",), temperatures_c=(27,), supply_tolerance=0)
        report = _synthetic_report(tb)
        entries = []
        for duty in tb.envelope_sweeps["duty_pct"]:
            corner = report["corners"][0].copy()
            corner["params"] = dict(corner["params"], duty_pct=duty)
            entries.append(corner)
        report["corners"] = entries
        self.assertEqual(klt.grid_problems([(None, report)], tb), [])
        return tb, report

    def test_each_duty_reports_its_own_coordinate_mismatch(self):
        tb, report = self._single_point_per_duty()
        report["corners"][1]["params"]["vdd_val"] = 3.304
        report["corners"][2]["params"]["vdd_val"] = 3.296
        problems = klt.grid_problems([(None, report)], tb)
        self.assertEqual(len(problems), 2, problems)
        self.assertRegex(problems[0], r"^duty_pct=45: .*3\.304")
        self.assertRegex(problems[1], r"^duty_pct=55: .*3\.296")

    def test_a_grid_collision_is_reported_once_across_all_duties(self):
        tb, report = self._single_point_per_duty()
        problems = klt.grid_problems([(None, report)], replace(tb, supply_tolerance=0.001))
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("3 grid points would write one log, tt_27c_3.30v_270mbps.log", problems[0])

    def test_one_duty_corner_cannot_add_an_undeclared_axis(self):
        tb, report = self._single_point_per_duty()
        corner = report["corners"][2]
        corner["params"]["extra"] = 1
        self.assertEqual(
            klt.grid_problems([(None, report)], tb),
            [f"undeclared swept parameters at {corner['corner_id']}: ['extra']"],
        )

    def test_duplicate_duty_cannot_stand_in_for_a_missing_one(self):
        tb, report = self._single_point_per_duty()
        report["corners"][-1]["params"]["duty_pct"] = 45
        with mock.patch.object(
            klt, "resolve_envelope_grid", wraps=klt.resolve_envelope_grid
        ) as resolve:
            errors = klt.grid_problems([(None, report)], tb)
        resolve.assert_called_once()
        self.assertTrue(any("duty_pct=45:" in e and "2 report entries" in e for e in errors))
        self.assertTrue(any("duty_pct=44.375:" in e and "0 report entries" in e for e in errors))


class TranslationFormTests(unittest.TestCase):
    """The shared translator's three forms on a real bench (the pex
    generator's own tests pin the semantics on synthetic benches)."""

    def test_eye_bench_forms(self):
        entries = klt.translate_measurements(_TB_BY_NAME["cml-driver-eye"])
        cards = [e for e in entries if "spice" in e and " PARAM='" not in e["spice"]]
        params = [e for e in entries if "spice" in e and " PARAM='" in e["spice"]]
        exprs = [e for e in entries if "expr" in e]
        self.assertEqual(len(entries), len(_TB_BY_NAME["cml-driver-eye"].measure))
        self.assertEqual(len(cards), 17)
        self.assertEqual(len(params), 4)
        self.assertEqual(len(exprs), 80)
        self.assertEqual(entries[0], {"name": "ui_ref", "spice": ".meas tran ui_ref TRIG v(inref) VAL=0 FALL=1 TARG v(inref) VAL=0 RISE=1"})
        self.assertEqual([e["name"] for e in params], ["dj_ui_c0", "dj_ui_c1", "dj_ui_c2", "dj_ui_cmis"])
        self.assertTrue(all(e["spice"].endswith("/ui_ref'") for e in params))
        self.assertTrue(all("m_" not in e["expr"] for e in exprs))
        # Row 5 is graded on the level-relative transition time (issue
        # #827): a `.meas` card's VAL= cannot read a measured level, so the
        # ratio and everything under it are expressions, and the
        # fixed-threshold interval on the same edge is the raw card.
        by_name = {e["name"]: e for e in entries}
        self.assertEqual(by_name["trise_ui_c0"]["expr"], "trise_c0/ui_tr")
        self.assertEqual(by_name["trise_c0"]["expr"], "t90_rise_c0-t10_rise_c0")
        self.assertEqual(
            by_name["trise_fix_c0"]["spice"],
            ".meas tran trise_fix_c0 TRIG v(vd_c0) VAL=-0.4 RISE=2 TARG v(vd_c0) VAL=0.4 RISE=2",
        )

    def test_realmux_fixed_threshold_cards_count_crossings_on_the_windowed_probes(self):
        """The real-mux bench's fixed -0.4/+0.4 V interval (reported beside
        the graded level-relative time since issue #827) counts its
        crossings on ``vdtr_c*`` -- ``vd_c*`` inside the edge window, 10 V
        above it outside -- from RISE=1 / FALL=1, never on the raw ``vd_c*``
        with the ideal bench's indices: the mux's same-data steering glitch
        crosses +0.4 V a corner-dependent number of times during the
        nine-bit run, so a raw index pairs a different edge at each corner
        (a negative interval that a one-sided ``max`` check passes). The
        windowed probes and the shared offset source must exist in the
        fragment the cards read. The graded ratio is two-sided and reads
        the level-relative time, which finds its crossings inside the edge
        gates and counts nothing."""
        tb = _TB_BY_NAME["cml-driver-eye-realmux"]
        for copy in ("c0", "c1", "c2"):
            self.assertEqual(
                tb.measure[f"trise_fix_{copy}"],
                f"TRIG v(vdtr_{copy}) VAL=-0.4 RISE=1 TARG v(vdtr_{copy}) VAL=0.4 RISE=1",
            )
            self.assertEqual(
                tb.measure[f"tfall_fix_{copy}"],
                f"TRIG v(vdtr_{copy}) VAL=0.4 FALL=1 TARG v(vdtr_{copy}) VAL=-0.4 FALL=1",
            )
            for name in (f"trise_ui_{copy}", f"tfall_ui_{copy}"):
                self.assertEqual(klt.limits_of(tb.checks[name]), {"min": 0.0, "max": 0.2})
            self.assertEqual(tb.measure[f"trise_ui_{copy}"], f"m_trise_{copy}/m_ui_tr")
            self.assertEqual(tb.measure[f"tfall_ui_{copy}"], f"m_tfall_{copy}/m_ui_tr")
            self.assertIn("v(grise)", tb.measure[f"t10_rise_{copy}"])
            self.assertIn("v(gfall)", tb.measure[f"t90_fall_{copy}"])
        netlist = tb.netlist_text
        self.assertRegex(netlist, r"(?m)^vwoff woff 0 PWL\(0 10 '\{ttr_a\}' 10 ")
        for copy in ("c0", "c1", "c2"):
            self.assertRegex(netlist, rf"(?m)^e\w+ vdtr_{copy} woff outn_{copy} outp_{copy} 1$")

    def test_no_reference_scans_without_lowercase_prefix(self):
        tb = SimpleNamespace(name="b", measure={"reading": "M_gain + v(tail)"})
        with mock.patch.object(
            request_inputs, "_REF_OR_PROBE_RE", wraps=request_inputs._REF_OR_PROBE_RE
        ) as matcher:
            entries = klt.translate_measurements(tb, node_rewrites=(("tail", "out"),))
        self.assertEqual(entries[0]["expr"], "M_gain + v(out)")
        matcher.finditer.assert_not_called()
        matcher.sub.assert_not_called()

    def test_forward_reference_and_literal_probe_share_one_scan(self):
        tb = SimpleNamespace(name="b", measure={"diff": "m_a - v(m_a) + m_a", "a": "v(in)"})
        for rewrites in ((), (("tail", "out"),)):
            with self.subTest(rewrites=rewrites), mock.patch.object(
                request_inputs, "_REF_OR_PROBE_RE", wraps=request_inputs._REF_OR_PROBE_RE
            ) as matcher:
                entries = klt.translate_measurements(tb, node_rewrites=rewrites)
                self.assertEqual(entries, [
                    {"name": "a", "expr": "v(in)"},
                    {"name": "diff", "expr": "a - v(m_a) + a"},
                ])
                matcher.sub.assert_called_once()
                matcher.finditer.assert_not_called()

    def test_node_rewrite_cannot_hide_an_unknown_reference(self):
        tb = SimpleNamespace(name="b", measure={"scaled": "m_missing+1"})
        with self.assertRaisesRegex(klt.EnvelopeError, "references unknown .*'missing'"):
            klt.translate_measurements(tb, node_rewrites=(("m_missing", "gain"),))

    def test_node_rewrite_can_introduce_measurement_prefix(self):
        tb = SimpleNamespace(name="b", measure={"scaled": "tail+1", "probe": "v(tail)"})
        entries = klt.translate_measurements(tb, node_rewrites=(("tail", "m_gain"),))
        self.assertEqual(entries, [
            {"name": "scaled", "expr": "gain+1"},
            {"name": "probe", "expr": "v(m_gain)"},
        ])

    def test_node_rewrites_are_opt_in(self):
        tb = SimpleNamespace(name="b", measure={"ui_ref": "TRIG v(in) VAL=0 FALL=1 TARG v(in) VAL=0 RISE=1", "m": "m_ui_ref*v(x.tail)"})
        self.assertEqual(klt.translate_measurements(tb)[1]["spice"], ".meas tran m PARAM='ui_ref*v(x.tail)'")
        self.assertEqual(
            klt.translate_measurements(tb, node_rewrites=(("x.tail", "x.y.tail"),))[1]["spice"],
            ".meas tran m PARAM='ui_ref*v(x.y.tail)'",
        )

    def test_node_rewrites_apply_in_table_order(self):
        # Sequential substitution: each rule sees the previous rule's
        # output, so a rule whose replacement a later rule matches is
        # chained. The one prepared pattern set keeps the table's order for
        # substitution and the residual assertion alike: reversed, the
        # later rule's leftover is caught here.
        tb = SimpleNamespace(name="b", measure={"m": "vecmax(v(tail))"})
        self.assertEqual(
            klt.translate_measurements(
                tb, node_rewrites=(("tail", "x.tail"), ("x.tail", "y.tail"))
            )[0]["expr"],
            "vecmax(v(y.tail))",
        )
        with self.assertRaises(klt.EnvelopeError) as ctx:
            klt.translate_measurements(
                tb, node_rewrites=(("x.tail", "y.tail"), ("tail", "x.tail"))
            )
        self.assertIn("node rewrite for 'x.tail' incomplete", str(ctx.exception))

    def test_mixed_dependency_refused(self):
        """A control-block expression can read no ``.meas`` card result,
        raw or PARAM form, whether or not it also reads an expression
        result (the klayout-tools#371 fixture finding)."""
        measure = {
            "ui_ref": "TRIG v(in) VAL=0 FALL=1 TARG v(in) VAL=0 RISE=1",  # raw card
            "ui_twice": "m_ui_ref*2",  # PARAM card
            "height": "vecmin(v(o))",  # control-block expression
        }
        for case, formula, unreadable in (
            ("raw and expr", "m_ui_ref*m_height", "ui_ref"),
            ("PARAM and expr", "m_ui_twice*m_height", "ui_twice"),
            ("expr on PARAM only", "m_ui_twice*2", "ui_twice"),
        ):
            with self.subTest(case):
                tb = SimpleNamespace(name="b", measure={**measure, "bad": formula})
                with self.assertRaises(klt.EnvelopeError) as ctx:
                    klt.translate_measurements(tb)
                message = str(ctx.exception)
                self.assertIn("measurement 'bad'", message)
                self.assertIn(f"depends on ['{unreadable}']", message)
                self.assertIn("klayout-tools#371 fixture", message)
                self.assertIn("cannot be expressed in either", message)

    def test_probe_arguments_are_literal_nodes_not_measurement_refs(self):
        """``v(m_sense)`` probes a node named ``m_sense``: it is neither a
        dependency on the ``sense`` measurement nor rewritten to ``v(sense)``,
        whether or not a measurement of that name exists; a bare ``m_<name>``
        beside it is still a genuine dependency."""
        self.assertEqual(klt.measurement_refs("v(m_sense)"), set())
        self.assertEqual(klt.measurement_refs("m_a - v(m_a) + vdb(m_b,m_c)"), {"a"})
        tb = SimpleNamespace(name="b", measure={
            "sense": "v(ref)",
            "reading": "v(m_sense)",
            "dup": "m_sense*2",
            "a": "v(ref)",
            "combined": "m_a - v(m_a) + vdb(m_b,m_c)",
        })
        by_name = {e["name"]: e for e in klt.translate_measurements(tb)}
        self.assertEqual(by_name["reading"]["expr"], "v(m_sense)")
        self.assertEqual(by_name["dup"]["expr"], "sense*2")
        self.assertEqual(by_name["combined"]["expr"], "a - v(m_a) + vdb(m_b,m_c)")
        lone = SimpleNamespace(name="b", measure={"swing": "v(m_outp)-v(m_outn)"})
        self.assertEqual(klt.translate_measurements(lone)[0]["expr"], "v(m_outp)-v(m_outn)")

    def test_kind_defaults_to_the_bench_analysis(self):
        """An explicit ``kind`` replaces the bench's own analysis on every
        card form; omitted, the envelope and PEX callers get what they
        always did, and a bench without ``analyses`` still renders ``tran``."""
        eye = _TB_BY_NAME["cml-driver-eye"]
        default = klt.translate_measurements(eye)
        self.assertEqual(klt.translate_measurements(eye, kind="tran"), default)
        raw_ui = "TRIG v(in) VAL=0 FALL=1 TARG v(in) VAL=0 RISE=1"
        bare = SimpleNamespace(name="b", measure={"ui_ref": raw_ui, "m": "m_ui_ref*v(x)"})
        self.assertEqual(
            [e["spice"] for e in klt.translate_measurements(bare)],
            [".meas tran ui_ref " + raw_ui, ".meas tran m PARAM='ui_ref*v(x)'"],
        )
        self.assertEqual(
            [e["spice"] for e in klt.translate_measurements(bare, kind="ac")],
            [".meas ac ui_ref " + raw_ui, ".meas ac m PARAM='ui_ref*v(x)'"],
        )
        op = klt.translate_measurements(eye, kind="op")
        self.assertEqual(len([e for e in op if "spice" in e]), 21)
        self.assertTrue(all(e["spice"].startswith(".meas op ") for e in op if "spice" in e))
        self.assertEqual([e["name"] for e in op], [e["name"] for e in default])
        self.assertEqual([e for e in op if "expr" in e], [e for e in default if "expr" in e])


class SharedMeasurementCheckTests(unittest.TestCase):
    """Issue #1960: every request builder takes its measurements from one
    step, ``request_inputs.request_measurements``, which holds each ``expr``
    entry to the two rules ``klt sim`` applies to that form -- a vector
    name, one line -- so a request it would refuse at submission is refused
    here. The envelope writer and the PEX generator used to call the
    translator and tagger themselves and emitted such an entry.

    The batch record leg also holds every ``measure`` entry to both rules
    before translating it (``MeasurementTranslationTests`` in the batch
    tests). The two writers do not: ``klt sim`` accepts a continued raw
    card and a digit-leading ``.meas`` name, and those stay writable.
    """

    RAW = "TRIG v(x) val=1 rise=1 TARG v(x) val=0 fall=1"
    CONTINUED = "TRIG v(x) val=1 rise=1\n+ TARG v(x) val=0 fall=1"

    @staticmethod
    def bench(measure: dict[str, str]) -> SimpleNamespace:
        return SimpleNamespace(name="unit-bench", measure=measure, checks={})

    def test_untagged_requests_return_fresh_entries_without_copying(self):
        tb = self.bench({"a": "v(in)"})
        with mock.patch.object(
            request_inputs, "tag_measurements", wraps=klt.tag_measurements
        ) as tag:
            first = request_inputs.request_measurements(tb)
            first[0]["expr"] = "changed"
            second = request_inputs.request_measurements(tb, spec_rows={})
        self.assertEqual(second, [{"name": "a", "expr": "v(in)"}])
        tag.assert_not_called()
        self.assertIsNot(klt.tag_measurements(second, tb)[0], second[0])

    def test_spec_row_without_checks_is_still_refused(self):
        tb = self.bench({"a": "v(in)"})
        with self.assertRaisesRegex(klt.EnvelopeError, "spec row tag on unchecked measurement 'a'"):
            request_inputs.request_measurements(tb, spec_rows={"a": "1"})

    def test_an_expr_entry_klt_sim_would_refuse_is_refused_whoever_asks(self):
        for measure, message in (
            ({"9bad": "vecmax(v(x))"}, "measurement name '9bad' is not a valid klt sim name"),
            ({"a.b": "vecmax(v(x))"}, "measurement name 'a.b' is not a valid klt sim name"),
            ({"h": "vecmax(v(x))\n+1"}, "measurement 'h': expression must be one line"),
            ({"h": "vecmax(v(x))\r+1"}, "measurement 'h': expression must be one line"),
            ({"h": "vecmax(v(x))\r\n+1"}, "measurement 'h': expression must be one line"),
            # Behind a valid entry, and reading one: still the entry named.
            (
                {"a": "vecmax(v(x))", "9bad": "m_a*2"},
                "measurement name '9bad' is not a valid klt sim name",
            ),
        ):
            for check_cards in (True, False):
                with self.subTest(measure=measure, check_cards=check_cards):
                    with (
                        mock.patch.object(request_inputs, "tag_measurements") as tag,
                        self.assertRaises(klt.EnvelopeError) as refused,
                    ):
                        request_inputs.request_measurements(
                            self.bench(measure), check_cards=check_cards
                        )
                    self.assertEqual(str(refused.exception), f"unit-bench: {message}")
                    tag.assert_not_called()

    def test_the_writers_keep_the_cards_klt_sim_accepts(self):
        """A continued raw card and digit-leading raw and ``PARAM`` names
        reach the request verbatim for the two writers; the batch leg's
        every-entry check refuses each."""
        measure = {
            "9raw": self.CONTINUED,
            "x": self.RAW,
            "9par": "m_x*2",
            "h": "vecmax(v(x))",
        }
        self.assertEqual(
            request_inputs.request_measurements(self.bench(measure), check_cards=False),
            [
                {"name": "9raw", "spice": f".meas tran 9raw {self.CONTINUED}"},
                {"name": "x", "spice": f".meas tran x {self.RAW}"},
                {"name": "9par", "spice": ".meas tran 9par PARAM='x*2'"},
                {"name": "h", "expr": "vecmax(v(x))"},
            ],
        )
        for only, message in (
            ({"9raw": self.RAW}, "measurement name '9raw' is not a valid klt sim name"),
            ({"x": self.RAW, "9par": "m_x*2"}, "measurement name '9par' is not a valid klt sim name"),
            ({"x": self.CONTINUED}, "measurement 'x': expression must be one line"),
        ):
            with self.subTest(only=only):
                with self.assertRaisesRegex(klt.EnvelopeError, message):
                    request_inputs.request_measurements(self.bench(only))

    def test_the_expression_is_checked_as_it_is_emitted(self):
        """The rules are read off the translated entry, so a line break a
        node rewrite brings in is refused too, under either setting."""
        for check_cards in (True, False):
            with self.subTest(check_cards=check_cards):
                with self.assertRaisesRegex(klt.EnvelopeError, "'h': expression must be one line"):
                    request_inputs.request_measurements(
                        self.bench({"h": "vecmax(v(tail))"}),
                        node_rewrites=(("tail", "a\nb"),),
                        check_cards=check_cards,
                    )

    def test_a_usable_bench_is_the_translation_then_the_tagging(self):
        """Nothing else is added: kind, node rewrites and row tags pass
        through, and the result is the tagger's over the translator's."""
        tb = _TB_BY_NAME["cml-driver-eye"]
        spec_rows = run_envelope.spec_row_tags(tb)
        rewrites = (("xdut.tail", "xdut.xcore.tail"),)
        for check_cards in (True, False):
            with self.subTest(check_cards=check_cards):
                self.assertEqual(
                    request_inputs.request_measurements(
                        tb, "tran", node_rewrites=rewrites, spec_rows=spec_rows,
                        check_cards=check_cards,
                    ),
                    klt.tag_measurements(
                        klt.translate_measurements(tb, node_rewrites=rewrites, kind="tran"),
                        tb,
                        spec_rows,
                    ),
                )

    def test_the_envelope_request_takes_the_shared_step(self):
        """With the kind its analysis selected and its row tags, and
        without the batch leg's every-entry check."""
        tb = _TB_BY_NAME["cml-driver-eye-mask"]
        spec_rows = run_envelope.spec_row_tags(tb)
        body = SIM_DIR / tb.name / "envelopes" / "unit.body.spice"
        with mock.patch.object(
            klt, "request_measurements", wraps=request_inputs.request_measurements
        ) as shared:
            _body, request = klt.render_envelope(
                tb, body, rate=tb.rates_mbps[0], spec_rows=spec_rows
            )
        shared.assert_called_once_with(tb, "tran", spec_rows=spec_rows, check_cards=False)
        self.assertEqual(
            request["measurements"],
            klt.tag_measurements(klt.translate_measurements(tb, kind="tran"), tb, spec_rows),
        )


class RequestTests(unittest.TestCase):
    def test_eye_request_covers_the_whole_grid_in_one_request(self):
        tb = _TB_BY_NAME["cml-driver-eye"]
        _, request = _render(tb, spec_rows=run_envelope.spec_row_tags(tb))
        self.assertEqual(request["corners"]["process"], [{"name": c.name, "sections": list(c.sections)} for c in (CORNERS[n] for n in ("tt", "ff", "ss", "fs", "sf"))])
        self.assertEqual(request["corners"]["temperature_c"], [-40.0, 27.0, 125.0])
        # supply outer, rate inner: the harness's own grid order
        self.assertEqual(request["corners"]["params"], {"vdd_val": [2.97, 2.97, 3.3, 3.3, 3.63, 3.63], "rate_val": [742.5, 270.0, 742.5, 270.0, 742.5, 270.0]})
        self.assertEqual(request["corners"]["temperature_param"], "temp_c")
        self.assertEqual(request["analysis"], {"kind": "tran", "args": "10e-12 61e-9 0 20e-12"})
        self.assertEqual(request["models"], {"pdk": "gf180mcuD", "lib": klt.MODELS_LIB, "param_file": klt.MODELS_PARAM_FILE})
        self.assertEqual(request["options"], {"timeout_s": klt.TIMEOUT_S, "keep_artifacts": False, "ngspice_init": list(klt.NGSPICE_INIT)})
        self.assertEqual(request["batch"], {"capacity_wait_s": 600, "job_ceiling_check": "split"})
        self.assertEqual(request["netlist_source"], "schematic")
        self.assertEqual(len(klt.resolve_envelope_grid(tb).points), 90)
        with self.assertRaisesRegex(klt.EnvelopeError, "single-request bench"):
            _render(tb, 742.5)

    def test_init_lines_are_complete_and_pin_single_thread(self):
        self.assertIn("set wnflag=1", klt.NGSPICE_INIT)
        self.assertIn("set num_threads=1", klt.NGSPICE_INIT)

    def test_mask_bench_is_per_rate_with_the_documented_window_exception(self):
        tb = _TB_BY_NAME["cml-driver-eye-mask"]
        with self.assertRaisesRegex(klt.EnvelopeError, "build one request per rate"):
            _render(tb)
        _, fast = _render(tb, 742.5)
        _, slow = _render(tb, 270.0)
        self.assertEqual(tb.analyses_for_rate(742.5), ("tran 20e-12 205e-9 0 40e-12",))
        self.assertEqual(fast["analysis"], {"kind": "tran", "args": "20e-12 300e-9 0 40e-12"})
        self.assertEqual(slow["analysis"], {"kind": "tran", "args": "20e-12 560e-9 0 40e-12"})
        for request in (fast, slow):
            self.assertEqual(request["corners"]["params"]["vdd_val"], [2.97, 3.3, 3.63])
        self.assertEqual(len(set(fast["corners"]["params"]["rate_val"])), 1)
        self.assertEqual(len(klt.resolve_envelope_grid(tb, 742.5).points), 45)
        with self.assertRaises(klt.EnvelopeError):
            klt.resolve_envelope_grid(tb, 600.0)
        # the window still covers every driven bit (150 UI) and stops
        # before the non-convergence event (300 UI)
        tstop_ui = float(fast["analysis"]["args"].split()[1]) * 742.5e6
        self.assertGreater(float(fast["analysis"]["args"].split()[1]), 205e-9)
        self.assertGreater(tstop_ui, 150)
        self.assertLess(tstop_ui, 300)

    def test_mask_window_exception_rejects_a_changed_bench_analysis(self):
        tb = _TB_BY_NAME["cml-driver-eye-mask"]
        for changed in ("tran 20e-12 100e-9 0 40e-12",
                        "tran 20e-12 350e-9 0 40e-12",
                        "tran 10e-12 205e-9 0 40e-12"):
            with self.subTest(analysis=changed):
                edited = replace(tb, analyses_by_rate={**tb.analyses_by_rate, 742.5: changed})
                with self.assertRaisesRegex(klt.EnvelopeError, "declared analysis changed"):
                    _render(edited, 742.5)

    def test_other_bench_uses_its_declared_per_rate_analysis(self):
        tb = replace(_TB_BY_NAME["cml-driver-eye"],
                     analyses_by_rate={742.5: "tran 10e-12 65e-9 0 20e-12"})
        with self.assertRaisesRegex(klt.EnvelopeError, "build one request per rate"):
            _render(tb)
        body, fast = _render(tb, 742.5)
        _, slow = _render(tb, 270.0)
        self.assertEqual(fast["analysis"], {"kind": "tran", "args": "10e-12 65e-9 0 20e-12"})
        self.assertEqual(slow["analysis"], {"kind": "tran", "args": "10e-12 61e-9 0 20e-12"})
        self.assertIn("* analysis  : tran 10e-12 65e-9 0 20e-12\n", body)
        reports = [(rate, _synthetic_report(tb, rate)) for rate in tb.rates_mbps]
        self.assertEqual(klt.grid_problems(reports, tb), [])
        self.assertIn("rate 270.0: 0 reports, expected exactly 1", klt.grid_problems(reports[:1], tb))

    def test_standalone_request_checks_swept_params_in_supply_rate_temperature_order(self):
        tb = _TB_BY_NAME["cml-driver-eye"]
        grid = klt.resolve_envelope_grid(tb)
        params = dict(tb.params)
        for key in ("temp_c", "RaTe_VaL", " VDD_VAL "):
            params[key] = 1.0
            with self.subTest(param=key), self.assertRaisesRegex(
                klt.EnvelopeError, f"already defines the swept parameter {key.strip().lower()!r}"
            ):
                klt.build_request(
                    replace(tb, params=params), grid, "b.spice", analysis=klt.analysis_of(tb)
                )


class AnalysisSelectionTests(unittest.TestCase):
    """Issue #805: the envelope validates and splits its one analysis line
    through the batch backend's parser (``request_inputs._parse_analysis``) -- the
    one the per-point requests and the PEX generator already use -- so the
    accepted analysis syntax is kept in one place. Every selection is read
    on both request paths and must agree; the selection itself, the rate-less
    ``tran`` fallback and the ``EnvelopeError`` wording stay the envelope's
    own."""

    def test_selections_agree_with_the_batch_parser_on_both_paths(self):
        eye = _TB_BY_NAME["cml-driver-eye"]
        per_rate = replace(eye, analyses_by_rate={742.5: "tran 10e-12 65e-9 0 20e-12"})
        cases = (
            ("default", eye, None),
            ("no-argument analysis", replace(eye, analyses=("op",)), None),
            ("per-rate override", per_rate, 742.5),
            ("unmapped rate uses the default", per_rate, 270.0),
        )
        for label, tb, rate in cases:
            with self.subTest(selection=label):
                selected = tb.analyses_for_rate(rate) if rate is not None else tb.analyses
                expected = batch_mod._parse_analysis(tb, selected)
                self.assertEqual(klt.analysis_of(tb, rate), expected)
        self.assertEqual(klt.analysis_of(per_rate, 742.5), ("tran", "10e-12 65e-9 0 20e-12"))
        self.assertEqual(klt.analysis_of(per_rate, 270.0), ("tran", "10e-12 61e-9 0 20e-12"))
        self.assertEqual(klt.analysis_of(replace(eye, analyses=("op",))), ("op", ""))

    def test_multiple_analyses_are_refused_on_both_paths(self):
        two = replace(_TB_BY_NAME["cml-driver-eye"], analyses=("op", "tran 10e-12 61e-9 0 20e-12"))
        with self.assertRaisesRegex(batch_mod.BatchError, "supports exactly one analysis"):
            batch_mod._parse_analysis(two, two.analyses)
        with self.assertRaisesRegex(klt.EnvelopeError, "carries exactly one analysis") as ctx:
            klt.analysis_of(two)
        self.assertIn("declares 2", str(ctx.exception))
        self.assertIsInstance(ctx.exception.__cause__, batch_mod.BatchError)
        self.assertNotIsInstance(ctx.exception.__cause__, klt.EnvelopeError)
        with self.assertRaisesRegex(klt.EnvelopeError, "carries exactly one analysis"):
            _render(two)

    def test_render_selects_the_slice_analysis_once(self):
        tb = _TB_BY_NAME["cml-driver-eye-mask"]
        select = mock.Mock(wraps=klt.analysis_of)
        with mock.patch.object(klt, "analysis_of", select), mock.patch.object(
            request_inputs, "analysis_of", select
        ):
            _render(tb, 742.5)
        # The body, the request and its measurement cards share the one
        # selection (issue #1720); the bench default is not looked up again.
        self.assertEqual(select.call_args_list, [mock.call(tb, 742.5)])

    def test_measurement_cards_follow_the_slice_analysis_kind(self):
        """Issue #1720: a slice whose analysis kind differs from the bench
        default gets its ``.meas`` cards for the kind its request runs, not
        for the default's."""
        mixed = replace(
            _TB_BY_NAME["cml-driver-eye"],
            analyses=("op",),
            analyses_by_rate={742.5: "tran 10e-12 65e-9 0 20e-12"},
        )
        for rate, kind in ((742.5, "tran"), (270.0, "op")):
            with self.subTest(rate=rate):
                _, request = _render(mixed, rate)
                self.assertEqual(request["analysis"]["kind"], kind)
                cards = [m["spice"] for m in request["measurements"] if "spice" in m]
                self.assertEqual(len(cards), 21)
                self.assertEqual({card.split()[1] for card in cards}, {kind})

    def test_rateless_fallback_supplies_a_bare_tran(self):
        raw = "TRIG v(in) VAL=0 FALL=1 TARG v(in) VAL=0 RISE=1"
        lone = SimpleNamespace(name="b", measure={"ui_ref": raw})
        empty = replace(_TB_BY_NAME["cml-driver-eye"], analyses=())
        for label, tb in (("no analyses attribute", lone), ("empty analyses tuple", empty)):
            with self.subTest(fixture=label):
                self.assertEqual(klt.analysis_of(tb), ("tran", ""))
        self.assertEqual(
            [e["spice"] for e in klt.translate_measurements(lone)],
            [".meas tran ui_ref " + raw],
        )
        # the fallback is the envelope's own and rate-less only: the batch
        # parser refuses the empty list, and so does a rate's selection
        with self.assertRaisesRegex(batch_mod.BatchError, "supports exactly one analysis"):
            batch_mod._parse_analysis(empty, ())
        with self.assertRaisesRegex(klt.EnvelopeError, "declares 0"):
            klt.analysis_of(empty, 270.0)

    def test_every_line_is_read_through_the_batch_parser(self):
        eye = _TB_BY_NAME["cml-driver-eye"]
        mask = _TB_BY_NAME["cml-driver-eye-mask"]
        with mock.patch.object(request_inputs, "_parse_analysis", wraps=batch_mod._parse_analysis) as spy:
            self.assertEqual(klt.analysis_of(eye, 742.5), ("tran", "10e-12 61e-9 0 20e-12"))
        spy.assert_called_once_with(eye, eye.analyses)
        # the window exception's fixed expected / collected lines as well
        # (the declared line is read in the shared module, the fixed ones here)
        spy = mock.Mock(wraps=batch_mod._parse_analysis)
        with mock.patch.object(klt, "_parse_analysis", spy), mock.patch.object(
            request_inputs, "_parse_analysis", spy
        ):
            self.assertEqual(klt.analysis_for(mask, 742.5), ("tran", "20e-12 300e-9 0 40e-12"))
        self.assertEqual(
            [c.args for c in spy.call_args_list],
            [
                (mask, ("tran 20e-12 205e-9 0 40e-12",)),
                (mask, ("tran 20e-12 205e-9 0 40e-12",)),
                (mask, ("tran 20e-12 300e-9 0 40e-12",)),
            ],
        )


class SharedBuilderTests(unittest.TestCase):
    """Issue #780: the envelope request comes from ``batch.build_mc_request``'s
    deterministic branch rather than a parallel dict literal, offline with a
    pinned ``Pdk``, inheriting the harness's batch defaults and keeping the
    JSON key order the committed envelopes were written with."""

    def test_request_comes_from_the_shared_builder(self):
        tb = _TB_BY_NAME["cml-driver-eye-mask"]
        with mock.patch.object(batch_mod, "CAPACITY_WAIT_S", 900), mock.patch.object(
            klt, "build_mc_request", wraps=batch_mod.build_mc_request
        ) as spy:
            _, fast = _render(tb, 742.5)
        spy.assert_called_once()
        grid = resolve_grid(tb, rates_mbps=[742.5])
        pdk, corners, netlist = spy.call_args.args
        kwargs = spy.call_args.kwargs
        self.assertIs(pdk, pdk_mod.PINNED_PDK)
        self.assertEqual(pdk.variant, klt.PDK_VARIANT)
        self.assertEqual(corners, grid.corners)
        self.assertEqual(netlist, "b.spice")
        self.assertEqual(kwargs["temperatures_c"], grid.temperatures_c)
        self.assertEqual(kwargs["analysis"], ("tran", "20e-12 300e-9 0 40e-12"))
        self.assertEqual(kwargs["ngspice_init"], klt.NGSPICE_INIT)
        self.assertEqual(kwargs["backend"], "batch")
        self.assertEqual(kwargs["timeout_s"], klt.TIMEOUT_S)
        self.assertEqual(kwargs["param_file"], klt.MODELS_PARAM_FILE)
        self.assertEqual(fast["measurements"], kwargs["measurements"])
        # the deterministic branch: no Monte Carlo block, no single temperature
        self.assertNotIn("n", kwargs)
        self.assertNotIn("temp_c", kwargs)
        self.assertNotIn("monte_carlo", fast)
        # a harness-wide batch option reaches the envelope through the builder
        self.assertEqual(fast["batch"]["capacity_wait_s"], 900)

    def test_offline_request_pins_models_and_key_order(self):
        misleading_env = {
            "GF180_PDK_PATH": "/tmp/wrong-pdk/gf180mcuC",
            "PDK_ROOT": "/tmp/wrong-pdk",
            "PDK": "gf180mcuC",
        }
        with mock.patch.dict(os.environ, misleading_env), mock.patch.object(
            pdk_mod, "find_pdk", side_effect=AssertionError("must stay offline")
        ):
            _, request = _render(_TB_BY_NAME["cml-driver-eye"])
        self.assertEqual(
            list(request),
            ["netlist", "engine", "backend", "models", "corners", "analysis",
             "measurements", "options", "batch", "netlist_source"],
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
        self.assertEqual(list(request["corners"]), ["process", "temperature_c", "params", "temperature_param"])
        self.assertEqual(list(request["options"]), ["timeout_s", "keep_artifacts", "ngspice_init"])
        self.assertEqual(list(request["batch"]), ["capacity_wait_s", "job_ceiling_check"])
        # issue #804: the stand-in is ``harness.pdk``'s, shared with the PEX
        # and yield writers; this module's own names remain aliases of it
        self.assertIs(klt.PINNED_PDK, pdk_mod.PINNED_PDK)
        self.assertEqual(
            (klt.PDK_VARIANT, klt.MODELS_LIB, klt.MODELS_PARAM_FILE),
            (pdk_mod.DEFAULT_VARIANT, pdk_mod.GF180_NGSPICE_MODEL_LIB, pdk_mod.GF180_NGSPICE_DESIGN_INCLUDE),
        )


class BodyTests(unittest.TestCase):
    def test_body_is_host_independent_and_resolves_its_includes(self):
        for slug in BENCHES:
            tb = _TB_BY_NAME[slug]
            directory = (SIM_DIR / slug / "envelopes").resolve()
            body, _ = _render(tb, 742.5 if tb.analyses_by_rate else None)
            self.assertNotIn("/home/", body, slug)
            self.assertNotIn(str(REPO), body, slug)
            self.assertNotIn(".lib", body, slug)
            self.assertNotIn(".control", body, slug)
            self.assertIn(f"sha256 {tb.dut_sha256}", body)
            self.assertIn(f"sha256 {tb.netlist_sha256}", body)
            self.assertIn(".options noinit", body)
            includes = [line.split('"')[1] for line in body.splitlines() if line.startswith(".include")]
            self.assertEqual(len(includes), 2, slug)
            for include in includes:
                self.assertTrue((directory / include).is_file(), (slug, include))
                self.assertFalse(include.startswith("/"), include)

    def test_slice_body_names_the_rate_and_the_window(self):
        tb = _TB_BY_NAME["cml-driver-eye-mask"]
        body, _ = _render(tb, 742.5)
        self.assertIn("45 corners at 742.5 Mbps/lane (one rate slice)", body)
        self.assertIn(".param rate_val=742.5", body)
        self.assertIn("TRANSIENT_WINDOWS override", body)
        slow, _ = _render(tb, 270.0)
        self.assertIn(".param rate_val=270.0", slow)
        self.assertNotIn("TRANSIENT_WINDOWS override", slow)

    def test_a_flag_free_body_names_no_method_and_the_flag_names_it_once(self):
        """Issue #796: the envelope body takes ``--solver-method`` through the
        same ``_prepare_options`` as the local deck and the batch body, while
        the request document -- what a signoff citation pins -- is untouched:
        the method rides in the body alone."""
        for slug in BENCHES:
            tb = _TB_BY_NAME[slug]
            rate = 742.5 if tb.analyses_by_rate else None
            plain, plain_request = _render(tb, rate)
            self.assertNotIn(".options method=", plain, slug)
            body, geared_request = _render(replace(tb, solver_method="gear"), rate)
            self.assertEqual(
                [ln for ln in body.splitlines() if ln.startswith(".options method=")],
                [".options method=gear"],
                slug,
            )
            lines = body.splitlines()
            include_at = [i for i, ln in enumerate(lines) if ln.startswith(".include")]
            self.assertEqual(len(include_at), 2, slug)
            self.assertGreater(lines.index(".options method=gear"), max(include_at), slug)
            # The one line is the whole difference, body and request alike.
            self.assertEqual(body.replace(".options method=gear\n", ""), plain, slug)
            self.assertEqual(geared_request, plain_request, slug)


class SharedGridTests(unittest.TestCase):
    """The envelope resolves its grid through ``corners.resolve_grid`` -- the
    one resolver the corner runner and the Spot campaigns use -- so a
    request, its body and the report coverage check cannot agree on a grid
    the corner run does not."""

    def test_points_and_request_axes_match_the_shared_resolver(self):
        for slug, tb in _ALL_TB_BY_NAME.items():
            for label, bench in _grid_variations(tb):
                # the requests the writer emits: one rate slice per declared
                # rate for a per-rate bench, otherwise the whole grid
                slices = bench.rates_mbps if bench.analyses_by_rate else [None]
                for rate in slices:
                    with self.subTest(slug=slug, variation=label, rate=rate):
                        grid = resolve_grid(bench, rates_mbps=None if rate is None else [rate])
                        self.assertEqual(
                            klt.resolve_envelope_grid(bench, rate).points,
                            grid.points,
                        )
                        block = klt.build_request(
                            bench, grid, "b.spice", analysis=klt.analysis_for(bench, rate)
                        )["corners"]
                        self.assertEqual(_block_axes(block), _grid_axes(grid))
                        # the axes the request declares, crossed, are exactly
                        # the resolved points
                        process, temperatures, rows = _block_axes(block)
                        described = Counter(
                            (corner["name"], temp, vdd, mbps)
                            for corner in process
                            for temp in temperatures
                            for vdd, mbps in rows
                        )
                        self.assertEqual(
                            described,
                            Counter(
                                (p.corner.name, p.temp_c, p.vdd, p.rate_mbps)
                                for p in grid.points
                            ),
                        )

    def test_render_and_report_verification_resolve_their_grids_independently(self):
        tb = _TB_BY_NAME["cml-driver-eye"]
        report = _synthetic_report(tb)
        with mock.patch.object(klt, "resolve_grid", wraps=resolve_grid) as resolve:
            _render(tb)
            resolve.assert_called_once_with(tb, rates_mbps=None)
            resolve.reset_mock()
            self.assertEqual(klt.grid_problems([(None, report)], tb), [])
            resolve.assert_called_once_with(tb, rates_mbps=None)

    def test_rate_must_be_a_declared_rate(self):
        for tb in (_TB_BY_NAME["cml-driver-eye"], _ALL_TB_BY_NAME["esd-clamp-cv"]):
            with self.assertRaisesRegex(klt.EnvelopeError, "not one of its declared rates"):
                klt.resolve_envelope_grid(tb, 600.0)
        # a per-rate bench's request slice is validated the same way
        with self.assertRaisesRegex(klt.EnvelopeError, "not one of its declared rates"):
            _render(_TB_BY_NAME["cml-driver-eye-mask"], 600.0)
        rateless = _ALL_TB_BY_NAME["esd-clamp-cv"]
        grid = resolve_grid(rateless)
        block = klt.build_request(
            rateless, grid, "b.spice", analysis=klt.analysis_for(rateless, None)
        )["corners"]
        self.assertEqual(_block_axes(block), _grid_axes(grid))

    def test_render_requires_a_dut(self):
        with self.assertRaisesRegex(klt.EnvelopeError, "needs the manifest's 'dut'"):
            _render(_ALL_TB_BY_NAME["esd-clamp-cv"])

    def test_body_defaults_and_grid_header_come_from_the_resolved_grid(self):
        rateless = replace(_ALL_TB_BY_NAME["esd-clamp-cv"], dut=_ALL_TB_BY_NAME["esd-clamp-cv"].netlist)
        benches = [(slug, tb) for slug, tb in _TB_BY_NAME.items()] + [("esd-clamp-cv", rateless)]
        for slug, tb in benches:
            slices = tb.rates_mbps if tb.analyses_by_rate else [None]
            for rate in slices:
                with self.subTest(slug=slug, rate=rate):
                    grid = resolve_grid(tb, rates_mbps=None if rate is None else [rate])
                    body, _ = _render(tb, rate)
                    self.assertIn(
                        f"* grid: {len(grid.corners)} process corners x"
                        f" {len(grid.temperatures_c)} temperatures x {len(grid.supplies)} supplies",
                        body,
                    )
                    self.assertIn(f"{len(grid.points)} corners", body)
                    self.assertIn(f".param vdd_val={grid.nominal_supply_v!r}", body)
                    self.assertIn(f".param temp_c={grid.temperatures_c[0]!r}", body)
                    if grid.rates_mbps is None:
                        self.assertNotIn(".param rate_val=", body)
                    else:
                        self.assertIn(f".param rate_val={grid.rates_mbps[0]!r}", body)


class ReportPointTests(unittest.TestCase):
    """``report_points`` -- the report mapper ``grid_problems`` grades."""

    #: Shaped like ``klt sim``'s diagnostics: at most three are summarized,
    #: and a diagnostic whose message is empty speaks through its code.
    DIAGNOSTICS = [
        {"code": "E1", "message": "first"},
        {"code": "E2", "message": ""},
        {"code": "E3", "message": "third"},
        {"code": "E4", "message": "fourth"},
    ]
    SUMMARY = "first; E2; third"

    def test_measurements_and_diagnostics_come_from_the_shared_batch_readers(self):
        tb = _TB_BY_NAME["cml-driver-eye"]
        report = _synthetic_report(tb)
        entry = report["corners"][0]
        self.assertEqual([m["name"] for m in entry["measurements"]], list(tb.measure))
        expected = {m["name"]: float(m["value"]) for m in entry["measurements"][2:]}
        null, boolean = entry["measurements"][:2]
        null["value"] = None
        boolean["value"] = True
        with mock.patch.object(klt, "corner_coverage", wraps=klt.corner_coverage) as cover, \
                mock.patch.object(klt, "diagnostic_summary", wraps=klt.diagnostic_summary) as summarize:
            results = klt.report_points(report["corners"], tb)
        self.assertEqual([c.args for c in cover.call_args_list], [(c, tb.measure) for c in report["corners"]])
        self.assertEqual([c.args[0] for c in summarize.call_args_list], report["corners"])
        self.assertIs(klt.corner_coverage, batch_mod.corner_coverage)
        self.assertIs(klt.diagnostic_summary, batch_mod.diagnostic_summary)
        self.assertEqual(results[0].measurements, expected)
        self.assertEqual(results[0].missing, [null["name"], boolean["name"]])
        self.assertEqual(results[0].status, "error")

    def test_diagnostic_text_is_retained_on_every_point(self):
        tb = _TB_BY_NAME["cml-driver-eye"]
        report = _synthetic_report(tb)
        failed = report["corners"][3]
        failed["status"] = "fail"
        for corner in report["corners"]:
            corner["diagnostics"] = self.DIAGNOSTICS
        results = klt.report_points(report["corners"], tb)
        self.assertEqual([r.status for r in results], ["ok"] * 3 + ["error"] + ["ok"] * 86)
        self.assertEqual({r.message for r in results}, {self.SUMMARY})
        failed_id = failed["corner_id"].split("/", 1)[1]
        self.assertEqual(
            klt.grid_problems([(None, report)], tb),
            [f"corner {failed_id}: klt sim status not 'pass' ({self.SUMMARY})"],
        )

    def test_a_passed_corner_with_every_measurement_is_ok_without_diagnostics(self):
        tb = _TB_BY_NAME["cml-driver-eye"]
        report = _synthetic_report(tb)
        results = klt.report_points(report["corners"], tb)
        self.assertEqual({r.status for r in results}, {"ok"})
        self.assertEqual({r.message for r in results}, {""})
        self.assertTrue(all(not r.missing for r in results))

    def test_a_reading_that_is_not_a_finite_number_is_missing_for_both_readers(self):
        # Issue #1937: ``1e999`` decodes to infinity, and one infinite
        # ``ui_ref`` turned the grid's spread into NaN, which compares as
        # neither below nor above the 50 % minimum -- so both readers passed
        # a grid whose rate-axis check had compared nothing.
        tb = _TB_BY_NAME["cml-driver-eye"]

        def report_with_first_ui_ref(value=None):
            report = _synthetic_report(tb)
            # Without a job id the batch reader errors every corner anyway.
            report["environment"] = {"remote": {"job_id": "job-a"}}
            if value is not None:
                first = report["corners"][0]["measurements"]
                next(m for m in first if m["name"] == "ui_ref")["value"] = value
            return report

        report = report_with_first_ui_ref()
        results = batch_mod.swept_results(report, tb)
        self.assertEqual({r.status for r in results}, {"ok"})
        self.assertEqual(evaluate_results(tb, results)["status"], "pass")
        self.assertEqual(klt.grid_problems([(None, report)], tb), [])
        first_id = results[0].point.corner_id

        for literal in UNUSABLE_NUMBERS:
            with self.subTest(literal=literal[:8]):
                report = report_with_first_ui_ref(json.loads(literal))
                values, missing = batch_mod.corner_coverage(report["corners"][0], tb.measure)
                self.assertNotIn("ui_ref", values)
                self.assertEqual(missing, ["ui_ref"])

                results = batch_mod.swept_results(report, tb)
                self.assertEqual([r.status for r in results], ["failed"] + ["ok"] * 89)
                self.assertEqual(results[0].missing, ["ui_ref"])
                self.assertEqual(results[0].job_id, "job-a")
                self.assertEqual(evaluate_results(tb, results)["status"], "error")

                point = klt.report_points(report["corners"], tb)[0]
                self.assertEqual((point.status, point.missing), ("error", ["ui_ref"]))
                self.assertEqual(
                    klt.grid_problems([(None, report)], tb),
                    [f"corner {first_id}: klt sim status not 'pass'"],
                )

    def test_a_swept_parameter_that_is_not_a_finite_number_names_no_slice(self):
        # The extra sweep axes take the same number rule as the PVT
        # coordinates; a slice is only ever one of the manifest's own values.
        tb = load_tb(SIM_DIR / "cml-driver-duty-eye")
        (name,) = tb.envelope_sweeps
        for literal in UNUSABLE_NUMBERS:
            with self.subTest(literal=literal[:8]):
                entry = {"corner_id": "tt/unit-0", "params": {name: json.loads(literal)}}
                with self.assertRaisesRegex(
                    klt.EnvelopeError, "unexpected swept parameters at tt/unit-0"
                ):
                    list(klt._parameter_slices([entry], tb))

    def test_non_numeric_corner_coordinates_are_refused_by_both_readers(self):
        # One decoder (issue #1044): a string or boolean echo names no point
        # for the verifier, just as for the swept runner -- never float()ed.
        # Nor does a number that is not finite (issue #1937): an oversized
        # integer is refused like the rest rather than overflowing float().
        tb = _TB_BY_NAME["cml-driver-eye"]
        for field in ("temperature_c", klt.SUPPLY_PARAM, klt.RATE_PARAM):
            for bad in ("27", True, *map(json.loads, UNUSABLE_NUMBERS)):
                with self.subTest(field=field, bad=repr(bad)[:8]):
                    report = _synthetic_report(tb)
                    entry = report["corners"][0]
                    (entry if field == "temperature_c" else entry["params"])[field] = bad
                    with self.assertRaisesRegex(klt.EnvelopeError, f"names no {field}"):
                        klt.report_points(report["corners"], tb)
                    with self.assertRaisesRegex(batch_mod.BatchError, f"names no {field}"):
                        batch_mod.swept_results(report, tb)
                    problems = klt.grid_problems([(None, report)], tb)
                    self.assertTrue(
                        any("does not map onto the bench grid" in p and field in p for p in problems),
                        problems,
                    )


class GridProblemTests(unittest.TestCase):
    def test_coinciding_supply_rails_cannot_share_report_rows(self):
        """Three rails round to 3.3 V. Neither one row per ID nor one per
        requested point can establish which rail each reading covers."""
        eye = _TB_BY_NAME["cml-driver-eye"]
        single = replace(eye, supply_tolerance=0)
        coincident = replace(eye, supply_tolerance=1e-7)
        nominal = _synthetic_report(single)
        with mock.patch.object(klt, "evaluate_results", wraps=evaluate_results) as grade:
            self.assertEqual(klt.grid_problems([(None, nominal)], single), [])
            grade.assert_called_once()
            self.assertEqual(len(grade.call_args.args[1]), 30)

        for report in (nominal, _synthetic_report(coincident)):
            with self.subTest(rows=len(report["corners"])):
                with mock.patch.object(klt, "evaluate_results") as grade:
                    problems = klt.grid_problems([(None, report)], coincident)
                    grade.assert_not_called()
                self.assertEqual(len(problems), 1, problems)
                self.assertIn(
                    "3 grid points would write one log, tt_-40c_3.30v_742p5mbps.log", problems[0]
                )

    def test_an_overlong_point_name_is_a_reported_problem(self):
        """A name too long to write is refused like a repeated one, as a
        problem naming the limit rather than an uncaught error."""
        eye = _TB_BY_NAME["cml-driver-eye"]
        overlong = replace(eye, temperatures_c=(1e-300,))
        report = _synthetic_report(eye)
        with mock.patch.object(klt, "evaluate_results") as grade:
            problems = klt.grid_problems([(None, report)], overlong)
            grade.assert_not_called()
        self.assertEqual(len(problems), 1, problems)
        self.assertRegex(problems[0], r"\.spice filename.*255-byte limit")

    def test_rounded_corner_id_cannot_hide_a_different_operating_point(self):
        tb = _TB_BY_NAME["cml-driver-eye"]
        points = list(klt.resolve_envelope_grid(tb).points)
        for field, value in (
            ("temperature_c", -39.99999), ("vdd_val", 2.974), ("rate_val", 742.5001)
        ):
            with self.subTest(field=field):
                report = _synthetic_report(tb)
                report["environment"] = {"remote": {"job_id": "test-job"}}
                entry = report["corners"][0]
                echo = entry if field == "temperature_c" else entry["params"]
                original = echo[field]
                echo[field] = value
                results = batch_mod.swept_results(report, tb)
                self.assertEqual(results[0].status, "ok")
                self.assertEqual(results[0].point.corner_id, points[0].corner_id)
                with self.assertRaises(batch_mod.BatchError) as caught:
                    batch_mod.assemble(points, results)
                message = str(caught.exception)
                self.assertIn(points[0].corner_id, message)
                self.assertIn(f"expected {original!r}, got {value!r}", message)
                self.assertEqual(
                    klt.grid_problems([(None, report)], tb),
                    [f"a corner entry does not map onto the bench grid: {message}"],
                )

    def test_passing_report_has_no_problems(self):
        for slug in BENCHES:
            tb = _TB_BY_NAME[slug]
            if tb.analyses_by_rate:
                reports = [(r, _synthetic_report(tb, r)) for r in tb.rates_mbps]
            else:
                reports = [(None, _synthetic_report(tb))]
            self.assertEqual(klt.grid_problems(reports, tb), [], slug)

    def test_non_passing_status_is_a_problem(self):
        tb = _TB_BY_NAME["cml-driver-eye"]
        report = _synthetic_report(tb, status="fail")
        report["corners"][3]["status"] = "fail"
        problems = klt.grid_problems([(None, report)], tb)
        self.assertTrue(any(p.startswith("klt sim status 'fail'") for p in problems))
        self.assertTrue(any("tt_-40c_3.30v_270mbps" in p for p in problems), problems)

    def test_missing_and_unexpected_points_are_problems(self):
        tb = _TB_BY_NAME["cml-driver-eye"]
        report = _synthetic_report(tb)
        gone = report["corners"].pop()
        problems = klt.grid_problems([(None, report)], tb)
        self.assertTrue(any(p == f"point {gone['corner_id'].split('/', 1)[1]}: 0 report entries, expected exactly 1" for p in problems), problems)
        report["corners"].append(dict(gone, corner_id="x/zz_27c_3.30v_742p5mbps", process="zz"))
        problems = klt.grid_problems([(None, report)], tb)
        self.assertTrue(any("does not map onto the bench grid" in p for p in problems), problems)

    def test_report_grid_checks_coverage_through_the_shared_helper(self):
        # The envelope's exact-once check is batch PVT's (issue #786): one
        # helper counts returned ids for both evidence paths, so a coverage
        # defect cannot pass one and fail the other.
        tb = _TB_BY_NAME["cml-driver-eye"]
        report = _synthetic_report(tb)
        expected = klt.resolve_envelope_grid(tb, None).points
        with mock.patch.object(klt, "grid_coverage", wraps=klt.grid_coverage) as coverage:
            problems, ordered = klt._report_grid(report["status"], report["corners"], tb, expected)
        self.assertEqual(problems, [])
        self.assertEqual(len(ordered), len(report["corners"]))
        coverage.assert_called_once()
        points, results = coverage.call_args.args
        self.assertIs(points, expected)
        self.assertEqual(tuple(r.point for r in results), expected)

    def test_flat_rate_axis_fails_the_spread_check_klt_sim_cannot_grade(self):
        tb = _TB_BY_NAME["cml-driver-eye"]
        report = _synthetic_report(
            tb, readings={name: 1e-6 / 742.5e6 for name in UI_MEASURES}
        )
        problems = klt.grid_problems([(None, report)], tb)
        self.assertEqual(
            problems,
            [
                "check ui_tr min_spread_pct: observed 0.0 at grid (limit 50.0)",
                "check ui_ref min_spread_pct: observed 0.0 at grid (limit 50.0)",
            ],
        )

    def test_request_rates_follow_the_manifest(self):
        eye = _TB_BY_NAME["cml-driver-eye"]
        self.assertEqual(klt.request_rates(eye), [None])
        # One window is enough to slice every rate, in manifest order.
        windowed = replace(eye, rates_mbps=(742.5, 270.0),
                           analyses_by_rate={270.0: "tran 10e-12 65e-9 0 20e-12"})
        self.assertEqual(klt.request_rates(windowed), [742.5, 270.0])

    def test_rate_slices_must_cover_each_declared_rate_once(self):
        tb = _TB_BY_NAME["cml-driver-eye-mask"]
        fast = (742.5, _synthetic_report(tb, 742.5))
        slow = (270.0, _synthetic_report(tb, 270.0))
        for reports, problem in (
            ([fast], "rate 270.0: 0 reports"),
            ([fast, slow, fast], "rate 742.5: 2 reports"),
            ([fast, (270.0, fast[1])], "unexpected point"),
        ):
            with self.subTest(problem=problem):
                self.assertTrue(any(problem in p for p in klt.grid_problems(reports, tb)))

    def test_flat_ui_across_passing_slices_fails(self):
        tb = _TB_BY_NAME["cml-driver-eye-mask"]
        reports = [(r, _synthetic_report(tb, r, readings={"ui_ref": 1.3468e-9})) for r in tb.rates_mbps]
        self.assertEqual(klt.grid_problems(reports, tb),
                         ["check ui_ref min_spread_pct: observed 0.0 at grid (limit 50.0)"])

    def test_harness_bounds_are_reapplied_to_reported_values(self):
        tb = _TB_BY_NAME["cml-driver-eye"]
        report = _synthetic_report(tb, readings={"swing_c0": 0.39})  # klt sim's own verdict is not what is under test
        problems = klt.grid_problems([(None, report)], tb)
        self.assertEqual(len(problems), 90)
        self.assertTrue(all(p.startswith("check swing_c0 min: observed 0.39") for p in problems))


def _archived_reports():
    """Every archived envelope report as ``(bench, record ID, path)``, in
    path order."""
    for path in sorted(SIM_DIR.glob("*/envelopes/*.json")):
        if not path.name.endswith(".request.json"):
            yield path.parts[-3], path.stem, path


#: A digest no file of the tree has.
ZEROS = "0" * 64


def _unproven(count: int) -> list[str]:
    return [f"{count} environment.netlist_closure entries name this path, expected exactly 1"]


def _scope(found) -> str:
    return f"environment.netlist_closure records scope {found!r}, not 'repo'"


def _digest(found, include) -> str:
    return (
        f"environment.netlist_closure records sha256 {found!r},"
        f" but the bench's file is sha256 {include.sha256}"
    )


def _closure_faults(include, other):
    """Every way one input's closure entry can fail to prove the run read
    it, as ``(label, edit, problems)``: ``edit(entries, at)`` alters the
    list in place around the input's entry at index ``at``, and ``problems``
    are the texts reported for the input, after ``<ID>: <role> <path>: ``.
    ``other`` is the bench's other input."""
    path = include.repo_path

    def put(**fields):
        return lambda entries, at: entries[at].update(fields)

    def drop(key):
        return lambda entries, at: entries[at].pop(key)

    return [
        ("entry removed", lambda entries, at: entries.pop(at), _unproven(0)),
        ("file renamed", put(path=path + ".orig"), _unproven(0)),
        ("path respelled", put(path="./" + path), _unproven(0)),
        ("path in another case", put(path=path.upper()), _unproven(0)),
        ("placed by digest alone", put(path=None, scope="external"), _unproven(0)),
        ("no path", drop("path"), _unproven(0)),
        ("entry repeated",
         lambda entries, at: entries.append(dict(entries[at])), _unproven(2)),
        ("a second entry with another digest",
         lambda entries, at: entries.insert(0, {**entries[at], "sha256": ZEROS}), _unproven(2)),
        ("another digest", put(sha256=ZEROS), [_digest(ZEROS, include)]),
        ("the other input's digest", put(sha256=other.sha256), [_digest(other.sha256, include)]),
        ("digest in upper case",
         put(sha256=include.sha256.upper()), [_digest(include.sha256.upper(), include)]),
        ("digest with its scheme",
         put(sha256="sha256:" + include.sha256), [_digest("sha256:" + include.sha256, include)]),
        ("null digest", put(sha256=None), [_digest(None, include)]),
        ("no digest", drop("sha256"), [_digest(None, include)]),
        ("scope external", put(scope="external"), [_scope("external")]),
        ("scope repo-ignored", put(scope="repo-ignored"), [_scope("repo-ignored")]),
        ("null scope", put(scope=None), [_scope(None)]),
        ("no scope", drop("scope"), [_scope(None)]),
        ("another scope and another digest",
         put(scope="external", sha256=ZEROS), [_scope("external"), _digest(ZEROS, include)]),
    ]


class IncludeClosureTests(unittest.TestCase):
    """``include_problems`` (issue #2100): a report shows that its run
    read the bench's DUT and fragment only when the include closure it
    recorded holds each of them once, by path, with scope ``repo`` and the
    digest of the bench's file. Every archived report is a fixture; each is
    decoded once and altered in memory only."""

    @classmethod
    def setUpClass(cls):
        benches: dict = {}
        #: ``(bench, record ID, includes, closure)`` per archived report.
        cls.archived = []
        for slug, record_id, path in _archived_reports():
            if slug not in benches:
                benches[slug] = load_tb(SIM_DIR / slug).direct_includes()
            closure = json.loads(path.read_text())["environment"]["netlist_closure"]
            cls.archived.append((slug, record_id, benches[slug], closure))
        #: The reports whose run read the bench's files as they are now.
        cls.current = [
            entry for entry in cls.archived
            if [e["sha256"] for e in entry[3][1:]] == [i.sha256 for i in entry[2]]
        ]

    @staticmethod
    def problems(record_id, closure, includes):
        return include_problems(
            record_id, {"environment": {"netlist_closure": closure}}, includes
        )

    def test_every_archive_records_the_body_then_both_inputs_by_repo_path(self):
        self.assertGreaterEqual(len(self.archived), 14)
        for slug, record_id, includes, closure in self.archived:
            with self.subTest(bench=slug, record=record_id):
                self.assertEqual([i.role for i in includes], ["DUT", "testbench"])
                self.assertEqual(
                    [(e["path"], e["scope"]) for e in closure],
                    [(f"sim/{slug}/envelopes/{record_id}.body.spice", "repo")]
                    + [(i.repo_path, "repo") for i in includes],
                )
                for entry in closure:
                    self.assertRegex(entry["sha256"], r"\A[0-9a-f]{64}\Z")

    def test_an_archive_passes_exactly_when_its_run_read_the_files_as_they_are_now(self):
        """The superseded reports are the natural negatives: each was
        collected before its bench's fragment last changed."""
        manifest = json.loads((REPO / "signoff" / "manifest.json").read_text())
        cited = {
            (Path(c["file"]).parts[1], Path(c["file"]).stem)
            for c in manifest["evidence"]["5.analog"]
        }
        self.assertLessEqual(cited, {(slug, record_id) for slug, record_id, *_ in self.current})
        self.assertLess(len(self.current), len(self.archived), "no superseded report left")
        for slug, record_id, includes, closure in self.archived:
            with self.subTest(bench=slug, record=record_id):
                stale = [
                    f"{record_id}: {include.role} {include.repo_path}: "
                    + _digest(entry["sha256"], include)
                    for include, entry in zip(includes, closure[1:])
                    if entry["sha256"] != include.sha256
                ]
                self.assertEqual(self.problems(record_id, closure, includes), stale)
                if not stale:
                    # What the fixture writes is what ``klt sim`` recorded.
                    self.assertEqual(
                        closure[1:], recorded_closure(*(i.path for i in includes))
                    )

    def test_order_and_other_dependencies_are_not_compared(self):
        nested = {"path": "sim/dut/nested_cell.spice", "scope": "repo", "sha256": ZEROS}
        external = {"path": None, "scope": "external", "sha256": ZEROS}
        host_resolved = {
            "target": "$PDK_ROOT/gf180mcuD/libs.tech/ngspice/design.ngspice",
            "sha256": None,
            "unhashed_reason": "pdk_root",
        }
        variants = 0
        for slug, record_id, includes, closure in self.current:
            for label, altered in (
                ("reversed", closure[::-1]),
                ("rotated", closure[1:] + closure[:1]),
                ("inputs swapped", [closure[0], closure[2], closure[1]]),
                ("without the body", closure[1:]),
                ("a nested repo include", closure + [nested]),
                ("an external include first", [external] + closure),
                ("a host-resolved include", closure[:1] + [host_resolved] + closure[1:]),
                ("a runner digest beside each", [{**e, "runner_sha256": ZEROS} for e in closure]),
            ):
                with self.subTest(bench=slug, record=record_id, closure=label):
                    self.assertEqual(self.problems(record_id, altered, includes), [])
                    variants += 1
        self.assertEqual(variants, 8 * len(self.current))

    def test_each_way_an_input_goes_unproven_names_the_record_and_that_input(self):
        rejected = 0
        for slug, record_id, includes, closure in self.current:
            for at, include in enumerate(includes, start=1):
                (other,) = [i for i in includes if i is not include]
                subject = f"{record_id}: {include.role} {include.repo_path}: "
                for label, edit, problems in _closure_faults(include, other):
                    altered = copy.deepcopy(closure)
                    edit(altered, at)
                    with self.subTest(bench=slug, record=record_id, input=include.role, fault=label):
                        self.assertNotEqual(altered, closure)
                        self.assertEqual(
                            self.problems(record_id, altered, includes),
                            [subject + problem for problem in problems],
                        )
                        rejected += 1
        self.assertEqual(rejected, len(self.current) * 2 * 19)

    def test_a_non_object_invalidates_the_closure_at_its_original_index(self):
        for slug, record_id, includes, closure in self.current:
            for at, entry in enumerate(closure):
                with self.subTest(bench=slug, record=record_id, index=at):
                    altered = list(closure)
                    altered[at] = entry["path"]
                    self.assertEqual(
                        self.problems(record_id, altered, includes),
                        [f"{record_id}: environment.netlist_closure[{at}] must be an object"],
                    )

    def test_a_report_with_no_closure_list_proves_neither_input(self):
        slug, record_id, includes, closure = self.current[0]
        expected = [
            f"{record_id}: {include.role} {include.repo_path}: the report has no"
            " environment.netlist_closure list, so nothing shows its run read"
            f" sha256 {include.sha256}"
            for include in includes
        ]
        for label, report in (
            ("no environment", {}),
            ("null environment", {"environment": None}),
            ("environment is the closure", {"environment": closure}),
            ("no closure", {"environment": {"engine": "ngspice"}}),
            ("null closure", {"environment": {"netlist_closure": None}}),
            ("closure keyed by path",
             {"environment": {"netlist_closure": {e["path"]: e for e in closure}}}),
            ("closure as text", {"environment": {"netlist_closure": json.dumps(closure)}}),
            ("an unresolved closure",
             {"environment": {"netlist_closure_error": "include not found: x.spice"}}),
        ):
            with self.subTest(report=label):
                self.assertEqual(include_problems(record_id, report, includes), expected)
        with self.subTest(report="empty closure"):
            self.assertEqual(
                self.problems(record_id, [], includes),
                [
                    f"{record_id}: {include.role} {include.repo_path}: " + _unproven(0)[0]
                    for include in includes
                ],
            )

    def test_an_input_outside_the_checkout_is_known_by_its_digest(self):
        """A report gives such a file no path (``{"path": null, "scope":
        "external"}``), so its digest is held to its place after the body."""
        tb, dut = dut_testbench(self)
        includes = tb.direct_includes()
        self.assertEqual([i.repo_path for i in includes], [None, None])
        files = recorded_closure(dut, tb.netlist)
        self.assertEqual([(e["path"], e["scope"]) for e in files], [(None, "external")] * 2)
        recorded = [BODY_ENTRY, *files]
        nested = {"path": None, "scope": "external", "sha256": ZEROS}
        for label, closure in (("as recorded", recorded), ("a nested include", recorded + [nested])):
            with self.subTest(closure=label):
                self.assertEqual(self.problems("r", closure, includes), [])

        def missing(include, at):
            return (
                f"r: {include.role} {include.path}: environment.netlist_closure[{at}] is not an"
                f" 'external' entry with sha256 {include.sha256}, the digest of this file"
                " outside the checkout"
            )

        both = [missing(include, at) for at, include in enumerate(includes, 1)]
        for label, closure in (
            ("without the body", files), ("inputs swapped", [BODY_ENTRY, *files[::-1]]),
        ):
            with self.subTest(closure=label):
                self.assertEqual(self.problems("r", closure, includes), both)

        for at, include in enumerate(includes, 1):
            for label, edit in (
                # The bytes the bench holds, reached through the changed file.
                ("expected bytes only in a nested include",
                 lambda entries, at: entries.append(entries[at]) or entries.__setitem__(at, nested)),
                ("another digest", lambda entries, at: entries[at].update(sha256=ZEROS)),
                ("null digest", lambda entries, at: entries[at].update(sha256=None)),
                ("named by its host path",
                 lambda entries, at, path=str(include.path): entries[at].update(path=path)),
                ("no path key", lambda entries, at: entries[at].pop("path")),
                ("scope repo", lambda entries, at: entries[at].update(scope="repo")),
                ("no scope", lambda entries, at: entries[at].pop("scope")),
            ):
                altered = copy.deepcopy(recorded)
                edit(altered, at)
                with self.subTest(input=include.role, fault=label):
                    self.assertEqual(self.problems("r", altered, includes), [missing(include, at)])
        # A bench with no DUT includes its fragment alone.
        alone = options_testbench(self)
        (only,) = alone.direct_includes()
        self.assertEqual(only.role, "testbench")
        alone_closure = [BODY_ENTRY, *recorded_closure(alone.netlist)]
        self.assertEqual(self.problems("r", alone_closure, (only,)), [])
        # Both fixtures write the same fragment, but the first bench's body
        # includes its DUT where this one includes the fragment.
        self.assertEqual(only.sha256, includes[1].sha256)
        self.assertEqual(self.problems("r", recorded, (only,)), [missing(only, 1)])
        alone.netlist.write_text("* another fragment\n")
        (rewritten,) = alone.direct_includes()
        self.assertEqual(self.problems("r", alone_closure, (rewritten,)), [missing(rewritten, 1)])

    def test_the_check_neither_opens_nor_resolves_paths(self):
        """Use the captured paths even when the live files have moved."""
        slug, record_id, includes, closure = self.current[0]
        decoys = [
            {"path": "signoff/manifest.json", "scope": "repo", "sha256": ZEROS},
            {"path": str(REPO / "signoff" / "manifest.json"), "scope": "repo", "sha256": ZEROS},
        ]

        def no_read(*_args, **_kwargs):
            raise AssertionError("include_problems opened a file")

        with (
            mock.patch.object(Path, "resolve", side_effect=AssertionError("resolved a path")),
            mock.patch.object(Path, "read_text", no_read),
            mock.patch.object(Path, "read_bytes", no_read),
            mock.patch.object(Path, "open", no_read),
            mock.patch("builtins.open", no_read),
        ):
            self.assertEqual(self.problems(record_id, closure + decoys, includes), [])
            self.assertEqual(
                self.problems(record_id, decoys, includes),
                [
                    f"{record_id}: {include.role} {include.repo_path}: " + _unproven(0)[0]
                    for include in includes
                ],
            )


class DirectIncludeTests(unittest.TestCase):
    """``Testbench.direct_includes`` (issue #2100): the one definition of the
    files a generated netlist includes, which the envelope body is rendered
    from and ``verify`` holds each report to."""

    def test_each_file_is_paired_with_the_digest_of_one_read_made_by_the_call(self):
        tb, dut = dut_testbench(self)
        with counted_byte_reads(dut) as dut_reads, counted_byte_reads(tb.netlist) as reads:
            includes = tb.direct_includes()
        self.assertEqual((len(dut_reads), len(reads)), (1, 1))
        self.assertEqual(
            [(i.role, i.path, i.sha256) for i in includes],
            [
                ("DUT", dut, hashlib.sha256(dut.read_bytes()).hexdigest()),
                ("testbench", tb.netlist, hashlib.sha256(tb.netlist.read_bytes()).hexdigest()),
            ],
        )
        # Nothing is cached: the next call describes the file as it is then.
        dut.write_text(".subckt dut_under_test\n* edited\n.ends\n")
        again = tb.direct_includes()
        self.assertEqual(again[0].sha256, hashlib.sha256(dut.read_bytes()).hexdigest())
        self.assertNotEqual(again[0].sha256, includes[0].sha256)
        self.assertEqual(again[1], includes[1])

    def test_retargeting_a_symlink_changes_only_the_next_capture(self):
        tb = options_testbench(self)
        external = tb.netlist.rename(tb.netlist.with_name("external.spice"))
        tracked = _ALL_TB_BY_NAME["pad-cap-budget"].netlist
        tb.netlist.symlink_to(tracked)
        (first,) = tb.direct_includes()
        tb.netlist.unlink()
        tb.netlist.symlink_to(external)
        (second,) = tb.direct_includes()
        self.assertEqual(first.path, tracked)
        self.assertEqual(first.repo_path, tracked.relative_to(REPO).as_posix())
        self.assertEqual((second.path, second.repo_path), (external, None))

    def test_a_file_of_the_checkout_has_the_path_a_report_names_it_by(self):
        for slug, tb in _ALL_TB_BY_NAME.items():
            with self.subTest(bench=slug):
                for include in tb.direct_includes():
                    self.assertEqual(REPO / include.repo_path, include.path)
                    self.assertNotIn("\\", include.repo_path)
        dut, fragment = _ALL_TB_BY_NAME["pad-cap-budget"].direct_includes()
        self.assertEqual(dut.repo_path, "sim/pad-cap-budget/testbench/pad_cap_dut.spice")
        self.assertEqual(fragment.repo_path, "sim/pad-cap-budget/testbench/pad_cap_budget.spice")

    def test_the_body_cites_and_includes_the_pairs_from_one_read_of_each(self):
        for slug in BENCHES:
            tb = _TB_BY_NAME[slug]
            directory = (SIM_DIR / slug / "envelopes").resolve()
            dut, fragment = tb.direct_includes()
            with counted_byte_reads(tb.dut) as dut_reads, counted_byte_reads(tb.netlist) as reads:
                body, _ = _render(tb, 742.5 if tb.analyses_by_rate else None)
            with self.subTest(bench=slug):
                self.assertEqual((len(dut_reads), len(reads)), (1, 1))
                lines = body.splitlines()
                included = [line.split('"')[1] for line in lines if line.startswith(".include")]
                self.assertEqual(
                    [(directory / rel).resolve() for rel in included], [dut.path, fragment.path]
                )
                self.assertIn(
                    f"* DUT       : {included[0]} ({tb.dut_provenance_class}, sha256 {dut.sha256})",
                    lines,
                )
                self.assertIn(f"* testbench : {included[1]} (sha256 {fragment.sha256})", lines)


@contextlib.contextmanager
def _served_reads(served=None):
    """Serve each path in ``served`` as the given string or the JSON of its
    data. Every other path is read from disk. Record each ``Path.open`` for
    reading once, covering text, bytes and streamed digests (issues #2213
    and #2248)."""
    texts = {
        path: data if isinstance(data, str) else json.dumps(data)
        for path, data in (served or {}).items()
    }
    real_open = Path.open
    reads = []

    def serve(path, mode="r", *args, **kwargs):
        if mode in ("r", "rt", "rb"):
            reads.append(path)
            if path in texts:
                text = texts[path]
                return io.BytesIO(text.encode()) if mode == "rb" else io.StringIO(text)
        return real_open(path, mode, *args, **kwargs)

    with mock.patch.object(Path, "open", serve):
        yield reads


class ServedReadsTests(unittest.TestCase):
    """``_served_reads`` itself: the ``verify`` tests below rely on it to
    notice a read whichever ``Path`` method makes it (issue #2213)."""

    def test_text_and_binary_reads_get_the_same_data_and_one_count(self):
        directory = make_temp_dir(self)
        doctored, untouched = directory / "doctored.json", directory / "untouched.json"
        doctored.write_text('"as archived"')
        untouched.write_text('"as archived"')
        data = {"status": "pass", "corners": [1.5, None]}
        with _served_reads({doctored: data}) as reads:
            text, raw = doctored.read_text(), doctored.read_bytes()
            on_disk = untouched.read_bytes(), untouched.read_text()
        self.assertEqual(raw, text.encode())
        self.assertEqual((json.loads(text), json.loads(raw)), (data, data))
        self.assertEqual(on_disk, (b'"as archived"', '"as archived"'))
        self.assertEqual(reads, [doctored, doctored, untouched, untouched])

    def test_a_string_is_served_as_written(self):
        """Text no decoded data can stand for, such as a repeated key."""
        path = make_temp_dir(self) / "report.json"
        repeated = '{"status": "pass", "status": "fail"}'
        with _served_reads({path: repeated}) as reads:
            self.assertEqual((path.read_text(), path.read_bytes()), (repeated, repeated.encode()))
            with path.open("rb") as stream:
                self.assertEqual(stream.read(5) + stream.read(), repeated.encode())
        self.assertEqual(reads, [path, path, path])


class VerifyIncludeClosureTests(unittest.TestCase):
    """``verify`` end to end (issue #2100) over archived reports that passed
    it with the closure entry of an input removed, given another digest or
    contradicted by a second entry. Each report is altered in memory and
    served in place of its file, to a text or a binary read
    (``_served_reads``); no archived file is written."""

    MASK = "cml-driver-eye-mask"
    EYE = "cml-driver-eye"
    #: The drawn-pad report (issue #834), which no citation reaches.
    PAD = ("pad-cap-budget", "20261223-085436-b183dbc")

    def setUp(self):
        self.manifest = json.loads((REPO / "signoff" / "manifest.json").read_text())

    def cited(self, slug):
        return [REPO / path for path in run_envelope.cited_reports(self.manifest, slug)]

    def verify(self, tb, record_ids, served=None):
        """``verify`` on ``tb``'s bench with each report or request in ``served``
        read in place of its file. Returns the exit code, stdout, stderr and
        every path read through ``Path``, in order."""
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(run_envelope, "load_testbench", return_value=tb),
            _served_reads(served) as reads,
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = run_envelope.main(["verify", tb.experiment, *record_ids])
        for path in served or {}:
            self.assertIn(path, reads, "the doctored file was never read")
        return code, out.getvalue(), err.getvalue(), reads

    #: The three defects the issue names, as ``(label, edit, problem)``.
    FAULTS = (
        ("entry removed", lambda entries, at: entries.pop(at), lambda i: _unproven(0)[0]),
        ("another digest",
         lambda entries, at: entries[at].update(sha256=ZEROS), lambda i: _digest(ZEROS, i)),
        ("a second entry with another digest",
         lambda entries, at: entries.append({**entries[at], "sha256": ZEROS}),
         lambda i: _unproven(2)[0]),
    )

    def refusals(self, tb, paths, modes):
        """Hold every fault, on every input, of every report in ``paths``,
        to exit 1 with the one problem that names the record and the input,
        under each of ``modes``. Returns the number of cases run."""
        includes = tb.direct_includes()
        reports = {path: json.loads(path.read_text()) for path in paths}
        cases = 0
        for mode, record_ids in modes:
            with self.subTest(bench=tb.experiment, mode=mode, report="as committed"):
                code, out, err, _ = self.verify(tb, record_ids)
                self.assertEqual((code, err), (0, ""))
                self.assertTrue(out.splitlines()[-1].startswith("PASS:"), out)
                committed_table = [line for line in out.splitlines() if not line.startswith("PASS:")]
            for path, report in reports.items():
                closure = report["environment"]["netlist_closure"]
                for include in includes:
                    (at,) = [i for i, e in enumerate(closure) if e["path"] == include.repo_path]
                    for label, edit, problem in self.FAULTS:
                        altered = copy.deepcopy(closure)
                        edit(altered, at)
                        doctored = {
                            **report,
                            "environment": {**report["environment"], "netlist_closure": altered},
                        }
                        with self.subTest(
                            bench=tb.experiment, mode=mode, record=path.stem,
                            input=include.role, fault=label,
                        ):
                            code, out, err, _ = self.verify(tb, record_ids, {path: doctored})
                            self.assertEqual((code, err), (1, ""))
                            # Every summary and table the passing run printed, then:
                            self.assertEqual(
                                out.splitlines(),
                                committed_table
                                + [
                                    f"PROBLEM: {path.stem}: {include.role} {include.repo_path}: "
                                    + problem(include),
                                    "FAIL: 1 problem(s); do not cite this envelope",
                                ],
                            )
                            cases += 1
        return cases

    def test_both_mask_slices_are_refused_on_citations_and_on_record_ids(self):
        tb = _TB_BY_NAME[self.MASK]
        paths = self.cited(self.MASK)
        self.assertEqual(len(paths), len(tb.rates_mbps), "one cited slice per rate")
        modes = (("citations", []), ("record IDs", [path.stem for path in paths]))
        self.assertEqual(self.refusals(tb, paths, modes), 24)

    def test_passing_grid_names_both_the_missing_input_and_the_stale_measurement(self):
        """The two defects belong to different slices of the same grid."""
        tb = _TB_BY_NAME[self.MASK]
        first, second = self.cited(self.MASK)
        dut, _fragment = tb.direct_includes()
        report = json.loads(first.read_text())
        closure = report["environment"]["netlist_closure"]
        closure.remove(next(entry for entry in closure if entry["path"] == dut.repo_path))
        request_path = second.with_suffix(".request.json")
        request = json.loads(request_path.read_text())
        card = next(m for m in request["measurements"] if m["name"] == "ui_ref")
        card["spice"] += " TD=1n"

        code, out, err, reads = self.verify(tb, [], {first: report, request_path: request})
        self.assertEqual((code, err), (1, ""))
        self.assertEqual(
            out.splitlines()[-3:],
            [
                f"PROBLEM: {first.stem}: DUT {dut.repo_path}: " + _unproven(0)[0],
                f"PROBLEM: {second.stem}: the saved request's measurements are not the bench's:"
                " measurement 'ui_ref' differs in spice",
                "FAIL: 2 problem(s); do not cite this envelope",
            ],
        )
        for path in (first, second):
            self.assertEqual(reads.count(path), 1)
            self.assertEqual(reads.count(path.with_suffix(".request.json")), 1)
        self.assertEqual(reads.count(run_envelope.ANALOG_SPEC), 1)

    def test_repeated_report_or_request_key_stops_both_modes_before_grading(self):
        tb = _TB_BY_NAME[self.EYE]
        (report,) = self.cited(self.EYE)
        request = report.with_suffix(".request.json")

        def refused(path, key, text):
            for ids in ([], [report.stem]):
                with self.subTest(ids=ids, path=path):
                    code, out, err, reads = self.verify(tb, ids, {path: text})
                    self.assertEqual(reads.count(path), 1)
                    self.assertEqual((code, out), (2, ""))
                    self.assertIn(f"{path}: object repeats key {key!r}", err)

        original = report.read_text()
        for pair in REPEATED_STATUSES:
            with self.subTest(statuses=pair):
                refused(report, "status", repeat_corner_status(original, pair))
        repeated = request.read_text().replace('"analysis":', '"analysis": {}, "analysis":', 1)
        refused(request, "analysis", repeated)

    def test_the_cited_driver_eye_report_is_refused_on_both_modes(self):
        tb = _TB_BY_NAME[self.EYE]
        paths = self.cited(self.EYE)
        modes = (("citations", []), ("record IDs", [path.stem for path in paths]))
        self.assertEqual(self.refusals(tb, paths, modes), 12)

    def test_the_drawn_pad_report_is_refused_by_record_id(self):
        slug, record_id = self.PAD
        tb = _ALL_TB_BY_NAME[slug]
        path = SIM_DIR / slug / "envelopes" / f"{record_id}.json"
        self.assertEqual(self.refusals(tb, [path], (("record ID", [record_id]),)), 6)

    def test_each_bench_file_is_read_once_and_no_file_the_reports_name(self):
        """Two slices, one read of the DUT and one of the fragment. Each
        doctored closure names another bench's DUT where its own should be,
        with that file's true digest: nothing opens it to find out."""
        tb = _TB_BY_NAME[self.MASK]
        dut, fragment = tb.direct_includes()
        decoy = _TB_BY_NAME["tmds-final-mux-eye"].dut
        self.assertNotEqual(decoy, dut.path)
        (decoy_entry,) = recorded_closure(decoy)
        paths = self.cited(self.MASK)
        served = {}
        for path in paths:
            report = json.loads(path.read_text())
            closure = [
                decoy_entry if entry["path"] == dut.repo_path else entry
                for entry in report["environment"]["netlist_closure"]
            ]
            self.assertIn(decoy_entry, closure)
            served[path] = {**report, "environment": {**report["environment"], "netlist_closure": closure}}
        code, out, err, reads = self.verify(tb, [path.stem for path in paths], served)
        self.assertEqual((code, err), (1, ""))
        self.assertEqual(
            [line for line in out.splitlines() if line.startswith("PROBLEM: ")],
            [f"PROBLEM: {path.stem}: DUT {dut.repo_path}: " + _unproven(0)[0] for path in paths],
        )
        self.assertEqual((reads.count(dut.path), reads.count(fragment.path)), (1, 1))
        self.assertNotIn(decoy, reads)


class RecordIdAllocationTests(RecordIdAllocationMixin, unittest.TestCase):
    """``run_envelope.py`` mints ids through ``report.allocate_record_id``
    (issue #779) under its own occupancy rule -- any ``<id>.*`` envelope
    file -- and never the working-tree scan: the envelope writer records no
    dirty flag, so ``git status`` had nothing to feed, and a per-rate bench
    used to repeat it for every slice.
    """

    SLUG = "cml-driver-eye-mask"

    def setUp(self):
        super().setUp()
        # Dirty on purpose: a scan would have an answer, and must not run.
        (self.root / "README.md").write_text("changed\n")
        self.directory = self.root / "sim" / self.SLUG / "envelopes"
        self.directory.mkdir(parents=True)
        for patched in (
            mock.patch.object(run_envelope, "REPO_ROOT", self.root),
            mock.patch.object(run_envelope, "WORK_DIR", self.root / "sim" / ".work" / "envelopes"),
        ):
            patched.start()
            self.addCleanup(patched.stop)

    def test_an_empty_directory_takes_the_clock_second_without_a_scan(self):
        with self.allocating() as git:
            record_id = run_envelope.allocate_record_id(
                run_envelope.REPO_ROOT, self.directory, occupied=run_envelope._envelope_occupied
            )
        self.assertEqual(record_id, self.id_at(0))
        # The commit lookup alone: no branch lookup, no ``status``.
        self.assertEqual([call.args[1:] for call in git.call_args_list], [("rev-parse", "HEAD")])

    def test_a_yield_campaign_directory_is_not_an_envelope(self):
        # The other klt writer names its campaigns ``<id>/``; the envelope
        # rule looks for ``<id>.*`` files only, so the id stays free here.
        (self.directory / self.id_at(0)).mkdir()
        with self.allocating():
            record_id = run_envelope.allocate_record_id(
                run_envelope.REPO_ROOT, self.directory, occupied=run_envelope._envelope_occupied
            )
        self.assertEqual(record_id, self.id_at(0))

    def _bench_with_lone_file(self, suffix, case=""):
        # Isolate each subtest so one failed write cannot affect the next.
        tb = _bench_in(self.root / suffix / case, self.SLUG)
        directory = tb.experiment_dir / "envelopes"
        directory.mkdir(parents=True)
        taken = directory / f"{self.id_at(0)}.{suffix}"
        taken.write_bytes(b"taken\n")
        return tb, directory, taken

    def test_any_envelope_file_under_the_id_occupies_it(self):
        """One lone file takes the id for both ways of choosing it: the
        allocator skips it, and ``--record-id`` is refused before anything
        is written (issue #1992). The writer used to find out file by file,
        so a lone request gained a body it was not rendered with, and a lone
        report a whole pair plus the ``klt sim`` command aimed at it."""
        for suffix in ("body.spice", "request.json", "json"):
            with self.subTest(file=suffix):
                tb, directory, taken = self._bench_with_lone_file(suffix)
                with self.allocating():
                    record_id = run_envelope.allocate_record_id(
                        run_envelope.REPO_ROOT, directory, occupied=run_envelope._envelope_occupied
                    )
                self.assertEqual(record_id, self.id_at(1))
                refusal = f"{taken.relative_to(self.root)} already exists; envelopes are append-only"
                with (
                    mock.patch.object(run_envelope, "load_testbench", return_value=tb),
                    contextlib.redirect_stdout(io.StringIO()) as out,
                    self.assertRaises(SystemExit) as refused,
                ):
                    run_envelope.cmd_write(self.SLUG, self.id_at(0), tb.rates_mbps[0])
                self.assertEqual(refused.exception.code, refusal)
                self.assertEqual(out.getvalue(), "")
                self.assertEqual(
                    {path.name: path.read_bytes() for path in directory.iterdir()},
                    {taken.name: b"taken\n"},
                )

    def test_a_missing_directory_cannot_hide_an_existing_envelope(self):
        # Listing new/.. fails until mkdir creates new. The write would then
        # land beside the existing report or request in envelopes/ (#1992).
        for suffix in ("json", "request.json"):
            with self.subTest(file=suffix):
                tb, directory, taken = self._bench_with_lone_file(suffix)
                record_id = f"new/../{self.id_at(0)}"
                with (
                    mock.patch.object(run_envelope, "load_testbench", return_value=tb),
                    contextlib.redirect_stdout(io.StringIO()) as out,
                    contextlib.redirect_stderr(io.StringIO()) as err,
                ):
                    code = run_envelope.main(["write", self.SLUG, "--rate", "742.5", "--record-id", record_id])
                self.assertEqual(code, 2)
                self.assertIn("--record-id", err.getvalue())
                self.assertEqual(out.getvalue(), "")
                self.assertEqual(list(directory.iterdir()), [taken])
                self.assertEqual(taken.read_bytes(), b"taken\n")

    def test_explicit_id_must_be_a_single_filename_even_when_free(self):
        tb = _bench_in(self.root, self.SLUG)
        with mock.patch.object(run_envelope, "load_testbench", return_value=tb):
            for record_id in ("", ".", "..", "./id", "id/", "sub/id", "../id", str(self.root / "id")):
                with self.subTest(record_id=record_id), self.assertRaisesRegex(klt.EnvelopeError, "--record-id"):
                    run_envelope.cmd_write(self.SLUG, record_id, 742.5)

    def test_a_directory_that_cannot_be_listed_is_never_read_as_free(self):
        """Write and search permission without read still lets files be
        created, so a denied listing stops both ways of choosing an id
        before anything is written. ``Path.glob`` skipped the directory
        instead, and a lone report gained a pair it does not describe."""

        def deny(real, denied):
            # Denied by path, not by mode bits, which root ignores.
            def listing(path="."):
                if Path(path) == denied:
                    raise PermissionError(errno.EACCES, "Permission denied", str(path))
                return real(path)
            return listing

        explicit = ["--record-id", self.id_at(0)]
        for suffix, chosen in itertools.product(("body.spice", "request.json", "json"), (explicit, [])):
            with self.subTest(file=suffix, chosen=chosen):
                tb, directory, taken = self._bench_with_lone_file(suffix, "explicit" if chosen else "minted")
                with (
                    self.allocating(),
                    mock.patch.object(run_envelope, "load_testbench", return_value=tb),
                    mock.patch.object(os, "listdir", deny(os.listdir, directory)),
                    mock.patch.object(os, "scandir", deny(os.scandir, directory)),
                    contextlib.redirect_stdout(io.StringIO()) as out,
                    contextlib.redirect_stderr(io.StringIO()) as err,
                ):
                    code = run_envelope.main(["write", self.SLUG, "--rate", "742.5", *chosen])
                self.assertEqual(code, 2)
                self.assertEqual(out.getvalue(), "")
                self.assertIn("Permission denied", err.getvalue())
                self.assertEqual(
                    {path.name: path.read_bytes() for path in directory.iterdir()},
                    {taken.name: b"taken\n"},
                )

    def test_an_id_is_matched_as_written_not_as_a_pattern(self):
        # ``[x]`` read as a pattern takes ``x.json`` for its own file and
        # misses ``[x].json``.
        (self.directory / "x.json").write_text("another id\n")
        for record_id in ("[x]", "?", "*"):
            self.assertFalse(run_envelope._envelope_occupied(self.directory, record_id), record_id)
        (self.directory / "[x].json").write_text("taken\n")
        self.assertTrue(run_envelope._envelope_occupied(self.directory, "[x]"))

    def test_the_printed_sim_command_reaches_the_shell_as_the_id_written(self):
        """Issue #2063: the printed ``klt sim`` command is pasted into a
        shell, and ``[x]`` unquoted is a pattern there too. With the record
        ``x`` beside it, the shell handed ``klt`` the 270 Mbps request and
        aimed ``--report-out`` at that record's collected report, so
        following the 742.5 Mbps command would have rerun the other rate
        over a report already cited."""
        tb = _bench_in(self.root, self.SLUG)
        envelopes = f"sim/{self.SLUG}/envelopes"
        with mock.patch.object(run_envelope, "load_testbench", return_value=tb):
            code, _ = run_cli(run_envelope.main, ["write", self.SLUG, "--rate", "270", "--record-id", "x"])
            self.assertEqual(code, 0)
            # What a collected neighbour leaves behind for each pattern to find.
            (self.directory / "x.json").write_text("the 270 Mbps report\n")
            (run_envelope.WORK_DIR / "x").mkdir(parents=True)
            code, out = run_cli(run_envelope.main, ["write", self.SLUG, "--rate", "742.5", "--record-id", "[x]"])
            self.assertEqual(code, 0)
        command = out.split("run from the repo root:\n")[1].rsplit("\n", 2)[0]
        for shell in PASTE_SHELLS:
            with self.subTest(shell=shell):
                argv = pasted_argv(shell, command, self.root)
                self.assertEqual(
                    argv,
                    [
                        "klt", "sim", f"{envelopes}/[x].request.json", "--backend", "batch",
                        "--wait-for-capacity", "600", "--format", "json",
                        "--report-out", f"{envelopes}/[x].json", "-o", "sim/.work/envelopes/[x]",
                    ],
                )
                request = json.loads((self.root / argv[2]).read_text())
                self.assertEqual(set(request["corners"]["params"]["rate_val"]), {742.5})
                self.assertFalse((self.root / argv[argv.index("--report-out") + 1]).exists())

    def test_the_printed_verify_command_reaches_the_shell_as_the_id_written(self):
        """Issue #2063: with ``TRIAL`` unset, a shell drops ``$TRIAL`` from
        an unquoted id, and the printed ``verify`` graded the report of the
        record beside the one just written. An id with nothing for a shell
        to read prints as it always did."""
        slug = "cml-driver-eye"
        tb = _bench_in(self.root, slug)
        directory = tb.experiment_dir / "envelopes"
        for record_id, printed_id in (("base", "base"), ("base$TRIAL", "'base$TRIAL'")):
            with self.subTest(record_id=record_id):
                with mock.patch.object(run_envelope, "load_testbench", return_value=tb):
                    code, out = run_cli(run_envelope.main, ["write", slug, "--record-id", record_id])
                    self.assertEqual(code, 0)
                    printed = out.splitlines()[-1]
                    self.assertEqual(printed, f"then: python3 sim/run_envelope.py verify {slug} {printed_id}")
                    for shell in PASTE_SHELLS:
                        argv = pasted_argv(shell, printed[len("then: "):], self.root)
                        self.assertEqual(argv, ["python3", "sim/run_envelope.py", "verify", slug, record_id], shell)
                        # Nothing is collected under the id yet, so the
                        # command finds no report: never a neighbour's.
                        with self.assertRaises(FileNotFoundError) as missing:
                            run_envelope.main(argv[2:])
                        self.assertEqual(Path(missing.exception.filename), directory / f"{record_id}.json")
                (directory / f"{record_id}.json").write_text("collected\n")

    def _collect(self, tb, record_id, *, status="pass"):
        """Write a request, supply its synthetic report and return the printed verify command."""
        with mock.patch.object(run_envelope, "load_testbench", return_value=tb):
            code, out = run_cli(run_envelope.main, ["write", tb.experiment, f"--record-id={record_id}"])
        self.assertEqual(code, 0, out)
        report = tb.experiment_dir / "envelopes" / f"{record_id}.json"
        report.write_text(json.dumps(_synthetic_report(tb, status=status)))
        return out.splitlines()[-1].removeprefix("then: ")

    def test_printed_verify_grades_option_like_ids_instead_of_the_manifest(self):
        """Issue #2214: argparse consumed ``--``, leaving verify to grade a passing citation."""
        slug = "cml-driver-eye"
        tb = _bench_in(self.root, slug)
        self._collect(tb, "cited")
        directory = f"sim/{slug}/envelopes"
        manifest = self.root / run_envelope.MANIFEST
        manifest.parent.mkdir()
        manifest.write_text(json.dumps({"evidence": {"5.analog": [{"file": f"{directory}/cited.json"}]}}))
        with mock.patch.object(run_envelope, "load_testbench", return_value=tb):
            code, out = run_cli(run_envelope.main, ["verify", slug])
        self.assertEqual(code, 0, out)
        self.assertIn(f"{directory}/cited.json: status pass", out)

        for record_id in ("--", "--help", "-$TRIAL"):
            command = self._collect(tb, record_id, status="fail")
            for shell in PASTE_SHELLS:
                with (
                    self.subTest(record_id=record_id, shell=shell),
                    mock.patch.object(run_envelope, "load_testbench", return_value=tb),
                ):
                    argv = pasted_argv(shell, command, self.root)
                    code, out = run_cli(run_envelope.main, argv[2:])
                    self.assertEqual(code, 1, out)
                    self.assertIn(f"{directory}/{record_id}.json: status fail", out)
                    self.assertNotIn("cited.json", out)

    def test_printed_verify_checks_the_probe_saved_under_the_literal_id(self):
        """Both grids pass, but only base$TRIAL used a different probe."""
        tb = _bench_in(self.root, "cml-driver-eye")
        probe = tb.measure["swing_c0"].replace("outp_c0", "vd_c0")
        current = self._collect(tb, "base")
        stale = self._collect(replace(tb, measure={**tb.measure, "swing_c0": probe}), "base$TRIAL")
        for shell in PASTE_SHELLS:
            with self.subTest(shell=shell), mock.patch.object(run_envelope, "load_testbench", return_value=tb):
                code, out = run_cli(run_envelope.main, pasted_argv(shell, current, self.root)[2:])
                self.assertEqual(code, 0, out)
                code, out = run_cli(run_envelope.main, pasted_argv(shell, stale, self.root)[2:])
                self.assertEqual(code, 1, out)
                self.assertIn("PROBLEM: base$TRIAL:", out)
                self.assertIn("measurement 'swing_c0' differs in expr", out)

    def test_each_rate_slice_gets_its_own_id_without_a_scan(self):
        # A per-rate bench writes one record per declared rate; the second
        # mint must see the first slice's files and advance a second.
        tb = _bench_in(self.root, self.SLUG)
        self.assertEqual(len(tb.rates_mbps), 2)
        with (
            mock.patch.object(run_envelope, "load_testbench", return_value=tb),
            self.allocating() as git,
            mock.patch.object(klt, "resolve_grid", wraps=resolve_grid) as resolve,
            mock.patch.object(
                run_envelope, "spec_row_tags", wraps=run_envelope.spec_row_tags
            ) as row_map,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            code = run_envelope.cmd_write(self.SLUG, None, None)
        self.assertEqual(code, 0)
        self.assertEqual(
            resolve.call_args_list, [mock.call(tb, rates_mbps=[rate]) for rate in tb.rates_mbps]
        )
        written = sorted(path.name.split(".")[0] for path in self.directory.iterdir())
        self.assertEqual(written, [self.id_at(0), self.id_at(0), self.id_at(1), self.id_at(1)])
        for record_id, rate in zip((self.id_at(0), self.id_at(1)), tb.rates_mbps):
            request = json.loads((self.directory / f"{record_id}.request.json").read_text())
            self.assertEqual(set(request["corners"]["params"]["rate_val"]), {rate})
            tags = [m["spec_row"] for m in request["measurements"] if "spec_row" in m]
            self.assertEqual(tags, ["6"] * 3)
        # One read of the DR-0013 map covers both slices.
        row_map.assert_called_once_with(tb)
        # One commit lookup per slice: still no branch or ``status``.
        self.assertEqual([call.args[1:] for call in git.call_args_list], [("rev-parse", "HEAD")] * 2)

    def test_an_explicit_record_id_is_used_verbatim_and_never_reused(self):
        record_id = "20990101-000000-abcdef0"
        with (
            mock.patch.object(
                run_envelope, "load_testbench", return_value=_bench_in(self.root, self.SLUG)
            ),
            contextlib.redirect_stdout(io.StringIO()) as out,
        ):
            self.assertEqual(run_envelope.cmd_write(self.SLUG, record_id, 742.5), 0)
            with self.assertRaisesRegex(SystemExit, "already exists; envelopes are append-only"):
                run_envelope.cmd_write(self.SLUG, record_id, 742.5)
        self.assertEqual(
            sorted(path.name for path in self.directory.iterdir()),
            [f"{record_id}.body.spice", f"{record_id}.request.json"],
        )
        self.assertIn(f"verify {self.SLUG} with the record IDs for all declared rates", out.getvalue())
        envelope = f"{self.directory.relative_to(run_envelope.REPO_ROOT)}/{record_id}"
        work = run_envelope.WORK_DIR.relative_to(run_envelope.REPO_ROOT)
        self.assertIn(
            f"  klt sim {envelope}.request.json --backend batch"
            f" --wait-for-capacity 600 --format json \\\n"
            f"      --report-out {envelope}.json -o {work}/{record_id}\n",
            out.getvalue(),
        )

    def test_a_same_id_write_finishing_inside_the_first_ones_body_write_leaves_one_pair(self):
        """Two ``cmd_write`` calls share an explicit id (issue #788). The
        first is held inside its body write -- past any existence check,
        before the name is claimed -- while the second runs to completion.
        The first is then refused at the body, and the second's body and
        request stay on disk byte for byte: a check-then-write let the first
        replace the body before refusing the request, pairing a
        742.5 Mbps/lane body with a 270 Mbps/lane request."""
        record_id = "20990101-000000-abcdef0"
        tb = _bench_in(self.root, self.SLUG)
        first, second = tb.rates_mbps
        body = self.directory / f"{record_id}.body.spice"
        request = self.directory / f"{record_id}.request.json"
        real_open = Path.open
        held: list[str] = []
        pair: dict[str, bytes] = {}
        second_out = io.StringIO()

        def racing_open(path, mode="r", *args, **kwargs):
            if path == body and mode != "r" and not held:
                held.append(mode)
                with contextlib.redirect_stdout(second_out):
                    self.assertEqual(run_envelope.cmd_write(self.SLUG, record_id, second), 0)
                pair.update({body.name: body.read_bytes(), request.name: request.read_bytes()})
            return real_open(path, mode, *args, **kwargs)

        with (
            mock.patch.object(run_envelope, "load_testbench", return_value=tb),
            mock.patch.object(Path, "open", racing_open),
            contextlib.redirect_stdout(io.StringIO()) as first_out,
            self.assertRaisesRegex(
                SystemExit, rf"{record_id}\.body\.spice already exists; envelopes are append-only"
            ),
        ):
            run_envelope.cmd_write(self.SLUG, record_id, first)

        self.assertEqual(held, ["x"])
        self.assertEqual(first_out.getvalue(), "")
        self.assertEqual({path.name: path.read_bytes() for path in self.directory.iterdir()}, pair)
        expected_body, expected_request = klt.render_envelope(
            tb, body, rate=second, spec_rows=run_envelope.spec_row_tags(tb)
        )
        self.assertEqual(body.read_text(), expected_body)
        self.assertEqual(request.read_text(), json.dumps(expected_request, indent=2) + "\n")
        relative = f"sim/{self.SLUG}/envelopes/{record_id}"
        self.assertEqual(
            second_out.getvalue().splitlines()[:2],
            [f"wrote {relative}.body.spice", f"wrote {relative}.request.json"],
        )


class UnusableExpressionWriteTests(RecordIdAllocationMixin, unittest.TestCase):
    """Issue #1960: ``run_envelope.py write`` refuses an ``expr`` entry
    ``klt sim`` would reject -- exit 2, naming the bench and the entry --
    before it saves a body or a request. An envelope is append-only, so a
    saved request that cannot be submitted could not be corrected in place.
    """

    RAW = "TRIG v(inref) VAL=0 FALL=1\n+ TARG v(inref) VAL=0 RISE=1"

    def setUp(self):
        super().setUp()
        for patched in (
            mock.patch.object(run_envelope, "REPO_ROOT", self.root),
            mock.patch.object(run_envelope, "WORK_DIR", self.root / "sim" / ".work" / "envelopes"),
        ):
            patched.start()
            self.addCleanup(patched.stop)

    def write(self, slug: str, extra: dict[str, str]) -> tuple[int, str, str, list[Path]]:
        """``write <slug>`` for the committed bench plus ``extra`` measure
        entries: exit code, stdout, stderr and the files it left."""
        tb = _bench_in(self.root, slug)
        tb = replace(tb, measure={**tb.measure, **extra})
        directory = self.root / "sim" / slug / "envelopes"
        with (
            mock.patch.object(run_envelope, "load_testbench", return_value=tb),
            self.allocating(),
            contextlib.redirect_stdout(io.StringIO()) as out,
            contextlib.redirect_stderr(io.StringIO()) as err,
        ):
            code = run_envelope.main(["write", slug])
        written = sorted(directory.iterdir()) if directory.is_dir() else []
        return code, out.getvalue(), err.getvalue(), written

    def test_an_unusable_expression_is_refused_before_anything_is_written(self):
        for slug in ("cml-driver-eye", "cml-driver-eye-mask"):
            for extra, message in (
                ({"9bad": "vecmax(v(outp_c0))"}, "measurement name '9bad' is not a valid klt sim name"),
                ({"linebreak": "vecmax(v(outp_c0))\n+1"}, "measurement 'linebreak': expression must be one line"),
                ({"cr": "vecmax(v(outp_c0))\r+1"}, "measurement 'cr': expression must be one line"),
            ):
                with self.subTest(slug=slug, extra=extra):
                    code, out, err, written = self.write(slug, extra)
                    self.assertEqual(code, 2)
                    self.assertEqual(err, f"error: {slug}: {message}\n")
                    self.assertEqual(out, "")
                    self.assertEqual(written, [])

    def test_cards_klt_sim_accepts_are_still_written(self):
        """A continued raw card and digit-leading raw and ``PARAM`` names
        are not the writer's to refuse: both files are written and the
        request carries the cards as declared."""
        slug = "cml-driver-eye"
        extra = {"9raw": self.RAW, "9par": "m_ui_ref*2"}
        code, out, err, written = self.write(slug, extra)
        self.assertEqual((code, err), (0, ""))
        record_id = self.id_at(0)
        self.assertEqual(
            [path.name for path in written],
            [f"{record_id}.body.spice", f"{record_id}.request.json"],
        )
        request = json.loads(written[1].read_text())
        by_name = {entry["name"]: entry for entry in request["measurements"]}
        self.assertEqual(by_name["9raw"], {"name": "9raw", "spice": f".meas tran 9raw {self.RAW}"})
        self.assertEqual(
            by_name["9par"], {"name": "9par", "spice": ".meas tran 9par PARAM='ui_ref*2'"}
        )


class ManifestErrorTests(unittest.TestCase):
    def test_both_commands_report_the_loader_diagnostic(self):
        tb = transient_testbench(self)
        path = tb.directory / "tb.json"
        manifest = json.loads(path.read_text())
        manifest["transient"]["reltol"] = True
        path.write_text(json.dumps(manifest))
        with self.assertRaises(ValueError) as ctx:
            load_tb(path)
        for command in ("write", "verify"):
            with (
                self.subTest(command=command),
                mock.patch.object(run_envelope, "SIM_DIR", tb.experiment_dir.parent),
                contextlib.redirect_stderr(io.StringIO()) as err,
            ):
                self.assertEqual(run_envelope.main([command, tb.experiment]), 2)
                self.assertEqual(err.getvalue(), f"error: {ctx.exception}\n")
        self.assertFalse((tb.experiment_dir / "envelopes").exists())


class NonNumericLimitEnvelopeTests(unittest.TestCase):
    """Issue #2038: both envelope commands load the bench through the shared
    loader, so a check limit that is not a number stops them before a request
    is written or a report graded, with the loader's own line instead of a
    traceback. Written ``false``, the 50 % minimum spread on ``ui_ref`` --
    the check that proves the rate axis reached the stimulus -- loaded, was
    compared as zero, and a report whose 90 unit intervals are identical
    verified as PASS."""

    SLUG = "tmds-final-mux-eye"

    def _commands(self, limit) -> dict:
        """``verify r`` and ``write --record-id w`` on a copy of the
        committed bench whose ``ui_ref`` minimum spread is ``limit``, with a
        whole-grid report of one flat unit interval saved as record ``r``.
        Each command's exit code, stdout and stderr, the point count of
        every grade, the files ``write`` left and the manifest edited."""
        root = make_temp_dir(self)
        bench = root / "sim" / self.SLUG / "testbench"
        shutil.copytree(SIM_DIR / self.SLUG / "testbench", bench)
        # Load the copied fragment before editing the spread limit.
        tb = load_tb(bench)
        manifest = bench / "tb.json"
        data = json.loads(manifest.read_text())
        self.assertEqual(data["checks"]["ui_ref"]["min_spread_pct"], 50.0)
        data["checks"]["ui_ref"]["min_spread_pct"] = limit
        manifest.write_text(json.dumps(data))
        envelopes = bench.parent / "envelopes"
        envelopes.mkdir()
        flat = _synthetic_report(tb, readings={"ui_ref": 1.3468e-9})
        (envelopes / "r.json").write_text(json.dumps(flat))
        # A spread limit is not in the request, so it matches for any ``limit``.
        (envelopes / "r.request.json").write_text(json.dumps(_verification_request(tb)))
        before = sorted(path.name for path in envelopes.iterdir())

        outcome: dict = {"manifest": manifest, "corners": len(flat["corners"]), "graded": []}

        def grade(tb, points):
            outcome["graded"].append(len(points))
            return evaluate_results(tb, points)

        with (
            mock.patch.object(run_envelope, "REPO_ROOT", root),
            mock.patch.object(run_envelope, "SIM_DIR", root / "sim"),
            mock.patch.object(run_envelope, "WORK_DIR", root / "sim" / ".work" / "envelopes"),
            mock.patch.object(klt, "evaluate_results", side_effect=grade),
        ):
            for command, argv in (
                ("verify", ["verify", self.SLUG, "r"]),
                ("write", ["write", self.SLUG, "--record-id", "w"]),
            ):
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    code = run_envelope.main(argv)
                outcome[command] = (code, out.getvalue(), err.getvalue())
        outcome["written"] = sorted(
            path.name for path in envelopes.iterdir() if path.name not in before
        )
        return outcome

    def test_the_numeric_limit_fails_the_flat_unit_interval(self):
        """The control: with the committed 50 %, and with the smallest
        limit a manifest can write, the flat report is graded and fails."""
        for limit in (50.0, 5e-324):
            with self.subTest(limit=limit):
                outcome = self._commands(limit)
                code, out, err = outcome["verify"]
                self.assertEqual((code, err), (1, ""))
                self.assertIn(
                    f"PROBLEM: check ui_ref min_spread_pct: observed 0.0 at grid (limit {limit!r})\n",
                    out,
                )
                self.assertEqual(outcome["graded"], [outcome["corners"]])
                self.assertEqual(outcome["graded"], [90])
                self.assertEqual(outcome["write"][0::2], (0, ""))
                self.assertEqual(outcome["written"], ["w.body.spice", "w.request.json"])

    def test_an_unset_limit_grades_nothing_for_that_check(self):
        outcome = self._commands(None)
        code, out, err = outcome["verify"]
        self.assertEqual((code, err), (0, ""))
        self.assertTrue(out.splitlines()[-1].startswith("PASS:"), out)
        self.assertEqual(outcome["graded"], [90])

    def test_a_limit_that_is_not_a_number_stops_both_commands_at_load(self):
        for limit, read_as in (
            (False, "the boolean false"),
            (True, "the boolean true"),
            ("50.0", "a string"),
            (float("inf"), "inf"),
            (10**400, "an integer too large for a float"),
        ):
            with self.subTest(limit=repr(limit)[:8]):
                outcome = self._commands(limit)
                refusal = (
                    f"error: {outcome['manifest']}: check 'ui_ref' limit 'min_spread_pct' "
                    f"must be a finite number, or null to leave it unset, not {read_as}\n"
                )
                for command in ("verify", "write"):
                    self.assertEqual(outcome[command], (2, "", refusal), command)
                self.assertEqual(outcome["graded"], [])
                self.assertEqual(outcome["written"], [])

    def test_the_commands_catch_the_refusal_alone(self):
        """Any other ``ValueError`` is a defect, not a manifest to correct:
        it keeps its traceback rather than being printed as one line."""
        with (
            mock.patch.object(run_envelope, "cmd_verify", side_effect=ValueError("a defect")),
            self.assertRaisesRegex(ValueError, "^a defect$"),
        ):
            run_envelope.main(["verify", self.SLUG, "r"])


class VerifyIncompleteFleetTests(unittest.TestCase):
    """``verify`` on a split run that lost a shard (issue #1069): ``klt sim``
    leaves a ``null`` ``fleet[]`` slot, and the verifier must still summarise
    the receipts it has and reach the grid check."""

    SLUG = "cml-driver-eye"

    def verify(self, fleet, mutate=None):
        root = make_temp_dir(self)
        tb = _bench_in(root, self.SLUG)
        report = _synthetic_report(tb, status="error")
        report["corners"][0]["status"] = "error"
        report["corners"][0]["measurements"] = []
        report["corners"][0]["diagnostics"] = [{"code": "lost_shard", "message": "shard never returned"}]
        report.update(passed=report["corner_count"] - 1, errored=1)
        report["environment"]["remote"] = {"fleet": fleet}
        if mutate:
            mutate(report)
        directory = tb.experiment_dir / "envelopes"
        directory.mkdir(parents=True)
        (directory / "r.json").write_text(json.dumps(report))
        (directory / "r.request.json").write_text("{}")
        out = io.StringIO()
        with (
            mock.patch.object(run_envelope, "REPO_ROOT", root),
            mock.patch.object(run_envelope, "load_testbench", return_value=tb),
            contextlib.redirect_stdout(out),
        ):
            code = run_envelope.cmd_verify(self.SLUG, ["r"])
        return code, out.getvalue()

    def test_surviving_receipts_are_summarised_before_the_grid_failure(self):
        def set_margins(report):
            by_name = {m["name"]: m for m in report["measurements"]}
            by_name["swing_c0"]["worst_case"] = {"value": 0.5, "margin": None, "corner_id": "surviving"}
            by_name["swing_c1"]["worst_case"] = {"value": 0.4, "margin": 0.0, "corner_id": "at-limit"}

        survivor = {"job_id": "job-a", "worker_environment": {"pdk": {"stamp_text": "stamp-a"}}}
        code, out = self.verify([survivor, None], mutate=set_margins)
        self.assertEqual(code, 1)
        summary = out.splitlines()[0]
        self.assertIn("fleet jobs job-a,", summary)
        self.assertTrue(summary.endswith("worker PDK stamp-a"), summary)
        self.assertRegex(out, r"\bswing_c0\b.*\s-\s+surviving\b")
        self.assertRegex(out, r"\bswing_c1\b.*\s0\s+at-limit\b")
        self.assertIn("PROBLEM:", out)
        self.assertIn("(shard never returned)", out)
        self.assertTrue(out.splitlines()[-1].startswith("FAIL:"), out)

    def test_no_surviving_receipt_shows_the_fallbacks(self):
        code, out = self.verify([None])
        self.assertEqual(code, 1)
        summary = out.splitlines()[0]
        self.assertIn("fleet jobs none,", summary)
        self.assertTrue(summary.endswith("worker PDK unreported"), summary)

    def test_unreadable_pdk_metadata_reads_as_unreported_and_keeps_the_diagnostic(self):
        """A surviving receipt whose PDK metadata is not the mapping, or the
        text, a worker reports says nothing about that worker's PDK. It must
        not cost the run its lost-shard diagnostic (issue #2147): the exit
        code alone is 1 for a crash as well, so the output is what is held."""
        stamped = {"job_id": "job-a", "worker_environment": {"pdk": {"stamp_text": "stamp-a"}}}
        for label, worker_environment in (
            ("worker_environment is text", "unavailable"),
            ("worker_environment is a list", [{"pdk": {"stamp_text": "stamp-b"}}]),
            ("pdk is text", {"pdk": "unavailable"}),
            ("pdk is a list", {"pdk": ["stamp-b"]}),
            ("stamp_text is a number", {"pdk": {"stamp_text": 7}}),
            ("stamp_text is a list", {"pdk": {"stamp_text": ["stamp-b"]}}),
            ("stamp_text is empty", {"pdk": {"stamp_text": ""}}),
            ("stamp_text is null", {"pdk": {"stamp_text": None}}),
            ("stamp_text is absent", {"pdk": {}}),
            ("pdk is null", {"pdk": None}),
            ("worker_environment is null", None),
        ):
            with self.subTest(label):
                unreadable = {"job_id": "job-b", "worker_environment": worker_environment}
                # The unreadable receipt first: the IDs keep the receipts'
                # order, the stamps are sorted.
                code, out = self.verify([unreadable, None, stamped])
                self.assertEqual(code, 1)
                summary = out.splitlines()[0]
                self.assertIn("fleet jobs job-b, job-a,", summary)
                self.assertTrue(summary.endswith("worker PDK stamp-a, unreported"), summary)
                self.assertIn("PROBLEM:", out)
                self.assertIn("(shard never returned)", out)
                self.assertTrue(out.splitlines()[-1].startswith("FAIL:"), out)

    def test_stamps_are_sorted_and_distinct_while_job_ids_keep_receipt_order(self):
        def receipt(job_id, stamp):
            return {"job_id": job_id, "worker_environment": {"pdk": {"stamp_text": stamp}}}

        fleet = [receipt("job-c", "stamp-b"), {"job_id": "job-a"}, None,
                 receipt("job-b", "stamp-a"), receipt("job-d", "stamp-b"), {"job_id": "job-e"}]
        code, out = self.verify(fleet)
        self.assertEqual(code, 1)
        summary = out.splitlines()[0]
        self.assertIn("fleet jobs job-c, job-a, job-b, job-d, job-e,", summary)
        self.assertTrue(summary.endswith("worker PDK stamp-a, stamp-b, unreported"), summary)

    def test_engine_host_and_version_are_independent_of_receipts(self):
        """A missing receipt says nothing about where ngspice ran (issue #2094)."""
        for fields, expected in (
            ({"engine_host": "local", "engine_version": "47"}, "ngspice-47 locally"),
            ({"engine_host": "worker", "engine_version": "47"}, "ngspice-47 on the worker"),
            ({"engine_version": "47"}, "ngspice-47 (host unreported)"),
            ({"engine_host": "local", "engine_version": "ngspice-48"}, "ngspice-48 locally"),
            ({"engine_host": "worker", "engine_version": "47p2"}, "47p2 on the worker"),
            ({"engine_host": "worker"}, "ngspice version unreported on the worker"),
            ({}, "ngspice version unreported (host unreported)"),
        ):
            with self.subTest(fields=fields):
                code, out = self.verify(
                    [None], mutate=lambda report: report["environment"].update(fields)
                )
                self.assertEqual(code, 1)
                summary = out.splitlines()[0]
                self.assertIn(f"fleet jobs none, {expected}, worker PDK unreported", summary)

    def test_measurement_without_a_summary_is_left_out_of_the_table(self):
        """A report saved before the bench gained a measurement (issue #1771)."""
        dropped = "xbrk_c0"

        def drop_one(report):
            report["measurements"] = [m for m in report["measurements"] if m["name"] != dropped]
            for corner in report["corners"]:
                corner["measurements"] = [m for m in corner["measurements"] if m["name"] != dropped]

        def table(out):
            lines = out.splitlines()
            header = next(i for i, line in enumerate(lines) if line.split()[:2] == ["row", "measurement"])
            end = next(i for i, line in enumerate(lines) if line.startswith("PROBLEM:"))
            return [line.split()[1] for line in lines[header + 1 : end]]

        _code, full = self.verify([None])
        code, out = self.verify([None], mutate=drop_one)
        self.assertEqual(code, 1)
        self.assertIn(dropped, table(full))
        self.assertEqual(table(out), [name for name in table(full) if name != dropped])
        self.assertTrue(out.splitlines()[-1].startswith("FAIL:"), out)

    def test_a_run_that_recorded_no_closure_keeps_its_grid_diagnostics(self):
        """Issue #2100: the unproven inputs are listed with the grid's
        problems, not instead of them."""

        def drop_closure(report):
            del report["environment"]["netlist_closure"]

        def problems(out):
            return [line for line in out.splitlines() if line.startswith("PROBLEM: ")]

        _code, recorded = self.verify([None])
        code, out = self.verify([None], mutate=drop_closure)
        self.assertEqual(code, 1)
        unproven = [
            f"PROBLEM: r: {role} {path}: the report has no environment.netlist_closure"
            f" list, so nothing shows its run read sha256 {entry['sha256']}"
            for role, path, entry in zip(
                ("DUT", "testbench"),
                ("sim/cml-driver-eye/testbench/cml_driver_dut.spice",
                 "sim/cml-driver-eye/testbench/cml_driver_eye.spice"),
                recorded_closure(_TB_BY_NAME[self.SLUG].dut, _TB_BY_NAME[self.SLUG].netlist),
            )
        ]
        self.assertTrue(problems(recorded))
        self.assertEqual(problems(out), unproven + problems(recorded))
        self.assertIn("(shard never returned)", out)
        self.assertEqual(
            out.splitlines()[-1],
            f"FAIL: {len(problems(out))} problem(s); do not cite this envelope",
        )


class VerifySavedMeasurementsTests(unittest.TestCase):
    """Issue #2065: a report that passes its grid is cited only if its saved
    request's ``measurements`` are the list the bench yields today -- the
    same formulas, limits and row tags in the same order. ``grid_problems``
    grades the reported values under the bench's current names, so without
    this a report taken with a formula the bench has since changed still
    read PASS. Submission options may differ, and a grid that fails keeps
    its own diagnostics."""

    PASS = "PASS: whole-grid envelope passes klt sim and every harness check"
    FAIL = "FAIL: 1 problem(s); do not cite this envelope"

    def verify(self, slug="cml-driver-eye", *, bench=None, saved=None, status="pass"):
        """``verify`` over one synthetic report per request of ``slug``,
        saved as records ``r0``, ``r1``... beside the request ``write``
        renders for the committed bench -- after ``saved(record_id,
        request)`` edited it -- and graded against ``bench(tb)``: exit code
        and the lines after the tables."""
        root = make_temp_dir(self)
        tb = _bench_in(root, slug)
        directory = tb.experiment_dir / "envelopes"
        directory.mkdir(parents=True)
        tags = run_envelope.spec_row_tags(tb)
        ids = []
        for index, rate in enumerate(klt.request_rates(tb)):
            record_id = f"r{index}"
            _body, request = klt.render_envelope(
                tb, directory / f"{record_id}.body.spice", rate=rate, spec_rows=tags
            )
            if saved:
                saved(record_id, request)
            report = _synthetic_report(tb, rate, status=status)
            (directory / f"{record_id}.json").write_text(json.dumps(report))
            (directory / f"{record_id}.request.json").write_text(json.dumps(request, indent=2))
            ids.append(record_id)
        out = io.StringIO()
        with (
            mock.patch.object(run_envelope, "REPO_ROOT", root),
            mock.patch.object(
                run_envelope, "load_testbench", return_value=bench(tb) if bench else tb
            ),
            contextlib.redirect_stdout(out),
        ):
            code = run_envelope.cmd_verify(slug, ids)
        return code, [
            line for line in out.getvalue().splitlines() if line.startswith(("PROBLEM", "PASS", "FAIL"))
        ]

    def refused(self, detail, record_id="r0"):
        return [
            f"PROBLEM: {record_id}: the saved request's measurements are not the bench's: {detail}",
            self.FAIL,
        ]

    @staticmethod
    def entry(request, name):
        return next(entry for entry in request["measurements"] if entry["name"] == name)

    def test_a_request_the_bench_still_yields_passes(self):
        for slug in BENCHES:
            with self.subTest(bench=slug):
                self.assertEqual(self.verify(slug), (0, [self.PASS]))

    def test_submission_options_may_differ(self):
        def resubmitted(_record_id, request):
            request["backend"] = "local"
            request["options"]["timeout_s"] += 30
            request["batch"]["capacity_wait_s"] = 1

        self.assertEqual(self.verify(saved=resubmitted), (0, [self.PASS]))

    def test_whole_grid_checks_the_saved_window_before_the_probe(self):
        def stale_probe(_record_id, request):
            entry = self.entry(request, "swing_c0")
            entry["expr"] = entry["expr"].replace("outp_c0", "vd_c0")

        def stale_both(record_id, request):
            stale_probe(record_id, request)
            request["analysis"]["args"] = "10e-12 40e-9 0 20e-12"

        with self.assertRaisesRegex(klt.EnvelopeError, r"r0: the saved request's analysis .*40e-9"):
            self.verify(saved=stale_both)
        # Restoring only the window exposes the stale probe. Reuse the
        # analysis that was checked when rebuilding the measurement list.
        with mock.patch.object(klt, "analysis_for", wraps=klt.analysis_for) as resolve:
            self.assertEqual(
                self.verify(saved=stale_probe),
                (1, self.refused("measurement 'swing_c0' differs in expr")),
            )
        resolve.assert_called_once()

    def test_a_changed_formula_is_refused_in_each_form(self):
        """A raw card counting a later edge, and a ``PARAM`` formula and an
        ``expr`` each scaled."""
        for name, form, old, new in (
            ("ui_ref", "spice", "RISE=1", "RISE=2"),
            ("dj_ui_c0", "spice", "/m_ui_ref", "/m_ui_ref/2"),
            ("swing_c0", "expr", "10*(1-v(winc))", "5*(1-v(winc))"),
        ):
            def changed(tb, name=name, old=old, new=new):
                self.assertIn(old, tb.measure[name])
                return replace(tb, measure={**tb.measure, name: tb.measure[name].replace(old, new)})

            with self.subTest(measurement=name):
                self.assertEqual(
                    self.verify(bench=changed),
                    (1, self.refused(f"measurement {name!r} differs in {form}")),
                )

    def test_a_changed_bound_is_refused_although_the_readings_pass_both(self):
        def relaxed(tb):
            checks = {**tb.checks, "swing_c0": {**tb.checks["swing_c0"], "max": 0.7}}
            return replace(tb, checks=checks)

        self.assertEqual(
            self.verify(bench=relaxed),
            (1, self.refused("measurement 'swing_c0' differs in limits")),
        )

    def test_a_boolean_bound_is_not_the_number_python_equates_it_with(self):
        """``False == 0.0`` and ``True == 1`` in Python, so a plain comparison
        took either for the bench's bound, on whichever side it was."""
        name = "trise_ui_c0"

        def saved_as(**bounds):
            return lambda _record_id, request: self.entry(request, name)["limits"].update(bounds)

        def bench_with(**bounds):
            return lambda tb: replace(
                tb, checks={**tb.checks, name: {**tb.checks[name], **bounds}}
            )

        refused = (1, self.refused(f"measurement {name!r} differs in limits"))
        for case, kwargs, expected in (
            ("saved false", {"saved": saved_as(min=False)}, refused),
            ("bench false", {"bench": bench_with(min=False)}, refused),
            ("saved true", {"saved": saved_as(max=True), "bench": bench_with(max=1)}, refused),
            # One number in two spellings is still one bound.
            ("saved 0", {"saved": saved_as(min=0)}, (0, [self.PASS])),
        ):
            with self.subTest(case=case):
                self.assertEqual(self.verify(**kwargs), expected)

    def test_a_changed_or_dropped_row_tag_is_refused(self):
        def retagged(_record_id, request):
            self.entry(request, "swing_c0")["spec_row"] = "2"

        def untagged(_record_id, request):
            del self.entry(request, "swing_c0")["spec_row"]

        for saved in (retagged, untagged):
            with self.subTest(saved=saved.__name__):
                self.assertEqual(
                    self.verify(saved=saved),
                    (1, self.refused("measurement 'swing_c0' differs in spec_row")),
                )

    def test_a_different_order_or_length_is_refused(self):
        def swapped(_record_id, request):
            entries = request["measurements"]
            entries[0], entries[1] = entries[1], entries[0]

        def shortened(_record_id, request):
            request["measurements"].pop()

        def lengthened(_record_id, request):
            request["measurements"].append(dict(request["measurements"][-1]))

        def emptied(_record_id, request):
            del request["measurements"]

        tb = _TB_BY_NAME["cml-driver-eye"]
        first, second = (entry["name"] for entry in klt.envelope_measurements(tb, "tran")[:2])
        count = len(tb.measure)
        for saved, detail in (
            (swapped, f"entry 1 is {second!r} where the bench has {first!r}"),
            (shortened, f"{count - 1} measurements where the bench has {count}"),
            (lengthened, f"{count + 1} measurements where the bench has {count}"),
            (emptied, "the request has no measurements list"),
        ):
            with self.subTest(saved=saved.__name__):
                self.assertEqual(self.verify(saved=saved), (1, self.refused(detail)))

    def test_only_the_stale_rate_slice_is_named(self):
        slug = "cml-driver-eye-mask"
        name = next(iter(_TB_BY_NAME[slug].checks))

        def second_slice(record_id, request):
            if record_id == "r1":
                self.entry(request, name)["limits"] = {"max": 1e9}

        self.assertEqual(
            self.verify(slug, saved=second_slice),
            (1, self.refused(f"measurement {name!r} differs in limits", "r1")),
        )

    def test_a_failing_grid_keeps_its_own_diagnostics(self):
        def changed(tb):
            return replace(tb, measure={**tb.measure, "swing_c0": f"({tb.measure['swing_c0']})"})

        code, lines = self.verify(bench=changed, status="error")
        self.assertEqual(code, 1)
        self.assertEqual(lines, ["PROBLEM: klt sim status 'error', not 'pass'", self.FAIL])


def _retagged(summary: dict, row: str | None) -> dict:
    """``summary`` carrying ``row`` as its ``spec_row``, or none for ``None``."""
    untagged = {key: value for key, value in summary.items() if key != "spec_row"}
    return untagged if row is None else {**untagged, "spec_row": row}


class SummariesMismatchTests(unittest.TestCase):
    """``klt.summaries_mismatch`` (issue #2194): a report's summaries held to
    the graded entries of a measurement list by name, limits and row tag.
    Each graded name must be summarised once; order is not compared, and a
    summary of an ungraded measurement is read only if it claims a grade."""

    SLUG = "cml-driver-eye-realmux"

    def setUp(self):
        tb = _TB_BY_NAME[self.SLUG]
        self.definitions = klt.envelope_measurements(tb, "tran", run_envelope.spec_row_tags(tb))
        self.summaries = _synthetic_report(tb)["measurements"]
        #: The graded names in the order the comparison walks them.
        self.graded = sorted(d["name"] for d in self.definitions if "limits" in d)
        self.ungraded = next(d["name"] for d in self.definitions if "limits" not in d)

    def index(self, name):
        (at,) = [i for i, m in enumerate(self.summaries) if m["name"] == name]
        return at

    def mismatch(self, edit=None):
        """The comparison after ``edit`` altered a copy of the summaries."""
        summaries = copy.deepcopy(self.summaries)
        if edit:
            edit(summaries)
        return klt.summaries_mismatch(summaries, self.definitions)

    def entry(self, name, bench):
        """The mismatch for a summary of ``name`` found where the bench's
        graded entry is ``bench``'s: positions count in name order."""
        return f"entry {self.graded.index(bench) + 1} is {name!r} where the bench has {bench!r}"

    def test_the_bench_fixture_grades_both_rows_and_leaves_some_measures_ungraded(self):
        rows = {d["name"]: d.get("spec_row") for d in self.definitions}
        self.assertEqual((rows["dj_ui_c2"], rows["trise_ui_c2"]), ("4", "5"))
        self.assertIsNone(rows[self.ungraded])
        self.assertIn("xbrk_c0", self.graded)
        self.assertIsNone(rows["xbrk_c0"], "a bounded check no row claims")

    def test_summaries_of_the_bench_match_in_any_order(self):
        self.assertIsNone(self.mismatch())
        self.assertIsNone(self.mismatch(list.reverse))
        self.assertIsNone(self.mismatch(lambda summaries: summaries.sort(key=lambda m: m["name"])))

    def test_a_rise_time_tagged_as_jitter_is_refused(self):
        """The issue's case: two ``spec_row`` strings exchanged, nothing else."""
        jitter, rise = self.index("dj_ui_c2"), self.index("trise_ui_c2")

        def swapped(summaries):
            summaries[jitter]["spec_row"], summaries[rise]["spec_row"] = "5", "4"

        self.assertEqual(self.mismatch(swapped), "measurement 'dj_ui_c2' differs in spec_row")

    def test_a_changed_tag_or_bound_of_a_graded_check_is_refused(self):
        for label, name, edit, keys in (
            ("another row", "swing_c0", lambda m: m.update(spec_row="2"), "spec_row"),
            ("row as a number", "swing_c0", lambda m: m.update(spec_row=1), "spec_row"),
            ("tag dropped", "swing_c0", lambda m: m.pop("spec_row"), "spec_row"),
            ("tag null", "swing_c0", lambda m: m.update(spec_row=None), "spec_row"),
            ("tag on a check no row claims", "xbrk_c0", lambda m: m.update(spec_row="5"), "spec_row"),
            ("relaxed bound", "dj_ui_c0", lambda m: m.update(limits={"max": 0.25}), "limits"),
            ("boolean bound", "trise_ui_c0", lambda m: m["limits"].update(min=False), "limits"),
            ("second bound", "dj_ui_c0", lambda m: m["limits"].update(min=0.0), "limits"),
            ("no bounds", "dj_ui_c0", lambda m: m.update(limits=None), "limits"),
            ("neither", "dj_ui_c0",
             lambda m: (m.update(limits=None), m.pop("spec_row")), "limits, spec_row"),
        ):
            at = self.index(name)
            with self.subTest(label):
                self.assertEqual(
                    self.mismatch(lambda summaries, at=at, edit=edit: edit(summaries[at])),
                    f"measurement {name!r} differs in {keys}",
                )

    def test_one_number_in_two_spellings_is_one_bound(self):
        at = self.index("trise_ui_c0")
        self.assertIsNone(self.mismatch(lambda summaries: summaries[at]["limits"].update(min=0)))

    def test_a_second_summary_of_a_graded_name_is_refused_whatever_it_carries(self):
        """The table's old name lookup kept the later of two summaries, so
        a wrongly tagged one ahead of it was dropped unseen."""
        at = self.index("dj_ui_c2")
        following = self.graded[self.graded.index("dj_ui_c2") + 1]
        repeated = self.entry("dj_ui_c2", following)
        for label, offset, extra, expected in (
            ("wrong row first", 0, {"spec_row": "5"}, "measurement 'dj_ui_c2' differs in spec_row"),
            ("wrong row last", 1, {"spec_row": "5"}, repeated),
            ("the same summary twice", 1, {}, repeated),
            ("no grade first", 0, {"spec_row": None, "limits": None},
             "measurement 'dj_ui_c2' differs in limits, spec_row"),
            ("no grade last", 1, {"spec_row": None, "limits": None}, repeated),
        ):
            def doubled(summaries, offset=offset, extra=extra):
                summaries.insert(at + offset, {**summaries[at], **extra})

            with self.subTest(label):
                self.assertEqual(self.mismatch(doubled), expected)

    def test_a_graded_check_with_no_summary_is_refused(self):
        count = len(self.graded)
        last = self.graded[-1]
        following = self.graded[self.graded.index("dj_ui_c2") + 1]
        self.assertEqual(
            self.mismatch(lambda summaries: summaries.pop(self.index("dj_ui_c2"))),
            self.entry(following, "dj_ui_c2"),
        )
        self.assertEqual(
            self.mismatch(lambda summaries: summaries.pop(self.index(last))),
            f"{count - 1} measurements where the bench has {count}",
        )
        for summaries in (None, [], {}, "dj_ui_c2"):
            with self.subTest(summaries=summaries):
                self.assertEqual(
                    klt.summaries_mismatch(summaries, self.definitions),
                    f"0 measurements where the bench has {count}",
                )

    def test_an_ungraded_summary_is_read_only_if_it_claims_a_grade(self):
        at = self.index(self.ungraded)
        following = next(name for name in self.graded if name > self.ungraded)
        claimed = self.entry(self.ungraded, following)
        for label, edit, expected in (
            ("as reported", lambda summaries: None, None),
            ("dropped", lambda summaries: summaries.pop(at), None),
            ("repeated", lambda summaries: summaries.append(dict(summaries[at])), None),
            ("tag null", lambda summaries: summaries[at].update(spec_row=None), None),
            ("tagged", lambda summaries: summaries[at].update(spec_row="4"), claimed),
            ("bounded", lambda summaries: summaries[at].update(limits={"max": 1.0}), claimed),
        ):
            with self.subTest(label):
                self.assertEqual(self.mismatch(edit), expected)

    def test_an_entry_that_is_no_summary_of_a_named_measurement_cannot_stop_the_check(self):
        first = self.graded[0]
        for label, extra, expected in (
            ("not an object", ["dj_ui_c2", None, 7], None),
            ("no name, no grade", [{"status": "pass"}], None),
            ("a number for a name, tagged", [{"name": 7, "spec_row": "4"}],
             f"entry 1 is 7 where the bench has {first!r}"),
            ("a list for a name, bounded", [{"name": ["x"], "limits": {"max": 1.0}}],
             f"entry 1 is ['x'] where the bench has {first!r}"),
        ):
            with self.subTest(label):
                self.assertEqual(self.mismatch(lambda summaries, extra=extra: summaries.extend(extra)), expected)

    def test_an_untagged_list_is_held_to_its_limits_alone(self):
        untagged = [_retagged(d, None) for d in self.definitions]
        self.assertEqual(
            klt.summaries_mismatch(self.summaries, untagged),
            f"measurement {self.graded[0]!r} differs in spec_row",
        )
        summaries = [_retagged(m, None) for m in self.summaries]
        self.assertIsNone(klt.summaries_mismatch(summaries, untagged))

    def test_every_archived_report_summarises_its_own_request(self):
        """What ``klt sim`` writes is what the comparison accepts: the
        reports that failed their grid included."""
        records = 0
        for slug, record_id, path in _archived_reports():
            request = json.loads(path.with_suffix(".request.json").read_text())
            report = json.loads(path.read_text())
            with self.subTest(bench=slug, record=record_id):
                self.assertIsNone(
                    klt.summaries_mismatch(report["measurements"], request["measurements"])
                )
            records += 1
        self.assertTrue(records)

    def test_every_exchange_of_two_rows_in_a_cited_report_is_refused(self):
        """Each pair of bounded summaries of every cited report that stand
        under different rows, a check no row claims included, with their
        tags exchanged: the first of the two in name order is named."""
        manifest = json.loads((REPO / "signoff" / "manifest.json").read_text())
        for citation in manifest["evidence"]["5.analog"]:
            path = REPO / citation["file"]
            definitions = json.loads(path.with_suffix(".request.json").read_text())["measurements"]
            summaries = json.loads(path.read_text())["measurements"]
            bounded = [i for i, m in enumerate(summaries) if m.get("limits")]
            exchanged, accepted = 0, []
            for a, b in itertools.combinations(bounded, 2):
                rows = summaries[a].get("spec_row"), summaries[b].get("spec_row")
                if rows[0] == rows[1]:
                    continue
                doctored = list(summaries)
                doctored[a] = _retagged(summaries[a], rows[1])
                doctored[b] = _retagged(summaries[b], rows[0])
                names = sorted((summaries[a]["name"], summaries[b]["name"]))
                exchanged += 1
                if (
                    klt.summaries_mismatch(doctored, definitions)
                    != f"measurement {names[0]!r} differs in spec_row"
                ):
                    accepted.append(names)
            with self.subTest(citation=citation["file"], exchanged=exchanged):
                self.assertEqual(accepted, [])
                # A report that grades two rows has tags to exchange.
                if len(citation["rows"]) > 1:
                    self.assertGreater(exchanged, 0)


class VerifyReportSummaryTests(unittest.TestCase):
    """``verify`` end to end (issue #2194) over cited reports whose summaries
    are retagged, repeated or rebounded in memory, by citation and by record
    ID. The request and all 90 corners stay as committed, so every other
    check passes: the report is refused by ID with the mismatch, below the
    table of what it claims. No archived file is written."""

    SLUG = "cml-driver-eye-realmux"
    MASK = "cml-driver-eye-mask"
    PASS = "PASS: whole-grid envelope passes klt sim and every harness check"
    FAIL = "FAIL: 1 problem(s); do not cite this envelope"

    #: Doctored files are served to text and binary reads (``_served_reads``).
    verify = VerifyIncludeClosureTests.verify

    def setUp(self):
        self.manifest = json.loads((REPO / "signoff" / "manifest.json").read_text())
        (cited,) = run_envelope.cited_reports(self.manifest, self.SLUG)
        self.path = REPO / cited
        self.tb = _TB_BY_NAME[self.SLUG]
        self.report = json.loads(self.path.read_text())
        self.modes = (("citation", []), ("record ID", [self.path.stem]))

    def doctored(self):
        """A copy of the cited report and the position of each summary."""
        report = copy.deepcopy(self.report)
        return report, {m["name"]: i for i, m in enumerate(report["measurements"])}

    def refused(self, detail, record_id=None):
        problem = (
            f"PROBLEM: {record_id or self.path.stem}: the report's graded summaries, in name"
            f" order, are not the bench's: {detail}"
        )
        return [problem, self.FAIL]

    @staticmethod
    def table(out):
        """``(row, measurement, worst)`` per printed table line."""
        lines = out.splitlines()
        header = next(i for i, line in enumerate(lines) if line.split()[:2] == ["row", "measurement"])
        end = next(i for i, line in enumerate(lines) if line.startswith(("PROBLEM", "PASS")))
        rows = []
        for line in lines[header + 1 : end]:
            row, name, rest = line.split(None, 2)
            rows.append((row, name, rest.rsplit("}", 1)[1].split()[0]))
        return rows

    def test_a_rise_time_tagged_as_jitter_is_refused_on_both_modes(self):
        """The issue's case. The committed report is the control."""
        report, at = self.doctored()
        jitter, rise = (report["measurements"][at[name]] for name in ("dj_ui_c2", "trise_ui_c2"))
        self.assertEqual((jitter["spec_row"], rise["spec_row"]), ("4", "5"))
        worst = rise["worst_case"]["value"]
        self.assertGreater(worst, jitter["limits"]["max"], "a reading row 4 would not allow")
        jitter["spec_row"], rise["spec_row"] = "5", "4"
        for mode, ids in self.modes:
            with self.subTest(mode=mode):
                code, out, err, _ = self.verify(self.tb, ids)
                self.assertEqual((code, err, out.splitlines()[-1]), (0, "", self.PASS))
                committed = self.table(out)
                self.assertIn(("5", "trise_ui_c2", str(worst)), committed)

                code, out, err, _ = self.verify(self.tb, ids, {self.path: report})
                self.assertEqual((code, err), (1, ""))
                self.assertEqual(
                    out.splitlines()[-2:], self.refused("measurement 'dj_ui_c2' differs in spec_row")
                )
                # The table still shows each summary under the row it claims.
                shown = self.table(out)
                self.assertIn(("4", "trise_ui_c2", str(worst)), shown)
                self.assertEqual(sorted(shown), sorted(
                    ({"dj_ui_c2": "5", "trise_ui_c2": "4"}.get(name, row), name, value)
                    for row, name, value in committed
                ))

    def test_a_second_jitter_summary_is_printed_and_refused_on_both_modes(self):
        graded = sorted(m["name"] for m in self.report["measurements"] if m["limits"])
        position = graded.index("dj_ui_c2") + 2
        self.assertEqual(graded[position - 1], "dj_ui_cmis")
        for label, offset, detail in (
            ("wrong row first", 0, "measurement 'dj_ui_c2' differs in spec_row"),
            ("wrong row last", 1, f"entry {position} is 'dj_ui_c2' where the bench has 'dj_ui_cmis'"),
        ):
            report, at = self.doctored()
            summaries = report["measurements"]
            summaries.insert(at["dj_ui_c2"] + offset, {**summaries[at["dj_ui_c2"]], "spec_row": "5"})
            for mode, ids in self.modes:
                with self.subTest(label, mode=mode):
                    code, out, err, _ = self.verify(self.tb, ids, {self.path: report})
                    self.assertEqual((code, err), (1, ""))
                    self.assertEqual(out.splitlines()[-2:], self.refused(detail))
                    # Neither summary is dropped from the table for the other.
                    self.assertEqual(
                        [row for row, name, _ in self.table(out) if name == "dj_ui_c2"], ["4", "5"]
                    )

    def test_a_summary_bound_the_bench_does_not_set_is_refused(self):
        report, at = self.doctored()
        report["measurements"][at["dj_ui_c2"]]["limits"] = {"max": 0.25}
        for mode, ids in self.modes:
            with self.subTest(mode=mode):
                code, out, err, _ = self.verify(self.tb, ids, {self.path: report})
                self.assertEqual((code, err), (1, ""))
                self.assertEqual(
                    out.splitlines()[-2:], self.refused("measurement 'dj_ui_c2' differs in limits")
                )

    def test_a_grade_without_a_string_name_is_refused_below_the_table(self):
        _, committed, _, _ = self.verify(self.tb, [])
        expected = [row for row in self.table(committed) if row[1] != "dj_ui_c2"]
        for name in (None, ["dj_ui_c2"]):
            report, at = self.doctored()
            jitter = report["measurements"][at["dj_ui_c2"]]
            if name is None:
                del jitter["name"]
            else:
                jitter["name"] = name
            detail = f"entry 1 is {name!r} where the bench has 'dj_ui_c0'"
            for mode, ids in self.modes:
                with self.subTest(mode=mode, name=name):
                    code, out, err, _ = self.verify(self.tb, ids, {self.path: report})
                    self.assertEqual((code, err), (1, ""))
                    self.assertEqual(out.splitlines()[-2:], self.refused(detail))
                    self.assertEqual(self.table(out), expected)

    def test_a_nonnumeric_row_is_shown_between_numbered_and_untagged_rows(self):
        report, at = self.doctored()
        jitter = report["measurements"][at["dj_ui_c2"]]
        jitter["spec_row"] = "jitter"
        for mode, ids in self.modes:
            with self.subTest(mode=mode):
                code, out, err, _ = self.verify(self.tb, ids, {self.path: report})
                self.assertEqual((code, err), (1, ""))
                self.assertEqual(
                    out.splitlines()[-2:], self.refused("measurement 'dj_ui_c2' differs in spec_row")
                )
                rows = self.table(out)
                index = rows.index(("jitter", "dj_ui_c2", str(jitter["worst_case"]["value"])))
                self.assertTrue(rows[index - 1][0].isdigit())
                self.assertEqual(rows[index + 1][0], "-")

    def test_an_unnamed_entry_without_a_grade_leaves_the_output_unchanged(self):
        for mode, ids in self.modes:
            code, committed, err, _ = self.verify(self.tb, ids)
            self.assertEqual((code, err, committed.splitlines()[-1]), (0, "", self.PASS))
            for extra in (None, {"status": "pass"}):
                with self.subTest(mode=mode, extra=extra):
                    report, _ = self.doctored()
                    report["measurements"].append(extra)
                    code, out, err, _ = self.verify(self.tb, ids, {self.path: report})
                    self.assertEqual((code, out, err), (0, committed, ""))

    def test_a_request_that_is_not_the_bench_s_is_named_first_and_alone(self):
        """A request and a report that agree with each other and not with
        the bench: the summaries are read once the request is the bench's."""
        report, at = self.doctored()
        report["measurements"][at["dj_ui_c2"]]["spec_row"] = "5"
        request_path = self.path.with_suffix(".request.json")
        request = json.loads(request_path.read_text())
        next(m for m in request["measurements"] if m["name"] == "dj_ui_c2")["spec_row"] = "5"
        self.assertIsNone(klt.summaries_mismatch(report["measurements"], request["measurements"]))
        problem = (
            f"PROBLEM: {self.path.stem}: the saved request's measurements are not"
            " the bench's: measurement 'dj_ui_c2' differs in spec_row"
        )
        for mode, ids in self.modes:
            with self.subTest(mode=mode):
                code, out, err, _ = self.verify(
                    self.tb, ids, {self.path: report, request_path: request}
                )
                self.assertEqual((code, err), (1, ""))
                self.assertEqual(
                    [line for line in out.splitlines() if line.startswith(("PROBLEM", "FAIL"))],
                    [problem, self.FAIL],
                )

    def test_a_failing_grid_keeps_its_own_diagnostics(self):
        report, at = self.doctored()
        report["measurements"][at["dj_ui_c2"]]["spec_row"] = "5"
        report["status"] = "fail"
        for mode, ids in self.modes:
            with self.subTest(mode=mode):
                code, out, err, _ = self.verify(self.tb, ids, {self.path: report})
                self.assertEqual((code, err), (1, ""))
                self.assertEqual(
                    [line for line in out.splitlines() if line.startswith(("PROBLEM", "FAIL"))],
                    ["PROBLEM: klt sim status 'fail', not 'pass'", self.FAIL],
                )

    def test_only_the_rate_slice_with_the_retagged_summary_is_named(self):
        tb = _TB_BY_NAME[self.MASK]
        paths = [REPO / path for path in run_envelope.cited_reports(self.manifest, self.MASK)]
        self.assertEqual(len(paths), len(tb.rates_mbps), "one cited slice per rate")
        second = json.loads(paths[1].read_text())
        tagged = next(m for m in second["measurements"] if m.get("spec_row"))
        tagged["spec_row"] = "4"
        for mode, ids in (("citations", []), ("record IDs", [path.stem for path in paths])):
            with self.subTest(mode=mode):
                code, out, err, _ = self.verify(tb, ids, {paths[1]: second})
                self.assertEqual((code, err), (1, ""))
                self.assertEqual(
                    [line for line in out.splitlines() if line.startswith(("PROBLEM", "FAIL"))],
                    self.refused(
                        f"measurement {tagged['name']!r} differs in spec_row", paths[1].stem
                    ),
                )


class RepeatedRateEnvelopeTests(unittest.TestCase):
    """Issue #2042: both envelope commands load the bench through the shared
    loader, so a manifest that writes a rate twice is refused before a
    request is written or a report graded. Graded against the repeat, the 90
    readings of a ``cml-driver-eye`` report counted as 135 -- the 742.5 Mbps
    half twice -- which moved the mean unit interval, and with it the spread
    the rate-axis check on ``ui_ref`` reads."""

    SLUG = "cml-driver-eye"

    def _commands(self, rates: list[float]) -> dict:
        """Run both commands on a copy of the bench declaring ``rates``.
        Record ``r`` pairs a synthetic passing 90-point report with the
        request for the original grid, even when the copy repeats a rate.
        Return the command results, point count graded and files written."""
        root = make_temp_dir(self)
        bench = root / "sim" / self.SLUG / "testbench"
        shutil.copytree(SIM_DIR / self.SLUG / "testbench", bench)
        committed = load_tb(bench)
        manifest = json.loads((bench / "tb.json").read_text())
        manifest["rates_mbps"] = rates
        (bench / "tb.json").write_text(json.dumps(manifest))
        envelopes = bench.parent / "envelopes"
        envelopes.mkdir()
        report = _synthetic_report(committed)
        (envelopes / "r.json").write_text(json.dumps(report))
        (envelopes / "r.request.json").write_text(json.dumps(_verification_request(committed)))
        before = sorted(p.name for p in envelopes.iterdir())

        outcome: dict = {"corners": len(report["corners"]), "graded": None}

        def grade(tb, points):
            self.assertIsNone(outcome["graded"], "the grid was graded more than once")
            self.assertCountEqual(
                (result.point for result in points), klt.resolve_envelope_grid(committed).points
            )
            outcome["graded"] = len(points)
            return evaluate_results(tb, points)

        def run(command, *args):
            try:
                return command(self.SLUG, *args)
            except ValueError as exc:
                return exc

        with (
            mock.patch.object(run_envelope, "REPO_ROOT", root),
            mock.patch.object(run_envelope, "SIM_DIR", root / "sim"),
            mock.patch.object(run_envelope, "WORK_DIR", root / "sim" / ".work" / "envelopes"),
            mock.patch.object(klt, "evaluate_results", side_effect=grade),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            outcome["verify"] = run(run_envelope.cmd_verify, ["r"])
            outcome["write"] = run(run_envelope.cmd_write, "w", None)
        outcome["written"] = sorted(
            p.name for p in envelopes.iterdir() if p.name not in before
        )
        outcome["manifest"] = bench / "tb.json"
        return outcome

    def test_the_declared_rates_grade_each_reading_once(self):
        for rates in ([742.5, 270.0], [270, 742.5]):
            with self.subTest(rates_mbps=rates):
                outcome = self._commands(rates)
                self.assertEqual(outcome["verify"], 0)
                self.assertEqual(outcome["graded"], outcome["corners"])
                self.assertEqual(outcome["graded"], 90)
                self.assertEqual(outcome["write"], 0)
                self.assertEqual(outcome["written"], ["w.body.spice", "w.request.json"])

    def test_a_repeated_rate_is_refused_before_a_write_or_a_grade(self):
        for rates in ([742.5, 270.0, 742.5], [742.5, 270.0, 270], [270, 270.0]):
            with self.subTest(rates_mbps=rates):
                outcome = self._commands(rates)
                refusal = (
                    f"{outcome['manifest']}: 'rates_mbps' sweep needs a list "
                    "of distinct finite numeric values"
                )
                for command in ("verify", "write"):
                    self.assertIsInstance(outcome[command], ValueError, command)
                    self.assertEqual(str(outcome[command]), refusal)
                self.assertIsNone(outcome["graded"])
                self.assertEqual(outcome["written"], [])


class SavedAnalysisTests(unittest.TestCase):
    """``verify`` on a rate slice (issue #2033): the rate comes from the
    decoded request, and the analysis that request ran must be the one the
    bench resolves for that rate now. ``verify`` used to print the current
    bench's window over readings collected with another and pass them."""

    SLUG = "cml-driver-eye-mask"
    #: The slice with no ``TRANSIENT_WINDOWS`` exception, and a window it was
    #: not collected over.
    RATE = 270.0
    STALE_LINE = "tran 20e-12 600e-9 0 40e-12"
    STALE_TSTOP_S = 600e-9

    def setUp(self):
        self.tb = _TB_BY_NAME[self.SLUG]
        manifest = json.loads((REPO / "signoff" / "manifest.json").read_text())
        self.cited = [REPO / path for path in run_envelope.cited_reports(manifest, self.SLUG)]
        #: Decoded request per cited record ID, in manifest order.
        self.requests = {
            path.stem: json.loads(path.with_suffix(".request.json").read_text())
            for path in self.cited
        }
        self.assertEqual(len(self.requests), len(self.tb.rates_mbps), "one cited slice per rate")

    def test_the_rate_is_selected_from_the_decoded_request_without_a_read(self):
        def slice_of(tb, rates):
            params = {klt.RATE_PARAM: rates, klt.SUPPLY_PARAM: list(range(len(rates)))}
            request = {"corners": {"params": params}}
            return run_envelope._slice_of(tb, request, "no-such-record")[0]

        def no_read(*_args, **_kwargs):
            raise AssertionError("_slice_of read a file")

        with (
            mock.patch.object(Path, "read_text", no_read),
            mock.patch.object(Path, "read_bytes", no_read),
            mock.patch.object(Path, "open", no_read),
            mock.patch("builtins.open", no_read),
        ):
            self.assertEqual(slice_of(self.tb, [270.0, 270.0, 270.0]), 270.0)
            with self.assertRaisesRegex(RequestCornerError, "corners.params contains no rows"):
                slice_of(self.tb, [])
            for rates in ([270.0, 742.5], [270.0, 270.0, 742.5]):
                with self.subTest(rates=rates), self.assertRaises(SystemExit) as refused:
                    slice_of(self.tb, rates)
                self.assertEqual(
                    refused.exception.code,
                    f"no-such-record: expected one rate in a per-rate request, found {sorted(set(rates))}",
                )
            # A whole-grid bench has no slice, whatever its request sweeps.
            whole_grid = _TB_BY_NAME["cml-driver-eye"]
            self.assertIsNone(slice_of(whole_grid, [270.0, 742.5]))
            self.assertIsNone(slice_of(whole_grid, [[]]))
            self.assertEqual(run_envelope._slice_of(whole_grid, {}, "no-such-record"), (None, None))

    def test_the_cited_slices_ran_the_analysis_their_bench_resolves(self):
        """Both archived slices are accepted as saved -- the fast one over
        its documented 300 ns window, not the 205 ns its bench declares."""
        seen = {}
        for record_id, request in self.requests.items():
            rate, _ = run_envelope._slice_of(self.tb, request, record_id)
            analysis = run_envelope._saved_analysis(self.tb, rate, request, record_id)
            self.assertEqual(analysis, klt.analysis_for(self.tb, rate))
            self.assertEqual(analysis, (request["analysis"]["kind"], request["analysis"]["args"]))
            seen[rate] = " ".join(analysis)
        declared, collected = klt.TRANSIENT_WINDOWS[self.SLUG][742.5]
        self.assertEqual(seen[742.5], collected)
        self.assertNotEqual(collected, declared)
        self.assertEqual(seen[self.RATE], self.tb.analyses_by_rate[self.RATE])

    def test_missing_or_different_analysis_data_is_refused_by_id_with_both_values(self):
        absent = object()
        for record_id, request in self.requests.items():
            rate, _ = run_envelope._slice_of(self.tb, request, record_id)
            kind, args = klt.analysis_for(self.tb, rate)
            expected = json.dumps({"kind": kind, "args": args})
            step, stop, rest = args.split(None, 2)
            declared = request_inputs.analysis_of(self.tb, rate)
            cases = [
                ("no analysis", absent),
                ("null analysis", None),
                ("empty analysis", {}),
                ("no kind", {"args": args}),
                ("no args", {"kind": kind}),
                ("null kind", {"kind": None, "args": args}),
                ("null args", {"kind": kind, "args": None}),
                ("one line, not a kind and args", f"{kind} {args}"),
                ("a pair, not an object", [kind, args]),
                ("another kind", {"kind": "ac", "args": args}),
                ("kind in another case", {"kind": kind.upper(), "args": args}),
                ("another stop time", {"kind": kind, "args": f"{step} 600e-9 {rest}"}),
                ("another step", {"kind": kind, "args": f"10e-12 {stop} {rest}"}),
                # Exact, as the byte-for-byte regeneration is: the same
                # window spelled differently is not the request the bench writes.
                ("equivalent stop spelling", {"kind": kind, "args": f"{step} {float(stop):g} {rest}"}),
                ("doubled space", {"kind": kind, "args": args.replace(" ", "  ", 1)}),
                ("trailing space", {"kind": kind, "args": args + " "}),
                ("args as a list", {"kind": kind, "args": args.split()}),
            ]
            if declared != (kind, args):
                # The window exception accepts the collected analysis only.
                excepted = {"kind": declared[0], "args": declared[1]}
                cases.append(("the declared window of an excepted slice", excepted))
            for label, analysis in cases:
                doctored = copy.deepcopy(request)
                if analysis is absent:
                    del doctored["analysis"]
                else:
                    doctored["analysis"] = analysis
                    self.assertNotEqual(analysis, request["analysis"], label)
                found = json.dumps(doctored.get("analysis"))
                with self.subTest(record=record_id, case=label):
                    with self.assertRaises(klt.EnvelopeError) as refused:
                        run_envelope._saved_analysis(self.tb, rate, doctored, record_id)
                    self.assertEqual(
                        str(refused.exception),
                        f"{record_id}: the saved request's analysis is {found}, but"
                        f" {self.SLUG} resolves {expected} at {rate:g} Mbps/lane",
                    )

    def verify(self, tb, record_ids):
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(run_envelope, "load_testbench", return_value=tb),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = run_envelope.main(["verify", self.SLUG, *record_ids])
        return code, out.getvalue(), err.getvalue()

    def test_verify_reuses_the_slice_analysis_for_measurement_cards(self):
        """Both slices specify tran. Changing the unused default to op
        must leave their saved .meas tran cards valid."""
        tb = replace(self.tb, analyses=("op",))
        with mock.patch.object(klt, "analysis_for", wraps=klt.analysis_for) as resolve:
            code, out, err = self.verify(tb, [])
        self.assertEqual((code, err), (0, ""), out)
        self.assertCountEqual([call.args[1] for call in resolve.call_args_list], tb.rates_mbps)

    def test_verify_refuses_a_bench_window_the_cited_slice_was_not_collected_over(self):
        """Only the bench's 270 Mbps stop time is changed, in memory, as an
        edit to the two ``"270"`` entries of its ``tb.json`` would: ``verify``
        used to print the new window and PASS for the 45 corners collected
        over the old one, on the manifest's citations and on their IDs alike."""
        saved = self.tb.analyses_by_rate[self.RATE]
        self.assertNotEqual(saved, self.STALE_LINE, "the bench now declares the stale window")
        rate_key = next(key for key in self.tb.transient["tstop_s_by_rate"] if float(key) == self.RATE)
        stale = replace(
            self.tb,
            analyses_by_rate={**self.tb.analyses_by_rate, self.RATE: self.STALE_LINE},
            transient={
                **self.tb.transient,
                "tstop_s_by_rate": {**self.tb.transient["tstop_s_by_rate"], rate_key: self.STALE_TSTOP_S},
            },
        )
        validate_transient(stale)  # a bench the loader accepts: both fields moved together
        stale_id, stale_request = next(
            (record_id, request)
            for record_id, request in self.requests.items()
            if run_envelope._slice_of(self.tb, request, record_id)[0] == self.RATE
        )
        kind, stale_args = self.STALE_LINE.split(None, 1)
        directory = self.tb.experiment_dir / "envelopes"
        before = {path.name: path.stat().st_mtime_ns for path in directory.iterdir()}
        archived = {path: path.read_bytes() for path in directory.glob("*.request.json")}
        for mode, record_ids in (("citations", []), ("record IDs", list(self.requests))):
            with self.subTest(mode=mode, bench="as committed"):
                code, out, err = self.verify(self.tb, record_ids)
                self.assertEqual((code, err), (0, ""))
                self.assertIn(f"analysis {klt.analysis_for(self.tb, self.RATE)}", out)
                self.assertTrue(out.splitlines()[-1].startswith("PASS:"), out)
            with self.subTest(mode=mode, bench="270 Mbps window changed"):
                code, out, err = self.verify(stale, record_ids)
                self.assertEqual(code, 2)
                self.assertEqual(
                    err,
                    f"error: {stale_id}: the saved request's analysis is"
                    f" {json.dumps(stale_request['analysis'])}, but {self.SLUG} resolves"
                    f" {json.dumps({'kind': kind, 'args': stale_args})} at {self.RATE:g} Mbps/lane\n",
                )
                self.assertNotIn("PASS", out)
                self.assertNotIn("600e-9", out)
        self.assertEqual({path.name: path.stat().st_mtime_ns for path in directory.iterdir()}, before)
        self.assertEqual({path: path.read_bytes() for path in archived}, archived)


def _section_problem(record_id: str, name: str, entry: dict) -> str:
    """The one problem ``verify`` lists for :func:`with_process_entry`'s request: the
    ID, the corner, and the sections sent against the harness's."""
    return (
        f"{record_id}: the saved request's corner {name!r} sends sections"
        f" {entry.get('sections')!r}, not the harness's {list(CORNERS[name].sections)!r}"
    )


def _count_problem(record_id: str, name: str, sent: int, expected: int) -> str:
    return (
        f"{record_id}: process corner {name!r}: {sent} entries in the saved"
        f" request, expected exactly {expected}"
    )


class ProcessProblemTests(unittest.TestCase):
    """``process_problems`` (issue #2107): the report of a whole-grid run
    names each corner's process and none of the model sections that ran, so
    a saved request stands for the bench's process axis only when it sends
    each of the bench's corners once, with that harness corner's sections
    in order -- the rule the PEX requests are held to (issue #1938), read
    through the same ``corners.request_corners``."""

    @staticmethod
    def rendered():
        """Every request ``write`` renders for the envelope benches now, one
        per rate slice: ``(bench, rate, request)``."""
        for tb in _TB_BY_NAME.values():
            for rate in klt.request_rates(tb):
                yield tb, rate, _render(tb, rate)[1]

    def test_a_rendered_request_sends_every_corner_once(self):
        requests = list(self.rendered())
        self.assertEqual(len(requests), 5, "one per whole-grid bench, two for the mask bench")
        for tb, rate, request in requests:
            with self.subTest(bench=tb.name, rate=rate):
                grid = klt.resolve_envelope_grid(tb, rate)
                self.assertEqual(klt.process_problems(request, tb, grid, "r"), [])

    def test_only_null_leaves_the_declared_process_axis_in_effect(self):
        tb = _TB_BY_NAME["cml-driver-eye"]
        grid = klt.resolve_envelope_grid(tb)
        _body, request = _render(tb)
        self.assertEqual(klt.process_problems({**request, "_explicit_points": None}, tb, grid, "r"), [])
        for points in ([], {}, False, 0, ""):
            with self.subTest(points=points):
                saved = {**request, "_explicit_points": points}
                self.assertEqual(
                    klt.process_problems(saved, tb, grid, "r"),
                    ["r: the saved request overrides corners.process with _explicit_points"],
                )

    def test_reordered_processes_are_the_same_axis(self):
        """The grid check places each reported point by its own coordinates,
        so the order a request lists its corners in is not evidence."""
        for tb, rate, request in self.rendered():
            grid = klt.resolve_envelope_grid(tb, rate)
            processes = request["corners"]["process"]
            for label, order in (
                ("reversed", processes[::-1]),
                ("rotated", processes[2:] + processes[:2]),
            ):
                with self.subTest(bench=tb.name, rate=rate, order=label):
                    doctored = copy.deepcopy(request)
                    doctored["corners"]["process"] = copy.deepcopy(order)
                    self.assertNotEqual(doctored, request)
                    self.assertEqual(klt.process_problems(doctored, tb, grid, "r"), [])

    def test_sections_of_another_corner_are_named_by_id_and_corner(self):
        """Every request x every process name x the four edits: each left
        the request naming the bench's five corners and each is one problem."""
        changes = 0
        for tb, rate, request in self.rendered():
            grid = klt.resolve_envelope_grid(tb, rate)
            for corner in grid.corners:
                for label, entry in section_edits(corner.name).items():
                    with self.subTest(bench=tb.name, rate=rate, corner=corner.name, case=label):
                        doctored = with_process_entry(request, corner.name, entry)
                        self.assertEqual(
                            [process["name"] for process in doctored["corners"]["process"]],
                            [process["name"] for process in request["corners"]["process"]],
                        )
                        self.assertEqual(
                            klt.process_problems(doctored, tb, grid, "20270101-000000-abcdef0"),
                            [_section_problem("20270101-000000-abcdef0", corner.name, entry)],
                        )
                        changes += 1
        self.assertEqual(changes, 5 * 5 * 4)

    def test_a_missing_repeated_or_foreign_corner_is_counted(self):
        tb = _TB_BY_NAME["cml-driver-eye"]
        grid = klt.resolve_envelope_grid(tb)
        _body, request = _render(tb)
        processes = request["corners"]["process"]
        by_name = {process["name"]: process for process in processes}
        self.assertEqual(list(by_name), ["tt", "ff", "ss", "fs", "sf"])
        foreign = {"name": "res_ff", "sections": list(CORNERS["res_ff"].sections)}
        cases = {
            "slow corner dropped": (
                [p for p in processes if p["name"] != "ss"],
                [_count_problem("r", "ss", 0, 1)],
            ),
            "slow corner sent twice": (
                [*processes, by_name["ss"]],
                [_count_problem("r", "ss", 2, 1)],
            ),
            "typical corner sent in the slow corner's place": (
                [by_name["tt"] if p["name"] == "ss" else p for p in processes],
                [_count_problem("r", "tt", 2, 1), _count_problem("r", "ss", 0, 1)],
            ),
            "a corner the bench does not sweep": (
                [*processes, foreign],
                [_count_problem("r", "res_ff", 1, 0)],
            ),
            "no corner at all": (
                [],
                [_count_problem("r", name, 0, 1) for name in by_name],
            ),
        }
        for label, (sent, problems) in cases.items():
            with self.subTest(case=label):
                doctored = copy.deepcopy(request)
                doctored["corners"]["process"] = copy.deepcopy(sent)
                self.assertEqual(klt.process_problems(doctored, tb, grid, "r"), problems)

    def test_the_bench_decides_which_corners_are_owed(self):
        """A bench sweeping its own corner list is owed that list: the
        default five are then four missing corners and three foreign ones."""
        tb = _TB_BY_NAME["cml-driver-eye"]
        narrowed = replace(tb, corners=("tt", "res_ss", "ss"))
        grid = klt.resolve_envelope_grid(narrowed)
        self.assertEqual(klt.process_problems(_render(narrowed)[1], narrowed, grid, "r"), [])
        self.assertEqual(
            klt.process_problems(_render(tb)[1], narrowed, grid, "r"),
            [
                _count_problem("r", "res_ss", 0, 1),
                _count_problem("r", "ff", 1, 0),
                _count_problem("r", "fs", 1, 0),
                _count_problem("r", "sf", 1, 0),
            ],
        )

    def test_a_request_with_no_process_axis_is_refused(self):
        tb = _TB_BY_NAME["cml-driver-eye"]
        grid = klt.resolve_envelope_grid(tb)
        for request in (
            {}, {"corners": None}, {"corners": []}, {"corners": {}},
            {"corners": {"process": None}}, None, [], "request",
        ):
            with self.subTest(request=request):
                self.assertEqual(
                    klt.process_problems(request, tb, grid, "r"),
                    ["r: the saved request's corners.process is None,"
                     " not a list of named section bundles"],
                )
        for label, processes, detail in (
            ("a mapping", {"ss": list(CORNERS["ss"].sections)}, "corners.process is {'ss': ["),
            ("bare section names", ["tt", "ff", "ss", "fs", "sf"], "corners.process entry 'tt' is not"),
            ("an unknown corner", [{"name": "slow", "sections": ["ss"]}], "corners.process names 'slow',"),
        ):
            with self.subTest(processes=label):
                (problem,) = klt.process_problems({"corners": {"process": processes}}, tb, grid, "r")
                self.assertTrue(problem.startswith(f"r: the saved request's {detail}"), problem)


class VerifySavedProcessTests(unittest.TestCase):
    """``verify`` on a report whose saved request sent other model sections
    under a process name (issue #2107). With the typical bundle saved as
    ``ss`` and the report untouched, ``verify`` printed PASS on the
    manifest's citations and on the record's ID alike: the report names the
    process alone, and the grid check read the slow corner back from that
    name. The committed requests are doctored in memory -- the archive is
    append-only evidence and no test writes it."""

    REALMUX = "cml-driver-eye-realmux"
    MASK = "cml-driver-eye-mask"
    FAIL = "FAIL: {} problem(s); do not cite this envelope\n"

    def setUp(self):
        manifest = json.loads((REPO / "signoff" / "manifest.json").read_text())
        #: Each cited report's request path, per bench, in manifest order.
        self.requests = {
            slug: [
                (REPO / path).with_suffix(".request.json")
                for path in run_envelope.cited_reports(manifest, slug)
            ]
            for slug in BENCHES
        }

    @staticmethod
    def record_id(request_path: Path) -> str:
        return request_path.name.removesuffix(".request.json")

    def modes(self, slug):
        """Both ways ``verify`` is told which reports to read."""
        return (
            ("citations", []),
            ("record IDs", [self.record_id(path) for path in self.requests[slug]]),
        )

    def verify(self, slug, record_ids, resaved=None):
        """``verify``'s exit code, stdout and stderr, with each request path
        in ``resaved`` decoding to the request given for it, read as text
        or as bytes. Every other read -- the manifest, the reports, the
        other requests -- is the committed file."""
        resaved = resaved or {}
        out, err = io.StringIO(), io.StringIO()
        with (
            _served_reads(resaved) as reads,
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = run_envelope.main(["verify", slug, *record_ids])
        self.assertEqual(
            sorted(path for path in reads if path in resaved),
            sorted(resaved),
            "each doctored request is read once",
        )
        return code, out.getvalue(), err.getvalue()

    def passing(self, slug, record_ids):
        """The committed records' own output, less its closing PASS line:
        the summaries and graded rows a failing run must still print."""
        code, out, err = self.verify(slug, record_ids)
        self.assertEqual((code, err), (0, ""))
        lines = out.splitlines(keepends=True)
        self.assertTrue(lines[-1].startswith("PASS:"), out)
        return "".join(lines[:-1])

    def test_typical_sections_saved_as_the_slow_corner_fail_in_both_modes(self):
        """The issue's reproduction, on every cited record in turn: only
        ``ss``'s sections are replaced by ``tt``'s. One problem names that
        record and corner with both lists, after the unchanged summary."""
        entry = {"sections": list(CORNERS["tt"].sections)}
        cited = 0
        for slug, paths in self.requests.items():
            for mode, record_ids in self.modes(slug):
                summary = self.passing(slug, record_ids)
                for path in paths:
                    with self.subTest(bench=slug, mode=mode, record=self.record_id(path)):
                        doctored = with_process_entry(json.loads(path.read_text()), "ss", entry)
                        code, out, err = self.verify(slug, record_ids, {path: doctored})
                        problem = _section_problem(self.record_id(path), "ss", entry)
                        self.assertEqual((code, err), (1, ""))
                        self.assertEqual(
                            out, summary + f"PROBLEM: {problem}\n" + self.FAIL.format(1)
                        )
                        cited += 1
        # Not vacuous: a whole-grid record and both mask slices at least.
        self.assertGreaterEqual(cited, 2 * 3)
        self.assertEqual(cited, 2 * sum(len(paths) for paths in self.requests.values()))

    def test_each_declared_grid_is_resolved_once_for_the_request_and_report(self):
        for slug in ("cml-driver-eye", self.MASK):
            with (
                self.subTest(bench=slug),
                mock.patch.object(klt, "resolve_envelope_grid", wraps=klt.resolve_envelope_grid) as resolve,
            ):
                code, out, err = self.verify(slug, [])
                self.assertEqual((code, err), (0, ""), out)
                self.assertCountEqual(
                    [call.args[1] for call in resolve.call_args_list],
                    klt.request_rates(_TB_BY_NAME[slug]),
                )

    def test_five_requested_points_cannot_back_a_ninety_point_report(self):
        slug = "cml-driver-eye"
        (path,) = self.requests[slug]
        request = json.loads(path.read_text())
        corners = request["corners"]
        corners["temperature_c"] = [27]
        corners["params"] = {"vdd_val": [3.3], "rate_val": [270]}
        for mode, ids in self.modes(slug):
            with self.subTest(mode=mode):
                summary = self.passing(slug, ids)
                code, out, err = self.verify(slug, ids, {path: request})
                self.assertEqual((code, err), (1, ""))
                self.assertTrue(out.startswith(summary), out)
                problems = out.removeprefix(summary)
                for axis in ("temperature_c", "params"):
                    self.assertIn(
                        f"PROBLEM: {self.record_id(path)}: the saved request's corners.{axis}",
                        problems,
                    )
                for coordinate in ("-40", "125", "vdd_val=2.97", "rate_val=742.5"):
                    self.assertIn(coordinate, problems)

    def test_invalid_grids_fail_by_record_in_both_modes(self):
        # On the 90-point eye grid these exclusions leave five points and
        # the option sweep makes 180. Redirecting the temperature parameter
        # preserves the count but changes every point.
        exclude = [
            {"temperature_c": -40}, {"temperature_c": 125},
            {"params": {"rate_val": 742.5}},
            {"params": {"vdd_val": 2.97}}, {"params": {"vdd_val": 3.63}},
        ]
        for slug in ("cml-driver-eye", self.MASK):
            path = self.requests[slug][-1]
            request = json.loads(path.read_text())
            corners = request["corners"]
            swept = {**corners, "options": {"reltol": [1e-6, 1e-5]}}
            redirected = {**corners, "temperature_param": "rterm"}
            invalid = {**corners, "temperature_c": [-40, "27.0", 125]}
            for mode, ids in self.modes(slug):
                summary = self.passing(slug, ids)
                for field, saved in (
                    ("exclude", {**request, "exclude": exclude}),
                    ("corners.options", {**request, "corners": swept}),
                    ("corners.temperature_param", {**request, "corners": redirected}),
                    ("corners.temperature_c", {**request, "corners": invalid}),
                ):
                    with self.subTest(bench=slug, mode=mode, field=field):
                        code, out, err = self.verify(slug, ids, {path: saved})
                        self.assertEqual((code, err), (1, ""))
                        self.assertTrue(out.startswith(summary + f"PROBLEM: {self.record_id(path)}: "), out)
                        self.assertIn(field, out.removeprefix(summary))
                        self.assertTrue(out.endswith(self.FAIL.format(1)), out)

    def test_unrunnable_temperature_strings_fail_by_record_in_both_modes(self):
        # Python reads each as 125, but klt passes the original string to ngspice.
        for slug in ("cml-driver-eye", self.MASK):
            path = self.requests[slug][-1]
            request = json.loads(path.read_text())
            prefix = f"PROBLEM: {self.record_id(path)}: the saved request's corners.temperature_c"
            for mode, ids in self.modes(slug):
                summary = self.passing(slug, ids)
                for value in ("125\n", "125\t", "1_25", "１２５"):
                    with self.subTest(bench=slug, mode=mode, temperature=value):
                        request["corners"]["temperature_c"][-1] = value
                        code, out, err = self.verify(slug, ids, {path: request})
                        self.assertEqual((code, err), (1, ""))
                        self.assertTrue(out.startswith(summary + prefix), out)
                        self.assertIn(repr(value), out.removeprefix(summary))
                        self.assertTrue(out.endswith(self.FAIL.format(1)), out)

    def test_slice_reports_missing_and_unexpected_coordinates_in_both_modes(self):
        path = self.requests[self.MASK][-1]
        for axis, replacement, differences in (
            ("temperature_c", [-40, 27, 124], ("missing 125", "unexpected 124")),
            ("vdd_val", [2.971, 3.3, 3.63], (
                "missing row (vdd_val=2.97, rate_val=270.0)",
                "unexpected row (vdd_val=2.971, rate_val=270.0)",
            )),
        ):
            request = json.loads(path.read_text())
            corners = request["corners"]
            target = corners if axis == "temperature_c" else corners["params"]
            target[axis] = replacement
            for mode, ids in self.modes(self.MASK):
                with self.subTest(axis=axis, mode=mode):
                    code, out, err = self.verify(self.MASK, ids, {path: request})
                    self.assertEqual((code, err), (1, ""))
                    problems = out.split("PROBLEM: ", 1)[1]
                    self.assertIn(self.record_id(path), problems)
                    for coordinate in differences:
                        self.assertIn(coordinate, problems)

    def test_malformed_slice_rate_is_a_named_row_error_in_both_modes(self):
        path = self.requests[self.MASK][-1]
        request = json.loads(path.read_text())
        for bad in (None, [], {}, False, "270", float("inf")):
            request["corners"]["params"]["rate_val"][1] = bad
            for mode, ids in self.modes(self.MASK):
                with self.subTest(rate=bad, mode=mode), mock.patch.object(klt, "evaluate_results") as grade:
                    code, out, err = self.verify(self.MASK, ids, {path: request})
                    self.assertEqual((code, err), (1, ""))
                    self.assertTrue(out.endswith(
                        f"PROBLEM: {self.record_id(path)}: the saved request's"
                        " corners.params row 2 must contain finite numbers\n" + self.FAIL.format(1)
                    ), out)
                    grade.assert_not_called()

    def test_repeated_sweep_row_fails_by_record_in_both_modes(self):
        for slug in ("cml-driver-eye", self.MASK):
            path = self.requests[slug][-1]
            request = json.loads(path.read_text())
            params = request["corners"]["params"]
            for column in params.values():
                column.append(column[0])
            repeated = len(params["vdd_val"])
            for mode, ids in self.modes(slug):
                with self.subTest(bench=slug, mode=mode):
                    code, out, err = self.verify(slug, ids, {path: request})
                    self.assertEqual((code, err), (1, ""))
                    self.assertIn(
                        f"PROBLEM: {self.record_id(path)}: the saved request's"
                        f" corners.params row {repeated} repeats row 1",
                        out,
                    )
                    self.assertTrue(out.endswith(self.FAIL.format(1)), out)

    def test_uneven_sweep_columns_fail_in_both_modes(self):
        (path,) = self.requests[self.REALMUX]
        request = json.loads(path.read_text())
        params = request["corners"]["params"]
        params["vdd_val"].pop()
        for mode, ids in self.modes(self.REALMUX):
            with self.subTest(mode=mode):
                code, out, err = self.verify(self.REALMUX, ids, {path: request})
                self.assertEqual((code, err), (1, ""))
                self.assertIn(
                    f"PROBLEM: {self.record_id(path)}: the saved request's corners.params", out
                )
                for name, column in params.items():
                    self.assertIn(f"{name}={len(column)}", out)

    def test_reordered_axes_rows_and_keys_still_pass(self):
        for slug in ("cml-driver-eye", self.MASK):
            path = self.requests[slug][-1]
            request = json.loads(path.read_text())
            corners = request["corners"]
            corners["temperature_c"] = [f"{t:g}" for t in reversed(corners["temperature_c"])]
            corners["params"] = {
                key: column[::-1] for key, column in reversed(corners["params"].items())
            }
            for mode, ids in self.modes(slug):
                with self.subTest(bench=slug, mode=mode):
                    clean = self.verify(slug, ids)
                    self.assertEqual(clean[0], 0)
                    self.assertEqual(self.verify(slug, ids, {path: request}), clean)

    def test_explicit_points_override_a_valid_process_axis_in_both_modes(self):
        """Keep the declared ss sections intact. Only the worker point
        selects typical sections, in a whole grid or one of two slices."""
        for slug in (self.REALMUX, self.MASK):
            path = self.requests[slug][-1]
            request = json.loads(path.read_text())
            rate = request["corners"]["params"]["rate_val"][0]
            request["_explicit_points"] = [{
                "process": "ss",
                "temperature_c": 125,
                "params": {"temp_c": 125, "vdd_val": 2.97, "rate_val": rate},
                "process_sections": list(CORNERS["tt"].sections),
            }]
            for mode, record_ids in self.modes(slug):
                with self.subTest(bench=slug, mode=mode):
                    summary = self.passing(slug, record_ids)
                    code, out, err = self.verify(slug, record_ids, {path: request})
                    self.assertEqual((code, err), (1, ""))
                    self.assertEqual(
                        out,
                        summary
                        + f"PROBLEM: {self.record_id(path)}: the saved request overrides"
                        " corners.process with _explicit_points\n"
                        + self.FAIL.format(1),
                    )

    def test_each_section_edit_is_refused_for_the_slow_and_the_typical_corner(self):
        (path,) = self.requests[self.REALMUX]
        record_id = self.record_id(path)
        request = json.loads(path.read_text())
        summary = self.passing(self.REALMUX, [record_id])
        for name in ("ss", "tt"):
            for label, entry in section_edits(name).items():
                with self.subTest(corner=name, case=label):
                    code, out, err = self.verify(
                        self.REALMUX, [record_id], {path: with_process_entry(request, name, entry)}
                    )
                    self.assertEqual((code, err), (1, ""))
                    self.assertEqual(
                        out,
                        summary
                        + f"PROBLEM: {_section_problem(record_id, name, entry)}\n"
                        + self.FAIL.format(1),
                    )

    def test_each_stale_eye_mask_slice_is_named_in_the_order_read(self):
        """Every rate slice sweeps the whole process axis, so each saved
        request is held to it: with both slices doctored, both are named."""
        paths = self.requests[self.MASK]
        self.assertEqual(len(paths), 2, "one cited slice per rate")
        entries = {
            paths[0]: ("ff", section_edits("ff")["one diode section"]),
            paths[1]: ("sf", section_edits("sf")["omitted"]),
        }
        resaved = {
            path: with_process_entry(json.loads(path.read_text()), name, entry)
            for path, (name, entry) in entries.items()
        }
        problems = [
            _section_problem(self.record_id(path), name, entry)
            for path, (name, entry) in entries.items()
        ]
        for mode, record_ids in self.modes(self.MASK):
            with self.subTest(mode=mode):
                code, out, err = self.verify(self.MASK, record_ids, resaved)
                self.assertEqual((code, err), (1, ""))
                self.assertEqual(
                    out,
                    self.passing(self.MASK, record_ids)
                    + "".join(f"PROBLEM: {problem}\n" for problem in problems)
                    + self.FAIL.format(2),
                )

    def test_one_slice_reports_both_wrong_sections_and_a_stale_measurement(self):
        path = self.requests[self.MASK][-1]
        record_id = self.record_id(path)
        entry = {"sections": list(CORNERS["tt"].sections)}
        request = with_process_entry(json.loads(path.read_text()), "ss", entry)
        card = next(m for m in request["measurements"] if m["name"] == "ui_ref")
        card["spice"] += " TD=1n"

        for mode, ids in self.modes(self.MASK):
            with self.subTest(mode=mode):
                code, out, err = self.verify(self.MASK, ids, {path: request})
                self.assertEqual((code, err), (1, ""))
                self.assertEqual(
                    out,
                    self.passing(self.MASK, ids)
                    + f"PROBLEM: {_section_problem(record_id, 'ss', entry)}\n"
                    + f"PROBLEM: {record_id}: the saved request's measurements are not the bench's:"
                    " measurement 'ui_ref' differs in spice\n"
                    + self.FAIL.format(2),
                )

    def test_a_reordered_process_axis_still_passes(self):
        (path,) = self.requests[self.REALMUX]
        reordered = json.loads(path.read_text())
        reordered["corners"]["process"].reverse()
        for mode, record_ids in self.modes(self.REALMUX):
            with self.subTest(mode=mode):
                clean = self.verify(self.REALMUX, record_ids)
                self.assertEqual(self.verify(self.REALMUX, record_ids, {path: reordered}), clean)
                self.assertEqual(clean[0], 0)

    def test_a_missing_or_repeated_process_fails(self):
        (path,) = self.requests[self.REALMUX]
        record_id = self.record_id(path)
        request = json.loads(path.read_text())
        summary = self.passing(self.REALMUX, [record_id])
        slow = next(p for p in request["corners"]["process"] if p["name"] == "ss")
        for label, processes, sent in (
            ("dropped", [p for p in request["corners"]["process"] if p is not slow], 0),
            ("repeated", [*request["corners"]["process"], slow], 2),
        ):
            with self.subTest(slow_corner=label):
                doctored = {**request, "corners": {**request["corners"], "process": processes}}
                code, out, err = self.verify(self.REALMUX, [record_id], {path: doctored})
                self.assertEqual((code, err), (1, ""))
                self.assertEqual(
                    out,
                    summary
                    + f"PROBLEM: {_count_problem(record_id, 'ss', sent, 1)}\n"
                    + self.FAIL.format(1),
                )

    def synthetic(self, request, *, status="pass", proven=True):
        """``verify r`` for a whole-grid bench under a scratch root, over a
        synthetic report with ``status`` and ``request`` saved beside it.
        The report records that its run read the bench's DUT and fragment
        (issue #2100) unless ``proven`` is false."""
        slug = "cml-driver-eye"
        root = make_temp_dir(self)
        tb = _bench_in(root, slug)
        directory = tb.experiment_dir / "envelopes"
        directory.mkdir(parents=True)
        report = _synthetic_report(tb, status=status)
        if not proven:
            report["environment"]["netlist_closure"] = []
        (directory / "r.json").write_text(json.dumps(report))
        (directory / "r.request.json").write_text(json.dumps(request))
        out = io.StringIO()
        with (
            mock.patch.object(run_envelope, "REPO_ROOT", root),
            mock.patch.object(run_envelope, "load_testbench", return_value=tb),
            contextlib.redirect_stdout(out),
        ):
            code = run_envelope.cmd_verify(slug, ["r"])
        return code, out.getvalue()

    def test_a_passing_grid_needs_a_request_that_sends_its_corners(self):
        request = _verification_request(_TB_BY_NAME["cml-driver-eye"])
        code, out = self.synthetic(request)
        self.assertEqual(code, 0)
        self.assertTrue(out.splitlines()[-1].startswith("PASS:"), out)
        # Remove only the process evidence, keeping the analysis and measurements.
        del request["corners"]
        for axes in ({}, {"corners": {}}):
            with self.subTest(axes=axes):
                code, out = self.synthetic({**request, **axes})
                self.assertEqual(code, 1)
                self.assertEqual(
                    out.splitlines()[-2:],
                    [
                        "PROBLEM: r: the saved request's corners.process is None,"
                        " not a list of named section bundles",
                        self.FAIL.format(1).rstrip("\n"),
                    ],
                )

    def test_invalid_whole_grid_columns_are_reported_by_id(self):
        request = _verification_request(_TB_BY_NAME["cml-driver-eye"])
        for params in (None, {}, {"rate_val": []}, {"rate_val": 270}, {"rate_val": [[]]}):
            with self.subTest(params=params):
                request["corners"]["params"] = params
                code, out = self.synthetic(request)
                self.assertEqual(code, 1)
                self.assertIn("PROBLEM: r: the saved request's corners.params", out)

    def test_a_failing_grid_keeps_its_own_diagnostics(self):
        """The request is consulted for a grid that would otherwise pass: a
        report ``klt sim`` failed lists what it listed before, whatever its
        request sends."""
        request = _verification_request(_TB_BY_NAME["cml-driver-eye"])
        as_saved = self.synthetic(request, status="fail")
        self.assertEqual(as_saved[0], 1)
        self.assertEqual(
            as_saved[1].splitlines()[-2:],
            ["PROBLEM: klt sim status 'fail', not 'pass'", self.FAIL.format(1).rstrip("\n")],
        )
        typical = with_process_entry(request, "ss", {"sections": list(CORNERS["tt"].sections)})
        uneven = copy.deepcopy(request)
        uneven["corners"]["params"]["rate_val"].pop()
        for label, saved in (
            ("typical sections as ss", typical),
            ("uneven sweep columns", uneven),
            ("explicit points", {**request, "_explicit_points": []}),
            ("empty request", {}),
        ):
            with self.subTest(saved=label):
                self.assertEqual(self.synthetic(saved, status="fail"), as_saved)

    def test_an_unproven_input_does_not_hide_the_saved_request(self):
        """The include closure (issue #2100) and the saved request are
        separate evidence: a passing grid that fails both lists both, and
        only a failing grid stands in for the request's problem."""
        entry = {"sections": list(CORNERS["tt"].sections)}
        typical = with_process_entry(_verification_request(_TB_BY_NAME["cml-driver-eye"]), "ss", entry)
        for status, last in (
            ("pass", _section_problem("r", "ss", entry)),
            ("fail", "klt sim status 'fail', not 'pass'"),
        ):
            with self.subTest(grid=status):
                code, out = self.synthetic(typical, status=status, proven=False)
                self.assertEqual(code, 1)
                *inputs, problem = [
                    line.removeprefix("PROBLEM: ")
                    for line in out.splitlines() if line.startswith("PROBLEM: ")
                ]
                self.assertEqual(
                    [line.split()[:2] for line in inputs], [["r:", "DUT"], ["r:", "testbench"]]
                )
                self.assertEqual(problem, last)
                self.assertEqual(out.splitlines()[-1], self.FAIL.format(3).rstrip("\n"))


class CitedEnvelopeTests(unittest.TestCase):
    """The committed contract: every item-5 (analog) citation in
    ``signoff/manifest.json`` regenerates byte for byte from its bench and
    passes ``grid_problems``. The report is the cited path itself; its
    request and body are the siblings ``Path.with_suffix`` names."""

    def setUp(self):
        manifest = json.loads((REPO / "signoff" / "manifest.json").read_text())
        self.manifest = manifest
        self.citations = (manifest.get("evidence") or {}).get("5.analog")
        self.rows = (manifest.get("spec_rows") or {}).get("5.analog")
        if not isinstance(self.citations, list):
            self.fail("manifest cites no item-5 (analog) envelopes")
        if not isinstance(self.rows, list):
            self.fail("manifest declares no spec_rows.\"5.analog\" row set")

    def test_manifest_declares_item5_analog(self):
        self.assertTrue(self.citations)
        self.assertEqual(sorted((r["id"] for r in self.rows), key=int), [str(i) for i in range(1, 12)])

    def _cited(self):
        """Each citation as its bench, the report path it names, and itself.
        The suffix is checked on the manifest's own string: ``Path`` drops a
        trailing ``/``, which names no report."""
        for citation in self.citations:
            self.assertTrue(citation["file"].endswith(".json"), citation["file"])
            path = Path(citation["file"])
            self.assertEqual(path.parts[0], "sim", path)
            self.assertEqual(path.parts[2], "envelopes", path)
            yield path.parts[1], REPO / path, citation

    def test_cited_envelopes_regenerate_byte_for_byte(self):
        for slug, report_path, _citation in self._cited():
            tb = load_tb(SIM_DIR / slug)
            # One read: the request bytes compared also select the slice.
            assert_envelope_regenerates(
                self,
                tb,
                report_path,
                spec_rows=run_envelope.spec_row_tags(tb),
                slice_of=lambda request, tb=tb, record_id=report_path.stem: (
                    run_envelope._slice_of(tb, request, record_id)[0]
                ),
            )

    def test_cited_reports_cover_the_bench_and_pass_its_grid_checks(self):
        slugs = {slug for slug, _, _ in self._cited()} | {slug for slug, tb in _TB_BY_NAME.items() if tb.analyses_by_rate}
        for slug in sorted(slugs):
            tb = load_tb(SIM_DIR / slug)
            reports = []
            for cited in run_envelope.cited_reports(self.manifest, slug):
                path = REPO / cited
                request = json.loads(path.with_suffix(".request.json").read_text())
                rate, _ = run_envelope._slice_of(tb, request, path.stem)
                report = json.loads(path.read_text())
                reports.append((rate, report))
                # Issue #2194: the tags the grader counts are the request's.
                self.assertIsNone(
                    klt.summaries_mismatch(report["measurements"], request["measurements"]),
                    cited,
                )
            self.assertEqual(klt.grid_problems(reports, tb), [], slug)

    def test_verify_refuses_a_cited_report_once_the_bench_changes_a_probe(self):
        """Issue #2065: ``swing_c0`` re-pointed from the single-ended
        ``outp_c0`` to ``vd_c0``, the bench's OUTN minus OUTP. The cited
        report still holds the single-ended readings, in limits under the
        unchanged name, so only its saved request shows that the bench no
        longer measures that. Both modes must name the record and fail; the
        unchanged bench is the control."""
        slug = "cml-driver-eye"
        tb = load_tb(SIM_DIR / slug)
        (cited,) = run_envelope.cited_reports(self.manifest, slug)
        record_id = cited.stem
        probed = tb.measure["swing_c0"].replace("outp_c0", "vd_c0")
        self.assertNotEqual(probed, tb.measure["swing_c0"])
        changed = replace(tb, measure={**tb.measure, "swing_c0": probed})
        problem = (
            f"PROBLEM: {record_id}: the saved request's measurements are not the"
            " bench's: measurement 'swing_c0' differs in expr"
        )
        tables = set()
        for mode, argv in (("manifest", [slug]), ("explicit", [slug, record_id])):
            for bench, tail in (
                (tb, ["PASS: whole-grid envelope passes klt sim and every harness check"]),
                (changed, [problem, "FAIL: 1 problem(s); do not cite this envelope"]),
            ):
                out = io.StringIO()
                with (
                    self.subTest(mode=mode, changed=bench is changed),
                    mock.patch.object(run_envelope, "load_testbench", return_value=bench),
                    contextlib.redirect_stdout(out),
                ):
                    code = run_envelope.main(["verify", *argv])
                    lines = out.getvalue().splitlines()
                    self.assertEqual(lines[-len(tail):], tail)
                    self.assertEqual(code, 0 if bench is tb else 1)
                    tables.add("\n".join(lines[: -len(tail)]))
        # The summary and graded rows are the report's, whatever the verdict.
        self.assertEqual(len(tables), 1)

    def test_every_cited_formula_is_held_to_the_bench(self):
        """Each ``measure`` entry of each cited bench, changed on its own,
        no longer matches the saved request, and the mismatch names that
        entry (issue #2065): a raw card given a delay, a ``PARAM`` formula or
        an ``expr`` put in brackets."""
        forms = Counter()
        for slug, report_path, _citation in self._cited():
            tb = load_tb(SIM_DIR / slug)
            request = json.loads(report_path.with_suffix(".request.json").read_text())
            rate, _ = run_envelope._slice_of(tb, request, report_path.stem)
            kind = klt.analysis_for(tb, rate)[0]
            tags = run_envelope.spec_row_tags(tb)
            saved = request["measurements"]
            self.assertIsNone(
                klt.measurements_mismatch(saved, klt.envelope_measurements(tb, kind, tags))
            )
            by_name = {entry["name"]: entry for entry in saved}
            for name, formula in tb.measure.items():
                form = "spice" if "spice" in by_name[name] else "expr"
                raw = form == "spice" and "PARAM='" not in by_name[name]["spice"]
                forms["raw" if raw else "PARAM" if form == "spice" else "expr"] += 1
                edited = f"{formula} TD=0" if raw else f"({formula})"
                changed = replace(tb, measure={**tb.measure, name: edited})
                with self.subTest(bench=slug, record=report_path.stem, measurement=name):
                    self.assertEqual(
                        klt.measurements_mismatch(
                            saved, klt.envelope_measurements(changed, kind, tags)
                        ),
                        f"measurement {name!r} differs in {form}",
                    )
        self.assertTrue(all(forms[form] for form in ("raw", "PARAM", "expr")), forms)

    def test_cited_reports_keep_the_manifest_order_and_duplicates(self):
        files = [
            "sim/b/envelopes/2.json",
            "sim/a/envelopes/1.json",
            "sim/b/envelopes/nested/3.json",
            "sim/b/envelopes/1.json",
            "sim/b/envelopes/2.json",
            "sim/bb/envelopes/4.jsno",
        ]
        manifest = {"evidence": {"5.analog": [{"file": file} for file in files]}}
        # Another bench's mistyped citation is that bench's problem.
        self.assertEqual(
            run_envelope.cited_reports(manifest, "b"),
            [Path(files[0]), Path(files[3]), Path(files[4])],
        )
        with self.assertRaisesRegex(klt.EnvelopeError, r"sim/bb/envelopes/4\.jsno"):
            run_envelope.cited_reports(manifest, "bb")

    def test_verify_checks_the_saved_analysis_of_a_whole_grid_report(self):
        """The 61 ns driver-eye report used to pass even when the bench
        stopped at 40 ns or the request had no analysis (issue #2098)."""
        slug = "cml-driver-eye"
        root = make_temp_dir(self)
        manifest = root / run_envelope.MANIFEST
        manifest.parent.mkdir()
        manifest.write_text(json.dumps(self.manifest))
        (report,) = run_envelope.cited_reports(self.manifest, slug)
        for directory in ("testbench", "envelopes"):
            shutil.copytree(SIM_DIR / slug / directory, root / "sim" / slug / directory)

        def verify_both(saved, expected):
            for ids in ([], [report.stem]):
                with (
                    self.subTest(ids=ids, saved=saved, expected=expected),
                    mock.patch.object(run_envelope, "REPO_ROOT", root),
                    mock.patch.object(run_envelope, "SIM_DIR", root / "sim"),
                    # The report names its DUT and fragment by repo path (issue
                    # #2100), so the copies must be at those paths.
                    mock.patch.object(tb_mod, "REPO_ROOT", root),
                    contextlib.redirect_stderr(io.StringIO()) as err,
                ):
                    code, out = run_cli(run_envelope.main, ["verify", slug, *ids])
                    self.assertNotIn("rate slice", out)
                    if saved == expected:
                        self.assertEqual((code, err.getvalue()), (0, ""))
                        self.assertIn("PASS:", out)
                    else:
                        self.assertEqual(code, 2)
                        self.assertNotIn("PASS", out)
                        self.assertEqual(
                            err.getvalue(),
                            f"error: {report.stem}: the saved request's analysis is"
                            f" {json.dumps(saved)}, but {slug} resolves {json.dumps(expected)}\n",
                        )

        request_path = (root / report).with_suffix(".request.json")
        request = json.loads(request_path.read_text())
        saved = request.pop("analysis")
        verify_both(saved, saved)

        # Move both the transient declaration and the analysis line together.
        bench = root / "sim" / slug / "testbench" / "tb.json"
        original = bench.read_text()
        bench.write_text(original.replace("61e-9", "40e-9"))
        verify_both(saved, {"kind": "tran", "args": "10e-12 40e-9 0 20e-12"})

        bench.write_text(original)
        request_path.write_text(json.dumps(request))
        verify_both(None, saved)

    def test_verify_refuses_a_mistyped_citation_instead_of_reading_its_neighbour(self):
        """Issue #1904: each cited report in turn is misspelled in memory --
        renamed ``.jsno``, or given a trailing ``/`` or ``/.`` that ``Path``
        drops. ``verify`` used to grade the real ``.json`` report instead and
        print PASS; it must name the citation as the manifest spells it and
        fail without reading that report, as text or as bytes."""
        manifest_path = REPO / "signoff" / "manifest.json"
        cases = [
            (index, slug, report_path, citation["file"], mistyped)
            for index, (slug, report_path, citation) in enumerate(self._cited())
            for mistyped in (
                citation["file"].removesuffix(".json") + ".jsno",
                citation["file"] + "/",
                citation["file"] + "/.",
            )
        ]
        for index, slug, report_path, file, mistyped in cases:
            manifest = copy.deepcopy(self.manifest)
            manifest["evidence"]["5.analog"][index]["file"] = mistyped
            out, err = io.StringIO(), io.StringIO()
            with (
                self.subTest(citation=mistyped),
                _served_reads({manifest_path: manifest}) as read,
                contextlib.redirect_stdout(out),
                contextlib.redirect_stderr(err),
            ):
                code = run_envelope.main(["verify", slug])
                self.assertIn(manifest_path, read, "the doctored manifest was never read")
                self.assertNotEqual(code, 0)
                self.assertIn(f"citation {mistyped} is not", err.getvalue())
                self.assertNotIn(report_path, read)
                # ``verify`` prints each report it reads by its path.
                self.assertNotIn(file, out.getvalue())
                self.assertNotIn("PASS", out.getvalue())

    def test_cited_envelopes_match_body_pins_and_spec_rows(self):
        for slug, report_path, citation in self._cited():
            report = json.loads(report_path.read_text())

            with self.subTest(bench=slug, citation=citation["file"], check="bench inputs"):
                includes = load_tb(SIM_DIR / slug).direct_includes()
                self.assertEqual(include_problems(report_path.stem, report, includes), [])

            with self.subTest(bench=slug, citation=citation["file"], check="body pin"):
                body_path = report_path.with_suffix(".body.spice")
                self.assertEqual(
                    report["netlist"], {"path": body_path.relative_to(REPO).as_posix(), "scope": "repo"}
                )
                body_hash = "sha256:" + hashlib.sha256(body_path.read_bytes()).hexdigest()
                self.assertEqual(report["provenance"]["input"]["content_hash"], body_hash)
                self.assertEqual(citation["content_hash"], body_hash, "manifest pin")

            with self.subTest(bench=slug, citation=citation["file"], check="spec rows"):
                tagged = {
                    m["spec_row"] for m in report["measurements"] if m.get("spec_row") and m.get("limits")
                }
                self.assertEqual(sorted(citation["rows"]), sorted(tagged))


if __name__ == "__main__":
    unittest.main()
