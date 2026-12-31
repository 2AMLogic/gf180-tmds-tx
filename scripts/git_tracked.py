"""The tracked-file listing shared by the checks in this directory. Stdlib only."""

from __future__ import annotations

import subprocess
from pathlib import Path


def tracked_files(root: Path, *pathspecs: str) -> list[str]:
    """Paths git tracks under ``root``, relative to it, in Git's listing order.

    ``pathspecs`` are Git pathspecs that narrow the listing; with none, every
    tracked path is listed.

    Failures propagate (``OSError`` or ``subprocess.CalledProcessError``) so each
    caller reports them in its own words.
    """
    command = ["git", "ls-files", "-z"]
    if pathspecs:
        command += ["--", *pathspecs]
    out = subprocess.run(
        command, cwd=root, check=True, capture_output=True, text=True
    ).stdout
    return [p for p in out.split("\0") if p]
