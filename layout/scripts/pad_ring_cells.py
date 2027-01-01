"""Shared pad-ring geometry for `pad_pitch_fit_study.py` and
`gen_pad_ring_assembly.py` (issue #262).

Both generators draw the same DR-0011 pad structure -- DVDD/DVSS ring straps,
a substrate tap, and the `gen_pad_v2.py`-geometry production bond pad with its
folded `diode_nd2ps_06v0` clamp -- and each used to carry its own copy of the
drawing helpers and the constants they depend on. They now live here
once, so a DRC-driven geometry fix reaches both the fit-study GDS and the
assembly GDS (same relationship `gf180_layers.py` gave the layer table,
issue #255). The folded finger array itself has one drawing,
`_draw_diode_clamp_array`, parameterised only by the implant layer: the
VSS-side `diode_nd2ps_06v0` leg and the assembly's VDD-side
`diode_pd2nw_06v0` leg (`gen_pad_ring_assembly._draw_vdd_clamp`, issue #210)
share it, so the area/periphery symmetry `klt extract` sees cannot drift
(issue #413).

The fold arithmetic (`clamp_rows`, `_row_span`, `_row_pitch`) and its
constants moved here from `pad_pitch_fit_study.py` (issue #242's single
implementation), and the slot-fit arithmetic built on it
(`_struct_width_um`, `require_fits_pad_pitch`) from the two generators' own
copies (issue #445).
The ratified DR-0011 slot constants (`PAD_PITCH_UM`, `RING_DEPTH_UM`,
`PAD_STRUCT_OY_UM`) live here too, once (issue #350) -- two copies of a
ratified number are two places it can silently drift.

Via-cut size is the one deliberately *parameterised* value: the fit study's
committed GDS/DRC evidence was drawn with 0.30 um cuts while the assembly
draws the fixed 0.26 um `via*.width.1` square, so each caller passes its own
`via_half` rather than this module picking one and silently changing the
other's geometry.

`klayout.db` stays optional so the pure arithmetic imports in CI's
KLayout-free job (same convention as the two generators).

Distributed well taps (issue #851) live here too: `tap_count` /
`tap_positions` decide where along a finger row the taps go, and `_draw_tap_row`
draws the row. `gen_pad_v2.py`'s substrate row (issue #422) and the assembly's
substrate and Nwell rows draw through them, so DF.13_MV / DF.14_MV's 15 um
reach is bounded by one arithmetic in every cell that has clamp fingers.
"""

from __future__ import annotations

from math import ceil, floor, sqrt

from gf180_layers import (
    COMP,
    CONTACT,
    CONTACT_SIZE,
    DIODE_MK,
    DUALGATE,
    METAL1,
    METAL1_LABEL,
    METAL2,
    METAL3,
    METAL4,
    METAL5,
    METAL5_LABEL,
    NPLUS,
    PAD_LAYER,
    PPLUS,
    VIA1,
    VIA2,
    VIA3,
    VIA4,
    make_drawers,
)

VIA_SIZE = 0.26  # via*.width.1 is a fixed 0.26 x 0.26um square at every level (klt >= 0.7)
VIA_HALF = VIA_SIZE / 2  # default cut half-size; callers may pass their own `via_half`

# ---------------------------------------------------------------------------
# DR-0011 (spec/decisions/0011-pad-esd-strategy.md): 350um pad pitch / 75um
# ring depth, from `gf180mcu_fd_io__bi_t.lef`'s `SIZE 75.000 BY 350.000`.
# Ratified; generators check geometry against it and never widen it.
# ---------------------------------------------------------------------------
PAD_PITCH_UM = 350.0
RING_DEPTH_UM = 75.0

# y-origin of each slot's clamp array (single source, issues #262/#350; both
# generators import it under this name). The Metal5 plate is centred on the
# array, so its lower edge is `PAD_STRUCT_OY_UM + array_height/2 - PAD_SIDE/2`;
# at the single-row minimum that is 18.0 um, clearing DVDD_BAND's 16.0 um top
# edge by 2.0 um (7x metal5.space.1's 0.28 um floor).
PAD_STRUCT_OY_UM = 30.0

