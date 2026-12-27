#!/usr/bin/env python3
"""Assemble a single block-level layout: `cml_driver_core` (issue #22) plus a
drawn ESD/pad-ring structure for its two differential outputs (issue #86,
T1 item 2 analog).

`layout/README.md`'s "not the final TMDS driver pad" / "ESD/pad-ring
integration is explicitly out of scope" disclosures (issues #2 / #22) mark
exactly the gap this script closes for a first concrete increment: it
combines the CML driver core (imported as a flattened GDS instance) with two
integrated, diode-clamped bond pads -- one per differential output (OUTP,
OUTN) -- laid out at DR-0011's ratified 350 um pad pitch, plus the physical
structures DR-0011 flagged as **not yet exercised by any committed cell**:

- **DVDD/DVSS ring continuity** through Metal3/Metal4/Metal5 straps, drawn
  continuously across the full two-pad span (not stopping at each pad's own
  footprint) and via-stitched at intervals so the three metal levels form one
  electrically continuous conductor per net -- the requirement DR-0011 states
  neither `gf180_tmds_pad_min` nor its own diode draft exercises.
- **A substrate tap on a real net**: an explicit Pplus/Comp region outside
  every Nwell, contacted and wired into the DVSS strap. Per
  `klayout_tools/decks/gf180mcu.py`'s issue-#1084 derivation (`tap_pplus`),
  this is exactly the mechanism that ties the deck's synthesized `vsubs`
  global to a real, drawn net -- resolving the `device.body_unverified`-class
  warning DR-0011 flags as open for the eventual driver-integrated pad. Since
  issue #851 each VSS-side clamp row also carries a distributed row of Pplus
  substrate taps (`TAP_ROW_GAP_UM` below it) and each VDD-side row a
  distributed row of Nwell taps above it, each row one Metal1 bar landed on
  its supply strap the same way, so no clamp finger lies beyond DRM
  DF.13_MV / DF.14_MV's 15 um tap reach -- the one-end taps this assembly
  drew before left 70 fingers beyond it under the pinned deck.
- **A production 25x25 um bond pad per output** (issue #149, folding in
  issue #143's fit study), not a DRC-legal-but-not-a-production-target
  placeholder: a 25x25 um Metal5 plate with a 20x20 um opening (2.5 um
  `pad.enclosing.metal5.1`-clearing margin) and a folded multi-finger
  `diode_nd2ps_06v0` clamp array, exactly `gen_pad_v2.py`'s own geometry
  (issue #87) -- see `_draw_production_pad` below, ported from
  `pad_pitch_fit_study.py`'s already-DRC-clean reference implementation
  (issue #143).

**Scope, deliberately bounded** (see the issue's own decomposition
guardrail -- "this issue's job is to get the assembly started ... not to
guarantee it finishes in one PR"):

- Two pads only (this driver's own OUTP/OUTN), not a full multi-lane TMDS
  ring (3 data lanes + clock, each needing its own differential pair) --
  that is a follow-up increment once this pattern is proven.
- Clamp topology is DR-0011's dual-diode pair per output: `diode_nd2ps_06v0`
  (pad-to-substrate/VSS, `gen_pad_v2.py`'s own DRC/LVS-clean multi-finger
  array geometry, issue #87/#143, translated and relabelled per pad) and the
  symmetric `diode_pd2nw_06v0` VDD-side leg (issue #210): the same folded
  finger array drawn as Pplus/Dualgate/diode_mk Comp inside its own Nwell
  above the first array, anode on the pad net, plus an Nplus Nwell tap that
  carries the Nwell (the cathode) to the DVDD strap through Metal1/Metal2/
  via2. The strap is labelled `VDD` at those taps. The driver itself still
  has no VDD pin (`cml_driver_core` is an NMOS-only differential pair + tail
  source, per `design/netlist/cml_driver.spice`), so VDD is carried by the
  ring clamps and the Nwell tap only.
- INP/INN/IBIAS (driver inputs, off-chip from a digital/bias source) are not
  routed to pads here -- out of scope for the *output* pad-ring integration
  this issue targets.
- Clamp size is `N_FINGERS` (20 fingers, `gf180_tmds_pad_v2`'s own as-drawn
  array) -- a representative, DRC/LVS-provable size, not yet the final
  HBM-qualified one (`design/esd-capacitance-budget.md` Sec.2a/9.6). The
  row-fold this module ports from `pad_pitch_fit_study.py`
  (`clamp_rows`/`_draw_production_pad`) means a future larger clamp is a
  constant change here, not a redesign -- issue #143 already checked the
  whole HBM-sizing window folds inside DR-0011's ratified 350 um pitch.
  Since issue #859 `--n-fingers` draws any such size as a separate
  `_n<fingers>` candidate, both legs per pad, under its own cell name, and
  prints each slot's whole two-leg extent; the committed default stays 20.

Layer numbers and DRC thresholds are taken from `klt`'s own curated gf180mcu
deck (`klayout_tools/decks/gf180mcu.py`), not assumed -- see DR-0011 and
this module's own inline citations.
"""

