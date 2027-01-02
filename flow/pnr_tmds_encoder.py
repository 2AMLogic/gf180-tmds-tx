#!/usr/bin/env python3
"""OpenROAD place-and-route driver for `tmds_encoder` (issue #84).

A command reference: inputs, invocation, outputs, and the reason for each
decision that the generated script, the evidence records and the layout
guide send readers here for. The commands themselves are in `build_tcl` and
in each run's saved `.pnr.tcl`, and are not restated here.

## Required inputs

  flow/tmds_encoder/netlist/tmds_encoder.synth.v   netlist, used as committed
  flow/tmds_encoder/pnr/tracks.tcl, pdn.tcl        routing tracks, power grid

Plus the gf180mcu PDK (its `gf180mcu_fd_sc_mcu9t5v0` standard cells), the
`klayout` PyPI package and OpenROAD on `PATH`, run in the pinned
`openroad/orfs` image, whose gf180 KLayout technology file and layer map the
GDS merge reads ("Pinned toolchain" in `flow/README.md`).

## Invocation

    python3 flow/pnr_tmds_encoder.py [--no-record] [--skip-gds]

Floorplan, tap/endcap, power grid, placement, clock-tree synthesis, setup
repair, hold repair, routing and filler insertion in OpenROAD, then the
DEF->GDS merge. No timing-closure verdict is made here: that is
`flow/sta_tmds_encoder.py`'s, re-run against the routed DEF this writes.

## Outputs

  flow/tmds_encoder/pnr/tmds_encoder.def        routed DEF
  layout/gds/tmds_encoder.gds                   block-level GDS
  flow/tmds_encoder/reports/<record-id>.pnr.tcl, .pnr.log, .gds_merge.log
                                                exact OpenROAD script, the logs
  flow/tmds_encoder/records/<record-id>.md      append-only evidence record

## Two mechanical, zero-semantic-impact Verilog preprocessing steps

OpenROAD's Verilog reader is a simplified structural parser and cannot take
two constructs in the committed netlist. `preprocess_netlist_for_openroad`
fixes both in a `flow/build/` scratch copy; the committed file is never
touched.

1. ``wire signed [N:0] <net>;`` loses ``signed``: the reader rejects it
   (``STA-0171 syntax error``), and nothing reads the signedness of a wire
   in a gate-level netlist.
2. Dead ties such as ``assign cnt[0] = 1'h0;`` are dropped: the reader turns
   the literal-0 driver into a ``zero_`` net of ``SignalType GROUND`` that
   TritonRoute refuses to route (``DRT-0305``), and `repair_tie_fanout` does
   not fire on a zero-fanout net. Yosys folded every reader of those bits to
   a constant (the running-disparity accumulator's LSB and both deltas'
   LSBs, all structurally even, and the two candidate-word bits that do not
   depend on the inversion decision), so each has zero fanout; the function
   proves that every run, and raises on a live assign or on one in a form it
   does not recognize.

## Clock-tree synthesis (issue #100)

Runs between placement and routing, at the period synthesis targets
(`CTS_PERIOD_NS`). #84 skipped it for want of a clock period; #100's
timing-driven resynthesis set one, so the clock is balanced rather than
routed as a signal net.

  - Hold is repaired after the tree is built: the inserted buffers change
    each register's clock insertion delay, which can turn a passing hold
    path into a violation.
  - The boundary constraints mirror the SDC `flow/sta_tmds_encoder.py`
    generates, so the resizer's view of the I/O boundary is no looser than
    the one the post-route timing record checks.
  - The root and internal tree buffers are named (`CTS_ROOT_BUF`,
    `CTS_TREE_BUF`, issue #115). Clock insertion delay is a setup-timing
    term here, not just a skew term: with TritonCTS's default root buffer
    the launching register's clock arrived later than the capturing
    register's on this design, a one-for-one subtraction from setup slack.
    The default and the measured gain are at `CTS_ROOT_BUF`.

## Two-corner optimization: setup at the slow corner, hold at the nominal one (issue #115)

`define_corners` declares two liberty corners, one per `repair_timing` pass:

  - **Setup** at `SETUP_CORNER` (`ss_125C_3v00`), the worst setup corner
    `flow/sta_tmds_encoder.py` signs off against and the one synthesis maps
    against. The nominal corner has nanoseconds of setup slack on this
    design, which gives a resizer nothing to do. Setup runs before hold:
    there is no point protecting a hold path that setup repair is about to
    restructure.
  - **Hold** at `HOLD_CORNER` (`tt_025C_3v30`), the single corner every
    earlier revision of this driver read, so the hold side is unchanged.

Both passes run before routing, against a placement-stage estimate that is
optimistic relative to the post-route extraction timing signs off against.
`SETUP_MARGIN_NS` and `HOLD_MARGIN_NS` pad the repair targets for that gap;
each constant carries the measurement that sized it.

Setup repair upsizes instances, so the routed DEF can name a different drive
strength than the committed netlist. `assert_def_matches_netlist` in
`flow/sta_tmds_encoder.py` accepts a drive-strength-only difference, rejects
any change of logic function, and names every resized instance in the
evidence record; its docstring says why the check relaxes that far and no
further.

## GDS streamout: DEF+LEF -> GDS, and a DBU mismatch that dropped most vias

`klt` (this repo's klayout-tools wrapper) does **not** expose DEF+LEF-to-GDS
streamout as a CLI verb of its own; the capability exists only as an internal
step of `klt place-and-route` (post-`v0.2.0`), which does not do the
tapcell/PDN/filler insertion this block needs. So this script runs the P&R
stages in OpenROAD directly, then merges the routed DEF into GDS in-process
through the `klayout` PyPI package's `klayout.db` module (never a `klayout`
subprocess) -- the same in-process approach `klt place-and-route`'s own merge
step uses.

The merge silently corrupts geometry unless two database-unit (DBU)
constraints both hold. Both produced real defects while this driver was being
built and were fixed at the root, not worked around; `merge_gds` now enforces
both, and any change to it must keep them:

1. **The DEF/LEF reader's DBU must equal the tech LEF's ``DATABASE MICRONS``,
   or vias are dropped.** OpenROAD-flow-scripts' bundled gf180 KLayout tech
   file declares ``<dbu>0.001</dbu>`` while gf180mcu's tech LEF declares
   ``DATABASE MICRONS 2000`` -- a mismatch between two upstream platform
   files, not anything design-specific. KLayout's reader only warns (``DEF
   UNITS does not match reader DBU``) and silently drops most Via1/Via2 cut
   geometry (10 of ~708 expected Via1 cuts in one observed run; 1849/3858
   per layer once fixed). `merge_gds` reads the LEF's value with
   `tech_lef_database_microns`, and `write_dbu_corrected_lyt` rewrites every
   ``<dbu>`` entry in a scratch copy of the tech file to match before the
   merge. Filed as klayout-tools
   [#1029](https://github.com/2AMLogic/klayout-tools/issues/1029) and
   [#1032](https://github.com/2AMLogic/klayout-tools/issues/1032); #1032
   supersedes [#1031](https://github.com/2AMLogic/klayout-tools/issues/1031),
   whose initial via-naming diagnosis was wrong.

2. **The standard-cell GDS library must be rescaled when copied into the
   routed layout, or its dimensions are corrupted.** The library's native
   DBU is ``0.001`` (a GDS-stream convention, independent of the LEF's
   ``DATABASE MICRONS``), which after step 1 no longer equals the
   DEF-populated layout's, and ``Layout.read()`` into a populated
   ``Layout`` does not convert units -- it reassigns the whole layout's DBU
   with no rescale, corrupting every already-read DEF-derived coordinate
   (this design's real 158.21 um die width read back at roughly twice that)
   and, downstream, merging unrelated signal nets in layout-side LVS.
   `merge_gds` therefore reads the library into a separate ``Layout`` at
   its native DBU and copies every shape across with an explicit
   magnification transform (``cell_layout.dbu / main_layout.dbu``); see its
   comment for the mechanism. Not filed upstream: a caller-side bug in this
   driver's own first fix for step 1, not a `klt`/``klayout.db`` defect.

DRC and LVS results are not stated here; they belong to the layout revision
that produced them. For the revision you are evaluating, read (or re-run)
``layout/drc_reports/tmds_encoder.drc.json``/``.txt`` and
``layout/lvs_reports/tmds_encoder.lvs.json``/``.txt``. For the full
investigation behind this section, including the ``mim.space.1`` result an
earlier revision of this layout produced and the upstream issue filed for
it, see the evidence record
``flow/tmds_encoder/records/20260817-105608-049c240.md``.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if not __package__:  # launched by file path
    sys.path.insert(0, str(REPO_ROOT))

from sim.harness.pdk import Pdk, PdkConfigError, PdkNotFound, find_pdk  # noqa: E402
from flow import synth_tmds_encoder as synth  # noqa: E402  (reuses new_record_id, write_flow_record, TIMING_CORNER, TARGET_PERIOD_NS)

TOP = "tmds_encoder"

OUT_DIR = REPO_ROOT / "flow" / "tmds_encoder"
PNR_DIR = OUT_DIR / "pnr"
BUILD_DIR = REPO_ROOT / "flow" / "build"
REPORTS_DIR = OUT_DIR / "reports"

LAYOUT_GDS_DIR = REPO_ROOT / "layout" / "gds"
FINAL_DEF = PNR_DIR / "tmds_encoder.def"
FINAL_GDS = LAYOUT_GDS_DIR / "tmds_encoder.gds"

STD_CELL_LIB = synth.STD_CELL_LIB
STD_CELL_CORNER = synth.STD_CELL_CORNER
# Two-corner timing view for the resizer (issue #115). Which `repair_timing`
# pass is aimed at which corner, and why, is in this module's docstring,
# "Two-corner optimization: setup at the slow corner, hold at the nominal
# one".
SETUP_CORNER = synth.TIMING_CORNER  # ss_125C_3v00
HOLD_CORNER = STD_CELL_CORNER  # tt_025C_3v30
SITE = "GF018hv5v_green_sc9"
CORE_UTILIZATION = 35  # percent -- see evidence record for the resulting effective utilization
PLACE_DENSITY = 0.45
CORE_SPACE_UM = 4

# Clock-tree synthesis (issue #100) -- see this module's docstring
# "Clock-tree synthesis" section. Same period synth_tmds_encoder.py's ABC
# mapping now targets (spec/tmds-tx.md §2's 720p60 pixel clock).
CTS_PERIOD_NS = synth.TARGET_PERIOD_NS
# Candidate buffer cells for CTS -- every clkbuf_* drive strength the library
# ships, so OpenROAD's CTS engine can pick the size each level of the tree
# needs rather than being limited to one.
CTS_BUF_LIST = [f"{STD_CELL_LIB}__clkbuf_{d}" for d in (1, 2, 3, 4, 8, 12, 16, 20)]
# Root/internal clock-tree buffers (issue #115), named explicitly rather than
# left to TritonCTS's default, which is the *first* entry of `-buf_list`,
# i.e. the weakest `clkbuf_1`. Why that costs setup slack is in this module's
# docstring, "Clock-tree synthesis". Measured, not guessed: naming them was
# worth 0.2148 ns of worst-corner setup slack on this design (-0.5397 ns ->
# -0.3249 ns at `ss_125C_3v00`) with no other change in the same run.
# `CTS_BUF_LIST` is left as-is, so CTS still picks per-level sizes for the
# leaves.
CTS_ROOT_BUF = f"{STD_CELL_LIB}__clkbuf_16"
CTS_TREE_BUF = f"{STD_CELL_LIB}__clkbuf_8"

# Per-layer resistance/capacitance for `estimate_parasitics -placement`
# (issue #115). Values copied verbatim from OpenROAD-flow-scripts' own gf180
# platform deck, `flow/platforms/gf180/setRC.tcl` in the pinned
# `openroad/orfs` image -- the same upstream, platform-authored numbers ORFS
# uses for every gf180 design, not numbers invented here. Ohms/square and
# farads/meter, OpenROAD's `set_layer_rc` units.
#
# Before this, no `set_wire_rc`/`set_layer_rc` was configured at all, so the
# placement-stage estimate was literally zero-wire-load (the `EST-0018 wire
# capacitance for corner ... is zero` warnings in this driver's own log were
# not cosmetic). That was survivable for `repair_timing -hold`, which only
# adds delay, but `repair_timing -setup` refuses to run without it outright
# (`RSZ-0089 Could not find a resistance value for any corner`), and it is
# the direct cause of the estimate-vs-extracted hold gap `HOLD_MARGIN_NS`
# below exists to paper over.
WIRE_RC_LAYERS = {
    "Metal2": (2.25636e-04, 1.35357e-04),
    "Metal3": (2.25636e-04, 1.46141e-04),
    "Metal4": (2.25637e-04, 1.50688e-04),
    "Metal5": (5.85545e-05, 1.55595e-04),
}
WIRE_RC_SIGNAL_LAYER = "Metal2"  # ORFS gf180's own choice for signal nets
WIRE_RC_CLOCK_LAYER = "Metal5"  # ...and for clock nets
# Hold-repair margin (issue #100). `repair_timing -hold` runs pre-route,
# against `estimate_parasitics -placement`'s RC estimate; the real
# post-route parasitics `flow/sdf_tmds_encoder.py` later extracts (OpenRCX,
# actual routed geometry) are not yet available at this point in the flow.
# Found directly (not assumed), before `WIRE_RC_LAYERS` above was configured
# and that estimate still had no wire load: a first `repair_timing -hold`
# run with no margin closed hold to +0.003 ns WNS against the estimate, but
# the post-route multi-corner STA re-check (`flow/sta_tmds_encoder.py`)
# still found small hold violations at 4/5 corners (worst -0.1401 ns,
# `ss_n40C_3v00`) once real extracted parasitics were used -- the
# estimate-vs-extracted gap, not a cross-corner issue (even `tt_025C_3v30`,
# the corner this repair step's own liberty targets, still failed by
# -0.0412 ns). This margin pads the repair target well past that measured
# gap so the post-route re-check has real, not estimate-derived, headroom.
HOLD_MARGIN_NS = 0.25
# Setup-repair margin (issue #115), for exactly the reason `HOLD_MARGIN_NS`
# above exists: `repair_timing` runs pre-route against `estimate_parasitics
# -placement`, and that estimate is optimistic relative to the post-route
# OpenRCX extraction `flow/sta_tmds_encoder.py` signs off against. Measured,
# not guessed: with no margin, `repair_timing -setup` reported `RSZ-0098 No
# setup violations found` at `SETUP_CORNER` and did nothing at all, while the
# post-route re-check on that same layout came back at -0.0706 ns. This margin
# is what makes the resizer optimize the paths that are actually going to be
# tight once real parasitics land.
SETUP_MARGIN_NS = 0.5

# OpenROAD-flow-scripts' bundled, gf180-platform-specific streamout assets
# this driver reuses read-only for the GDS merge step -- static PDK viewer
# metadata (KLayout technology file + GDS layer map), not design data. Paths
# are inside the `openroad/orfs` container image this driver was run
# through; see flow/README.md's "Pinned toolchain".
ORFS_GF180_PLATFORM = Path("/OpenROAD-flow-scripts/flow/platforms/gf180")
ORFS_KLAYOUT_LYT = ORFS_GF180_PLATFORM / "KLayout" / "gf180mcu_5LM_1TM_9K_9t.lyt"
ORFS_LAYER_MAP = ORFS_GF180_PLATFORM / "gds" / "9t" / "gf180mcu_5LM_1TM_9K_9t_edi2gds.layermap"

_DATABASE_MICRONS_RE = re.compile(r"DATABASE\s+MICRONS\s+(\d+)")
_LYT_DBU_RE = re.compile(r"<dbu>[^<]*</dbu>")
# A cell type anywhere on a line, and the start of any `#` parameter override.
# `header` marks a module being defined rather than instantiated.
_CELL_TYPE_RE = re.compile(
    r"(?P<header>\b(?:macro)?module\s+(?:(?:automatic|static)\s+)?\\?)?"
    rf"\b(?P<cell>{STD_CELL_LIB}__\w+)\b\s*(?P<override>#\s*[`\w.]*\s*)?"
)
# An instance name (possibly a macro), an optional array range, then `(`.
_INSTANCE_NAME_RE = re.compile(r"\s*(\\\S+|`?[A-Za-z_][^\s(]*)(?:\s*\[[^\]]*\])?\s*\(")
# Escaped identifiers may contain parentheses, so they are matched whole.
_PAREN_RE = re.compile(r"\\\S+|[()]")
# A comment, or a token that may legally contain comment markers (a string or
# an escaped identifier), which has to be matched so it is skipped over.
_COMMENT_OR_OPAQUE_RE = re.compile(
    r'(?P<comment>//[^\n]*|/\*.*?\*/)|(?P<string>"(?:\\.|[^"\\\n])*")|\\\S+', re.DOTALL
)


class PnrError(RuntimeError):
    pass


def _skip_parens(text: str, pos: int) -> int:
    """Return the offset after the parenthesized group at `pos`."""
    depth = 0
    for token in _PAREN_RE.finditer(text, pos):
        depth += {"(": 1, ")": -1}.get(token[0], 0)
        if depth == 0:
            return token.end()
    return len(text)


def instance_declarations(text: str) -> list[tuple[str, str]]:
    """Return each standard-cell (cell type, instance name) pair in source order.

    Comments count as whitespace, as they do to a Verilog compiler, and string
    contents are never declarations. Module headers are not instances, and a
    parameter override is skipped to reach the instance name.
    """
    text = _COMMENT_OR_OPAQUE_RE.sub(
        lambda m: " " if m["comment"] else '""' if m["string"] else m[0], text
    )
    declarations = []
    pos = 0
    while cell := _CELL_TYPE_RE.search(text, pos):
        pos = cell.end()
        if cell["header"]:
            continue
        if cell["override"] and text.startswith("(", pos):
            pos = _skip_parens(text, pos)
        if name := _INSTANCE_NAME_RE.match(text, pos):
            declarations.append((cell["cell"], name[1]))
            pos = name.end()
    return declarations


def netlist_instances(text: str) -> dict[str, str]:
    """Map instance names to cell types in a flat netlist."""
    return {name: cell for cell, name in instance_declarations(text)}


def lef_paths(pdk: Pdk) -> tuple[Path, Path]:
    """The tech LEF and standard-cell LEF. Callers check their other inputs."""
    base = pdk.path / "libs.ref" / STD_CELL_LIB
    tech_lef = base / "techlef" / f"{STD_CELL_LIB}__nom.tlef"
    sc_lef = base / "lef" / f"{STD_CELL_LIB}.lef"
    for p in (tech_lef, sc_lef):
        if not p.is_file():
            raise PnrError(f"expected gf180mcu PDK file not found: {p}")
    return tech_lef, sc_lef


#: A top-level continuous assignment in the written netlist, e.g.
#: `  assign cnt[0] = 1'h0;` or `  assign word_keep_s3[9:8] = { 1'h0, qm8_s3 };`.
_ASSIGN_RE = re.compile(
    r"^  assign (?P<net>\w+)\[(?P<msb>\d+)(?::(?P<lsb>\d+))?\] = [^;]+;\n",
    re.MULTILINE,
)

#: `wire signed [...] foo;` -- the signedness annotation OpenROAD's reader
#: rejects. Matched generically (any net), not by name: DR-0009's four-stage
#: encoder synthesizes several signed nets (`cnt`, both candidate accumulator
#: deltas) where the pre-DR-0009 netlist had exactly one (`cnt`).
_SIGNED_WIRE_RE = re.compile(r"^(?P<lead>\s*wire )signed (?P<rest>\[)", re.MULTILINE)


def _strip_dead_tie_assigns(text: str) -> str:
    """Strip top-level bit-select assignments or raise if any are unrecognized or live."""
    all_assigns = re.findall(r"^  assign .*$", text, re.MULTILINE)
    removed: list[re.Match[str]] = []

    def remove_assign(match: re.Match[str]) -> str:
        removed.append(match)
        return ""

    without_assigns, recognized = _ASSIGN_RE.subn(remove_assign, text)
    if len(all_assigns) != recognized:
        raise PnrError(
            f"netlist has {len(all_assigns)} top-level continuous assignment(s) but only "
            f"{recognized} match the bit-select dead-tie form -- an unrecognized "
            "assignment cannot be dropped; investigate the netlist before using it; "
            "investigate before place-and-route"
        )

    # Check individual bits even for a range LHS such as word_keep_s3[9:8].
    # A literal search also catches cell pins such as .A(cnt[0]).
    live = [target for target in _assign_target_bits(removed) if target in without_assigns]
    if live:
        raise PnrError(
            "netlist contains top-level continuous assignment(s) whose target bits "
            f"are actually read: {', '.join(live)} -- dropping the assignment would "
            "lose its driver; investigate the netlist before using it; investigate before place-and-route"
        )
    return without_assigns


def _assign_target_bits(removed: list[re.Match[str]]) -> Iterator[str]:
    """Yield every ``<net>[<bit>]`` the removed assignments drive."""
    for m in removed:
        msb = int(m.group("msb"))
        lsb = int(m.group("lsb")) if m.group("lsb") is not None else msb
        lo, hi = min(msb, lsb), max(msb, lsb)
        for bit in range(lo, hi + 1):
            yield f"{m.group('net')}[{bit}]"


def preprocess_netlist_for_openroad(src: Path, dst: Path) -> None:
    """Strip validated dead ties and wire signedness from the OpenROAD input copy."""
    text = _strip_dead_tie_assigns(src.read_text())
    text = _SIGNED_WIRE_RE.sub(lambda m: m.group("lead") + m.group("rest"), text)
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(text)


def build_io_constraints() -> str:
    """Render the encoder I/O constraints shared by P&R and post-route STA."""
    return f"""\
