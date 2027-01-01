"""The tracked-file listing shared by the checks in this directory. Stdlib only."""

from __future__ import annotations

import os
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
    # Text mode would translate CR and CRLF inside filenames to LF.
    out = subprocess.check_output(command, cwd=root, stderr=subprocess.PIPE)
    paths = os.fsdecode(out).split("\0")
    paths.pop()  # The final field is empty even when Git lists no paths.
    return paths
