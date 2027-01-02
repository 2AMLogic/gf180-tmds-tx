"""Stubs and helpers shared by the flow tests (not a test module)."""

from __future__ import annotations

import datetime
import fcntl
import multiprocessing
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]

#: A record ID no committed record uses, so every run's paths are known and a
#: citation of any *other* run shows up as a mismatch.
RID = "20990101-000000-0a1b2c3"
#: Any record ID: the short commit in one has been seven or eight digits.
RECORD_ID_RE = re.compile(r"\b\d{8}-\d{6}-[0-9a-f]{7,}\b")
SHA = "0a1b2c3d"
WHEN = datetime.datetime(2099, 1, 1, tzinfo=datetime.timezone.utc)
#: Root can open a read-only file for writing, so no driver refuses one.
not_root = unittest.skipIf(os.geteuid() == 0, "root ignores file permissions")
PDK = SimpleNamespace(variant="stubvariant", version="0.0.0", source="the stub PDK")
#: Stand-ins for the hashes of an STA run's netlist, routed DEF and SPEF copies.
INPUT_SHA256 = ("a" * 64, "b" * 64, "c" * 64)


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


def overlap_replacement(first, second, destination: Path) -> tuple[list[str], int | None]:
    """Run ``second`` while ``first`` is about to rename a file to ``destination``.

    ``first`` runs here under umask 022 and ``second`` in a child process under
    umask 077. The rename goes ahead once the child has either finished or found
    a lock held, so no timing is involved. Returns which of those happened and
    the child's exit code.
    """
    context = multiprocessing.get_context("fork")
    start = context.Event()
    receiver, sender = context.Pipe(duplex=False)
    flock, replace = fcntl.flock, Path.replace
    seen: list[str] = []

    def observed_flock(fd, operation):
        try:
            flock(fd, operation | fcntl.LOCK_NB)
        except BlockingIOError:
            sender.send("blocked")
            flock(fd, operation)

    def child():
        start.wait()
        os.umask(0o077)
        with mock.patch.object(fcntl, "flock", observed_flock):
            second()
        sender.send("finished")

    def paused_replace(source, target):
        if target == destination and not seen:
            start.set()
            seen.append(receiver.recv())
        return replace(source, target)

    # Forked before ``first`` takes its lock, which the child would inherit.
    process = context.Process(target=child)
    process.start()
    sender.close()
    umask = os.umask(0o022)
    try:
        with mock.patch.object(Path, "replace", paused_replace):
            first()
    finally:
        os.umask(umask)
        start.set()
        process.join()
    return seen, process.exitcode


def touch(path: Path) -> Path:
    """Create `path` as an empty file, with its parent directories."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("")
    return path
