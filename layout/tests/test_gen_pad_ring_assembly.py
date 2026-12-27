#!/usr/bin/env python3
"""Tests for layout/scripts/gen_pad_ring_assembly.py (issue #149).

Stdlib ``unittest``, no PDK, no ``klt``, no KLayout -- run by ``python3 -m
unittest discover -s layout/tests`` locally and by CI's PDK-free ``test``
job (same convention `test_pad_pitch_fit_study.py` established, issue #143
-- `gen_pad_ring_assembly.py` keeps its own `klayout.db` import optional for
exactly this reason).

**What is worth testing here, and what is not.** The drawn geometry itself
is checked by the strongest tool available: `klt drc --deck gf180mcu`
reports `status: clean` for both the assembly and its `_shorted` twin, and
`klt lvs` reports `status: match` / `status: mismatch` respectively
(`layout/lvs_reports/gf180_tmds_pad_ring_assembly*.lvs.{json,txt}`,
enforced by `check_lvs_signoff.py`). Re-asserting shapes here would
duplicate that weakly.

What DRC/LVS cannot catch is the *arithmetic that decides whether a clamp
structure is drawn at all* -- the row fold (`clamp_rows`) and the
slot-fit/hard-error guard (`_struct_width_um` / `require_fits_pad_pitch`,
scope item 4 of issue #149: "raise a hard error rather than overrunning the
slot if a requested clamp size cannot be folded to fit"). A silently-wrong
fold would produce a tile that is DRC-clean and *still* wrong -- two adjacent
pad structures could overlap, or a structure could overrun its 350 um slot,
in a way no per-shape DRC rule flags. These tests pin that arithmetic, which
has a single definition in `pad_ring_cells.py` that both generators import
rather than copy (issues #242/#262/#350/#445).
"""

from __future__ import annotations

import collections
import contextlib
import io
import json
import re
import sys
import types
import unittest
from math import hypot
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "layout" / "scripts"))

import gen_pad_ring_assembly as gen  # noqa: E402
import gf180_layers as layers  # noqa: E402
import pad_pitch_fit_study as study  # noqa: E402
import pad_ring_cells as cells  # noqa: E402

try:  # gen_pad_v2.py imports klayout.db at module scope
    import gen_pad_v2 as pad  # noqa: E402
except ImportError:  # no klayout in the PDK-free environment
    pad = None

HBM_WINDOW_FINGERS = (111, 222, 334)

LAYOUT = REPO_ROOT / "layout"
CELL = "gf180_tmds_pad_ring_assembly"


class _FakeDb:
    """Just enough of `klayout.db` for `make_drawers`: a box keeps its corners
    in database units and a text its position, as KLayout's own do. The
    drawing helpers reach KLayout only through `gf180_layers.db`, so patching
    that name runs them in CI's KLayout-free job."""

    class DPoint:
        def __init__(self, x, y):
            self.x, self.y = x, y

        def to_itype(self, dbu):
            return _FakeDb.DPoint(round(self.x / dbu), round(self.y / dbu))

    class Box:
        def __init__(self, p0, p1):
            self.left, self.bottom = p0.x, p0.y
            self.right, self.top = p1.x, p1.y

    class DTrans:
        def __init__(self, point):
            self.point = point

    class DText:
        def __init__(self, text, trans):
            self.text, self.trans = text, trans


class _StandInCell:
    """The slice of a KLayout cell the drawers touch -- `layout()` and
    `shapes(layer).insert(shape)` -- keeping every inserted shape per layer,
    in insertion order."""

    def __init__(self):
        self.inserted = collections.defaultdict(list)
        self._layout = types.SimpleNamespace(dbu=layers.DBU)

    def layout(self):
        return self._layout

    def shapes(self, layer):
        return types.SimpleNamespace(insert=self.inserted[layer].append)


def _corners(box):
    return box.left, box.bottom, box.right, box.top


def _centre(box):
    return (box.left + box.right) / 2 * layers.DBU, (box.bottom + box.top) / 2 * layers.DBU