# No block-boundary timing budget has been ratified for this block, so none
# is assumed: the whole period is available to the I/O paths. This is the
# most optimistic legal choice -- real surrounding logic can only make these
# slacks worse -- so a violation reported under it is a real violation.
set non_clk_inputs [get_ports {{data[*] ctrl[*] de rst}}]
set_input_delay 0.0000 -clock clk $non_clk_inputs
set_output_delay 0.0000 -clock clk [all_outputs]

# Stated design assumptions, not measurements: drive every primary input
# with the library's smallest inverter, and load every output with 4x that
# inverter's own input capacitance ({synth.DRIVING_CELL_INPUT_CAP_PF} pF).
set_driving_cell -lib_cell {synth.DRIVING_CELL} -pin {synth.DRIVING_CELL_PIN} $non_clk_inputs
set_load {synth.OUTPUT_LOAD_PF} [all_outputs]"""


def build_tcl(
    tech_lef: Path,
    sc_lef: Path,
    setup_liberty: Path,
    nominal_liberty: Path,
    pnr_input: Path,
    routed_def: Path,
) -> str:
    return f"""\
read_lef {tech_lef}
read_lef {sc_lef}
define_corners {SETUP_CORNER} {HOLD_CORNER}
read_liberty -corner {SETUP_CORNER} {setup_liberty}
read_liberty -corner {HOLD_CORNER} {nominal_liberty}
read_verilog {pnr_input}
link_design {TOP}

