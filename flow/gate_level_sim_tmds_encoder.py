#!/usr/bin/env python3
"""Filtered gf180mcu vendor Verilog models for the `tmds_encoder` SDF
gate-level run, and the inputs that run shares.

`flow/klt_fv_tmds_encoder.py` re-runs the *exact same, unmodified* cocotb
testbench (`verification/tmds_encoder/test_tmds_encoder.py`) that already
verifies `rtl/tmds_encoder.v` -- against the routed gate-level netlist
(`flow/tmds_encoder/netlist/tmds_encoder.pnr.v`), with the post-route SDF
`flow/sdf_tmds_encoder.py` extracted
(`flow/tmds_encoder/sta/tmds_encoder.sdf`) back-annotated through `klt`'s
`options.sdf`. Icarus Verilog cannot compile the vendor cell-library
Verilog as shipped, so this module builds the filtered copy that run reads
(`build_filtered_library`) and locates the vendor `primitives.v` beside it
(`primitives_path`), and holds the SDF path (`SDF_PATH`) and the test
clock period (`CLOCK_PERIOD_NS`) that run uses. It is a library only:
there is no command line, and nothing here invokes the simulator or
writes a record.

The standalone `$sdf_annotate` driver this file used to carry is retired
(issue #863). It was documented as an SDF-back-annotated re-simulation of
the synthesized netlist, but its build named only `tmds_encoder` as a
root, never the `sdf_loader` module it wrote, so `$sdf_annotate` was
never elaborated and the SDF file was never read, whatever the run
reported. No committed version of that driver named the loader as a root.
The `klt` run above is the one SDF path. The retired driver's records
under `flow/tmds_encoder/records/` and its logs under
`flow/tmds_encoder/reports/` stay committed, unchanged.

## Only the cell types the netlist actually instantiates are compiled

`build_filtered_library` extracts the transitive closure of vendor-library
modules the standard-cell types the netlist instantiates need (each
`_1`-suffixed cell instantiates its own `_func` submodule) via the vendor
file's own per-cell `` `ifndef ..._V``/`` `endif`` header guards, rather than
compiling all ~300 cells in the full library -- smaller compile, and (a
secondary benefit) avoids reset/preset-flop cell types this design never
instantiates whose specify blocks carry unrelated Icarus-unsupported
constructs.

## One Icarus Verilog 13.0 limitation, worked around mechanically here

Disclosed here rather than silently patched around:

1. **`ifnone` combined with an edge-sensitive specify path is unsupported**
   (`sorry: ifnone with an edge-sensitive path is not supported`). The
   gf180mcu vendor Verilog cell library encodes *all* of some cells' timing
   arcs (e.g. every arc in `xor2_1`/`xor3_1`/`xnor2_1`/`xnor3_1`, this
   design's own dominant cell types) exclusively via
   `ifnone \n (posedge/negedge SRC => (DST:SRC)) = (...);` state-dependent
   path statements -- there is no non-`ifnone` fallback arc to fall back on
   for those pins. `rewrite_ifnone_edge_paths` below rewrites each such
   statement (once per unique (SRC, DST) pin pair, keeping the first-seen
   placeholder delay pair and dropping duplicates) into a plain,
   unconditional, non-edge module path `(SRC => DST) = (...);`. This changes
   only how Icarus parses the *declaration* of the timing arc; the numeric
   placeholder values in the vendor file are themselves generic stand-ins
   (every arc in this deck uses the same literal `(1.0,1.0)`) that
   `$sdf_annotate` overwrites from the real SDF by matching declared
   (source => dest) path names -- so only the *existence* of a same-named
   path for the annotator to bind to matters, not this rewrite's own
   placeholder numbers or the edge-qualifier it drops.

## Test clock period: not an operating-frequency claim

`CLOCK_PERIOD_NS` below (50 ns, i.e. 20 MHz) is deliberately far slower
than the RTL/negative-control legs' 10 ns default (`verification/tmds_encoder/
test_tmds_encoder.py`'s `CLOCK_PERIOD_NS`, itself unconstrained by any
timing analysis). `flow/klt_fv_tmds_encoder.py` passes it to its SDF run as
TMDS_SIM_CLOCK_PERIOD_NS, and it exists only so that run's
functional-equivalence check is meaningful under *real* back-annotated
delays: this design's own SDF evidence record measured a 13.27 ns
worst-case unconstrained input-to-register combinational delay for the
DR-0008 single-register netlist, and 5.18 ns for the DR-0009 four-stage
netlist the committed post-route SDF was extracted from (down from the
pre-pipeline 18.30 ns issue #85 originally measured --
`report_checks -unconstrained`, no clock/SDC applied -- see
`flow/sdf_tmds_encoder.py`). Icarus does not support SDF `TIMINGCHECK`
enforcement (`$setup`/`$hold`: `klt` drops the SDF's timing-check sections
before annotating and counts them under `environment.sdf.dropped`), so a
too-tight period would not show as a hard X-propagating violation the way
a full SDF-aware simulator's `notifier`-driven X-forcing would -- it would
instead silently *pass* with stale data. 50 ns gives ample margin over the
observed worst case, comfortably covering setup + the interconnect entries
Icarus cannot bind (every extracted net delay is 0.000 ns --
`flow/sdf_tmds_encoder.py`'s own evidence record -- so the unbound ones
model no delay) and Icarus's own unenforced hold requirements. This is
the same "mechanical convenience, not a verified operating frequency"
disclaimer `flow/pnr_tmds_encoder.py`'s own one `create_clock` already
carries -- any operating-frequency claim is issue #83's (STA) job, not this
one's.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "flow"))

from sim.harness.pdk import Pdk  # noqa: E402
import pnr_tmds_encoder as pnr  # noqa: E402  (reuses STD_CELL_LIB/CORNER)

SDF_PATH = REPO_ROOT / "flow" / "tmds_encoder" / "sta" / "tmds_encoder.sdf"

BUILD_DIR = REPO_ROOT / "flow" / "build" / "gate_level_sim"

CLOCK_PERIOD_NS = 50  # see this module's docstring, "Test clock period"

_CELL_TYPE_RE = re.compile(r"\bgf180mcu_fd_sc_mcu9t5v0__[a-z0-9_]+\b")
_GUARD_BLOCK_RE = re.compile(
    r"^`ifndef (GF180MCU_FD_SC_MCU9T5V0__\w+_V)\n(.*?)\n`endif // \1\n",
    re.MULTILINE | re.DOTALL,
)
_MODULE_REF_RE = re.compile(r"\b(gf180mcu_fd_sc_mcu9t5v0__[a-z0-9_]+)\s+\S+\s*\(")
_IFNONE_EDGE_RE = re.compile(
    r"\tifnone\n\t// comb arc (?:posedge|negedge)[^\n]*\n"
    r"\t\s*\((?:posedge|negedge)\s+(\w+)\s*=>\s*\((\w+)(?::\w+)?\)\)\s*=\s*(\([^;]*\));\n\n?"
)


class GateLevelSimError(RuntimeError):
    pass


def used_cell_types(netlist_text: str) -> set[str]:
    return set(_CELL_TYPE_RE.findall(netlist_text))


def guard_for(cell_type: str) -> str:
    return f"GF180MCU_FD_SC_MCU9T5V0__{cell_type[len('gf180mcu_fd_sc_mcu9t5v0__'):].upper()}_V"


def guarded_blocks(lib_text: str) -> dict[str, str]:
    return {m.group(1): m.group(0) for m in _GUARD_BLOCK_RE.finditer(lib_text)}


def transitive_closure(used_types: set[str], blocks: dict[str, str]) -> list[str]:
    """Every guard needed to compile `used_types`, plus every vendor-file
    module type those blocks themselves instantiate (each `_1` wrapper cell
    instantiates its own `_func` submodule)."""
    needed: set[str] = set()
    worklist = [guard_for(t) for t in used_types]
    while worklist:
        g = worklist.pop()
        if g in needed:
            continue
        if g not in blocks:
            raise GateLevelSimError(f"no vendor-library block found for guard {g}")
        needed.add(g)
        for ref in set(_MODULE_REF_RE.findall(blocks[g])):
            rg = guard_for(ref)
            if rg not in needed:
                worklist.append(rg)
    return sorted(needed)


def rewrite_ifnone_edge_paths(text: str) -> tuple[str, int]:
    """See this module's docstring, limitation 1."""
    out: list[str] = []
    pos = 0
    n = 0
    for m in _IFNONE_EDGE_RE.finditer(text):
        out.append(text[pos : m.start()])
        pos = m.end()
        # Deduplicate within this call's overall output stream is handled by
        # the caller re-invoking per-block; here we just rewrite in place.
        src, dst, val = m.group(1), m.group(2), m.group(3)
        out.append(f"\t({src} => {dst}) = {val};\n\n")
        n += 1
    out.append(text[pos:])
    return "".join(out), n