from __future__ import annotations

import argparse

from pad_ring_cells import (  # single source (issues #242, #262, #350, #413, #445)
    CONTACT_SIZE,
    DEFAULT_BUS_WIDTH_UM,
    DVDD_BAND,
    DVSS_BAND,
    FINGER_DEPTH,
    MAX_FINGERS_PER_ROW,
    PAD_PITCH_UM,
    PAD_SIDE,
    PAD_STRUCT_OY_UM,
    RING_DEPTH_UM,
    TAP_M1_HALF_UM,
    TAP_WIDTH_UM,
    VIA_HALF,
    _array_height,
    _draw_diode_clamp_array,
    _draw_production_pad,
    _draw_ring_strap,
    _draw_substrate_tap,
    _draw_tap,
    _row_pitch,
    _row_span,
    _struct_width_um,
    clamp_rows,
    require_fits_pad_pitch,
    tap_positions,
)

try:  # pragma: no cover -- exercised by whichever environment is present
    import klayout.db as db
except ModuleNotFoundError:  # pragma: no cover
    # The pure arithmetic this module imports (`clamp_rows`,
    # `_struct_width_um`, `require_fits_pad_pitch`) is stdlib and
    # unit-tested in layout/tests/, which runs in CI's deliberately
    # PDK-free, KLayout-free job (same convention `pad_pitch_fit_study.py`
    # established, issue #143). Only `build()` needs klayout.db, and it says
    # so with a clean error rather than an import traceback.
    db = None

# ---------------------------------------------------------------------------
# gf180mcu GDS layer/datatype pairs (klayout_tools/decks/gf180mcu.py
# EXTRACTION_DECK/DECK and the installed PDK's own layers_def.py).
# ---------------------------------------------------------------------------
from gf180_layers import (  # shared layer table (issue #255)
    COMP,
    CONTACT,
    DBU,
    METAL1,
    METAL1_LABEL,
    METAL2,
    NPLUS,
    NWELL,
    PPLUS,
    VIA1,
    VIA2,
    _box,
    layer_cache,
    make_drawers,
)


# The DR-0011 slot constants (PAD_PITCH_UM, RING_DEPTH_UM, PAD_STRUCT_OY_UM)
# and the shared pad/strap constants (DVSS_BAND, DVDD_BAND,
# STRAP_STITCH_PITCH_UM, PAD_SIDE, PAD_OPENING_MARGIN, PAD_VIA_GAP_UM,
# FINGER_*, ROW_GAP_UM, DEFAULT_BUS_WIDTH_UM, MAX_FINGERS_PER_ROW), the fold
# arithmetic (`clamp_rows`, `_row_span`, `_row_pitch`, `_array_height`), the
# slot-fit arithmetic built on it (`_struct_width_um`,
# `require_fits_pad_pitch`) and the strap / substrate-tap / clamp-array /
# production-pad drawing helpers have one definition, in pad_ring_cells.py
# (issues #262, #350, #413, #445; the fold itself was
# pad_pitch_fit_study.py's, issue #143/#242), shared with
# pad_pitch_fit_study.py and imported at the top of this module.

# This driver's own as-drawn clamp size -- gf180_tmds_pad_v2's own 20-finger
# array (issue #87), not yet the final HBM-qualified size
# (design/esd-capacitance-budget.md Sec.2a/9.6 -- literature-bounded, still
# open). `clamp_rows` below folds any larger future size into rows, so
# raising this later is a constant change, not a redesign.
N_FINGERS = 20