initialize_floorplan -utilization {CORE_UTILIZATION} -aspect_ratio 1 -core_space {CORE_SPACE_UM} -site {SITE}

source {PNR_DIR}/tracks.tcl

place_pins -hor_layers Metal3 -ver_layers Metal4

tapcell -distance 100 -tapcell_master {STD_CELL_LIB}__filltie -endcap_master {STD_CELL_LIB}__endcap

source {PNR_DIR}/pdn.tcl
pdngen

global_placement -density {PLACE_DENSITY}
detailed_placement
optimize_mirroring

# Clock-tree synthesis (issue #100) -- see this module's docstring "Clock-tree
# synthesis" section for the full recipe and rationale.
create_clock -name clk -period {CTS_PERIOD_NS:.4f} [get_ports clk]

{build_io_constraints()}

# Placement-stage RC estimate (issue #115) -- see WIRE_RC_LAYERS.
{chr(10).join(f"set_layer_rc -layer {layer} -resistance {r:.5E} -capacitance {c:.5E}" for layer, (r, c) in WIRE_RC_LAYERS.items())}
set_wire_rc -signal -layer {WIRE_RC_SIGNAL_LAYER}
set_wire_rc -clock -layer {WIRE_RC_CLOCK_LAYER}

estimate_parasitics -placement
clock_tree_synthesis -buf_list {{{" ".join(CTS_BUF_LIST)}}} \\
    -root_buf {CTS_ROOT_BUF} -tree_buf {CTS_TREE_BUF} -sink_clustering_enable