def _d_cards(path: Path) -> dict[str, tuple[str, str, str, dict[str, str]]]:
    """name -> (anode, cathode, model, params) for each D card in a
    reference netlist."""
    cards = {}
    for line in path.read_text().splitlines():
        if not re.match(r"^D\S*\s", line):
            continue
        name, anode, cathode, model, *params = line.split()
        cards[name] = (anode, cathode, model, dict(p.split("=") for p in params))
    return cards


class DR0011ConstantsTest(unittest.TestCase):
    """DR-0011 is ratified. If these change, a decision record changed --
    or something silently relaxed a ratified number to make a fit pass,
    which CLAUDE.md forbids in as many words."""

    def test_pad_pitch_is_the_ratified_350um(self):
        self.assertEqual(gen.PAD_PITCH_UM, 350.0)

    def test_ring_depth_is_the_ratified_75um(self):
        self.assertEqual(gen.RING_DEPTH_UM, 75.0)

    def test_pad_side_and_opening_margin_match_gen_pad_v2(self):
        # gen_pad_v2.py's own numbers -- the geometry design/
        # esd-capacitance-budget.md's #87/#143 sections validated the
        # <=2 pF budget against. Landing it here (#149) means adopting
        # these exactly.
        self.assertEqual(gen.PAD_SIDE, 25.0)
        self.assertEqual(cells.PAD_OPENING_MARGIN, 2.5)
        self.assertGreater(cells.PAD_OPENING_MARGIN, 2.0)  # pad.enclosing.metal5.1 floor

    def test_pad_struct_oy_clears_the_dvdd_strap_band(self):
        # Issue #143's second required change: raised from 25.0 (which put
        # the 25um plate straight through DVDD_BAND) to 30.0.
        self.assertEqual(gen.PAD_STRUCT_OY_UM, 30.0)
        self.assertGreater(gen.PAD_STRUCT_OY_UM, gen.DVDD_BAND[1])


class ClampSizeTest(unittest.TestCase):
    def test_default_clamp_size_matches_gen_pad_v2s_own_as_drawn_array(self):
        # gen_pad_v2.py's own N_FINGERS -- this driver's actual clamp size,
        # not yet the final HBM-qualified one (see module docstring).
        self.assertEqual(gen.N_FINGERS, 20)


class _StubLayout:
    """What `main()` touches on the layout `build()` returns."""

    dbu = layers.DBU

    def __init__(self):
        self.written = []

    def write(self, path):
        self.written.append(path)

    def top_cell(self):
        return types.SimpleNamespace(name="stub", bbox=lambda: types.SimpleNamespace(to_dtype=lambda dbu: "bbox"))