# Ring supply-strap bands (Metal3/Metal4/Metal5, DR-0011's ring-continuity
# requirement), both comfortably inside RING_DEPTH_UM and clear of the
# diode-pad structures placed above them.
DVSS_BAND = (2.0, 6.0)
DVDD_BAND = (12.0, 16.0)
STRAP_STITCH_PITCH_UM = 50.0  # via3/via4 stitch interval tying M3-M4-M5 together

# Pad + clamp geometry, adopted verbatim from gen_pad_v2.py (issue #87).
PAD_SIDE = 25.0  # um -- gf180mcu_fd_io__bi_t.lef's own PAD pin size
PAD_OPENING_MARGIN = 2.5  # um -- above pad.enclosing.metal5.1's 2.0um floor
PAD_VIA_GAP_UM = 1.5  # x gap from the last finger to the via-stack centre

FINGER_L = 2.0  # um, long (periphery/width) axis of one diode finger
FINGER_DEPTH = 1.0  # um, short axis
FINGER_PITCH = 2.6  # um, x pitch == FINGER_L + 0.6um (>= comp.space.mv.1 0.36um)
ROW_GAP_UM = 0.6  # um, y gap between rows -- the same margin FINGER_PITCH uses

# Metal1 cathode-gather bus width. gen_pad_v2.py's own bus is
# `2*0.13 + CONTACT_SIZE` = 0.48 um, which is what the default reproduces.
# `--bus-width` (pad_pitch_fit_study.py) exists because it is a *measurable*
# budget term, not a cosmetic one: `design/esd-capacitance-budget.md` Sec.9.3
# flagged that an HBM-sized clamp "would need a somewhat longer/wider Metal1
# bus to gather current from more fingers, which would add some additional
# routing capacitance beyond this figure ... not literally re-measured at
# every clamp size". Widening it and re-running `klt extract --parasitics`
# turns that caveat into a number.
DEFAULT_BUS_WIDTH_UM = 2 * 0.13 + CONTACT_SIZE

# Largest round per-row finger count that leaves >= 10um of slot margin at
# each end of a PAD_PITCH_UM slot once the via stack and the 25um Metal5
# plate are accounted for -- see `pad_pitch_fit_study.fit_report` for the
# arithmetic, which is reported rather than asserted so the margin is
# auditable per run.
MAX_FINGERS_PER_ROW = 120

# Distributed well taps (issues #422, #851). DRM DF.13_MV / DF.14_MV
# (`comp.tap_distance.nwell.mv.1` / `comp.tap_distance.psub.mv.1`) need every
# MV clamp finger within 15 um of a tap, so taps are spread along the finger
# row with an adjacent-tap pitch of at most TAP_MAX_PITCH_UM. One definition
# for the standalone pad's substrate row (gen_pad_v2.py, issue #422) and for
# the assembly's two clamp legs (issue #851).
TAP_WIDTH_UM = 2.0
TAP_MAX_PITCH_UM = 25.0
MV_TAP_REACH_UM = 15.0
MANUFACTURING_GRID_UM = 0.005
TAP_IMPLANT_MARGIN_UM = 0.16  # implant-over-COMP margin, the clamp arrays' convention
TAP_M1_HALF_UM = 0.31  # half-side of the contacted Metal1 square over one tap


def tap_count(row_span: float, vertical_distance: float = 0.0) -> int:
    """Cover the farthest finger row from a tap edge at `vertical_distance`.

    Between two taps the horizontal distance to the nearest COMP edge is
    at most half the gap. Reserve the vertical part of the 15 um reach
    before choosing that gap, then round the pitch limit down to whole
    manufacturing-grid steps so snapping cannot exceed it.
    """
    if vertical_distance > MV_TAP_REACH_UM:
        raise ValueError(
            f"farthest clamp edge is {vertical_distance:g} um from the tap row "
            f"(maximum {MV_TAP_REACH_UM:g} um)"
        )
    horizontal_reach = sqrt(MV_TAP_REACH_UM**2 - vertical_distance**2)
    # At one tap per finger the COMP edges align, so the horizontal
    # distance is zero even when the vertical distance takes the full reach.
    pitch = max(FINGER_PITCH, min(TAP_MAX_PITCH_UM, TAP_WIDTH_UM + 2 * horizontal_reach))
    pitch_steps = floor(pitch / MANUFACTURING_GRID_UM)
    span_steps = round((row_span - TAP_WIDTH_UM) / MANUFACTURING_GRID_UM)
    return ceil(span_steps / pitch_steps) + 1