set_propagated_clock [all_clocks]
estimate_parasitics -placement
detailed_placement

# Setup repair (issue #115). Runs against the two-corner timing view defined
# above, so the slack it optimizes is the one at `{SETUP_CORNER}` -- the corner
# 720p60 setup actually has to close at -- rather than at the nominal corner,
# which has multiple nanoseconds of slack and would give the resizer nothing
# to do. Setup before hold, the conventional order: hold repair adds delay,
# and there is no point protecting hold on a path setup repair is about to
# restructure.
estimate_parasitics -placement
repair_timing -setup -setup_margin {SETUP_MARGIN_NS}
detailed_placement

# Hold repair (issue #100 step 2): CTS changes per-register clock insertion
# delay, which can turn a pre-CTS-passing hold path into a violation even
# though hold is clock-period-independent (see #83's record, "Known
# limitations" 1). repair_timing legalizes via another detailed_placement.
estimate_parasitics -placement
repair_timing -hold -hold_margin {HOLD_MARGIN_NS}
detailed_placement

global_route
detailed_route -output_drc {BUILD_DIR}/route_drc.rpt -output_maze {BUILD_DIR}/maze.log

filler_placement {STD_CELL_LIB}__fill_*

write_def {routed_def}
write_verilog {BUILD_DIR}/tmds_encoder.pnr.v
write_db {BUILD_DIR}/tmds_encoder.odb

