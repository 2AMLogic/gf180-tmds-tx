"""Stubs and helpers shared by the flow tests (not a test module)."""

from __future__ import annotations

import datetime
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parents[2]

#: A record ID no committed record uses, so every run's paths are known and a
#: citation of any *other* run shows up as a mismatch.
RID = "20990101-000000-0a1b2c3"
WHEN = datetime.datetime(2099, 1, 1, tzinfo=datetime.timezone.utc)
PDK = SimpleNamespace(variant="stubvariant", version="0.0.0", source="the stub PDK")


def help_text(driver: Path) -> str:
    """``driver --help`` as a user sees it, at a fixed 80-column terminal."""
    proc = subprocess.run(
        [sys.executable, str(driver), "--help"],
        capture_output=True,
        text=True,
        check=True,
        cwd=REPO_ROOT,
        env={**os.environ, "COLUMNS": "80"},
    )
    return proc.stdout
