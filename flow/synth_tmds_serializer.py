#!/usr/bin/env python3
"""Yosys synthesis of ``rtl/tmds_serializer.v`` alone (issue #997).

Same library, mapping corner, ABC recipe (Yosys's default) and I/O boundary
assumption as ``flow/synth_tmds_encoder.py``, which this module imports the
library, corner, boundary and the Yosys script renderer
(``build_yosys_script``) from: both drivers render the one mapping recipe,
and the only differences are the RTL source, top module and netlist this
driver passes it, and ABC's ``-D`` target -- the 480p ``clk_half`` period
(135 MHz) less the same measured sequential overhead. DR-0014 rules out
synthesizing this module at 720p60, so there is no 720p60 netlist.

Writes:

  flow/tmds_serializer/netlist/tmds_serializer.synth.v
  flow/tmds_serializer/reports/<record-id>.synth.{ys,constr,log}
  flow/tmds_serializer/records/<record-id>.md      append-only

Needs ``yosys`` on PATH and the gf180mcu PDK (resolved as for the encoder).

    python3 flow/synth_tmds_serializer.py [--no-record]
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if not __package__:  # launched by file path
    sys.path.insert(0, str(REPO_ROOT))

from flow import synth_tmds_encoder as enc  # noqa: E402
from flow.serializer_rate_feasibility import CLK_HALF_MHZ
from sim.harness import report as harness  # noqa: E402
from sim.harness.pdk import PdkConfigError, PdkNotFound, find_pdk  # noqa: E402

TOP = "tmds_serializer"
RTL_SOURCE = REPO_ROOT / "rtl" / "tmds_serializer.v"
OUT_DIR = REPO_ROOT / "flow" / "tmds_serializer"
NETLIST_PATH = OUT_DIR / "netlist" / f"{TOP}.synth.v"
REPORTS_DIR = OUT_DIR / "reports"
RECORDS_DIR = OUT_DIR / "records"

CLK_HALF_480P_MHZ = CLK_HALF_MHZ["480p"]
ABC_TARGET_PS = round((1000.0 / CLK_HALF_480P_MHZ - enc.SEQUENTIAL_OVERHEAD_NS) * 1000)

#: Sequential cell families of the library: flip-flops (``*dff*``) and latches.
_FLIP_FLOP_RE = re.compile(r"__s?dff")
_LATCH_RE = re.compile(r"__(?:i?lat|icgt)")


def sequential_counts(counts: dict[str, int]) -> tuple[dict[str, int], dict[str, int]]:
    """``(flip-flops by cell, latches by cell)`` out of ``cell_counts``."""
    return (
        {c: n for c, n in counts.items() if _FLIP_FLOP_RE.search(c)},
        {c: n for c, n in counts.items() if _LATCH_RE.search(c)},
    )


def record_provenance() -> dict:
    """``commit``, ``short`` and ``dirty`` for a serializer record.

    Both forms of the SHA come from one lookup, so a ``HEAD`` that moves during
    the run cannot split the record's ID from its body.
    """
    log = enc._git("log", "-1", "--format=%H%n%h", "--no-show-signature", "--no-notes", "HEAD", "--")
    commit, _, short = log.partition("\n")
    return {
        "commit": commit or "unknown",
        "short": short or "nogit",
        "dirty": harness.working_tree_dirty(REPO_ROOT),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--no-record", action="store_true", help="write the netlist and reports, no record")
    args = parser.parse_args()

    try:
        pdk = find_pdk()
    except (PdkConfigError, PdkNotFound) as exc:
        print(str(exc), file=sys.stderr)
        return 3
    try:
        nominal = enc.liberty_path(pdk)
        timing = enc.liberty_path(pdk, enc.TIMING_CORNER)
    except enc.SynthError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    git = None if args.no_record else record_provenance()  # before this run writes anything
    when, rid = enc.new_record_id(git and git["short"])
    for directory in (REPORTS_DIR, RECORDS_DIR, NETLIST_PATH.parent):
        directory.mkdir(parents=True, exist_ok=True)
    paths = {ext: REPORTS_DIR / f"{rid}.synth.{ext}" for ext in ("ys", "constr", "log")}
    paths["constr"].write_text(enc.build_constr_file())
    paths["ys"].write_text(
        enc.build_yosys_script(
            rtl_source=RTL_SOURCE,
            top=TOP,
            abc_target_ps=ABC_TARGET_PS,
            netlist_path=NETLIST_PATH,
            timing_liberty=timing,
            nominal_liberty=nominal,
            constr_path=paths["constr"],
        )
    )

    NETLIST_PATH.unlink(missing_ok=True)
    returncode, log = enc.run_yosys(["-s", str(paths["ys"])], paths["log"])
    if returncode != 0:
        print(f"ERROR: yosys exited {returncode} -- see {paths['log']}", file=sys.stderr)
        return 1
    if not NETLIST_PATH.is_file():
        print(f"ERROR: yosys reported success but {NETLIST_PATH} was not written", file=sys.stderr)
        return 1

    try:
        counts = enc.cell_counts(NETLIST_PATH)
        enc.assert_fully_mapped(counts)
    except enc.SynthError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    flops, latches = sequential_counts(counts)
    if latches:
        print(f"ERROR: latches in the netlist: {latches}", file=sys.stderr)
        return 1
    areas = re.findall(r"Chip area for module '\\" + TOP + r"': ([0-9.]+)", log)
    if not areas:
        print("ERROR: no chip area in the Yosys log", file=sys.stderr)
        return 1
    total = sum(counts.values())
    print(f"OK: {total} cells, {sum(flops.values())} flip-flops, 0 latches, area {areas[-1]} um^2")

    if args.no_record:
        return 0

    def listing(items: dict[str, int]) -> str:
        return "\n".join(f"  - `{c}`: {n}" for c, n in sorted(items.items()))

    warnings = enc.extract_warnings(log)
    record = f"""\