# VDD-side clamp (`diode_pd2nw_06v0`, DR-0011's symmetric P-clamp-toward-VDD
# leg): the second finger array of each pad sits this far above the first
# array's top edge. Wide enough that the Nwell (NWELL_MARGIN_UM past the
# Pplus fingers) clears the VSS-side N+ diode's Nplus/Dualgate/diode_mk
# halos with room to spare.
VDD_CLAMP_GAP_UM = 7.0
NWELL_MARGIN_UM = 0.7  # Nwell overlap of the Pplus fingers (clears NW enclosure)
# x of the Nwell tap's Comp, left of the VDD clamp array. Far enough that the
# tap's Nplus clears the array's Pplus/diode_mk, near enough to stay in the
# same Nwell island.
NWELL_TAP_X_UM = -3.4

# Distributed taps along each clamp row (issue #851). DRM DF.13_MV / DF.14_MV
# (`comp.tap_distance.nwell.mv.1` / `.psub.mv.1`) need every MV clamp finger
# within 15 um of a tap; the one-end Nwell tap and the assembly's single
# substrate tap left 30 VDD-side and all 40 VSS-side fingers beyond it under
# the pinned deck (`layout/drc-deck-drift-assembly.md`). Each leg now gets a
# `pad_ring_cells.tap_positions` row of taps this far clear of its fingers:
# a Pplus substrate row below the VSS-side `diode_nd2ps_06v0` array, and an
# Nplus row above the VDD-side `diode_pd2nw_06v0` array inside the same
# Nwell -- the remedy `gen_pad_v2.py` applies to the standalone pad (#422).
TAP_ROW_GAP_UM = 1.0

# Top-cell name of the committed assembly. A clamp-size candidate drawn with
# `--n-fingers` (issue #859) takes an `_n<fingers>` suffix, so its reports
# name a top cell no committed report does.
CELL_NAME = "gf180_tmds_pad_ring_assembly"


def cell_name(n_fingers: int, shorted: bool = False) -> str:
    """Top-cell name for a clamp size: the committed name at `N_FINGERS`,
    `CELL_NAME_n<fingers>` for any other size."""
    size = "" if n_fingers == N_FINGERS else f"_n{n_fingers}"
    return f"{CELL_NAME}{size}{'_shorted' if shorted else ''}"


def pad_structure_bbox_um(layout: db.Layout, slot: int) -> tuple[float, float, float, float]:
    """Bounding box, in um, of one slot's whole two-leg pad structure in the
    flattened `build()` output -- the extent DR-0011's slot has to hold.

    It is every shape that overlaps the slot's PAD_PITCH_UM span in x and
    starts at or above the supply straps (`DVDD_BAND`'s top edge): both
    clamp arrays with their implants and markers, the contacts, the Metal1
    gather buses and spines, the two tap rows and their bars, the Nwell and
    its landing tap, the via stack, and the Metal5 plate and opening. The
    ring straps and their stitches, the routes landing on them and the
    driver below y = 0 all start lower and are left out. Overlap, not
    containment, decides membership, so a structure that overruns its slot
    is measured doing so rather than dropped from the measurement.
    """
    top = layout.top_cell()
    dbu = layout.dbu
    x_lo, x_hi = slot * PAD_PITCH_UM, (slot + 1) * PAD_PITCH_UM
    y_lo = DVDD_BAND[1]
    bbox = None
    for layer in layout.layer_indexes():
        for shape in top.shapes(layer).each():
            if not shape.is_box():
                continue
            box = shape.box
            if box.right * dbu <= x_lo or box.left * dbu >= x_hi or box.bottom * dbu < y_lo:
                continue
            bbox = box if bbox is None else bbox + box
    if bbox is None:  # pragma: no cover - every slot build() draws has one
        raise ValueError(f"slot {slot} holds no pad structure above the supply straps")
    return (bbox.left * dbu, bbox.bottom * dbu, bbox.right * dbu, bbox.top * dbu)