def dedupe_module_paths(block_text: str) -> str:
    """Drop a rewritten `(SRC => DST) = (...);` statement if an identical
    (SRC, DST) pair already appears earlier in the same specify block
    (posedge/negedge entries for the same pin pair both rewrite to the same
    unconditional path -- see this module's docstring, limitation 1)."""
    seen: set[tuple[str, str]] = set()
    lines = block_text.split("\n")
    out_lines = []
    pair_re = re.compile(r"^\t\((\w+) => (\w+)\) = \([^;]*\);$")
    for line in lines:
        m = pair_re.match(line)
        if m:
            key = (m.group(1), m.group(2))
            if key in seen:
                continue
            seen.add(key)
        out_lines.append(line)
    return "\n".join(out_lines)


def build_filtered_library(pdk: Pdk, netlist_text: str) -> Path:
    lib_path = (
        pdk.path / "libs.ref" / pnr.STD_CELL_LIB / "verilog" / f"{pnr.STD_CELL_LIB}.v"
    )
    if not lib_path.is_file():
        raise GateLevelSimError(f"expected gf180mcu vendor Verilog library not found: {lib_path}")

    lib_text = lib_path.read_text()
    blocks = guarded_blocks(lib_text)
    if not blocks:
        raise GateLevelSimError(f"found no guarded cell blocks in {lib_path}")

    needed = transitive_closure(used_cell_types(netlist_text), blocks)

    out_blocks = []
    total_rewritten = 0
    for g in needed:
        rewritten, n = rewrite_ifnone_edge_paths(blocks[g])
        rewritten = dedupe_module_paths(rewritten)
        out_blocks.append(rewritten)
        total_rewritten += n

    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    out_path = BUILD_DIR / f"{pnr.STD_CELL_LIB}.gate_level_filtered.v"
    out_path.write_text("\n".join(out_blocks))
    print(
        f"Filtered vendor library: {len(needed)} of {len(blocks)} cell blocks compiled "
        f"({total_rewritten} ifnone-edge specify entries rewritten -- see this module's "
        "docstring, limitation 1)"
    )
    return out_path


def primitives_path(pdk: Pdk) -> Path:
    p = pdk.path / "libs.ref" / pnr.STD_CELL_LIB / "verilog" / "primitives.v"
    if not p.is_file():
        raise GateLevelSimError(f"expected gf180mcu vendor primitives.v not found: {p}")
    return p
