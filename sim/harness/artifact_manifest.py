"""The one reader of a stored-evidence manifest (``klt artifact``, schema 1).

A manifest is judged in two places, and both call :func:`read_manifest`:

- the writer (``evidence_store.store_run``), on the private manifest ``klt
  artifact put`` has just left, before it is published;
- the lint over committed files (``scripts/check_artifact_manifests.py``),
  which adds the checks that need the Git index.

So a manifest the lint would reject for its own contents is refused while it
is still private, and a run cannot publish a record that cites one.

:func:`size_and_sha256` is the one streaming file read both use: the writer
checks each entry's size and digest against its staged log, and the lint,
through :func:`sha256_of`, that no stored object's bytes are also committed.

The entry shape mirrors the ``klt artifact`` manifest (``schema_version`` 1);
it is restated here so neither caller needs a klt install. Stdlib only.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import NamedTuple

SCHEMA_VERSION = 1
REQUIRED = ("sha256", "size", "kind", "producer", "uri")
OPTIONAL = ("name", "media_type")
KINDS = ("evidence", "transcript", "log", "pdk")
PRODUCER_TEXT_FIELDS = ("tool", "version", "loom.repo")
PRODUCER_FIELDS = (*PRODUCER_TEXT_FIELDS, "commit")
ENTRY_FIELD_SET = frozenset((*REQUIRED, *OPTIONAL))
PRODUCER_FIELD_SET = frozenset(PRODUCER_FIELDS)
URI_PREFIX = "artifact:"
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
STORAGE_LOCATION_RE = re.compile(r"s3://|arn:aws:")

#: Bytes read per update by :func:`size_and_sha256`; a log is hashed in chunks
#: so a large one never has to be held in memory.
HASH_CHUNK = 1 << 20


def size_and_sha256(path: Path) -> tuple[int, str]:
    """The byte count and SHA-256 of the file at ``path``, from one read.

    The count is of the bytes hashed, not a separate ``stat``: for a file
    rewritten between a ``stat`` and the hash, that would pair one version's
    size with another's digest. Raises ``OSError`` for a file that cannot be
    read.
    """
    size, digest = 0, hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(HASH_CHUNK), b""):
            size += len(chunk)
            digest.update(chunk)
    return size, digest.hexdigest()


def sha256_of(path: Path) -> str:
    """The SHA-256 of the file at ``path``, as :func:`size_and_sha256` reads it."""
    return size_and_sha256(path)[1]


def entry_problems(entry) -> list[str]:
    """Every way ``entry`` departs from the manifest entry shape."""
    if not isinstance(entry, dict):
        return ["entry is not an object"]
    problems = []
    missing = [f for f in REQUIRED if f not in entry]
    extra = sorted(entry.keys() - ENTRY_FIELD_SET)
    if missing:
        problems.append(f"missing {', '.join(missing)}")
    if extra:
        problems.append(f"unknown field(s) {', '.join(extra)}")
    sha256 = entry.get("sha256")
    if not isinstance(sha256, str) or not SHA256_RE.match(sha256):
        problems.append("sha256 must be 64 lowercase hex digits")
    size = entry.get("size")
    if not isinstance(size, int) or isinstance(size, bool) or size < 1:
        problems.append("size must be a positive integer")
    if entry.get("kind") not in KINDS:
        problems.append(f"kind must be one of {', '.join(KINDS)}")
    producer = entry.get("producer")
    if not isinstance(producer, dict):
        problems.append("producer is not an object")
    else:
        if producer.keys() != PRODUCER_FIELD_SET:
            problems.append(f"producer must carry exactly {', '.join(PRODUCER_FIELDS)}")
        for name in PRODUCER_TEXT_FIELDS:
            if not isinstance(producer.get(name), str) or not producer.get(name):
                problems.append(f"producer.{name} must be a non-empty string")
        if producer.get("commit") is not None and not isinstance(producer.get("commit"), str):
            problems.append("producer.commit must be a string or null")
    uri = entry.get("uri")
    if not isinstance(uri, str) or not uri.startswith(URI_PREFIX):
        problems.append(f"uri must be a logical {URI_PREFIX}<key> (got {uri!r})")
    elif uri[len(URI_PREFIX):].rsplit("/", 1)[-1] != sha256:
        problems.append("uri key does not end in the entry's sha256")
    for name in OPTIONAL:
        if name in entry and not isinstance(entry[name], str):
            problems.append(f"{name} must be a string")
    return problems


class ManifestRead(NamedTuple):
    """What :func:`read_manifest` found in one manifest file."""

    #: Whole-file problems in report order: unreadable, names a storage
    #: location, not a schema-version-1 manifest of one or more entries.
    file_problems: list[str]
    #: ``(entry, its problems)`` in file order. Empty unless the file parsed
    #: as a manifest; an entry is usable only when its problem list is empty.
    entries: list[tuple[object, list[str]]]

    @property
    def problems(self) -> list[str]:
        """Every problem in report order; empty for a manifest that passes."""
        return [
            *self.file_problems,
            *(
                f"entries[{index}]: {message}"
                for index, (_, bad) in enumerate(self.entries)
                for message in bad
            ),
        ]


def read_manifest(path: Path) -> ManifestRead:
    """Read the manifest at ``path`` and check it, entry by entry.

    Checks the file (readable UTF-8 JSON), its text (no bucket or ARN), its
    schema and every entry (:func:`entry_problems`). Messages carry no path:
    each caller says which manifest it read.
    """
    try:
        text = path.read_text(encoding="utf-8")
        manifest = json.loads(text)
    except (OSError, ValueError) as exc:
        return ManifestRead([f"unreadable manifest: {exc}"], [])
    file_problems = []
    if STORAGE_LOCATION_RE.search(text):
        file_problems.append("names a storage location (s3:// or arn:aws:)")
    if (
        not isinstance(manifest, dict)
        or manifest.get("schema_version") != SCHEMA_VERSION
        or not isinstance(manifest.get("entries"), list)
        or not manifest["entries"]
    ):
        file_problems.append(
            f"not {{schema_version: {SCHEMA_VERSION}, entries: [<one or more>]}}"
        )
        return ManifestRead(file_problems, [])
    return ManifestRead(
        file_problems, [(entry, entry_problems(entry)) for entry in manifest["entries"]]
    )
