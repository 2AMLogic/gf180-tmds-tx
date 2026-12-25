#!/usr/bin/env python3
"""Freshness check for sim/dut/tmds_output_stage.spice (issue #904).

    python3 sim/check_tmds_output_stage.py

Exit 0 when every cell of the committed composite matches what
`klt netlist --block` derives from its schematic today, 1 otherwise. Needs
`klt` and xschem, so it is not a lint step (the CI runner has neither): it is
the `check_argv` of the `analog.tmds_output_stage` row in
signoff/derived-stamps.json, which pairs it with the toolchain-free hash
tripwire CI does run.

Why this exists
---------------
The composite is the shared DUT of sim/tmds-final-mux-eye and
sim/cml-driver-eye-realmux: the final mux and the CML driver, as two callable
`.subckt` cells, each a mechanical derivation of its schematic. Its header
carries a hand-run shell recipe over design/netlist/<cell>.spice, and before
this check nothing held the committed file to the schematics. The recipe has
also gone stale silently: it un-comments xschem's `**.subckt` line, whose port
order moved with an xschem upgrade, so followed as written it would swap the
driver's inputs and outputs -- the order 26 positional instance lines across
five benches connect to -- and nothing would say so.

`klt netlist --check` is the staleness gate for a committed netlist, but one
check takes one schematic, and either schematic checked against the two-cell
file reports `drifted` for holding an extra cell. So this script does the one
thing the tool cannot: it splits the composite into its cells and hands each
to the tool on its own.

What is checked
---------------
1. **Shape.** The composite's non-comment lines are exactly the
   `.subckt <name> ... .ends` block of each declared cell, back to back and in
   file order. A card outside any block, an unterminated, a missing, an extra
   or a renamed cell fails here, before `klt` runs -- so nothing in the file
   is left outside the per-cell checks.
2. **Each cell.** Its block is written to a scratch file and judged by
   `klt netlist <schematic> --block --check --ignore-comments`, the same
   command that gates sim/cml-driver-eye/testbench/cml_driver_dut.spice. The
   verdict is the tool's: exit 0 on `match`, 3 on `drifted` with the diff and
   the cause (a port-order drift names the symbol pin order it came from).

What is deliberately NOT checked
--------------------------------
- **Comments.** `--ignore-comments` is what lets a committed fragment carry
  its explanatory header; a comment-only edit is not drift.
- **sim/cml-driver-mismatch/testbench/cml_driver_dut_mismatch.spice.** It is
  the eye fragment plus a model substitution and parameters the tool does not
  emit, so it is not a `klt netlist` derivation and is not checked as one.
- **The header text itself.** It is documentation; only the cells are data.
"""

from __future__ import annotations

import re
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
COMPOSITE = "sim/dut/tmds_output_stage.spice"
RCFILE = "design/xschemrc"

#: The composite's cells, in file order: (schematic, cell name).
CELLS = (
    ("design/tmds_final_mux.sch", "tmds_final_mux"),
    ("design/cml_driver.sch", "cml_driver"),
)

_SUBCKT = re.compile(r"^\.subckt\s+(\S+)", re.IGNORECASE)
_ENDS = re.compile(r"^\.ends\b", re.IGNORECASE)


def noncomment_lines(text: str) -> list[str]:
    """The lines `klt netlist --check --ignore-comments` compares: not blank, not `*`-initial."""
    return [
        line for line in text.splitlines() if line.strip() and not line.lstrip().startswith("*")
    ]


def split_cells(text: str, names: Sequence[str]) -> list[list[str]]:
    """The non-comment lines of each cell's `.subckt <name> ... .ends` block, in `names` order.

    Raises ValueError unless the deck's non-comment content is exactly those
    blocks, back to back and in order.
    """
    blocks: list[list[str]] = []
    block: list[str] | None = None
    for line in noncomment_lines(text):
        match = _SUBCKT.match(line)
        if block is None:
            if match is None:
                raise ValueError(f"stray card outside any .subckt: {line!r}")
            index = len(blocks)
            if index < len(names) and match.group(1) != names[index]:
                raise ValueError(
                    f"expected .subckt {names[index]!r} as cell {index + 1}, "
                    f"found {match.group(1)!r}"
                )
            block = [line]
            continue
        if match is not None:
            raise ValueError(f"cell {len(blocks) + 1} (.subckt {_name(block)}) has no .ends")
        block.append(line)
        if _ENDS.match(line):
            blocks.append(block)
            block = None
    if block is not None:
        raise ValueError(f"cell {len(blocks) + 1} (.subckt {_name(block)}) has no .ends")
    if len(blocks) != len(names):
        raise ValueError(f"expected {len(names)} cells, found {len(blocks)}")
    return blocks


def _name(block: Sequence[str]) -> str:
    return _SUBCKT.match(block[0]).group(1)  # type: ignore[union-attr]


def check_argv(schematic: str, candidate: Path) -> list[str]:
    """The `klt netlist` invocation that judges one cell's block against its schematic."""
    return [
        "klt",
        "netlist",
        schematic,
        "-o",
        str(candidate),
        "--rcfile",
        RCFILE,
        "--block",
        "--check",
        "--ignore-comments",
    ]


def check(
    composite: Path | None = None,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> int:
    """0 when every cell of `composite` matches its schematic, 1 otherwise."""
    composite = REPO_ROOT / COMPOSITE if composite is None else composite
    try:
        blocks = split_cells(composite.read_text(), [name for _, name in CELLS])
    except (OSError, ValueError) as exc:
        print(f"FAIL: {composite}: {exc}", file=sys.stderr)
        return 1
    status = 0
    with tempfile.TemporaryDirectory() as scratch:
        for (schematic, name), block in zip(CELLS, blocks):
            candidate = Path(scratch) / f"{name}.spice"
            candidate.write_text("\n".join(block) + "\n")
            argv = check_argv(schematic, candidate)
            try:
                result = run(argv, cwd=REPO_ROOT, check=False)
            except FileNotFoundError:
                print(f"FAIL: {argv[0]} is not on PATH; this check needs klt and xschem", file=sys.stderr)
                return 1
            if result.returncode != 0:
                print(f"FAIL: the {name} cell of {composite} is stale", file=sys.stderr)
                print(f"  re-export with: {' '.join(argv[:-2])}", file=sys.stderr)
                status = 1
    if status:
        print(
            f"  then concatenate the exports into {COMPOSITE} and re-add its header comment",
            file=sys.stderr,
        )
    return status


def main() -> int:
    return check()


if __name__ == "__main__":
    raise SystemExit(main())
