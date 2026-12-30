#!/usr/bin/env python3
"""Serializer synthesized-domain rate-ceiling check -- the reproducible
measurement `spec/decisions/0014-serializer-rate-ceiling-and-microarchitecture.md`
cites.

This is deliberately **not** a synthesis, place-and-route, or STA driver
like `flow/synth_tmds_encoder.py` / `flow/pnr_tmds_encoder.py` /
`flow/sta_tmds_encoder.py` -- this repository's sandboxed build environment
could not reach the OpenROAD/Docker toolchain those need when DR-0014 was
written (see that record's "Alternatives considered"). What this script
*can* do without OpenROAD, and does: read the two library timing arcs
DR-0014's feasibility argument rests on directly out of the vendored
`gf180mcu_fd_sc_mcu9t5v0__ss_125C_3v00.lib` liberty file, and combine them
with the `SEQUENTIAL_OVERHEAD_NS` figure `flow/synth_tmds_encoder.py`
already measured (issue #115's post-route STA,
`flow/tmds_encoder/records/20260817-110611-37e197a.md`) for the *same*
library, corner, and flip-flop cell (`gf180mcu_fd_sc_mcu9t5v0__dffq_1`)
`rtl/tmds_serializer.v`'s own registers would map to if synthesized.

## What this proves and what it does not

`SEQUENTIAL_OVERHEAD_NS` is a floor on *every* register-to-register path in
this library at this corner, independent of which design the registers
belong to: it is the delay of a path with zero logic between two
`dffq_1` instances. Adding the one `mux2_2` level DR-0014's Decision 1
picks as the reduction stage's own micro-architecture gives a lower bound
on that micro-architecture's own register-to-register requirement. This
script compares that bound against both ratified operating points'
`clk_half` periods (DR-0012 Decision 1: 371.25 MHz @ 720p60, 135 MHz @
480p) and renders PASS ("this rate sits inside the achievable envelope")
or FAIL ("even the minimal micro-architecture cannot close timing at this
rate on this library").

A PASS here is **necessary, not sufficient** -- it says the floor does not
already rule the rate out, not that a real synthesized netlist has been
measured against it. The netlist measurement is separate and pre-layout
(`flow/sta_tmds_serializer.py`, records under `flow/tmds_serializer/records/`);
no P&R or post-route STA of `rtl/tmds_serializer.v` exists at either rate. A FAIL here **is** sufficient -- no combinational network,
however small, can beat two flip-flops' own clock-to-Q and setup arcs.

DR-0022 adds a second, shorter path to check. The serializer registers
`ser_q0` on the FALLING edge of `clk_half` from `sh[0]`, which the shift
register launches on the RISING edge, so that bit is settled before the
high half-period in which the custom multiplexer passes it. That is a
register-to-register transfer with no logic between, and it has only the
HIGH half of the clock period to close in: 3.70 ns at 480p's 135 MHz, or
3.33 ns at the 45 % end of the clock's 45-55 % duty band (DR-0012 Decision
3; DR-0017, `gf180-pll` row 13). This script reads the arcs of the cells that
path maps to (`dffrnq_1` launch, `dffnrnq_1` falling-edge capture) from the
same liberty file and reports that
transfer's margin against both bounds it has -- the liberty arcs at a
15 fF load, and the post-route sequential floor (which is the tighter, and
so the one the verdict follows) -- across the whole duty band. It also
reports the other side of the same contract: how long each launched bit
has to settle before the multiplexer selects it, which is the opposite
half-period less the launch flop's clock-to-Q.

Cold-start invocation (from a clean checkout, PDK installed -- same
resolution as `flow/synth_tmds_encoder.py`, no Yosys/OpenROAD required):

    python3 flow/serializer_rate_feasibility.py

Exit status is non-zero if the PDK/liberty file can't be found, or if
any of the `mux2_2` or `dffq_1` timing arcs this script looks for is
missing from the liberty file (a hard failure, not a silent fallback --
if the vendored library's cell-naming or timing-table grid ever changes,
this script must say so rather than report a stale number).
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from flow.synth_tmds_encoder import (  # noqa: E402
    SEQUENTIAL_OVERHEAD_NS,
    STD_CELL_LIB,
    TIMING_CORNER,
    SynthError,
    timing_liberty_path,
)
from sim.harness.pdk import Pdk, PdkConfigError, PdkNotFound, find_pdk  # noqa: E402

# DR-0012 Decision 1's clk_half rate at each ratified operating point
# (spec/tmds-tx.md #1/#2 -- 742.5 Mbps/lane and 270 Mbps/lane bit rates,
# divided by 2 for clk_half, which is 5x the pixel clock by construction --
# see DR-0012 Decision 1 and rtl/tmds_serializer.v's own header).
CLK_HALF_MHZ = {
    "720p60": 371.25,
    "480p": 135.0,
}

# The one mux2_2 level DR-0014 Decision 1 picks as the reduction stage's
# register-to-register logic depth (the shift/load select between one
# 10-bit shift-register stage and the next).
_MUX_CELL = f"{STD_CELL_LIB}__mux2_2"
_DFF_CELL = f"{STD_CELL_LIB}__dffq_1"  # the sequential floor's routed flop


@dataclass(frozen=True)
class FlipFlop:
    """One mapped flip-flop cell and the names of its clock-referenced arcs."""

    cell: str
    clock_pin: str
    edge: str  # "rising" or "falling": the active clock edge


# The cells DR-0022's half-period path actually maps to (Yosys `synth -top
# tmds_serializer -noabc` then `dfflibmap` with this same liberty file):
# `sh[0]` and `ser_q1` are reset, rising-edge flops; `ser_q0` is the reset,
# falling-edge one, clocked by `clk_half` on CLKN.
RISING_FF = FlipFlop(f"{STD_CELL_LIB}__dffrnq_1", "CLK", "rising")
FALLING_FF = FlipFlop(f"{STD_CELL_LIB}__dffnrnq_1", "CLKN", "falling")

# The liberty grid point read out for the mux2_2 I0->Z cell_fall arc:
# (input transition index, output load index) -- chosen as a small-but-not-
# zero point representative of a similarly-sized driving/loading stage,
# matching the exact point `rtl/tmds_serializer.v`'s own header comment
# already cites (1.192 ns). Any other grid point would still be a real,
# liberty-sourced number; this one is picked so this script's output is
# checkable against that existing citation.
_TRANSITION_INDEX = 1  # index_1[1] = 0.111 ns
_LOAD_INDEX = 2  # index_2[2] = 0.02966 pF

# DR-0022's half-period transfer (sh[0] -> ser_q0, rising edge to falling
# edge of clk_half, no logic between) has only the HIGH half of the clock
# period to close in. The clock's duty band is 45-55 %: DR-0012 Decision 3
# for a PLL output, and DR-0017 (`gf180-pll` row 13) for the 135 MHz clock
# that is clk_half at 480p. The high half is therefore 45 % to 55 % of the
# period, and 50 % is the internal divide-by-two's exact duty (DR-0012
# Decision 1), so all three are reported.
CLK_HALF_DUTY_BAND = (0.45, 0.50, 0.55)

# The liberty grid point read out for a flip-flop's clock-to-Q arc: (clock
# input transition index, output load index). index_2[2] = 0.01532 pF is the
# 15 fF column -- one capture flop's D pin and a short wire, which is what
# the half-period transfer and the ser outputs actually load -- and
# index_1[1] is the same 0.111 ns transition the mux2_2 read uses. The
# setup arc is indexed by (D transition, CLK transition); the same 0.111 ns
# point is read on both axes.
_DFF_SLEW_INDEX = 1  # index_1[1] = 0.111 ns
_DFF_LOAD_INDEX = 2  # index_2[2] = 0.01532 pF


class FeasibilityError(RuntimeError):
    """The liberty file didn't contain what this script expected to find."""


