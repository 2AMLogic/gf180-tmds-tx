#!/usr/bin/env python3
"""Per-pad capacitance against DR-0005/DR-0011's <= 2 pF budget for a
two-leg clamp candidate: the measured metal of a drawn candidate plus the
measured junction capacitance of both clamp legs, at every PVT point.

    python3 layout/scripts/pad_cap_totals.py \\
        --parasitics layout/drc_reports/gf180_tmds_pad_ring_assembly_n222.parasitics.json \\
        --fingers 222

The metal term is each output net's own `capacitance_ff` from `klt extract
--parasitics` on the candidate (Metal1 through Metal5; the deck's parasitic
table carries no junction term, so nothing here counts a junction twice).
The junction terms are the issue #850 C-V records of the same finger
geometry -- A = 2 um^2, P = 6 um per finger, N fingers per leg -- read per
point (design/esd-capacitance-budget.md Sec.10.5b):

- pad = VDD:   `cap_f{N}_opv` + `cap_pd2nw_f{N}_padopv`, same point.
- pad = 3.3 V: `cap_f{N}_opv` at the same process and temperature on the
  3.30 V supply + `cap_pd2nw_f{N}_padnom` at the point itself.

The 45-point grid is spread over three append-only records: the grid run,
and two re-runs of the process x temperature groups the fleet refused. A
point is read from whichever record measured it; a shared point is
bit-identical in both. This script reads only; it writes its table to
stdout for `design/esd-capacitance-budget.md` to cite.

stdlib only (sim/harness/README.md: python3 >= 3.9, no packages).
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "sim"))

from compare_records import load_record, parse_results  # noqa: E402

EXPERIMENT = "esd-diode-clamp-cv"
RECORD_IDS = (
    "20261221-183056-1363542",  # the 45-point grid, 36 returned
    "20261221-194457-1363542",  # ss at 27 and 125 C
    "20261221-195609-d1d3a61",  # fs at -40 and 27 C
)
PROCESSES = ("tt", "ff", "ss", "fs", "sf")
TEMPERATURES = ("-40", "27", "125")
SUPPLIES = ("2.97", "3.30", "3.63")
BUDGET_FF = 2000.0
PAD_NOMINAL_SUPPLY = "3.30"
FF_PER_FARAD = 1e15  # the records tabulate capacitance in farads


def corner_id(process: str, temperature: str, supply: str) -> str:
    return f"{process}_{temperature}c_{supply}v"


def grid() -> list[str]:
    return [
        corner_id(process, temperature, supply)
        for process in PROCESSES
        for temperature in TEMPERATURES
        for supply in SUPPLIES
    ]


def read_points(records_dir: Path, record_ids: tuple[str, ...] = RECORD_IDS) -> dict[str, dict[str, float]]:
    """{corner-id: {measure: value}} over every record, later ones filling
    only the points an earlier one did not return."""
    points: dict[str, dict[str, float]] = {}
    for record_id in record_ids:
        _, values, _ = parse_results(load_record(records_dir / f"{record_id}.md"))
        for corner, measures in values.items():
            for name, value in measures.items():
                if math.isfinite(value):
                    points.setdefault(corner, {})[name] = value
    return points


def _at_supply(corner: str, supply: str) -> str:
    return corner.rsplit("_", 1)[0] + f"_{supply}v"


def two_leg_junction_ff(points: dict[str, dict[str, float]], corner: str, fingers: int) -> dict[str, float]:
    """Both legs' junction capacitance at `corner`, in fF, at the two pad
    voltages. Raises KeyError naming the missing measure rather than
    silently dropping a point."""
    at_nominal = points[_at_supply(corner, PAD_NOMINAL_SUPPLY)]
    here = points[corner]
    return {
        "pad_vdd": FF_PER_FARAD * (here[f"cap_f{fingers}_opv"] + here[f"cap_pd2nw_f{fingers}_padopv"]),
        "pad_3v3": FF_PER_FARAD * (at_nominal[f"cap_f{fingers}_opv"] + here[f"cap_pd2nw_f{fingers}_padnom"]),
    }


def metal_ff(parasitics_path: Path) -> dict[str, float]:
    report = json.loads(parasitics_path.read_text())
    metals = {
        net["net"]: net["capacitance_ff"] for net in report["parasitics"]["nets"] if net["net"] in ("OUTP", "OUTN")
    }
    missing = {"OUTP", "OUTN"} - set(metals)
    if missing:
        raise KeyError(f"{parasitics_path}: no parasitics for {sorted(missing)}")
    return metals


def totals_ff(points: dict[str, dict[str, float]], metals: dict[str, float], fingers: int) -> dict[str, dict[str, float]]:
    """{corner: {'OUTP_pad_vdd': fF, 'OUTN_pad_vdd': ..., 'OUTP_pad_3v3': ..., 'OUTN_pad_3v3': ...}}."""
    table: dict[str, dict[str, float]] = {}
    for corner in grid():
        junction = two_leg_junction_ff(points, corner, fingers)
        table[corner] = {
            f"{net}_{bias}": junction[bias] + metal for net, metal in metals.items() for bias in ("pad_vdd", "pad_3v3")
        }
    return table


def binding(table: dict[str, dict[str, float]], column: str) -> tuple[str, float]:
    """The corner and value of a column's maximum."""
    corner = max(table, key=lambda c: table[c][column])
    return corner, table[corner][column]


def render(table: dict[str, dict[str, float]], metals: dict[str, float], fingers: int, budget_ff: float = BUDGET_FF) -> str:
    columns = ("OUTP_pad_vdd", "OUTN_pad_vdd", "OUTP_pad_3v3", "OUTN_pad_3v3")
    lines = [
        f"metal: OUTP {metals['OUTP']:.3f} fF, OUTN {metals['OUTN']:.3f} fF; {fingers} fingers per leg",
        "",
        "| corner-id | OUTP, pad = VDD [fF] | OUTN, pad = VDD [fF] | OUTP, pad = 3.3 V [fF] | OUTN, pad = 3.3 V [fF] |",
        "|---|---|---|---|---|",
    ]
    for corner, row in table.items():
        lines.append(f"| `{corner}` | " + " | ".join(f"{row[c]:.3f}" for c in columns) + " |")
    lines.append("")
    for column in columns:
        corner, worst = binding(table, column)
        lines.append(
            f"{column}: max {worst:.3f} fF at `{corner}`, "
            f"{budget_ff - worst:.3f} fF ({100 * (budget_ff - worst) / budget_ff:.1f} %) headroom"
            + ("" if worst <= budget_ff else " -- EXCEEDS")
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--parasitics", required=True, type=Path, help="klt extract --parasitics report of the candidate")
    parser.add_argument("--fingers", required=True, type=int, help="clamp fingers per leg the candidate draws")
    parser.add_argument("--records-dir", type=Path, default=REPO_ROOT / "sim" / EXPERIMENT / "records")
    args = parser.parse_args(argv)

    points = read_points(args.records_dir)
    metals = metal_ff(args.parasitics)
    table = totals_ff(points, metals, args.fingers)
    print(render(table, metals, args.fingers))
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
