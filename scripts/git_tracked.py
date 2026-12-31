"""The tracked-file listing shared by the checks in this directory. Stdlib only."""

from __future__ import annotations

import subprocess
from pathlib import Path


def tracked_files(root: Path) -> list[str]:
    """Paths git tracks under ``root``, relative to it, in Git's listing order.

    Failures propagate (``OSError`` or ``subprocess.CalledProcessError``) so each
    caller reports them in its own words.
    """
    out = subprocess.run(
        ["git", "ls-files", "-z"], cwd=root, check=True, capture_output=True, text=True
    ).stdout
    return [p for p in out.split("\0") if p]