exit
"""


def copy_inputs(rid: str, *sources: Path) -> tuple[Path, ...]:
    """Copy shared inputs once so every check, tool pass and hash uses the same bytes.

    Upstream drivers publish by rename, so each copy captures a complete
    revision. The copies are independent: a new DEF can be available while
    the SPEF still describes the previous layout.
    """
    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    run_dir = Path(tempfile.mkdtemp(prefix=f"{rid}.", dir=BUILD_DIR))
    copies = tuple(run_dir / source.name for source in sources)
    for source, copy in zip(sources, copies):
        shutil.copyfile(source, copy)
    return copies


def run_openroad_script(
    script_path: Path, *, cwd: Path | None = None
) -> subprocess.CompletedProcess[str]:
    """Run an existing Tcl file and capture both output streams."""
    return subprocess.run(
        ["openroad", "-no_init", "-exit", str(script_path)],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )


def run_openroad(script: str, log_path: Path) -> tuple[int, str]:
    """Save the Tcl beside its combined OpenROAD log and return the status and log text.

    Creating the Tcl claims both names. Two runs started on one commit in the
    same second share a record ID, so an existing script belongs to another
    run: raises ``PnrError`` without launching, leaving its script and log.
    """
    log_path.parent.mkdir(parents=True, exist_ok=True)
    script_path = log_path.with_suffix(".tcl")
    try:
        with script_path.open("x") as handle:
            handle.write(script)
    except FileExistsError:
        raise PnrError(
            f"OpenROAD script {script_path} already exists -- refusing to overwrite another run's"
        ) from None
    result = run_openroad_script(script_path, cwd=REPO_ROOT)
    log_text = (result.stdout or "") + (result.stderr or "")
    log_path.write_text(log_text)
    return result.returncode, log_text


def publish_def(run_def: Path) -> None:
    """Replace ``FINAL_DEF`` with a copy of ``run_def`` in one step.

    A reader that has ``FINAL_DEF`` open keeps the complete revision it opened.
    ``run_def``'s directory name is unique to the run, and so is the staged copy's.
    """
    FINAL_DEF.parent.mkdir(parents=True, exist_ok=True)
    staged = FINAL_DEF.with_name(f".{FINAL_DEF.name}.{run_def.parent.name}")
    try:
        shutil.copyfile(run_def, staged)
        os.replace(staged, FINAL_DEF)
    finally:
        staged.unlink(missing_ok=True)


def require_output(output: Path, destination: Path) -> None:
    """Refuse OpenROAD's success unless it wrote ``output``, staged for ``destination``."""
    problem = synth.output_problem(output)
    if problem:
        raise PnrError(f"openroad reported success but {destination} {problem}")


