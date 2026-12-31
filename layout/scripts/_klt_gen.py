"""Run klt layout generators, write gen-compose block reports, and share the cell CLI."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable


def run_klt_json(args: list[str], *, ok_codes: tuple[int, ...]) -> dict[str, Any]:
    """Read JSON on accepted exits. gen-compose can report unrouted nets on exit 3."""
    cmd = [*args, "--format", "json"]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode not in ok_codes:
        sys.stderr.write(proc.stderr)
        raise subprocess.CalledProcessError(proc.returncode, cmd, proc.stdout, proc.stderr)
    return json.loads(proc.stdout)


def run_compose(klt: str, request_path: Path, request: dict[str, Any]) -> dict[str, Any]:
    """Write `request` to `request_path` and compose it; the caller checks the routing report."""
    request_path.write_text(json.dumps(request, indent=2))
    return run_klt_json([klt, "gen-compose", str(request_path)], ok_codes=(0, 3))


def generate_block(
    klt: str,
    pdk: str,
    work: Path,
    block_id: str,
    template: str,
    params: dict[str, Any],
    *,
    ok_codes: tuple[int, ...],
) -> dict[str, Any]:
    report = run_klt_json(
        [
            klt, "gen", template, "--pdk", pdk,
            "--params", json.dumps(params),
            "--cell-name", f"{block_id}_unit",
            "-o", str(work / f"{block_id}.gds"),
        ],
        ok_codes=ok_codes,
    )
    (work / f"{block_id}.json").write_text(json.dumps(report))
    return report


def run_generator_cli(
    build: Callable[[str, str, Path, bool], dict[str, Any]],
    *,
    description: str | None,
    default_pdk: str,
    shorted_help: str,
    pdk_help: str,
) -> None:
    """Parse a cell generator's command line, call `build`, and print its summary."""
    ap = argparse.ArgumentParser(description=description, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-o", "--output", required=True, help="output GDS/OASIS path")
    ap.add_argument("--shorted", action="store_true", help=shorted_help)
    ap.add_argument("--pdk", default=default_pdk, help=pdk_help)
    ap.add_argument("--klt", default="klt", help="klt executable (default: klt on $PATH)")
    args = ap.parse_args()

    result = build(args.klt, args.pdk, Path(args.output), args.shorted)
    print(
        f"wrote {result['gds_path']}: cell {result['cell_name']!r}, "
        f"bbox {result['bbox_um']}, {len(result['blocks'])} blocks, "
        f"{len(result['nets'])} nets routed"
    )