def _draw_vdd_clamp(
    top,
    L,
    ox: float,
    oy: float,
    net_name: str,
    n_fingers: int = N_FINGERS,
    bus_width: float = DEFAULT_BUS_WIDTH_UM,
) -> dict[str, float]:
    """Draw one pad's VDD-side clamp: a folded `diode_pd2nw_06v0` finger
    array (Pplus/Dualgate/diode_mk Comp inside an Nwell -- anode = the pad
    net, cathode = the Nwell), plus an Nplus Nwell tap row that carries the
    Nwell (the diode cathode) to VDD: one landing tap west of the array and a
    distributed row above it (issue #851, DF.13_MV's reach), joined by one
    Metal1 bar. The array itself is `pad_ring_cells._draw_diode_clamp_array`
    with PPLUS (issue #413): the same finger geometry and row fold as the
    VSS-side `_draw_production_pad` array by construction, so both legs
    present the same area/periphery (`A=40P P=120U` at 20 fingers) to
    `klt extract`.

    (ox, oy) is the array's own origin; the anode's Metal1 gather bus runs
    out to x = via_cx (this pad's cathode-spine column, `_draw_production_pad`
    at the same ox) so the caller can tie it to the pad net with a vertical
    Metal1 spine. Returns the absolute (x, y) of the landing tap's Metal2
    landing, for the caller to route down to the DVDD strap.
    """

    _, rect, label = make_drawers(top.layout(), top, origin=(ox, oy), L=L)

    m = _draw_diode_clamp_array(top, L, ox, oy, PPLUS, n_fingers, bus_width)
    array_x1 = m["array_x1"]
    array_y1 = m["array_y1"]
    via_cx = m["via_cx"]
    bus_cy = m["bus_cy"]

    # Nwell tap row above the array (issue #851): a 1x1 um Nplus landing tap
    # west of the array -- no Dualgate / diode_mk, a plain well tie, not a
    # diode terminal -- and a distributed row of Nplus taps above the
    # fingers, so no Pplus finger lies beyond DF.13_MV's 15 um reach of an
    # Nplus tap. One Metal1 bar joins the row: `klt erc` wants `VDD` to be a
    # single electrical island, so a label alone is not a tie here (it is on
    # the standalone pad, whose `VSS` is no declared supply).
    tap_cy = array_y1 + TAP_ROW_GAP_UM + TAP_WIDTH_UM / 2
    margin = 0.16
    tap_x0 = NWELL_TAP_X_UM
    tap_x1 = tap_x0 + 1.0
    rect(COMP, tap_x0, tap_cy - 0.5, tap_x1, tap_cy + 0.5)
    rect(NPLUS, tap_x0 - margin, tap_cy - 0.5 - margin, tap_x1 + margin, tap_cy + 0.5 + margin)
    tcx = (tap_x0 + tap_x1) / 2
    rect(CONTACT, tcx - CONTACT_SIZE / 2, tap_cy - CONTACT_SIZE / 2, tcx + CONTACT_SIZE / 2, tap_cy + CONTACT_SIZE / 2)
    m1_half = 0.35
    label(METAL1_LABEL, net_name, tcx, tap_cy)

    # The lowest finger edge is at y=0, even when the rows fold upward.
    positions = tap_positions(array_x1, tap_cy - TAP_WIDTH_UM / 2)
    for pos in positions:
        _draw_tap(top, L, ox + pos + TAP_WIDTH_UM / 2, oy + tap_cy, NPLUS, net_name)
    rect(METAL1, tcx - m1_half, tap_cy - m1_half, positions[-1] + TAP_WIDTH_UM / 2 + TAP_M1_HALF_UM, tap_cy + m1_half)

    # One Nwell over the tap row and every Pplus finger.
    rect(
        NWELL,
        tap_x0 - NWELL_MARGIN_UM,
        -NWELL_MARGIN_UM,
        array_x1 + NWELL_MARGIN_UM,
        tap_cy + TAP_WIDTH_UM / 2 + NWELL_MARGIN_UM,
    )

    # Via1 + Metal2 landing on the tap's Metal1 pad; the caller runs Metal2
    # from here down to the DVDD strap.
    via_half = VIA_HALF
    rect(VIA1, tcx - via_half, tap_cy - via_half, tcx + via_half, tap_cy + via_half)
    rect(METAL2, tcx - m1_half, tap_cy - m1_half, tcx + m1_half, tap_cy + m1_half)
    return {"x": ox + tcx, "y": oy + tap_cy, "spine_x": ox + via_cx, "bus_y": oy + bus_cy}