def openroad_failed(
    returncode: int, log_text: str, log_path: Path, *, check_bracketed: bool = True
) -> bool:
    """Report a nonzero exit or ``Error:`` in the OpenROAD log.

    SDF and STA also reject ``[ERROR`` anywhere in the log. P&R skips that check.
    """
    if returncode != 0 or "Error:" in log_text or (check_bracketed and "[ERROR" in log_text):
        print(f"ERROR: openroad exited {returncode} -- see {log_path}", file=sys.stderr)
        return True
    return False


def openroad_version(log_text: str) -> str:
    m = re.search(r"^OpenROAD (\S+)", log_text, re.MULTILINE)
    return m.group(1) if m else "unknown"


def tech_lef_database_microns(tech_lef: Path) -> int:
    """The tech LEF's own `DATABASE MICRONS <N>` value -- see this module's
    docstring's "GDS streamout" section for why this must match the KLayout
    tech file's own `<dbu>` during the DEF->GDS merge, and what silently
    goes wrong (dropped via-cut geometry) when it doesn't."""
    m = _DATABASE_MICRONS_RE.search(tech_lef.read_text())
    if not m:
        raise PnrError(f"could not find 'DATABASE MICRONS <N>' in {tech_lef}")
    return int(m.group(1))


def write_dbu_corrected_lyt(src_lyt: Path, dst_lyt: Path, database_microns: int) -> None:
    """Write a copy of `src_lyt` (OpenROAD-flow-scripts' bundled gf180
    KLayout tech file) with every `<dbu>...</dbu>` entry rewritten to match
    `database_microns` (`1 / database_microns`), instead of that file's own
    stock `0.001` (1000 units/micron) -- gf180mcu's tech LEF declares 2000.
    See this module's docstring's "GDS streamout" section."""
    text = src_lyt.read_text()
    dbu = 1.0 / database_microns
    fixed, n = _LYT_DBU_RE.subn(f"<dbu>{dbu:g}</dbu>", text)
    if n == 0:
        raise PnrError(f"found no '<dbu>...</dbu>' entries to rewrite in {src_lyt}")
    dst_lyt.parent.mkdir(parents=True, exist_ok=True)
    dst_lyt.write_text(fixed)


def merge_gds(def_path: Path, tech_lef: Path, sc_lef: Path, cell_gds: Path, log_path: Path) -> str:
    """Merge the DEF into GDS and return the KLayout version used.

    Runs in-process via the `klayout` PyPI package's
    `klayout.db` module (never a `klayout` subprocess) -- ported from
    OpenROAD-flow-scripts' `flow/util/def2stream.py`, the same source
    `klt place-and-route`'s own in-process merge step was ported from. See
    this module's docstring's "GDS streamout" section for why this
    reimplements that step instead of shelling out to it, and for the
    DBU-mismatch defect this function's `write_dbu_corrected_lyt` call
    fixes. Raises `PnrError` on any merge failure (bad DEF, unmatched
    macro/LEF cell, etc.) -- never a silent empty/partial GDS."""
    import klayout.db as kdb  # local import -- only needed for this step

    corrected_lyt = BUILD_DIR / "gf180mcu_5LM_1TM_9K_9t.dbu_corrected.lyt"
    write_dbu_corrected_lyt(ORFS_KLAYOUT_LYT, corrected_lyt, tech_lef_database_microns(tech_lef))

    tech = kdb.Technology()
    tech.load(str(corrected_lyt))
    opts = tech.load_layout_options
    opts.lefdef_config.map_file = str(ORFS_LAYER_MAP)
    opts.lefdef_config.lef_files = [str(tech_lef), str(sc_lef)]

    main_layout = kdb.Layout()
    try:
        main_layout.read(str(def_path), opts)
    except Exception as exc:  # klayout raises RuntimeError for bad/unknown streams
        raise PnrError(f"could not read DEF '{def_path}' for GDS merge: {exc}") from exc

    top_cell = main_layout.cell(TOP)
    if top_cell is None:
        raise PnrError(f"DEF '{def_path}' does not define top cell '{TOP}'")
    top_cell_index = top_cell.cell_index()

    # Clear every non-top cell except LEF-via cells (KLayout prepends "VIA_"
    # when reading a DEF that instantiates a LEF via) and DEF fill cells --
    # matching def2stream.py's own orphan-cell handling exactly.
    for cell in main_layout.each_cell():
        if cell.cell_index() != top_cell_index:
            if not cell.name.startswith("VIA_") and not cell.name.endswith("_DEF_FILL"):
                cell.clear()

    # The standard-cell GDS library is at its own native DBU (0.001, i.e.
    # 1000 units/micron -- a GDS-stream-format convention, independent of
    # and NOT required to match the tech LEF's `DATABASE MICRONS` value used
    # above), which after `write_dbu_corrected_lyt` no longer equals
    # `main_layout.dbu` (0.0005 for this design). `Layout.read()` merging a
    # second file into an already-populated `Layout` does **not** convert
    # units -- confirmed live: it silently reassigns the *whole* layout's
    # `dbu` to the incoming file's own value, with **no rescale** of
    # previously-read content, corrupting every already-read DEF-derived
    # coordinate (e.g. a real 158.21 um top-level dimension silently read
    # back as ~316 um, exactly 2x, after a naive `main_layout.read(cell_gds)`
    # call -- caught before this fix shipped, not a hypothetical). So the
    # cell library is read into its own, separate `Layout` at its own native
    # dbu, and every shape is copied across with an explicit magnification
    # transform (`cell_layout.dbu / main_layout.dbu`) instead -- this GDS
    # library is flat (no cell in it instantiates another; verified via
    # `child_instances()` while building this driver), so a per-cell,
    # per-layer shape copy is sufficient; it would need to be a recursive
    # `copy_tree`-with-transform if that were ever not true.
    cell_layout = kdb.Layout()
    try:
        cell_layout.read(str(cell_gds))
    except Exception as exc:
        raise PnrError(f"could not read standard-cell GDS view '{cell_gds}' for GDS merge: {exc}") from exc

    mag = cell_layout.dbu / main_layout.dbu
    cell_trans = kdb.ICplxTrans(mag)
    for src_cell in cell_layout.each_cell():
        dst_cell = main_layout.cell(src_cell.name) or main_layout.create_cell(src_cell.name)
        for src_lyr in cell_layout.layer_indexes():
            src_shapes = src_cell.shapes(src_lyr)
            if src_shapes.is_empty():
                continue
            dst_lyr = main_layout.layer(cell_layout.get_info(src_lyr))
            dst_cell.shapes(dst_lyr).insert(src_shapes, cell_trans)

    top_only = kdb.Layout()
    top_only.dbu = main_layout.dbu
    top = top_only.create_cell(TOP)
    top.copy_tree(main_layout.cell(TOP))

    missing = sorted(cell.name for cell in top_only.each_cell() if cell.is_empty())
    if missing:
        raise PnrError(
            "DEF/GDS merge produced empty (unmatched) cells: "
            + ", ".join(missing[:10])
            + (f" (+{len(missing) - 10} more)" if len(missing) > 10 else "")
        )

    FINAL_GDS.parent.mkdir(parents=True, exist_ok=True)
    try:
        top_only.write(str(FINAL_GDS))
    except RuntimeError as exc:
        raise PnrError(f"could not write merged GDS '{FINAL_GDS}': {exc}") from exc
    log_path.write_text(
        "[INFO] All LEF cells have matching GDS/OAS cells\n"
        f"[INFO] wrote {FINAL_GDS} (dbu={top_only.dbu}, corrected tech file: {corrected_lyt})\n"
    )
    return kdb.__version__