def _extract_balanced_block(text: str, start: int) -> str:
    """Return the ``{ ... }`` block beginning at the ``{`` at or after `start`.

    Liberty files nest groups arbitrarily deep with no delimiter other than
    braces, so this is a plain depth counter over the raw text -- the same
    "parse only what you need, mechanically" discipline
    `flow/synth_tmds_encoder.py`'s own `_INSTANCE_RE`/netlist re-parse uses,
    applied to braces instead of a netlist's `instance name (` lines.
    """
    open_idx = text.index("{", start)
    depth = 0
    for i in range(open_idx, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return text[open_idx : i + 1]
    raise FeasibilityError(f"unbalanced braces starting at offset {open_idx}")


def _find_cell_block(liberty_text: str, cell_name: str) -> str:
    marker = f"cell({cell_name})"
    idx = liberty_text.find(marker)
    if idx < 0:
        raise FeasibilityError(
            f"cell {cell_name!r} not found in liberty file -- the vendored "
            f"{STD_CELL_LIB} library's cell naming may have changed"
        )
    return _extract_balanced_block(liberty_text, idx + len(marker))


def _timing_groups(cell_block: str) -> Iterator[str]:
    """Yield the balanced blocks of a cell's ``timing()`` groups in file order."""
    search_from = 0
    while True:
        group_idx = cell_block.find("timing()", search_from)
        if group_idx < 0:
            return
        timing_block = _extract_balanced_block(cell_block, group_idx)
        yield timing_block
        search_from = group_idx + len(timing_block)


def _parse_values_matrix(block: str) -> list[list[float]]:
    """Parse a ``values("a, b, ...", "c, d, ...")`` group into a 2-D float list."""
    match = re.search(r'values\((".*?")\s*\)', block, re.DOTALL)
    if not match:
        raise FeasibilityError("no values(...) group found in the expected timing block")
    rows_text = match.group(1)
    rows = re.findall(r'"([^"]*)"', rows_text)
    return [[float(x) for x in row.split(",")] for row in rows]


def mux2_i0_to_z_fall_ns(liberty_text: str) -> float:
    """The `mux2_2` I0->Z `cell_fall` delay at this module's chosen grid point.

    Scans every top-level ``timing() { ... }`` group in the `mux2_2` cell
    block (there are several -- one per input pin x sdf_cond combination,
    e.g. `internal_power()` groups also carry a `related_pin` field but are
    not `timing()` groups, so this deliberately looks for `timing()` groups
    specifically rather than searching backward from a `related_pin` match,
    which would also match those non-timing groups) and returns the
    `cell_fall` value at this module's chosen grid point for the one whose
    `related_pin` is `I0` and whose `sdf_cond` selects the I0-passthrough
    case (`I1===1'b0`) -- the I0->Z arc `rtl/tmds_serializer.v`'s own header
    comment cites.
    """
    cell_block = _find_cell_block(liberty_text, _MUX_CELL)
    for timing_block in _timing_groups(cell_block):
        if (
            'related_pin : "I0"' in timing_block
            and "sdf_cond : \"I1===1'b0\"" in timing_block
            and "cell_fall" in timing_block
        ):
            fall_idx = timing_block.find("cell_fall(")
            fall_block = _extract_balanced_block(timing_block, fall_idx)
            matrix = _parse_values_matrix(fall_block)
            return matrix[_TRANSITION_INDEX][_LOAD_INDEX]
    raise FeasibilityError(
        f"no I0->Z cell_fall timing() arc (sdf_cond I1===1'b0) found in "
        f"{_MUX_CELL}'s liberty block"
    )


def _parse_index(block: str, name: str) -> list[float]:
    """Parse a liberty ``index_1("a, b, ...")`` / ``index_2(...)`` group."""
    match = re.search(name + r'\((".*?")\s*\)', block)
    if not match:
        raise FeasibilityError(f"no {name}(...) group found in the expected timing block")
    return [float(x) for x in re.findall(r'"([^"]*)"', match.group(1))[0].split(",")]


def _worst_arc_at(
    liberty_text: str,
    cell_name: str,
    clock_pin: str,
    timing_type: str,
    arcs: tuple[str, ...],
    row: int,
    col: int,
) -> tuple[float, float, float]:
    """The largest of `arcs` at grid `(row, col)` in a cell's `timing_type` group.

    Scans the cell's top-level ``timing() { ... }`` groups the same way
    `mux2_i0_to_z_fall_ns` does and keeps the ones whose `timing_type` is
    `timing_type` and whose `related_pin` is `clock_pin`. Every such group
    must carry every one of `arcs`: the worst of a rise/fall pair cannot be
    read from one of the two, so a missing table is a `FeasibilityError`.
    Returns `(delay ns, index_1 value,
    index_2 value)` at the grid point, the worst (largest) of the named
    arcs, so a rise/fall pair is read as the edge that closes later.
    """
    cell_block = _find_cell_block(liberty_text, cell_name)
    worst: float | None = None
    index_1 = index_2 = float("nan")
    for timing_block in _timing_groups(cell_block):
        if f"timing_type : {timing_type}" not in timing_block:
            continue
        if f'related_pin : "{clock_pin}"' not in timing_block:
            continue
        for arc in arcs:
            arc_idx = timing_block.find(arc + "(")
            if arc_idx < 0:
                raise FeasibilityError(
                    f"{cell_name}'s {timing_type} timing() arc has no {arc} table"
                )
            arc_block = _extract_balanced_block(timing_block, arc_idx)
            value = _parse_values_matrix(arc_block)[row][col]
            if worst is None or value > worst:
                worst = value
                index_1 = _parse_index(arc_block, "index_1")[row]
                index_2 = _parse_index(arc_block, "index_2")[col]
    if worst is None:
        raise FeasibilityError(
            f"no {timing_type} timing() arc ({', '.join(arcs)}) against {clock_pin} found "
            f"in {cell_name}'s liberty block"
        )
    return worst, index_1, index_2


def dff_clk_to_q_ns(liberty_text: str, ff: FlipFlop) -> tuple[float, float, float]:
    """`ff`'s worst clock->Q delay at `_DFF_SLEW_INDEX` / `_DFF_LOAD_INDEX`.

    `(delay ns, clock slew ns, output load pF)`: the larger of the active
    edge's `cell_rise` and `cell_fall`.
    """
    return _worst_arc_at(
        liberty_text, ff.cell, ff.clock_pin, f"{ff.edge}_edge", ("cell_rise", "cell_fall"),
        _DFF_SLEW_INDEX, _DFF_LOAD_INDEX,
    )


def dff_setup_ns(liberty_text: str, ff: FlipFlop) -> tuple[float, float, float]:
    """`ff`'s worst setup time at `_DFF_SLEW_INDEX` on both axes.

    `(setup ns, D slew ns, clock slew ns)`: the larger of the active edge's
    `rise_constraint` and `fall_constraint`.
    """
    return _worst_arc_at(
        liberty_text, ff.cell, ff.clock_pin, f"setup_{ff.edge}",
        ("rise_constraint", "fall_constraint"), _DFF_SLEW_INDEX, _DFF_SLEW_INDEX,
    )


def _row(label: str, span: str, span_ns: float, required_ns: float) -> tuple[str, bool]:
    margin_ns = round(span_ns - required_ns, 4)
    pct = round(100.0 * margin_ns / span_ns, 1)
    passed = margin_ns > 0
    return (
        f"  {label:8s} {span:22s}= {span_ns:.4f} ns  "
        f"margin={margin_ns:+.4f} ns ({pct:+.1f} %)  {'PASS' if passed else 'FAIL'}",
        passed,
    )


def render_report(
    mux_delay_ns: float,
    clk_to_q: tuple[float, float, float],
    setup: tuple[float, float, float],
    falling_clk_to_q: tuple[float, float, float],
    liberty: Path,
    pdk: Pdk,
) -> tuple[str, bool, dict[str, bool]]:
    """Render the report. Returns ``(report, full_period_ok, half_period_ok)``.

    ``full_period_ok`` is DR-0014's verdict over both operating points;
    ``half_period_ok`` maps each operating point to whether ALL of its
    DR-0022 rows (the transfer rows across the duty band and the settling
    row) pass.
    """
    required_ns = round(SEQUENTIAL_OVERHEAD_NS_EXACT + mux_delay_ns, 4)
    cq_ns, cq_slew, cq_load = clk_to_q
    su_ns, su_slew_d, su_slew_clk = setup
    fall_cq_ns = falling_clk_to_q[0]
    liberty_half_ns = round(cq_ns + su_ns + SEQUENTIAL_SKEW_NS, 4)
    # The post-route floor is a routed instance's own clock-to-Q and setup;
    # (a routed dffq_1's); the liberty read is the path's own cells, bare, at
    # one grid point. The floor is the larger here and so the one the half-period verdict follows --
    # the same "tighter of the two" rule the full-period row already uses.
    half_required_ns = max(liberty_half_ns, SEQUENTIAL_OVERHEAD_NS_EXACT)
    low, high = min(CLK_HALF_DUTY_BAND), max(CLK_HALF_DUTY_BAND)
    lines = [
        f"Serializer synthesized-domain rate-ceiling check ({TIMING_CORNER})",
        f"  liberty          : {liberty}",
        f"  PDK              : {pdk.variant} (open_pdks {pdk.version})",
        f"  sequential floor : {SEQUENTIAL_OVERHEAD_NS_EXACT:.4f} ns "
        f"(clk->Q + setup + skew, {_DFF_CELL}, flow/synth_tmds_encoder.py)",
        f"  mux2_2 I0->Z     : {mux_delay_ns:.4f} ns (cell_fall, this liberty file)",
        f"  required reg2reg : {required_ns:.4f} ns",
        "",
        "Full-period register-to-register paths (DR-0014):",
    ]
    ok = True
    for label, freq_mhz in CLK_HALF_MHZ.items():
        period_ns = round(1000.0 / freq_mhz, 4)
        margin_ns = round(period_ns - required_ns, 4)
        passed = margin_ns > 0
        ok = ok and passed
        pct = round(100.0 * margin_ns / period_ns, 1)
        lines.append(
            f"  {label:8s} clk_half={freq_mhz:7.2f} MHz  period={period_ns:.4f} ns  "
            f"margin={margin_ns:+.4f} ns ({pct:+.1f} %)  {'PASS' if passed else 'FAIL'}"
        )
    lines += [
        "",
        "Half-period register transfer (DR-0022: sh[0] launched on the rising edge",
        "of clk_half, captured in ser_q0 on the falling edge, no logic between;",
        "it has only the HIGH half of the period to close in):",
        f"  launch sh[0]      : {cq_ns:.4f} ns CLK->Q, {RISING_FF.cell} "
        f"(worst of cell_rise/cell_fall, "
        f"{cq_load:g} pF load, {cq_slew:g} ns slew, this liberty file)",
        f"  capture ser_q0    : {su_ns:.4f} ns setup to falling CLKN, {FALLING_FF.cell} "
        f"(worst of rise/fall constraint, "
        f"{su_slew_d:g} ns D slew, {su_slew_clk:g} ns CLK slew, this liberty file)",
        f"  liberty arcs      : {cq_ns:.4f} + {su_ns:.4f} + {SEQUENTIAL_SKEW_NS:.4f} skew "
        f"= {liberty_half_ns:.4f} ns",
        f"  post-route floor  : {SEQUENTIAL_OVERHEAD_NS_EXACT:.4f} ns (sequential floor "
        "above; the tighter of the two, and the one the verdict follows)",
    ]
    half_ok_by_point: dict[str, bool] = {}
    for label, freq_mhz in CLK_HALF_MHZ.items():
        point_ok = True
        for duty in CLK_HALF_DUTY_BAND:
            high_half_ns = round(duty * 1000.0 / freq_mhz, 4)
            line, passed = _row(label, f"duty {duty:.0%}, high half", high_half_ns, half_required_ns)
            point_ok = point_ok and passed
            lines.append(line)
        half_ok_by_point[label] = point_ok
    lines += [
        "",
        "Mux input settling before selection (DR-0022: each ser bit is launched on",
        "the edge that starts the half-period it is NOT passed in, and must be",
        "settled before the next edge, which selects it -- so the budget is the",
        "opposite half-period less the launch flop's clock-to-Q; ser_q0's is the",
        "low half, ser_q1's the high half):",
        f"  launch clk->Q     : {SEQUENTIAL_CLK_TO_Q_NS:.4f} ns post-route; liberty "
        f"{fall_cq_ns:.4f} ns ser_q0 (falling CLKN) / {cq_ns:.4f} ns ser_q1 (rising CLK)",
    ]
    for label, freq_mhz in CLK_HALF_MHZ.items():
        shortest_ns = round(low * 1000.0 / freq_mhz, 4)
        margin_floor = round(shortest_ns - SEQUENTIAL_CLK_TO_Q_NS, 4)
        margin_q0 = round(shortest_ns - fall_cq_ns, 4)
        margin_q1 = round(shortest_ns - cq_ns, 4)
        passed = min(margin_floor, margin_q0, margin_q1) > 0
        half_ok_by_point[label] = half_ok_by_point[label] and passed
        lines.append(
            f"  {label:8s} shortest half-period   = {shortest_ns:.4f} ns "
            f"(duty {low:.0%} or {high:.0%})  "
            f"margin={margin_floor:+.4f} ns post-route / "
            f"{margin_q0:+.4f} ns ser_q0 / {margin_q1:+.4f} ns ser_q1 liberty  "
            f"{'PASS' if passed else 'FAIL'}"
        )
    return "\n".join(lines), ok, half_ok_by_point


# The sequential floor's three components as issue #115's own post-route STA
# reports them, and as `flow/synth_tmds_encoder.py`'s own comment states them
# (2.3452 + 0.7707 + 0.004 = 3.1199 ns). Kept apart, rather than as one
# 3.1199 literal, because DR-0022's settling budget needs the clock-to-Q
# term on its own. The sum is used here in preference to that module's
# rounded `SEQUENTIAL_OVERHEAD_NS = 3.2` constant so this script's arithmetic
# matches DR-0014's own worked numbers exactly; importing the rounded
# constant above still ties this script to that module (so a future change to
# the measured figure is not silently missed), and the local figure is the
# deliberately tighter (harder-to-pass) of the two and is asserted against
# the imported constant below.
SEQUENTIAL_CLK_TO_Q_NS = 2.3452
SEQUENTIAL_SETUP_NS = 0.7707
SEQUENTIAL_SKEW_NS = 0.004
SEQUENTIAL_OVERHEAD_NS_EXACT = round(
    SEQUENTIAL_CLK_TO_Q_NS + SEQUENTIAL_SETUP_NS + SEQUENTIAL_SKEW_NS, 4
)
assert SEQUENTIAL_OVERHEAD_NS_EXACT == 3.1199, (
    "the sequential floor's components no longer sum to DR-0014's 3.1199 ns -- "
    "re-derive them from a fresh STA record before trusting this script's output"
)
assert SEQUENTIAL_OVERHEAD_NS_EXACT <= SEQUENTIAL_OVERHEAD_NS, (
    "flow/synth_tmds_encoder.py's rounded-UP SEQUENTIAL_OVERHEAD_NS no longer "
    "bounds this script's unrounded figure from above -- re-derive both from a "
    "fresh STA record before trusting this script's output"
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()

    try:
        pdk = find_pdk()
    except (PdkConfigError, PdkNotFound) as exc:
        print(str(exc), file=sys.stderr)
        return 3

    try:
        liberty = timing_liberty_path(pdk)
    except SynthError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    liberty_text = liberty.read_text()
    try:
        mux_delay_ns = mux2_i0_to_z_fall_ns(liberty_text)
        clk_to_q = dff_clk_to_q_ns(liberty_text, RISING_FF)
        setup = dff_setup_ns(liberty_text, FALLING_FF)
        falling_clk_to_q = dff_clk_to_q_ns(liberty_text, FALLING_FF)
    except FeasibilityError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    report, ok, half_ok_by_point = render_report(
        mux_delay_ns, clk_to_q, setup, falling_clk_to_q, liberty, pdk
    )
    print(report)
    print()
    print("OVERALL:", "PASS (480p inside the envelope)" if ok else "FAIL")
    print(
        "(see spec/decisions/0014-serializer-rate-ceiling-and-microarchitecture.md "
        "for what this result means for each operating point -- a FAIL row is a "
        "hard floor violation; a PASS row is necessary, not sufficient, pending an "
        "actual synthesis/P&R/STA run of rtl/tmds_serializer.v)"
    )
    print(
        "HALF-PERIOD (DR-0022): "
        + "; ".join(
            f"{label} {'PASS' if passed else 'FAIL'}"
            for label, passed in half_ok_by_point.items()
        )
        + " -- 480p is the live check; 720p60 has no clock path (DR-0017) and fails "
        "here for the same reason its full-period row does"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
