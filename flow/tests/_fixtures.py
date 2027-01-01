"""Stubs and helpers shared by the flow tests (not a test module)."""

from __future__ import annotations

import datetime
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parents[2]

#: A record ID no committed record uses, so every run's paths are known and a
#: citation of any *other* run shows up as a mismatch.
RID = "20990101-000000-0a1b2c3"
SHA = "0a1b2c3d"
WHEN = datetime.datetime(2099, 1, 1, tzinfo=datetime.timezone.utc)
#: Root can open a read-only file for writing, so no driver refuses one.
not_root = unittest.skipIf(os.geteuid() == 0, "root ignores file permissions")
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


def prose(text: str) -> str:
    """`text` with line breaks and indentation collapsed, and markdown emphasis
    and code spans stripped -- the templates wrap sentences across lines, so a
    phrase assertion must depend on neither where nor how it is marked up."""
    return " ".join(text.replace("*", "").replace("`", "").split())


def slice_between(text: str, start_marker: str, end_marker: str) -> str:
    """`text` from `start_marker` up to (excluding) the next `end_marker`."""
    start = text.index(start_marker)
    return text[start : text.index(end_marker, start)]


def tcl_path(script: str, command: str) -> Path:
    """The file the one ``command`` line of an OpenROAD script names."""
    (path,) = re.findall(rf"(?m)^{command} (\S+)$", script)
    return Path(path)


def touch(path: Path) -> Path:
    """Create `path` as an empty file, with its parent directories."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("")
    return path
