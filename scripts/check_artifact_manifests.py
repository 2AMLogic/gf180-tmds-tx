#!/usr/bin/env python3
"""Check the committed stored-evidence manifests under ``manifests/artifacts/``.

    python3 scripts/check_artifact_manifests.py [--root DIR]

Run as a step of ``.github/scripts/lint.sh`` (so ``npm run lint`` and the CI
``lint`` job both execute it). Stdlib only; reads tracked files, never the
broker (CI cannot reach it -- ``klt artifact verify`` is the out-of-band half).

For every tracked ``manifests/artifacts/*.manifest.json``:

- the manifest is ``{"schema_version": 1, "entries": [...]}`` and every entry
  carries exactly the ``klt artifact`` fields (sha256, size, kind, producer,
  uri, optional name / media_type) with the right shapes;
- no object in the manifest writes a key twice: which member such a key has
  depends on the reader, so none of the file's entries is checked further;
- every ``uri`` is a logical ``artifact:<key>`` whose last path segment is the
  entry's sha256 -- nothing that names a storage location;
- no stored object's bytes are also committed: no tracked file sits at an
  entry's ``name`` path, and no tracked file has an entry's sha256;
- no string in the manifest names a bucket, a URL or an ARN (``s3://``,
  ``http(s)://``, ``arn:aws:``), in any letter case and however the JSON
  escapes it.

Every check that reads only the manifest is
``sim/harness/artifact_manifest.py``'s ``read_manifest``, which the writer
(``sim/harness/evidence_store.py``) applies to a manifest before publishing
it. The checks against the Git index -- no stored object's bytes committed --
are made here.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

from git_tracked import tracked_files

# Resolved from this file, not --root or the working directory.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sim"))

# ``entry_problems`` stays importable from this module.
from harness.artifact_manifest import entry_problems, read_manifest  # noqa: E402, F401
from harness.evidence_lint import MANIFEST_PATH_RE  # noqa: E402


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


class CheckResult(NamedTuple):
    problems: list[str]
    manifests_checked: int


def check(root: Path) -> CheckResult:
    """What one pass over the tracked manifests found.

    ``problems`` are the ``<path>: <message>`` strings; ``manifests_checked``
    counts every tracked manifest the pass inspected, failing ones included.
    """
    # Ordered path index: keeps Git's listing order and answers membership.
    try:
        tracked = dict.fromkeys(tracked_files(root))
    except subprocess.CalledProcessError as exc:
        detail = os.fsdecode(exc.stderr).strip()
        raise SystemExit(f"error: git ls-files failed in {root}: {detail}") from exc
    manifests = {p for p in tracked if MANIFEST_PATH_RE.match(p)}
    problems: list[str] = []
    # size -> tracked paths, so a candidate is hashed only when its size matches.
    # A size is popped the first time an entry asks for it, moving its paths into
    # ``by_content``.
    by_size: dict[int, list[str]] | None = None
    by_content: dict[tuple[int, str], list[str]] = {}

    for rel in sorted(manifests):
        read = read_manifest(root / rel)
        problems += [f"{rel}: {message}" for message in read.file_problems]
        for index, (entry, bad) in enumerate(read.entries):
            where = f"{rel}: entries[{index}]"
            problems += [f"{where}: {message}" for message in bad]
            if bad:
                continue
            name = entry.get("name")
            if name and name in tracked:
                problems.append(f"{where}: bytes are committed at {name} as well as stored")
            if by_size is None:
                by_size = {}
                for path in tracked:
                    if path in manifests:
                        continue
                    try:
                        by_size.setdefault((root / path).stat().st_size, []).append(path)
                    except OSError:
                        continue
            size = entry["size"]
            for path in by_size.pop(size, ()):
                by_content.setdefault((size, sha256_of(root / path)), []).append(path)
            for path in by_content.get((size, entry["sha256"]), ()):
                problems.append(
                    f"{where}: stored object (sha256 {entry['sha256'][:12]}...) "
                    f"is also committed at {path}"
                )
    return CheckResult(problems, len(manifests))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--root", default=None, help="repo root (default: this checkout)")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve() if args.root else Path(__file__).resolve().parents[1]
    problems, count = check(root)
    print(f"{count} stored-evidence manifest(s) checked")
    for problem in problems:
        print(problem)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