class CandidateClampSizeCliTest(unittest.TestCase):
    """Issue #859: `--n-fingers` draws a clamp-size candidate from the same
    generator. The committed 20-finger streams must not move: the default is
    `N_FINGERS`, and only another size gets its own cell name, so a
    candidate's reports name a top cell no committed report does."""

    def _main(self, argv):
        layout = _StubLayout()
        # The slot measurement needs a real layout; it has its own test.
        with mock.patch.object(gen, "pad_structure_bbox_um", return_value=(0.0, 16.0, 1.0, 17.0)):
            with mock.patch.object(sys, "argv", ["gen_pad_ring_assembly.py", *argv]):
                with mock.patch.object(gen, "build", return_value=layout) as build, contextlib.redirect_stdout(io.StringIO()):
                    gen.main()
        return build.call_args.kwargs, layout

    def test_cli_defaults_to_the_committed_clamp_size(self):
        kwargs, layout = self._main(["-o", "out.gds"])
        self.assertEqual(kwargs["n_fingers"], gen.N_FINGERS)
        self.assertFalse(kwargs["shorted"])
        self.assertEqual(layout.written, ["out.gds"])

    def test_cli_passes_n_fingers_through_to_build(self):
        kwargs, _ = self._main(["-o", "out.gds", "--n-fingers", "222", "--shorted"])
        self.assertEqual(kwargs["n_fingers"], 222)
        self.assertTrue(kwargs["shorted"])

    def test_cli_rejects_a_non_positive_clamp_size(self):
        for bad in ("0", "-3"):
            with self.subTest(n_fingers=bad):
                with self.assertRaises(SystemExit) as raised:
                    self._main(["-o", "out.gds", "--n-fingers", bad])
                self.assertEqual(raised.exception.code, 2)

    def test_cell_name_separates_a_candidate_from_the_committed_streams(self):
        self.assertEqual(gen.cell_name(gen.N_FINGERS), "gf180_tmds_pad_ring_assembly")
        self.assertEqual(gen.cell_name(gen.N_FINGERS, shorted=True), "gf180_tmds_pad_ring_assembly_shorted")
        self.assertEqual(gen.cell_name(222), "gf180_tmds_pad_ring_assembly_n222")
        self.assertEqual(gen.cell_name(222, shorted=True), "gf180_tmds_pad_ring_assembly_n222_shorted")

    @unittest.skipIf(gen.db is None, "drawn geometry needs klayout")
    def test_two_leg_candidate_sits_inside_its_slot(self):
        # Issue #859's pitch check is on the whole two-leg structure, not
        # `require_fits_pad_pitch`'s VSS-leg-only width: the Nwell tap west of
        # the array and the Nwell margin add to it. Both pads are measured.
        layout = gen.build(str(LAYOUT / "gds/cml_driver_core.gds"), n_fingers=222)
        self.assertEqual(layout.top_cell().name, "gf180_tmds_pad_ring_assembly_n222")
        for slot in (0, 1):
            x0, y0, x1, y1 = gen.pad_structure_bbox_um(layout, slot)
            with self.subTest(slot=slot):
                slot_x0 = slot * gen.PAD_PITCH_UM
                self.assertGreaterEqual(x0, slot_x0)
                self.assertLessEqual(x1, slot_x0 + gen.PAD_PITCH_UM)
                # Wider than the one-leg arithmetic, and above the straps.
                self.assertGreater(x1 - x0, gen.require_fits_pad_pitch(222) - 1e-9)
                self.assertGreaterEqual(y0, gen.DVDD_BAND[1])
                self.assertLessEqual(y1, gen.RING_DEPTH_UM)


