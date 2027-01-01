"""Stored-evidence writer: raw run output goes to the artifact store, git keeps
a manifest.

Raw per-corner ngspice logs are bulk run output, not source. A run stages them
in a git-ignored scratch directory, stores them all with one
``klt artifact put`` call (which hashes each log, uploads it via the artifact
broker and emits a manifest entry per log), and only the manifest
(``manifests/artifacts/<bench>-<run-id>.manifest.json``) plus the summary
record are committed. The record lists name, size and sha256 per object so it
stays hand-checkable without the store.

The writer fails closed: no broker configured, a ``klt`` without ``artifact
put`` or older than :data:`MIN_KLT_VERSION` (it cannot name a run's logs in
one call), an unreachable broker, a stage directory git would track, or a put
that exits 0 with a manifest the committed-manifest check would reject, or
whose entries do not describe the staged logs (each named as staged, with
the size and sha256 of that log's bytes), is an
:class:`EvidenceStoreError`, and there is no option to commit the bytes
instead. :func:`preflight` runs before the simulation so a misconfigured host
does not burn a grid; a failure after the grid leaves the staged bytes in
place and writes no manifest or record.

Stdlib only. Layout and rules: ``manifests/artifacts/README.md``.
"""

from __future__ import annotations

import itertools
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from . import SIM_DIR, artifact_manifest, evidence_lint
from .corners import PvtPoint
from .evidence_lint import _git

#: Environment variable naming the artifact broker (read by ``klt artifact``).
ENV_BROKER = "KLT_ARTIFACT_BROKER"

#: Name of the staged-bytes directory under ``sim/.work/`` (git-ignored).
STAGE_DIRNAME = ".stage"

#: ``sim/.work/.stage`` -- ``sim/.work/`` is git-ignored.
STAGE_ROOT = SIM_DIR / ".work" / STAGE_DIRNAME

LOG_MEDIA_TYPE = "text/plain"

#: ``klt artifact put`` options that name every log of a run in one call.
#: :func:`store_run` passes both; neither exists before
#: :data:`MIN_KLT_VERSION`.
REQUIRED_PUT_OPTIONS = ("--name-prefix", "--name-root")

#: The first klayout-tools release whose ``artifact put`` has
#: :data:`REQUIRED_PUT_OPTIONS`. It bounds the ``klt`` that stores a run, not
#: the older ``klayout-tools==0.10.0`` CI pins for signoff grading: CI never
#: stores one.
MIN_KLT_VERSION = "0.10.1"

#: How many of a rejected manifest's problems the error spells out. The rest
#: are counted: a grid can repeat one problem on every entry.
MAX_REPORTED_PROBLEMS = 3


class EvidenceStoreError(RuntimeError):
    """The evidence cannot be stored; nothing was recorded."""


def stage_dir(bench: str, run_id: str) -> Path:
    """Git-ignored scratch directory the run's logs are written to."""
    return STAGE_ROOT / bench / run_id


def entry_name(bench: str, run_id: str, filename: str) -> str:
    """The manifest entry name a staged log is stored under.

    ``klt`` builds the same name from :func:`store_run`'s ``--name-prefix``
    and the log's path under ``--name-root`` (the stage directory).
    """
    return f"{evidence_lint.stored_log_prefix(bench, run_id)}{filename}"