def _route(top, L, waypoints: list[tuple[float, float]], width: float, metal_spec) -> None:
    """Draw a Manhattan metal path through `waypoints` (each consecutive
    pair sharing one coordinate) on a single metal layer.

    Every segment is over-extended by `width / 2` at *both* ends (not just
    squared off at its own two endpoints). Without this, a corner waypoint
    sits exactly on the centreline of the perpendicular segment meeting it
    there, so the two rectangles overlap over only half the trace width at
    the joint -- a sub-minimum-width sliver `metal2.width.1` (and the
    equivalent rule on any other metal level) correctly flags. Over-
    extending guarantees a full-width square overlap at every corner, and a
    harmless small overshoot into whatever via/pad landing sits at each
    path's true start/end.
    """

    def rect(x0, y0, x1, y1):
        top.shapes(L(metal_spec)).insert(_box(top.layout(), x0, y0, x1, y1))

    half = width / 2
    for (x0, y0), (x1, y1) in zip(waypoints, waypoints[1:]):
        if x0 == x1:
            rect(x0 - half, min(y0, y1) - half, x1 + half, max(y0, y1) + half)
        elif y0 == y1:
            rect(min(x0, x1) - half, y0 - half, max(x0, x1) + half, y1 + half)
        else:
            raise ValueError(f"non-Manhattan segment: ({x0},{y0}) -> ({x1},{y1})")


def _land_via_stack(top, L, x: float, y: float, size: float = 0.4) -> None:
    """Drop a Metal1<->Metal2 via1 stack at (x, y): a small Metal1 pad (to
    overlap whatever net already occupies that point -- a driver pin, or a
    pad's own cathode landing) plus Metal2 pad and the via1 cut joining
    them, so a Metal2 router segment can pick up an M1-level net."""

    def rect(spec, x0, y0, x1, y1):
        top.shapes(L(spec)).insert(_box(top.layout(), x0, y0, x1, y1))

    half = size / 2
    rect(METAL1, x - half, y - half, x + half, y + half)
    rect(METAL2, x - half, y - half, x + half, y + half)
    via_half = VIA_HALF
    rect(VIA1, x - via_half, y - via_half, x + via_half, y + via_half)