# Record {rid}

- **Record ID**: {rid}
- **Claim**: a gate-level netlist of `{TOP}` alone, mapped to `{enc.STD_CELL_LIB}`
  (issue #997). Synthesis only: **pre-layout**, no placement, routing or clock tree,
  and no timing claim (timing is `flow/sta_tmds_serializer.py`'s record).
- **Applies to 480p only**: DR-0014 rules this module out of the synthesized domain at
  720p60; no 720p60 netlist exists.
- **Result**: PASS -- {total} cell instances, 0 unmapped, **0 latches**, {sum(flops.values())} flip-flops.
- **Area**: {areas[-1]} um^2 of standard cells (Yosys `stat`, `{enc.STD_CELL_CORNER}` liberty);
  not a placed area.
- **Flip-flop kinds**:
{listing(flops)}
- **All cells**:
{listing(counts)}
- **Recipe**: the encoder's (`flow/synth_tmds_encoder.py`): Yosys's default ABC recipe, `-constr` boundary and
  `{enc.TIMING_CORNER}` mapping corner; `-D {ABC_TARGET_PS}` ps (the {CLK_HALF_480P_MHZ:g} MHz `clk_half` period
  less {enc.SEQUENTIAL_OVERHEAD_NS} ns sequential overhead).
- **Source hashes (SHA-256)**:
  - `rtl/tmds_serializer.v`: `{enc.sha256(RTL_SOURCE)}`
  - `flow/synth_tmds_serializer.py`: `{enc.sha256(Path(__file__))}`
  - `flow/synth_tmds_encoder.py`: `{enc.sha256(Path(enc.__file__))}`
  - `{timing.name}`: `{enc.sha256(timing)}`
  - netlist written: `{enc.sha256(NETLIST_PATH)}`
- **Tool versions**: `{enc.yosys_version()}`; PDK `{pdk.variant}`, open_pdks `{pdk.version}`.
- **Warnings** (every distinct `Warning:` line in the log):
{chr(10).join(f"  - `{w}`" for w in warnings) or "  - none"}
  - "used but has no driver" on `clk_half` / `ser[*]`: each is the `Q` of a mapped flip-flop,
    whose port directions Yosys's `check` does not know (the same quirk the encoder records).
    ABC's notes concern the library's multi-output cells and the flip-flop-free logic cone.
- **Reproducibility**: working tree {"DIRTY (the source hashes above identify what ran)" if git["dirty"] else "clean"} at commit `{git["commit"]}`.
- **Reports**: `flow/tmds_serializer/reports/{rid}.synth.{{ys,constr,log}}`
- **Timestamp / author**: {when:%Y-%m-%d %H:%M:%S UTC}, `flow/synth_tmds_serializer.py` (agent-run)
"""
    path = RECORDS_DIR / f"{rid}.md"
    return enc.publish_record(path, record)


if __name__ == "__main__":
    raise SystemExit(main())