def preflight(repo_root: Path, klt: str = "klt", env: dict | None = None) -> None:
    """Raise :class:`EvidenceStoreError` unless bytes can be stored at all.

    Checks, in order: the broker is configured, ``klt artifact put`` is
    available and lists :data:`REQUIRED_PUT_OPTIONS` in its help, and the
    configured :data:`STAGE_ROOT` is git-ignored under ``repo_root`` so staged
    bytes can never be committed.
    """
    env = os.environ if env is None else env
    if not env.get(ENV_BROKER):
        raise EvidenceStoreError(
            f"{ENV_BROKER} is not set; evidence bytes are stored through the "
            "artifact broker and there is no option to commit them instead"
        )
    if shutil.which(klt) is None:
        raise EvidenceStoreError(f"{klt!r} not found on PATH")
    try:
        probe = subprocess.run(
            [klt, "artifact", "put", "--help"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        raise EvidenceStoreError(f"cannot run {klt!r}: {exc}") from exc
    if probe.returncode != 0:
        raise EvidenceStoreError(
            f"{klt!r} does not provide `artifact put` (upgrade klayout-tools)"
        )
    help_text = probe.stdout + probe.stderr
    missing = [option for option in REQUIRED_PUT_OPTIONS if option not in help_text]
    if missing:
        raise EvidenceStoreError(
            f"{klt!r} `artifact put` has no {', '.join(missing)}; storing a run "
            f"needs klayout-tools {MIN_KLT_VERSION} or later"
        )
    stage_probe = STAGE_ROOT / "probe"
    result = _git(repo_root, "check-ignore", "-q", str(stage_probe))
    if result is None or result.returncode != 0:
        raise EvidenceStoreError(
            f"stage directory {STAGE_ROOT} is not git-ignored; staged evidence "
            "bytes must live under an ignored path (sim/.work/)"
        )


def _log_inventory(
    log_dir: Path, points: list[PvtPoint] | None
) -> tuple[list[Path], list[str] | None]:
    """Return sorted log paths and, on a mismatch, the missing names.

    An exact match or no grid returns None for the missing names. Extra logs
    alone yield [].
    """
    logs = sorted(log_dir.glob("*.log"), key=lambda log: log.name)
    if points is None:
        return logs, None
    found = {log.name for log in logs}
    expected = {point.log_name for point in points}
    # Repeated corner IDs share a filename but still count as separate points.
    if len(logs) == len(points) and found == expected:
        return logs, None
    return logs, sorted(expected - found)


def store_run(
    bench: str,
    run_id: str,
    stage_dir: Path,
    repo_root: Path,
    klt: str = "klt",
    *,
    points: list[PvtPoint] | None = None,
) -> dict:
    """Store every ``*.log`` in ``stage_dir``; write and return the manifest.

    With ``points``, require exactly one log per requested point before upload.
    A retry can share a stage directory with a failed run.

    Returns ``{"manifest": <repo-relative path>, "entries": [...]}``. One
    ``klt artifact put`` stores the whole run and writes a private manifest.
    Publish it exclusively, as written, once it passes the committed-manifest
    checks (:func:`artifact_manifest.read_manifest`) and describes exactly the
    staged logs: each under its :func:`entry_name`, with the size and sha256
    of that log's bytes. Even simultaneous writers cannot replace a manifest.
    """
    logs, missing = _log_inventory(stage_dir, points)
    if missing is not None:
        detail = f"missing {', '.join(missing)}" if missing else "extra logs or repeated corner IDs"
        raise EvidenceStoreError(
            f"expected one staged log per grid point in {stage_dir} ({detail})"
        )
    if not logs:
        raise EvidenceStoreError(f"no staged logs in {stage_dir}")
    for log in logs:
        if log.stat().st_size == 0:
            raise EvidenceStoreError(f"{log.name} is empty; the store holds non-empty objects")

    rel = evidence_lint.manifest_rel_path(bench, run_id)
    final = repo_root / rel
    append_only = f"{rel} already exists; manifests are append-only"
    if final.exists() or final.is_symlink():
        raise EvidenceStoreError(append_only)
    pending_name = f"{final.name}.pending"
    # Clean up scratch left by older writers that shared a pending path.
    (stage_dir.parent / pending_name).unlink(missing_ok=True)

    # Stay on the destination filesystem without creating the manifest tree
    # until the upload has passed validation.
    scratch = next(parent for parent in final.parents if parent.is_dir())
    with tempfile.TemporaryDirectory(dir=scratch, prefix=".manifest-") as tmp:
        pending = Path(tmp) / pending_name
        prefix = evidence_lint.stored_log_prefix(bench, run_id)
        proc = subprocess.run(
            [
                klt, "artifact", "put",
                "--manifest", str(pending),
                "--name-prefix", prefix,
                "--name-root", str(stage_dir),
                "--media-type", LOG_MEDIA_TYPE,
                *(str(log) for log in logs),
            ],
            capture_output=True,
            text=True,
            cwd=repo_root,
            check=False,
        )
        if proc.returncode != 0:
            raise EvidenceStoreError(
                f"`klt artifact put` failed (exit {proc.returncode}); "
                f"staged bytes kept in {stage_dir}: "
                + (proc.stderr.strip() or proc.stdout.strip() or "no output")
            )

        entries = _validated_entries(pending, prefix, stage_dir, logs)
        final.parent.mkdir(parents=True, exist_ok=True)
        try:
            # The early check saves an upload. Only the link decides who wins.
            os.link(pending, final)
        except FileExistsError as exc:
            raise EvidenceStoreError(append_only) from exc
        except OSError as exc:
            raise EvidenceStoreError(
                f"cannot link manifest {rel}: {exc}; staged bytes kept in {stage_dir}"
            ) from exc
    return {"manifest": rel, "entries": entries}


def _counted(singular: str, plural: str, items: list) -> str:
    """``"<n> <noun>"`` for a refusal that says how many there were."""
    return f"{len(items)} {singular if len(items) == 1 else plural}"


def _validated_entries(
    pending: Path, prefix: str, stage_dir: Path, logs: list[Path],
) -> list[dict]:
    """The private manifest's entries, sorted by name, if it may be published.

    A put that exits 0 has not thereby written a manifest CI will accept, so
    the checks CI runs on a committed manifest's own contents run here first;
    any problem refuses the whole upload. The entries must then describe the
    staged logs: one per log, in sorted order, each named as the record and
    the linter look it up and carrying the size and sha256 of that log's
    bytes. Only the writer holds both the staged files and the private
    manifest, so only it can tell that a receipt is about the log it names.
    """
    read = artifact_manifest.read_manifest(pending)
    problems = read.problems
    if problems:
        unlisted = len(problems) - MAX_REPORTED_PROBLEMS
        raise EvidenceStoreError(
            "`klt artifact put` exited 0 but left a manifest the stored-evidence "
            "checks reject: "
            + "; ".join(problems[:MAX_REPORTED_PROBLEMS])
            + (f" (and {unlisted} more)" if unlisted > 0 else "")
            + f"; nothing published, staged bytes kept in {stage_dir}"
        )
    entries = sorted((entry for entry, _ in read.entries), key=lambda e: e.get("name", ""))
    kept = f"; staged bytes kept in {stage_dir}"
    for entry, log in itertools.zip_longest(entries, logs):
        if entry is None or log is None:
            raise EvidenceStoreError(
                f"manifest has {_counted('entry', 'entries', entries)} for "
                f"{_counted('staged log', 'staged logs', logs)}" + kept
            )
        # klt chose the names: one entry per staged log is not enough, each
        # log must be named the way the record and the linter look it up.
        name = prefix + log.name
        if entry.get("name") != name:
            raise EvidenceStoreError(
                f"manifest has {_counted('entry', 'entries', entries)} for "
                f"{_counted('staged log', 'staged logs', logs)} "
                f"and does not name each log as staged (entry {entry.get('name')!r} "
                f"where {name!r} was staged)" + kept
            )
        # The record prints the size and sha256 unchecked and CI cannot read
        # the store, so the entry is compared with the log it names: equal-size
        # logs could otherwise be swapped under a PASS record (issue #2118).
        try:
            size, sha256 = log.stat().st_size, artifact_manifest.sha256_of(log)
        except OSError as exc:
            raise EvidenceStoreError(f"cannot read staged log {log}: {exc}" + kept) from exc
        if (entry["size"], entry["sha256"]) != (size, sha256):
            raise EvidenceStoreError(
                f"manifest entry {name} reports size {entry['size']} and sha256 "
                f"{entry['sha256'][:12]}... but the staged log {log} has size {size} "
                f"and sha256 {sha256[:12]}..." + kept
            )
    return entries


def stored_evidence_lines(stored: dict) -> list[str]:
    """Markdown section listing name, size and sha256 per stored object."""
    lines = [
        "## Stored evidence",
        "",
        f"Raw per-corner logs are in the artifact store, not in git; manifest "
        f"`{stored['manifest']}` names each object. `klt artifact verify` "
        "re-checks size and sha256 against the store.",
        "",
        "| name | size (bytes) | sha256 |",
        "| --- | ---: | --- |",
    ]
    for entry in stored["entries"]:
        lines.append(f"| `{entry['name']}` | {entry['size']} | `{entry['sha256']}` |")
    lines.append("")
    return lines
