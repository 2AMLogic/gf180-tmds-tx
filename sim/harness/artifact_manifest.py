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

from .provenance import RepeatedKeyError, decode_json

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
#: Where bytes live, as opposed to a logical key: a bucket, a broker or
#: endpoint URL, an AWS ARN. Spelled once, here; the Spot job envelope's
#: ``spot_campaign.PUBLIC_SAFE_RE`` is this plus its own account-id rule. A
#: scheme is case-insensitive, and the flag is scoped to the group so the
#: pattern means the same inside a larger one.
STORAGE_LOCATION = r"(?i:(?:s3|https?)://|arn:aws:)"
STORAGE_LOCATION_RE = re.compile(STORAGE_LOCATION)
#: One JSON string token. In text that parsed as JSON a ``"`` only opens or
#: closes a string, so this finds every key and value the file spells.
JSON_STRING_RE = re.compile(r'"(?:[^"\\]|\\.)*"')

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
    #: location, repeats a key within one object, not a schema-version-1
    #: manifest of one or more entries.
    file_problems: list[str]
    #: ``(entry, its problems)`` in file order. Empty unless the file parsed
    #: as a manifest with every key written once in its object; an entry is
    #: usable only when its problem list is empty.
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


def names_storage_location(text: str) -> bool:
    """Whether any string in the JSON document ``text`` names a storage location.

    Each string is searched as it decodes, so a location the file spells with
    escapes (``s3:\\/\\/``, ``\\u00733://``) is still one. The strings come
    from the text rather than a parsed value: an object that repeats a key
    has none (:func:`read_manifest` refuses it), and a location under either
    member is still reported. ``text`` must already have parsed as JSON.
    """
    return any(
        STORAGE_LOCATION_RE.search(json.loads(token))
        for token in JSON_STRING_RE.findall(text)
    )


def read_manifest(path: Path) -> ManifestRead:
    """Read the manifest at ``path`` and check it, entry by entry.

    Checks the file (readable UTF-8 JSON), its strings (no bucket, URL or
    ARN: :func:`names_storage_location`), its objects (no key written twice
    in one: :func:`~.provenance.decode_json`, issue #2165), its schema and
    every entry (:func:`entry_problems`). The file is never rewritten: what
    the writer publishes is the text ``klt`` left. Messages carry no path:
    each caller says which manifest it read.
    """
    repeat = None
    try:
        text = path.read_text(encoding="utf-8")
        try:
            manifest = decode_json(text)
        except RepeatedKeyError as exc:
            # The decode stopped where the repeat was found. The string scan
            # below needs the whole text to be JSON, so parse the rest first.
            repeat = exc
            json.loads(text)
    except (OSError, ValueError) as exc:
        return ManifestRead([f"unreadable manifest: {exc}"], [])
    file_problems = []
    if names_storage_location(text):
        file_problems.append("names a storage location (s3://, http(s):// or arn:aws:)")
    if repeat is not None:
        # Which member counts is each reader's own choice (``json`` keeps the
        # last, SQLite's ``json_extract`` the first), so no entry is usable.
        file_problems.append(str(repeat))
        return ManifestRead(file_problems, [])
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