def tap_positions(row_span: float, vertical_distance: float = 0.0) -> list[float]:
    """Left edges on the 5 nm grid, including both ends of the finger row."""
    intervals = tap_count(row_span, vertical_distance) - 1
    if not intervals:
        return [0.0]
    span_steps = round((row_span - TAP_WIDTH_UM) / MANUFACTURING_GRID_UM)
    return [(i * span_steps // intervals) * MANUFACTURING_GRID_UM for i in range(intervals + 1)]


def _draw_tap_row(top, L, tap_cxs: list[float], cy: float, implant_spec, net_name: str) -> None:
    """Draw a well tap at each absolute x centre along the row at absolute y = cy.

    Each tap has a TAP_WIDTH_UM square of COMP under `implant_spec` (PPLUS
    outside every Nwell for a substrate tap, NPLUS inside one for an Nwell
    tap), one contact, and a Metal1 square labelled `net_name`. The deck
    derives the tap region from the implant and binds it to the labelled net.
    """
    _, rect, label = make_drawers(top, L=L)

    h = TAP_WIDTH_UM / 2
    m = TAP_IMPLANT_MARGIN_UM
    for cx in tap_cxs:
        rect(COMP, cx - h, cy - h, cx + h, cy + h)
        rect(implant_spec, cx - h - m, cy - h - m, cx + h + m, cy + h + m)
        rect(CONTACT, cx - CONTACT_SIZE / 2, cy - CONTACT_SIZE / 2, cx + CONTACT_SIZE / 2, cy + CONTACT_SIZE / 2)
        rect(METAL1, cx - TAP_M1_HALF_UM, cy - TAP_M1_HALF_UM, cx + TAP_M1_HALF_UM, cy + TAP_M1_HALF_UM)
        label(METAL1_LABEL, net_name, cx, cy)


def clamp_rows(n_fingers: int) -> list[int]:
    """Fold `n_fingers` fingers into rows of at most MAX_FINGERS_PER_ROW."""
    if n_fingers < 1:
        raise ValueError("clamp finger count must be >= 1")
    rows: list[int] = []
    remaining = n_fingers
    while remaining > 0:
        take = min(remaining, MAX_FINGERS_PER_ROW)
        rows.append(take)
        remaining -= take
    return rows


def _row_span(fingers_in_row: int) -> float:
    return (fingers_in_row - 1) * FINGER_PITCH + FINGER_L


def _row_pitch(bus_width: float) -> float:
    """y row-to-row pitch: whichever of the diode finger or its Metal1
    gather bus is taller, plus the same ROW_GAP_UM margin FINGER_PITCH uses
    in x. At the default bus width this is the finger-limited 1.6 um."""
    return max(FINGER_DEPTH, bus_width) + ROW_GAP_UM


def _array_height(rows: list[int], bus_width: float) -> float:
    """y extent of a folded finger array: every full row's pitch plus the
    taller of the diode finger and its Metal1 gather bus. Single source for
    the array-height formula (issue #413), shared by both generators' clamp
    drawing and fit arithmetic."""
    return (len(rows) - 1) * _row_pitch(bus_width) + max(FINGER_DEPTH, bus_width)


def _struct_width_um(n_fingers: int) -> float:
    """Total x footprint (rows folded) of one production pad structure --
    the number DR-0011's 350um pad-pitch slot has to hold. Row-span-driven
    only: the Metal1 gather bus costs y, not x."""
    rows = clamp_rows(n_fingers)
    array_x = _row_span(max(rows))
    return array_x + PAD_VIA_GAP_UM + PAD_SIDE / 2


def require_fits_pad_pitch(n_fingers: int) -> float:
    """Return `_struct_width_um(n_fingers)`, or raise ValueError when the
    folded structure overruns DR-0011's ratified PAD_PITCH_UM slot. DR-0011
    is ratified: the fold widens (MAX_FINGERS_PER_ROW), never the pitch."""
    struct_width = _struct_width_um(n_fingers)
    if struct_width > PAD_PITCH_UM:
        raise ValueError(
            f"a {n_fingers}-finger clamp needs {struct_width:.3f} um of x, which does "
            f"not fit DR-0011's ratified {PAD_PITCH_UM:.0f} um pad pitch even folded at "
            f"MAX_FINGERS_PER_ROW={MAX_FINGERS_PER_ROW}. DR-0011 is ratified: widen the "
            f"fold, not the pitch."
        )
    return struct_width


def _draw_ring_strap(
    rect, x0: float, x1: float, y0: float, y1: float, via_half: float = VIA_HALF
) -> None:
    """Draw one DVDD/DVSS supply strap, continuous across [x0, x1] on
    Metal3/Metal4/Metal5, via-stitched every STRAP_STITCH_PITCH_UM so the
    three levels form one electrically continuous conductor (DR-0011's
    ring-continuity requirement)."""

    for metal_spec in (METAL3, METAL4, METAL5):
        rect(metal_spec, x0, y0, x1, y1)
    cy = (y0 + y1) / 2
    x = x0 + STRAP_STITCH_PITCH_UM / 2
    while x < x1:
        rect(VIA3, x - via_half, cy - via_half, x + via_half, cy + via_half)
        rect(VIA4, x - via_half, cy - via_half, x + via_half, cy + via_half)
        x += STRAP_STITCH_PITCH_UM


def _draw_substrate_tap(
    top, L, ox: float, oy: float, net_name: str, via_half: float = VIA_HALF
) -> dict[str, float]:
    """Draw an explicit substrate tap: Pplus-covered Comp *outside* every
    Nwell (these tiles draw no Nwell at the tap), contacted and strapped
    straight up through Metal1/Metal2 into the caller's already-drawn Metal3
    strap at this same (ox, oy).

    Per `klayout_tools/decks/gf180mcu.py`'s issue-#1084 `tap_pplus`
    derivation, this is exactly the drawn structure that ties the deck's
    synthesized `vsubs` global to a real net (`net_name`, wired via the
    Metal2->Metal3 via2 landing below) -- DR-0011's "substrate tap ...
    required on a real net" requirement, not yet exercised by any
    previously-committed cell in this repo.

    Returns the absolute (x, y) centre of the Via1/Via2 stack it drew, for a
    caller routing into the tap to land on: a via drawn there coincides with
    the tap's own cut, while one 0.25um away would merge with it into a 0.26
    x 0.51um rectangle that via*.width.1's fixed square size rejects. The fit
    study ignores it.
    """

    _, rect, label = make_drawers(top, origin=(ox, oy), L=L)

    # Same 1x1um Comp + 2-stacked-contact idiom the pre-#149 placeholder
    # cathode used (DRC-clean under the current deck) -- Pplus in place of
    # Nplus/Dualgate, and deliberately no Dualgate/diode_mk here: this is a
    # plain substrate tie, not a diode terminal.
    comp_x0, comp_x1 = 0.0, 1.0
    comp_y0, comp_y1 = 0.0, 1.0
    rect(COMP, comp_x0, comp_y0, comp_x1, comp_y1)
    margin = 0.16
    rect(PPLUS, comp_x0 - margin, comp_y0 - margin, comp_x1 + margin, comp_y1 + margin)

    cx = (comp_x0 + comp_x1) / 2
    c0_y0, c1_y0 = 0.63, 1.15
    for cy0 in (c0_y0, c1_y0):
        rect(CONTACT, cx - CONTACT_SIZE / 2, cy0, cx + CONTACT_SIZE / 2, cy0 + CONTACT_SIZE)
    m1_x0, m1_x1 = cx - 0.31, cx + 0.31
    m1_y0, m1_y1 = c0_y0 - 0.13, c1_y0 + CONTACT_SIZE + 0.13
    rect(METAL1, m1_x0, m1_y0, m1_x1, m1_y1)
    label(METAL1_LABEL, net_name, cx, (m1_y0 + m1_y1) / 2)

    # Straight via1/via2 stack, landing on Metal2 sized to reach up into the
    # Metal3 strap the caller has already drawn at this (ox, oy).
    stack_half = 0.35
    sx0, sx1 = cx - stack_half, cx + stack_half
    sy0, sy1 = m1_y1 - 0.10, m1_y1 + 0.60
    rect(METAL1, sx0, sy0, sx1, sy1)
    rect(METAL2, sx0, sy0, sx1, sy1)
    vcx, vcy = cx, (sy0 + sy1) / 2
    rect(VIA1, vcx - via_half, vcy - via_half, vcx + via_half, vcy + via_half)
    rect(VIA2, vcx - via_half, vcy - via_half, vcx + via_half, vcy + via_half)
    return {"x": ox + vcx, "y": oy + vcy}


def _draw_diode_clamp_array(
    rect,
    implant_spec,
    n_fingers: int,
    bus_width: float = DEFAULT_BUS_WIDTH_UM,
) -> dict[str, float]:
    """Draw the folded diode-clamp finger array shared by both clamp legs:
    per row, `COMP` fingers with their `CONTACT` cuts gathered onto a
    horizontal Metal1 bus; the implant/markers (`DUALGATE`, `DIODE_MK` and
    `implant_spec` -- NPLUS for the VSS-side `diode_nd2ps_06v0`, PPLUS for
    the VDD-side `diode_pd2nw_06v0`) enclosing the whole array; and the
    vertical Metal1 spine tying every row's bus onto one terminal net.

    One drawing, parameterised only by the implant layer (issue #413): the
    two legs keep identical finger geometry and row fold by construction, so
    both present the same area/periphery to `klt extract`.

    `rect` is the caller's rectangle drawer (`make_drawers`); its origin is
    the array's origin.

    Returns the array metrics the callers' own terminal work needs:
    `array_x1`/`array_y1` (array extents), `via_cx` (the spine column, where
    the pad's via stack lands), `spine_half` (the spine's drawn half-width),
    `bus_cx`/`bus_cy` (the centre of row 0's gather bus), `bus_dy0` (its
    lower edge), and `finger_top`, the last finger row's top edge (below
    `array_y1` when the bus is taller than a finger).
    """

    rows = clamp_rows(n_fingers)
    array_x1 = _row_span(max(rows))
    row_pitch = _row_pitch(bus_width)
    array_y1 = _array_height(rows, bus_width)

    contact_y_off = 0.39  # gen_pad_v2.py's own within-finger contact offset
    bus_cy = contact_y_off + CONTACT_SIZE / 2
    bus_dy0 = bus_cy - bus_width / 2
    bus_dy1 = bus_cy + bus_width / 2
    via_cx = array_x1 + PAD_VIA_GAP_UM
    bus_x0, bus_x1 = -0.10, via_cx + 0.60

    for r, count in enumerate(rows):
        row_y0 = r * row_pitch
        for i in range(count):
            fx0 = i * FINGER_PITCH
            rect(COMP, fx0, row_y0, fx0 + FINGER_L, row_y0 + FINGER_DEPTH)
            cx = fx0 + FINGER_L / 2
            rect(
                CONTACT,
                cx - CONTACT_SIZE / 2,
                row_y0 + contact_y_off,
                cx + CONTACT_SIZE / 2,
                row_y0 + contact_y_off + CONTACT_SIZE,
            )
        finger_top = row_y0 + FINGER_DEPTH
        rect(METAL1, bus_x0, row_y0 + bus_dy0, bus_x1, row_y0 + bus_dy1)

    # Implants/markers enclose the whole (possibly multi-row) array: only
    # Comp defines the diffusion, so one rectangle per layer is equivalent to
    # per-row rectangles and introduces no sliver spacing between rows.
    margin = 0.16  # implant-over-COMP margin (gen_pad_v2.py convention)
    rect(implant_spec, -margin, -margin, array_x1 + margin, array_y1 + margin)
    dg = 0.30
    rect(DUALGATE, -dg, -dg, array_x1 + dg, array_y1 + dg)
    mk = 0.40
    rect(DIODE_MK, -mk, -mk, array_x1 + mk, array_y1 + mk)

    # Vertical Metal1 spine: ties every row's gather bus onto one terminal
    # net (and, on the VSS leg, is the column the via stack lands on).
    spine_half = max(0.60, bus_width / 2)
    rect(METAL1, via_cx - spine_half, bus_dy0, via_cx + spine_half, (len(rows) - 1) * row_pitch + bus_dy1)

    return {
        "array_x1": array_x1,
        "array_y1": array_y1,
        "via_cx": via_cx,
        "spine_half": spine_half,
        "bus_cx": (bus_x0 + bus_x1) / 2,
        "bus_cy": bus_cy,
        "bus_dy0": bus_dy0,
        "finger_top": finger_top,
    }


def _draw_production_pad(
    top,
    L,
    ox: float,
    oy: float,
    net_name: str,
    n_fingers: int,
    bus_width: float = DEFAULT_BUS_WIDTH_UM,
    via_half: float = VIA_HALF,
) -> dict[str, float]:
    """Draw one `gf180_tmds_pad_v2`-geometry bond pad at origin (ox, oy):
    a folded `diode_nd2ps_06v0` finger array (`_draw_diode_clamp_array` with
    NPLUS), a shared Metal1 cathode bus per row plus a vertical Metal1 spine
    tying the rows together, a Metal1-Metal5 via stack, and the 25x25 um
    Metal5 plate / 20x20 um opening on top (issue #87 geometry, folded per
    issue #143).

    Returns the absolute (x, y) of row 0's own Metal1 gather-bus centre, for
    the assembly's top-level router to connect the driver's output pin to
    (scope item 5: "land the driver->pad Metal2 routes on the row-0 Metal1
    bus centre"); `bus_y0`, the absolute Y of that bus's bottom edge, for the
    assembly's tap clearance and `gen_pad_v2`'s shorted negative control;
    `array_top`, the absolute Y of the whole array's top edge (bus included),
    for the assembly's VDD-side clamp placement; and, for substrate tap
    placement, `row_span`, the widest finger row's x extent, and `finger_top`,
    the absolute Y of the last finger row's top edge. The fit study ignores all
    of them.
    """

    _, rect, label = make_drawers(top, origin=(ox, oy), L=L)

    m = _draw_diode_clamp_array(rect, NPLUS, n_fingers, bus_width)
    array_y1 = m["array_y1"]
    via_cx = m["via_cx"]
    bus_cy = m["bus_cy"]
    bus_dy0 = m["bus_dy0"]

    label(METAL1_LABEL, net_name, 1.0, bus_cy)

    stack_cy = array_y1 / 2
    for metal_spec in (METAL2, METAL3, METAL4):
        rect(metal_spec, via_cx - 0.60, stack_cy - 0.60, via_cx + 0.60, stack_cy + 0.60)
    for via_spec in (VIA1, VIA2, VIA3, VIA4):
        rect(via_spec, via_cx - via_half, stack_cy - via_half, via_cx + via_half, stack_cy + via_half)

    pad_half = PAD_SIDE / 2
    rect(METAL5, via_cx - pad_half, stack_cy - pad_half, via_cx + pad_half, stack_cy + pad_half)
    opening_half = pad_half - PAD_OPENING_MARGIN
    rect(PAD_LAYER, via_cx - opening_half, stack_cy - opening_half, via_cx + opening_half, stack_cy + opening_half)
    label(METAL5_LABEL, net_name, via_cx, stack_cy)

    # Row 0's own Metal1 gather-bus centre (row_y0 == 0 for row 0): the
    # landing point the top-level router connects to (scope item 5).
    return {
        "x": ox + m["bus_cx"],
        "y": oy + bus_cy,
        "bus_y0": oy + bus_dy0,
        "row_span": m["array_x1"],
        "array_top": oy + array_y1,
        "finger_top": oy + m["finger_top"],
    }
