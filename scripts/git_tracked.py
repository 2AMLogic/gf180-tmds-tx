"""Shared checks for tracked files. Stdlib only."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path


def through_symlink(path: Path, root: Path) -> bool:
    """Whether opening ``path`` would follow a symlink below ``root``."""
    if root not in path.parents:
        return False
    while path != root:
        if path.is_symlink():
            return True
        path = path.parent
    return False


def tracked_files(root: Path, *pathspecs: str, require_content: bool = False) -> list[str]:
    """Paths git tracks under ``root``, relative to it, in Git's listing order.

    ``pathspecs`` are Git pathspecs that narrow the listing; with none, every
    tracked path is listed. With ``require_content``, keep only nonempty
    regular files at stage zero. This excludes symlinks, unresolved merges
    and ``git add -N`` placeholders, which have an empty blob in the index.

    Failures propagate (``OSError`` or ``subprocess.CalledProcessError``) so each
    caller reports them in its own words.
    """
    command = ["git", "ls-files", "-z"]
    if require_content:
        command.append("--format=%(objectmode) %(stage) %(objectsize) %(path)")
    if pathspecs:
        command += ["--", *pathspecs]
    # Text mode would translate CR and CRLF inside filenames to LF.
    out = subprocess.check_output(command, cwd=root, stderr=subprocess.PIPE)
    paths = os.fsdecode(out).split("\0")
    paths.pop()  # The final field is empty even when Git lists no paths.
    if not require_content:
        return paths
    files = []
    for entry in paths:
        mode, stage, size, path = entry.split(" ", 3)
        if mode in ("100644", "100755") and stage == "0" and size != "0":
            files.append(path)
    return files