def build(
    driver_gds: str,
    shorted: bool = False,
    n_fingers: int = N_FINGERS,
    bus_width: float = DEFAULT_BUS_WIDTH_UM,
) -> db.Layout:
    # Scope item 4: centre each pad structure in its own PAD_PITCH_UM slot,
    # and raise a hard error rather than silently overrunning the slot if the
    # requested clamp size cannot be folded to fit -- DR-0011 is ratified,
    # the fold widens (MAX_FINGERS_PER_ROW), never the pitch. Checked before
    # the klayout.db guard, as pad_pitch_fit_study.build() does, so the
    # pitch error is the one raised even where klayout.db is absent.
    struct_width = require_fits_pad_pitch(n_fingers)

    if db is None:  # pragma: no cover -- environment-dependent
        raise RuntimeError(
            "drawing this assembly needs the `klayout` PyPI package (klayout.db); "
            "the pure fold/fit arithmetic (clamp_rows, _struct_width_um) needs no "
            "such thing and is exercised directly by layout/tests/"
        )

    layout = db.Layout()
    layout.dbu = DBU
    top = layout.create_cell(cell_name(n_fingers, shorted))

    L = layer_cache(layout)

    # -- Import the driver core as a flattened instance --------------------
    # `Layout.read` merges the source GDS's cells directly into the
    # destination `Layout` object (no name collisions here, so no
    # auto-renaming); the driver's own dbu (0.001, checked against every
    # other GDS this repo commits) must match this layout's for the imported
    # coordinates below to be correct without an extra rescale.
    if layout.dbu != DBU:  # pragma: no cover - defensive, DBU is a constant
        raise RuntimeError("layout dbu changed out from under this import")
    layout.read(driver_gds)  # merges the source cells into `layout` in place
    driver_top_index = layout.cell_by_name("cml_driver_core")
    driver_top = layout.cell(driver_top_index)

    # Locate OUTP/OUTN/VSS pin coordinates from the driver's own Metal1
    # label layer (34/10) -- the same convention gen_cml_driver_core.py's
    # `klt gen-compose` output and gen_pad_min.py/gen_pad_diode_draft.py's
    # hand-drawn labels both already use.
    label_layer = L(METAL1_LABEL)
    pins: dict[str, tuple[float, float]] = {}
    for shape in driver_top.shapes(label_layer).each():
        if shape.is_text():
            t = shape.text
            pins[t.string] = (t.x * layout.dbu, t.y * layout.dbu)
    for required in ("OUTP", "OUTN", "VSS"):
        if required not in pins:
            raise RuntimeError(f"driver GDS {driver_gds!r} has no {required!r} pin label")

    # Place the driver below the ring, x-centred under the OUTP/OUTN pad
    # gap so both output routes run roughly symmetric distances.
    driver_bbox = driver_top.bbox().to_dtype(layout.dbu)
    pad0_cx = PAD_PITCH_UM / 2
    pad1_cx = PAD_PITCH_UM * 1.5
    gap_cx = (pad0_cx + pad1_cx) / 2
    driver_local_cx = (driver_bbox.left + driver_bbox.right) / 2
    tx = gap_cx - driver_local_cx
    ty = -30.0  # comfortably below the ring's y=0 edge, room for routing jogs

    top.insert(db.CellInstArray(driver_top_index, db.Trans(db.DVector(tx, ty).to_itype(layout.dbu))))

    outp_x, outp_y = pins["OUTP"][0] + tx, pins["OUTP"][1] + ty
    outn_x, outn_y = pins["OUTN"][0] + tx, pins["OUTN"][1] + ty
    vss_x, vss_y = pins["VSS"][0] + tx, pins["VSS"][1] + ty

    # -- Ring supply straps (DR-0011 ring continuity) -----------------------
    total_width = 2 * PAD_PITCH_UM
    _draw_ring_strap(top, L, 0.0, total_width, *DVSS_BAND)
    _draw_ring_strap(top, L, 0.0, total_width, *DVDD_BAND)

    # -- Substrate tap, tied into the DVSS strap at the pad-pair gap -------
    tap_x = PAD_PITCH_UM - 0.5
    tap_y = DVSS_BAND[0]
    tap_land = _draw_substrate_tap(top, L, tap_x, tap_y, "VSS")

    # -- Two diode-clamped pads: OUTP (west slot), OUTN (east slot) --------
    # Each structure is centred in its own PAD_PITCH_UM slot (scope item 4)
    # rather than offset by the pre-#149 placeholder's fixed 0.5um, which was
    # fine for a 6.6um plate and is not for a struct_width-um one.
    pad0 = _draw_production_pad(top, L, pad0_cx - struct_width / 2, PAD_STRUCT_OY_UM, "OUTP", n_fingers, bus_width)
    pad1 = _draw_production_pad(top, L, pad1_cx - struct_width / 2, PAD_STRUCT_OY_UM, "OUTN", n_fingers, bus_width)

    # -- Distributed substrate taps along each VSS-side clamp row -----------
    # DF.14_MV's 15 um reach, the VSS-side counterpart of the Nwell row in
    # `_draw_vdd_clamp` (issue #851): the pad-pair-gap tap above left all 40
    # fingers beyond it. A Pplus row TAP_ROW_GAP_UM below each array, joined
    # by one Metal1 bar and landed on the first tap; the bar reaches the DVSS
    # strap's Metal3 through via1 / Metal2 / via2 exactly as the gap tap and
    # the Nwell taps do, so `VSS` stays one electrical island for `klt erc`.
    # The landing sits on the row's first tap, clear of both Metal2 columns
    # beside it: the Nwell tap's route 3 um west and the driver's output
    # route 25 um east.
    rows = clamp_rows(n_fingers)
    bus_bottom = pad0["y"] - bus_width / 2
    tap_top = min(PAD_STRUCT_OY_UM, bus_bottom) - TAP_ROW_GAP_UM
    psub_tap_cy = tap_top - TAP_WIDTH_UM / 2
    last_finger_top = PAD_STRUCT_OY_UM + (len(rows) - 1) * _row_pitch(bus_width) + FINGER_DEPTH
    positions = tap_positions(_row_span(max(rows)), last_finger_top - tap_top)
    dvss_cy = (DVSS_BAND[0] + DVSS_BAND[1]) / 2
    for slot_cx in (pad0_cx, pad1_cx):
        row_x0 = slot_cx - struct_width / 2
        for pos in positions:
            _draw_tap(top, L, row_x0 + pos + TAP_WIDTH_UM / 2, psub_tap_cy, PPLUS, "VSS")
        land_cx = row_x0 + positions[0] + TAP_WIDTH_UM / 2
        bar_x1 = row_x0 + positions[-1] + TAP_WIDTH_UM / 2 + TAP_M1_HALF_UM
        m1_half = 0.35
        top.shapes(L(METAL1)).insert(
            _box(top.layout(), land_cx - m1_half, psub_tap_cy - m1_half, bar_x1, psub_tap_cy + m1_half)
        )
        top.shapes(L(VIA1)).insert(
            _box(top.layout(), land_cx - VIA_HALF, psub_tap_cy - VIA_HALF, land_cx + VIA_HALF, psub_tap_cy + VIA_HALF)
        )
        top.shapes(L(METAL2)).insert(
            _box(top.layout(), land_cx - m1_half, psub_tap_cy - m1_half, land_cx + m1_half, psub_tap_cy + m1_half)
        )
        _route(top, L, [(land_cx, psub_tap_cy), (land_cx, dvss_cy)], 0.7, METAL2)
        top.shapes(L(VIA2)).insert(
            _box(top.layout(), land_cx - VIA_HALF, dvss_cy - VIA_HALF, land_cx + VIA_HALF, dvss_cy + VIA_HALF)
        )

    # -- VDD-side clamp per pad: pd2nw array + Nwell tap -> DVDD strap ------
    # (DR-0011's symmetric P-clamp-toward-VDD leg, issue #210.) Each array
    # sits above its pad's VSS-side array; a Metal1 spine ties its anode bus
    # to the pad net, and the Nwell tap's Metal2 runs down onto the DVDD
    # strap's Metal3 through one via2.
    array_top = _array_height(rows, bus_width)
    vdd_oy = PAD_STRUCT_OY_UM + array_top + VDD_CLAMP_GAP_UM
    strap_cy = (DVDD_BAND[0] + DVDD_BAND[1]) / 2
    for slot_cx in (pad0_cx, pad1_cx):
        ox = slot_cx - struct_width / 2
        clamp = _draw_vdd_clamp(top, L, ox, vdd_oy, "VDD", n_fingers, bus_width)
        # anode bus -> pad net: Metal1 spine from the pad's own bus up to this
        # array's bus, on the column both arrays' buses already reach.
        spine_half = max(0.60, bus_width / 2)
        top.shapes(L(METAL1)).insert(
            _box(
                top.layout(),
                clamp["spine_x"] - spine_half,
                PAD_STRUCT_OY_UM,
                clamp["spine_x"] + spine_half,
                clamp["bus_y"] + bus_width / 2,
            )
        )
        # Nwell tap -> DVDD strap: Metal2 straight down, via2 into Metal3.
        _route(top, L, [(clamp["x"], clamp["y"]), (clamp["x"], strap_cy)], 0.7, METAL2)
        top.shapes(L(VIA2)).insert(
            _box(top.layout(), clamp["x"] - VIA_HALF, strap_cy - VIA_HALF, clamp["x"] + VIA_HALF, strap_cy + VIA_HALF)
        )

    # -- Route driver outputs up to their pads, on Metal2 -------------------
    # Landing point is each pad's row-0 Metal1 bus centre (scope item 5).
    _land_via_stack(top, L, outp_x, outp_y)
    _land_via_stack(top, L, pad0["x"], pad0["y"])
    _route(
        top,
        L,
        [(outp_x, outp_y), (outp_x, outp_y - 3.0), (pad0["x"], outp_y - 3.0), (pad0["x"], pad0["y"])],
        0.35,
        METAL2,
    )

    _land_via_stack(top, L, outn_x, outn_y)
    _land_via_stack(top, L, pad1["x"], pad1["y"])
    _route(
        top,
        L,
        [(outn_x, outn_y), (outn_x, outn_y + 3.0), (pad1["x"], outn_y + 3.0), (pad1["x"], pad1["y"])],
        0.35,
        METAL2,
    )

    # -- Route driver VSS into the substrate tap / DVSS strap ---------------
    # Land on the tap's own via1/via2 stack, at the centre `_draw_substrate_tap`
    # returns -- two 0.26um vias 0.25um apart would merge into one 0.26 x
    # 0.51um via, which via1.width.1's fixed square size rejects.
    tap_land_x, tap_land_y = tap_land["x"], tap_land["y"]
    _land_via_stack(top, L, vss_x, vss_y)
    _land_via_stack(top, L, tap_land_x, tap_land_y)
    _route(
        top,
        L,
        [(vss_x, vss_y), (vss_x, tap_land_y), (tap_land_x, tap_land_y)],
        0.35,
        METAL2,
    )

    if shorted:
        # LVS negative control (mirroring every other cell's own `_shorted`
        # variant, e.g. gen_pad_min.py, gen_cml_driver_core.py): bridge
        # OUTP's pad-net landing directly to the VSS ring strap with one
        # extra Metal2 wire -- a pure connectivity (net.merged) defect, not
        # a new DRC-illegal shape. Must FAIL `klt lvs` against the same
        # reference netlist the unshorted assembly passes.
        _land_via_stack(top, L, pad0["x"] + 0.9, pad0["y"])
        _land_via_stack(top, L, tap_land_x + 0.9, tap_land_y)
        _route(
            top,
            L,
            [
                (pad0["x"] + 0.9, pad0["y"]),
                (pad0["x"] + 0.9, tap_land_y),
                (tap_land_x + 0.9, tap_land_y),
            ],
            0.35,
            METAL2,
        )
        _route(
            top,
            L,
            [(pad0["x"] + 0.9, pad0["y"]), (pad0["x"], pad0["y"])],
            0.35,
            METAL1,
        )
        _route(
            top,
            L,
            [(tap_land_x + 0.9, tap_land_y), (tap_land_x, tap_land_y)],
            0.35,
            METAL1,
        )

    top.flatten(True)
    return layout


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-o", "--output", required=True, help="output GDS path")
    ap.add_argument(
        "--driver-gds",
        default="gds/cml_driver_core.gds",
        help="cml_driver_core GDS to import (default: gds/cml_driver_core.gds)",
    )
    ap.add_argument(
        "--shorted",
        action="store_true",
        help="emit the LVS negative-control (OUTP-shorted-to-VSS) variant",
    )
    ap.add_argument(
        "--n-fingers",
        type=int,
        default=N_FINGERS,
        help=(
            "clamp fingers per leg per pad (default: %(default)s, the committed assembly). "
            "Any other size is a candidate drawn under its own cell name, "
            f"{CELL_NAME}_n<fingers>; DR-0011's pitch guard still applies"
        ),
    )
    args = ap.parse_args()
    if args.n_fingers < 1:
        ap.error("--n-fingers must be >= 1")

    layout = build(args.driver_gds, shorted=args.shorted, n_fingers=args.n_fingers)
    layout.write(args.output)
    top = layout.top_cell()
    bbox = top.bbox()
    print(f"wrote {args.output}: cell {top.name!r}, bbox {bbox.to_dtype(layout.dbu)}")
    for slot in (0, 1):
        x0, y0, x1, y1 = pad_structure_bbox_um(layout, slot)
        slot_x0 = slot * PAD_PITCH_UM
        print(
            f"pad structure, slot {slot}: x {x0:.3f}..{x1:.3f} um "
            f"({x1 - x0:.3f} um of the {PAD_PITCH_UM:.0f} um slot, "
            f"{x0 - slot_x0:.3f} um west / {slot_x0 + PAD_PITCH_UM - x1:.3f} um east spare), "
            f"y {y0:.3f}..{y1:.3f} um above the supply straps "
            f"({y1 - y0:.3f} um of the {RING_DEPTH_UM:.0f} um ring depth)"
        )


if __name__ == "__main__":
    main()