class ClampRowsTest(unittest.TestCase):
    """The fold's invariants, pinned once (issues #242, #350): `clamp_rows`
    has a single definition in pad_ring_cells.py which both generators
    import, and it is what `build()` actually calls."""

    def test_rejects_empty_clamp(self):
        for bad in (0, -1):
            with self.assertRaises(ValueError):
                gen.clamp_rows(bad)

    def test_small_clamp_is_a_single_row(self):
        self.assertEqual(gen.clamp_rows(20), [20])

    def test_every_row_is_within_the_cap(self):
        for n in (1, 20, 111, 120, 121, 222, 334, 1000):
            rows = gen.clamp_rows(n)
            self.assertTrue(all(r <= gen.MAX_FINGERS_PER_ROW for r in rows), rows)

    def test_fold_conserves_the_finger_count(self):
        """A fold that loses or duplicates fingers would silently mis-size
        the clamp -- the one error DRC cannot see."""
        for n in (1, 19, 20, 111, 120, 121, 222, 334, 1000):
            self.assertEqual(sum(gen.clamp_rows(n)), n)

    def test_fold_uses_the_fewest_rows_possible(self):
        for n in (1, 120, 121, 240, 241, 334):
            expected = -(-n // gen.MAX_FINGERS_PER_ROW)  # ceil division
            self.assertEqual(len(gen.clamp_rows(n)), expected, n)

    def test_fold_is_the_study_s_single_implementation(self):
        """Issues #242/#262/#350/#445: the fold, its constants, the slot-fit
        arithmetic and the ratified DR-0011 slot numbers are imported from
        pad_ring_cells.py, not copied, so they cannot drift apart."""
        self.assertIs(gen.clamp_rows, study.clamp_rows)
        self.assertIs(gen.clamp_rows, cells.clamp_rows)
        for name in ("_draw_ring_strap", "_draw_substrate_tap", "_draw_production_pad"):
            self.assertIs(getattr(gen, name), getattr(cells, name), name)
            self.assertIs(getattr(study, name), getattr(cells, name), name)
        for name in ("_struct_width_um", "require_fits_pad_pitch"):
            self.assertIs(getattr(gen, name), getattr(cells, name), name)
            self.assertIs(getattr(study, name), getattr(cells, name), name)
        self.assertEqual(gen.MAX_FINGERS_PER_ROW, study.MAX_FINGERS_PER_ROW)
        for name in ("PAD_PITCH_UM", "RING_DEPTH_UM", "PAD_STRUCT_OY_UM"):
            self.assertIs(getattr(gen, name), getattr(cells, name), name)
            self.assertIs(getattr(study, name), getattr(cells, name), name)


class SharedClampArrayTest(unittest.TestCase):
    """Issue #413: the folded diode-clamp finger array has one drawing --
    `pad_ring_cells._draw_diode_clamp_array`, parameterised only by the
    implant layer (NPLUS on the VSS-side `diode_nd2ps_06v0` leg, PPLUS on
    the VDD-side `diode_pd2nw_06v0` leg) -- and one array-height formula,
    `_array_height`. The drawn geometry is judged by `klt drc`/`klt lvs` and
    the committed GDS; what those cannot see is a second copy of either
    quietly growing back (the exact hand-maintained drift the consolidation
    removed)."""

    def test_array_drawing_and_height_are_the_single_implementation(self):
        # gen re-exports the array drawing for `_draw_vdd_clamp`'s PPLUS leg;
        # the study reaches it only through `_draw_production_pad`, so its
        # single-source anchor is the height formula both generators use.
        self.assertIs(gen._draw_diode_clamp_array, cells._draw_diode_clamp_array)
        for module in (gen, study):
            self.assertIs(module._array_height, cells._array_height)

    def test_array_height_is_the_bus_limited_row_stack(self):
        # Default bus (0.48 um) is finger-limited: one row is exactly
        # FINGER_DEPTH tall, each further row adds the 1.6 um row pitch.
        self.assertAlmostEqual(cells._array_height([20], gen.DEFAULT_BUS_WIDTH_UM), 1.0)
        self.assertAlmostEqual(cells._array_height([120, 20], gen.DEFAULT_BUS_WIDTH_UM), 2.6)
        # A 4 um gather bus is bus-limited: the row pitch and the final row
        # both follow the bus, not the 1.0 um finger.
        self.assertAlmostEqual(cells._array_height([334], 4.0), 4.0)
        self.assertAlmostEqual(cells._array_height([120, 94], 4.0), 4.0 + 4.6)

    def test_array_height_agrees_with_the_committed_fit_reports(self):
        # fit_report's Metal5-plate y window is derived from the array
        # height; re-deriving it here pins `_array_height` against the
        # committed `pad_pitch_fit_*.fit.json` arithmetic (which
        # CommittedReportsTest separately re-derives against the files).
        for n in (gen.N_FINGERS,) + HBM_WINDOW_FINGERS:
            for w in (gen.DEFAULT_BUS_WIDTH_UM, 4.0):
                plate_y0 = float(study.fit_report(n, bus_width=w)["pad_plate_y_um"][0])
                self.assertAlmostEqual(
                    cells._array_height(gen.clamp_rows(n), w),
                    2.0 * (plate_y0 - gen.PAD_STRUCT_OY_UM) + gen.PAD_SIDE,
                    places=3,
                    msg=f"{n} fingers, {w} um bus",
                )


class SubstrateTapLandingTest(unittest.TestCase):
    """Issue #732: `_draw_substrate_tap` returns the absolute centre of the
    Via1/Via2 stack it drew, and the assembly lands the driver's VSS route on
    that returned point instead of re-deriving it from a second copy of the
    tap's offsets. The two must coincide exactly: two 0.26um cuts 0.25um
    apart merge into one 0.26 x 0.51um via, which via1.width.1's fixed square
    size rejects -- a tap-landing change that reached only one of two copies
    would otherwise surface as a DRC failure at signoff, not here."""

    def _draw_tap(self, ox, oy, via_half=cells.VIA_HALF):
        cell = _StandInCell()
        with mock.patch.object(layers, "db", _FakeDb):
            landing = cells._draw_substrate_tap(cell, lambda spec: spec, ox, oy, "VSS", via_half)
        return landing, cell

    def test_returns_the_absolute_centre_of_the_via_stack_it_drew(self):
        for ox, oy, via_half in ((349.5, 2.0, cells.VIA_HALF), (10.37, 7.91, 0.15)):
            with self.subTest(origin=(ox, oy), via_half=via_half):
                landing, cell = self._draw_tap(ox, oy, via_half)
                self.assertIsInstance(landing, dict, "_draw_substrate_tap returned no landing point")
                for spec in (cells.VIA1, cells.VIA2, cells.METAL2):
                    cx, cy = _centre(cell.inserted[spec][-1])
                    self.assertAlmostEqual(cx, landing["x"], msg=spec)
                    self.assertAlmostEqual(cy, landing["y"], msg=spec)
                (via1,) = cell.inserted[cells.VIA1]
                self.assertAlmostEqual((via1.right - via1.left) * layers.DBU, 2 * via_half)

    def test_via_stack_landed_on_the_returned_point_reproduces_the_tap_s_own_cut(self):
        cell = _StandInCell()
        with mock.patch.object(layers, "db", _FakeDb):
            landing = cells._draw_substrate_tap(cell, lambda spec: spec, 349.5, 2.0, "VSS")
            gen._land_via_stack(cell, lambda spec: spec, landing["x"], landing["y"])
        # Identical database-unit boxes: KLayout merges the two into the one
        # 0.26um square the tap drew, never into a 0.26 x 0.51um cut.
        tap_cut, landed_cut = (_corners(s) for s in cell.inserted[cells.VIA1])
        self.assertEqual(landed_cut, tap_cut)


class HardErrorGuardTest(unittest.TestCase):
    """Scope item 4: raise a hard error rather than silently overrunning the
    slot if a requested clamp size cannot be folded to fit -- DR-0011 is
    ratified, the fold widens (MAX_FINGERS_PER_ROW), never the pitch.

    `MAX_FINGERS_PER_ROW=120` already keeps every point up through the full
    HBM-sizing window inside the 350um pitch (`FitReportTest`,
    test_pad_pitch_fit_study.py), so the guard cannot be exercised through
    `n_fingers` alone at the ratified fold cap -- it is exercised here by
    widening the per-row cap instead, which is exactly the "single row
    overruns the pitch" condition the guard exists to catch.

    Both `build()`s check the pitch *before* their `klayout.db` guard, so the
    `ValueError` is what this KLayout-free run sees; `db` is pinned to None
    so that ordering -- not the environment -- is what the test asserts.
    """

    def setUp(self):
        # The cap lives in pad_ring_cells (issues #242, #262); `clamp_rows`
        # reads it from there, so that is where it must be widened.
        self._orig_max = cells.MAX_FINGERS_PER_ROW

    def tearDown(self):
        cells.MAX_FINGERS_PER_ROW = self._orig_max

    def test_build_raises_value_error_once_a_single_row_is_forced_too_wide(self):
        cells.MAX_FINGERS_PER_ROW = 1000
        with mock.patch.object(gen, "db", None):
            with self.assertRaises(ValueError, msg="gen.build"):
                gen.build("unused.gds", n_fingers=500)
        with mock.patch.object(study, "db", None):
            with self.assertRaises(ValueError, msg="study.build"):
                study.build(n_fingers=500)


class VddClampGeometryTest(unittest.TestCase):
    """Issue #210: the VDD-side `diode_pd2nw_06v0` leg. The drawn geometry is
    judged by `klt drc`/`klt lvs`/`klt erc`; what those cannot see is a
    constant edited to a value that merely stops mattering to them."""

    def test_nwell_stays_clear_of_the_vss_side_array_halos(self):
        # The VSS-side array's Nplus/Dualgate/diode_mk halos reach 0.4 um past
        # its top edge; the VDD array's Nwell starts NWELL_MARGIN_UM below
        # its own first row. The gap must leave real room between them.
        self.assertGreater(gen.VDD_CLAMP_GAP_UM - gen.NWELL_MARGIN_UM, 0.4 + 1.0)

    def test_nwell_tap_sits_left_of_the_array_inside_the_nwell(self):
        self.assertLess(gen.NWELL_TAP_X_UM, 0.0)
        self.assertGreater(gen.NWELL_MARGIN_UM, 0.12)  # nwell.enclosing.comp.1

    def test_vdd_clamp_array_stays_under_the_pad_plate_column(self):
        # The Nwell now also encloses the distributed tap row above the array
        # (issue #851): its top, not the array's, is what must stay under the
        # pad plate column.
        top = (
            gen.PAD_STRUCT_OY_UM
            + gen.VDD_CLAMP_GAP_UM
            + 1.0
            + gen.TAP_ROW_GAP_UM
            + cells.TAP_WIDTH_UM
            + gen.NWELL_MARGIN_UM
        )
        self.assertLess(top, gen.PAD_STRUCT_OY_UM + gen.PAD_SIDE)

    def test_tap_row_gap_clears_the_array_halos(self):
        # The clamp arrays' Dualgate / diode_mk halos reach 0.30 / 0.40 um
        # past the fingers; a tap row any closer would sit under them.
        self.assertGreater(gen.TAP_ROW_GAP_UM, 0.40)

    def test_via_cuts_are_the_fixed_026um_square(self):
        # via*.width.1 is a fixed 0.26 x 0.26 um square at every level.
        self.assertAlmostEqual(cells.VIA_SIZE, 0.26)
        self.assertAlmostEqual(2 * gen.VIA_HALF, 0.26)


class DistributedTapTest(unittest.TestCase):
    """Issue #851: DRM DF.13_MV / DF.14_MV's 15 um tap reach, applied to the
    assembly's two clamp rows. `klt drc --deck gf180mcu` judges the drawn GDS
    at the pinned release (0 violations on both variants); what DRC cannot
    see is the arithmetic that decides how many taps a row gets drifting
    away from the standalone pad's, or a row that quietly stops being drawn
    -- the one-end taps this assembly drew before left 70 fingers beyond the
    reach and were DRC-clean under the deck the reports were graded on."""

    @unittest.skipIf(pad is None, "klayout not installed")
    def test_tap_arithmetic_is_the_single_implementation(self):
        # gen_pad_v2.py's substrate row (issue #422) and the assembly's two
        # rows share one pitch bound and one drawing in pad_ring_cells.py.
        self.assertIs(pad.tap_count, cells.tap_count)
        self.assertIs(pad.tap_positions, cells.tap_positions)
        self.assertIs(pad._draw_tap, cells._draw_tap)
        self.assertIs(gen._draw_tap, cells._draw_tap)
        for name in ("TAP_WIDTH_UM", "TAP_MAX_PITCH_UM"):
            self.assertIs(getattr(pad, name), getattr(cells, name), name)

    def test_snapped_taps_span_the_row_within_the_pitch_limit(self):
        for count in range(1, cells.MAX_FINGERS_PER_ROW + 1):
            span = cells._row_span(count)
            positions = cells.tap_positions(span)
            with self.subTest(fingers=count):
                self.assertEqual(positions[0], 0)
                self.assertAlmostEqual(positions[-1] + cells.TAP_WIDTH_UM, span)
                for pos in positions:
                    self.assertAlmostEqual(pos * 200, round(pos * 200))  # 5 nm grid
                for left, right in zip(positions, positions[1:]):
                    self.assertLessEqual(right - left, cells.TAP_MAX_PITCH_UM + 1e-9)

    def test_one_tap_per_finger_at_the_vertical_reach_limit(self):
        span = cells._row_span(20)
        positions = cells.tap_positions(span, 15)
        self.assertEqual(len(positions), 20)
        for index, pos in enumerate(positions):
            self.assertAlmostEqual(pos, index * cells.FINGER_PITCH)
        with self.assertRaisesRegex(ValueError, "farthest clamp edge"):
            cells.tap_positions(span, 15.005)

    @unittest.skipIf(gen.db is None, "drawn geometry needs klayout")
    def test_drawn_tap_reach_and_bus_clearance_across_the_sizing_window(self):
        for fingers in (gen.N_FINGERS,) + HBM_WINDOW_FINGERS:
            for width in (gen.DEFAULT_BUS_WIDTH_UM, 4.0):
                with self.subTest(fingers=fingers, bus_width=width):
                    layout = gen.build(
                        str(LAYOUT / "gds/cml_driver_core.gds"), n_fingers=fingers, bus_width=width
                    )
                    self._check_drawn_clamps(layout, fingers)

    def _check_drawn_clamps(self, layout, count):
        # Inspect the west pad above the supply straps. Its Nwell separates
        # the two clamp legs. All coordinates below are drawn GDS units (nm).
        def boxes(spec):
            shapes = layout.top_cell().shapes(layout.layer(*spec))
            return [
                s.box for s in shapes.each()
                if s.is_box() and s.box.right < 350_000 and s.box.bottom > 16_000
            ]

        (well,) = boxes(layers.NWELL)
        metal = boxes(layers.METAL1)
        for inside in (False, True):
            comp = [b for b in boxes(layers.COMP) if well.contains(b.center()) == inside]
            fingers = [b for b in comp if (b.width(), b.height()) == (2000, 1000)]
            taps = sorted((b for b in comp if (b.width(), b.height()) == (2000, 2000)), key=lambda b: b.left)
            self.assertEqual(len(fingers), count)
            self.assertEqual(taps[0].left, min(b.left for b in fingers))
            self.assertEqual(taps[-1].right, max(b.right for b in fingers))
            for tap in taps:
                self.assertTrue(all(coord % 5 == 0 for coord in _corners(tap)), tap)

            # Bound every point across the folded array by its widest gap
            # between tap edges and its farthest finger edge in y.
            dx = max(b.left - a.right for a, b in zip(taps, taps[1:])) / 2
            dy = max(max(taps[0].bottom - b.bottom, b.top - taps[0].top) for b in fingers)
            self.assertLessEqual(hypot(dx, dy), 15_000)

            # The horizontal gather bus is centred on each row of contacts.
            # Measure from its metal edge to the actual supply bar edge.
            bar = max((b for b in metal if b.center().y == taps[0].center().y), key=lambda b: b.width())
            for row_y in {b.center().y for b in fingers}:
                bus = max((b for b in metal if b.center().y == row_y), key=lambda b: b.width())
                self.assertGreaterEqual(max(bar.bottom - bus.top, bus.bottom - bar.top), 230)

    def test_committed_clamp_rows_get_three_taps_each(self):
        self.assertEqual(cells.tap_count(cells._row_span(gen.N_FINGERS)), 3)

    def _um(self, box):
        l, b, r, t = _corners(box)
        return l * layers.DBU, b * layers.DBU, r * layers.DBU, t * layers.DBU

    def test_draw_tap_is_a_contacted_implanted_comp_square_labelled_on_metal1(self):
        cell = _StandInCell()
        with mock.patch.object(layers, "db", _FakeDb):
            cells._draw_tap(cell, lambda spec: spec, 10.0, 20.0, cells.PPLUS, "VSS")
        (comp,) = cell.inserted[cells.COMP]
        l, b, r, t = self._um(comp)
        self.assertAlmostEqual((r - l, t - b), (cells.TAP_WIDTH_UM, cells.TAP_WIDTH_UM))
        self.assertAlmostEqual((l + r) / 2, 10.0)
        self.assertAlmostEqual((b + t) / 2, 20.0)
        for spec, pad in ((cells.PPLUS, cells.TAP_IMPLANT_MARGIN_UM), (cells.METAL1, cells.TAP_M1_HALF_UM)):
            (shape,) = cell.inserted[spec]
            l, b, r, t = self._um(shape)
            self.assertAlmostEqual(r - l, 2 * pad + (cells.TAP_WIDTH_UM if spec == cells.PPLUS else 0.0))
        (contact,) = cell.inserted[cells.CONTACT]
        l, b, r, t = self._um(contact)
        self.assertAlmostEqual(r - l, layers.CONTACT_SIZE)
        (text,) = cell.inserted[cells.METAL1_LABEL]
        self.assertEqual(text.text, "VSS")

    def test_vdd_clamp_draws_a_distributed_nwell_tap_row_inside_its_nwell(self):
        cell = _StandInCell()
        oy = 38.0
        with mock.patch.object(layers, "db", _FakeDb):
            gen._draw_vdd_clamp(cell, lambda spec: spec, 100.0, oy, "VDD", gen.N_FINGERS)
        span = cells._row_span(gen.N_FINGERS)
        # One Nplus halo for the west tap, one per distributed tap.
        self.assertEqual(len(cell.inserted[cells.NPLUS]), 1 + cells.tap_count(span))
        for pos in cells.tap_positions(span):
            cx = 100.0 + pos + cells.TAP_WIDTH_UM / 2
            self.assertTrue(
                any(abs(c[0] - cx) < 1e-9 for c in map(_centre, cell.inserted[cells.METAL1])),
                f"no contacted Metal1 square at x={cx}",
            )
        (nwell,) = cell.inserted[layers.NWELL]
        _, _, _, top = self._um(nwell)
        tap_row_top = oy + 1.0 + gen.TAP_ROW_GAP_UM + cells.TAP_WIDTH_UM
        self.assertAlmostEqual(top, tap_row_top + gen.NWELL_MARGIN_UM)


class VddReferenceAndSpecTest(unittest.TestCase):
    """The reference netlists and ERC specs carry VDD for real, and the VDD
    assertion was neither dropped nor weakened (the owner's ruling on #210)."""

    def test_reference_has_a_vdd_port_and_pd2nw_cards(self):
        for suffix in ("", "_shorted"):
            ref = LAYOUT / "lvs" / f"{CELL}{suffix}.ref.spice"
            subckt = next(
                line for line in ref.read_text().splitlines() if line.startswith(".SUBCKT")
            )
            self.assertIn(" VDD", subckt, ref.name)
            cards = _d_cards(ref)
            pd = {n: c for n, c in cards.items() if c[2] == "diode_pd2nw_06v0"}
            self.assertEqual(
                sorted((c[0], c[1]) for c in pd.values()),
                [("OUTN", "VDD"), ("OUTP", "VDD")],
                f"{ref.name}: anode = protected output, cathode = VDD",
            )

    def test_vdd_leg_matches_the_vss_leg_area_and_perimeter(self):
        cards = _d_cards(LAYOUT / "lvs" / f"{CELL}.ref.spice")
        params = {c[2]: c[3] for c in cards.values()}
        self.assertEqual(params["diode_pd2nw_06v0"], params["diode_nd2ps_06v0"])

    def test_supply_spec_keeps_vdd_and_ties_the_nwell_to_it(self):
        for name in ("", ".negctl-short", ".negctl-tie"):
            spec = json.loads((LAYOUT / f"erc-supply-spec.pad-ring{name}.json").read_text())
            self.assertIn({"name": "VDD", "kind": "supply"}, spec["nets"], name)
            ties = {t["name"]: t for t in spec["ties"]}
            self.assertEqual(ties["nwell_vdd_tap"]["net"], "VDD", name)
            self.assertEqual(ties["nwell_vdd_tap"]["well_layer"], "21/0", name)

    def test_vdd_negative_control_points_the_nwell_tie_at_a_signal_net(self):
        spec = json.loads(
            (LAYOUT / "erc-supply-spec.pad-ring.negctl-vdd-tie.json").read_text()
        )
        ties = {t["name"]: t for t in spec["ties"]}
        self.assertEqual(ties["nwell_vdd_tap"]["net"], "OUTP")
        self.assertEqual(ties["substrate_vss_tap"]["net"], "VSS")

    def test_committed_erc_reports(self):
        reports = LAYOUT / "erc_reports"
        pos = json.loads((reports / f"{CELL}.erc.json").read_text())
        self.assertEqual(pos["erc_finding_count"], 0)
        nets = {n["name"]: n for n in pos["nets"]}
        self.assertEqual(nets["VDD"]["matched_islands"], 1)
        self.assertEqual(nets["VDD"]["expected_islands"], 1)
        self.assertEqual(pos["erc_coverage"]["skipped"], [])
        self.assertIn('erc.missing_tie:["nwell_vdd_tap"]', pos["erc_coverage"]["checked"])
        neg = json.loads((reports / f"{CELL}.negctl_vdd_tie.erc.json").read_text())
        self.assertTrue(neg["erc_findings"])
        self.assertTrue(all(f["rule"] == "erc.missing_tie" for f in neg["erc_findings"]))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
