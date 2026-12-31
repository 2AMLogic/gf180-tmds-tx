"""Run klt layout generators and write the block reports used by gen-compose."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any


def run_klt_json(args: list[str], *, ok_codes: tuple[int, ...]) -> dict[str, Any]:
    """Read JSON on accepted exits. gen-compose can report unrouted nets on exit 3."""
    cmd = [*args, "--format", "json"]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode not in ok_codes:
        sys.stderr.write(proc.stderr)
        raise subprocess.CalledProcessError(proc.returncode, cmd, proc.stdout, proc.stderr)
    return json.loads(proc.stdout)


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