def parse_utilization(log_text: str) -> dict[str, str]:
    fields = {}
    for pattern, key in (
        (r"Core area:\s+([\d.]+) um\^2", "core_area_um2"),
        (r"Total instances area:\s+([\d.]+) um\^2", "instances_area_um2"),
        (r"Effective utilization:\s+([\d.]+)", "effective_utilization"),
        (r"Number of instances:\s+(\d+)", "instance_count"),
        (r"Total wire length = ([\d.]+) um", "total_wire_length_um"),
        (r"Total number of vias = (\d+)", "via_count"),
    ):
        m = re.search(pattern, log_text)
        if m:
            fields[key] = m.group(1)
    return fields


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--no-record",
        action="store_true",
        help="skip the Markdown evidence record; the routed DEF, the GDS, the "
        "OpenROAD script and the logs are still written (for iterating on the recipe)",
    )
    parser.add_argument(
        "--skip-gds",
        action="store_true",
        help="run P&R only, skip the KLayout GDS merge step (implies --no-record: the evidence "
        "record claims a merged GDS, so none is written)",
    )
    args = parser.parse_args()

    try:
        pdk = find_pdk()
    except (PdkConfigError, PdkNotFound) as exc:
        print(str(exc), file=sys.stderr)
        return 3

    try:
        tech_lef, sc_lef = lef_paths(pdk)
        nominal_liberty = synth.liberty_path(pdk)
        setup_liberty = synth.liberty_path(pdk, SETUP_CORNER)
        cell_gds = pdk.path / "libs.ref" / STD_CELL_LIB / "gds" / f"{STD_CELL_LIB}.gds"
        if not args.skip_gds and not cell_gds.is_file():
            raise PnrError(f"expected gf180mcu PDK file not found: {cell_gds}")
    except (PnrError, synth.SynthError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    pnr_input = BUILD_DIR / "tmds_encoder.pnr_input.v"
    try:
        preprocess_netlist_for_openroad(synth.NETLIST_PATH, pnr_input)
    except PnrError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    when, rid = synth.new_record_id()
    log_path = REPORTS_DIR / f"{rid}.pnr.log"

    # Another run in this checkout can replace FINAL_DEF at any time, so this
    # run's DEF is hashed and merged from a directory no other run writes to.
    run_def = Path(tempfile.mkdtemp(prefix=f"{rid}.", dir=BUILD_DIR)) / FINAL_DEF.name
    script = build_tcl(tech_lef, sc_lef, setup_liberty, nominal_liberty, pnr_input, run_def)
    print(f"Place-and-routing {TOP} ...")
    try:
        returncode, log_text = run_openroad(script, log_path)
        if openroad_failed(returncode, log_text, log_path, check_bracketed=False):
            return 1
        require_output(run_def, FINAL_DEF)
    except PnrError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    def_sha256 = synth.sha256(run_def)
    publish_def(run_def)

    metrics = parse_utilization(log_text)
    print(f"OK: routed DEF written to {FINAL_DEF} ({metrics})")

    if args.skip_gds:
        print("OK: GDS merge skipped (--skip-gds); no evidence record written")
        return 0

    gds_log = REPORTS_DIR / f"{rid}.gds_merge.log"
    try:
        klayout_version = merge_gds(run_def, tech_lef, sc_lef, cell_gds, gds_log)
    except PnrError as exc:
        print(f"ERROR: GDS merge failed: {exc}", file=sys.stderr)
        return 1
    print(f"OK: merged GDS written to {FINAL_GDS} (see {gds_log})")

    if not args.no_record:
        status = synth.write_flow_record(
            rid,
            lambda sha, dirty: render_record(
                rid, when, pdk, metrics, dirty, sha, gds_log,
                or_version=openroad_version(log_text),
                klayout_version=klayout_version,
                def_sha256=def_sha256,
            ),
        )
        if status:
            return status

    return 0


def render_record(
    rid, when, pdk, metrics, dirty, sha, gds_log,
    *, or_version: str, klayout_version: str, def_sha256: str,
) -> str:
    netlist = Path(os.path.relpath(synth.NETLIST_PATH, REPO_ROOT)).as_posix()
    return f"""\
# Record {rid}

- **Record ID**: {rid}
- **Claim**: A block-level digital place-and-routed layout for `tmds_encoder`
  exists (DEF + merged GDS), built against the gate-level netlist issue #82
  produced (`{netlist}`, unmodified) and
  the gf180mcu `{STD_CELL_LIB}` standard-cell library at the `{STD_CELL_CORNER}`
  corner (spec/tmds-tx.md DR-0003's synthesized-domain corner, same as #82).
  Addresses #65 item 2 (layout) on the digital partition.
- **Scope**: Place-and-route -- floorplan, tap/endcap, PDN, placement,
  clock-tree synthesis, setup repair, hold repair, routing, filler insertion.
  No standalone timing-closure *verdict* is made here: whether setup and hold
  actually closed is `flow/sta_tmds_encoder.py`'s job, re-run against this
  record's DEF, and is not claimed by this record.
- **Tool versions**:
  - OpenROAD: `{or_version}` (run via the `openroad/orfs:latest`
    Docker image -- see `flow/README.md`'s "Pinned toolchain")
  - `klayout` PyPI package (`klayout.db`, GDS merge step only, in-process --
    never a `klayout` subprocess): `{klayout_version}`
  - gf180mcu PDK: variant `{pdk.variant}`, open_pdks `{pdk.version}` (via {pdk.source})
- **P&R configuration**:
  - Site: `{SITE}` (9-track, matching `{STD_CELL_LIB}`)
  - Floorplan: `initialize_floorplan -utilization {CORE_UTILIZATION} -aspect_ratio 1 -core_space {CORE_SPACE_UM}`
  - Placement: `global_placement -density {PLACE_DENSITY}`, then `detailed_placement` + `optimize_mirroring`
  - Tap/endcap: `tapcell -distance 100` (`{STD_CELL_LIB}__filltie` / `{STD_CELL_LIB}__endcap`)
  - PDN: `flow/tmds_encoder/pnr/pdn.tcl` (Metal1 followpins + Metal4/Metal5
    stripes, the same grid strategy OpenROAD-flow-scripts' own gf180 9-track
    platform config uses)
  - Timing (issues #100, #115): clock-tree synthesis, then setup repair, then
    hold repair, between placement and routing. The exact commands this run
    executed -- clock period, buffer cells, corners, margins -- are in this
    record's saved OpenROAD script,
    `flow/tmds_encoder/reports/{rid}.pnr.tcl`, not restated here; the
    rationale is in `flow/pnr_tmds_encoder.py`'s "Clock-tree synthesis" and
    "Two-corner optimization" sections. Whether timing closed is
    `flow/sta_tmds_encoder.py`'s verdict (see "Scope"), not this record's.
  - Routing: `global_route` + `detailed_route` (TritonRoute), Metal2-Metal5
    (IO pins on Metal3/Metal4)
  - Filler: `filler_placement {STD_CELL_LIB}__fill_*`
- **Result metrics** (from the captured OpenROAD log): {metrics}
- **Preprocessing** (mechanical, zero-semantic-impact, applied only to an
  in-memory/`flow/build/`-scratch copy fed to OpenROAD's simplified Verilog
  reader -- the committed `{synth.NETLIST_PATH.name}` is never modified): see
  `flow/pnr_tmds_encoder.py`'s "Two mechanical ... preprocessing steps".
- **Known limitations (disclosed, not silently worked around)**:
  1. **No standalone timing-closure verdict** -- CTS, setup repair and hold
     repair run (see "Scope" above), but the quantitative multi-corner
     setup/hold verdict remains `flow/sta_tmds_encoder.py`'s job, re-run
     separately against this record's DEF.
  2. **No physical-verification verdict is made here** -- this driver runs
     OpenROAD and optionally merges the routed DEF into a GDS; P&R alone
     establishes no DRC or LVS signoff verdict. Physical verification is the
     job of the separate DRC and LVS reports -- see
     `layout/drc_reports/tmds_encoder.drc.json`/`.txt` and
     `layout/lvs_reports/tmds_encoder.lvs.json`/`.txt` -- read (or re-run)
     against the layout revision being evaluated, never asserted by this
     record.
- **Reproducibility**: working tree {synth.working_tree_status(dirty)} at commit `{sha}`.
- **Links**:
  - Netlist (input, unmodified): `{netlist}`
  - Routed DEF: `flow/tmds_encoder/pnr/tmds_encoder.def` -- SHA-256 `{def_sha256}`
  - Merged GDS: `layout/gds/tmds_encoder.gds`
  - OpenROAD script: `flow/tmds_encoder/reports/{rid}.pnr.tcl`
  - Full OpenROAD log: `flow/tmds_encoder/reports/{rid}.pnr.log`
  - GDS merge log: `flow/tmds_encoder/reports/{gds_log.name}`
- **Timestamp / author**: {when.strftime("%Y-%m-%d %H:%M:%S UTC")}, `flow/pnr_tmds_encoder.py` (agent-run)
"""


if __name__ == "__main__":
    sys.exit(main())
