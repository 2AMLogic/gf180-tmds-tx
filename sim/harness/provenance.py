"""The single-read input provenance contract (stdlib only).

Shared by the testbench manifest loader, the publication's input snapshot and
the extracted-netlist DUT translators in ``layout/scripts``.

Also the one JSON decoder for a file whose members are evidence
(:func:`decode_json`): a testbench manifest, and a stored-evidence manifest
as the writer, the manifest lint and the record lint each read it.
"""

from __future__ import annotations

import hashlib
import io
import json
from collections.abc import Iterable
from pathlib import Path


def digest_and_text(source: Path) -> tuple[str, str]:
    """``(sha256, text)`` of ``source``, both from one read of its bytes.

    The one file-read contract behind every recorded input digest: the
    manifest loader hashes the bytes it parses (issue #704), a publication's
    snapshot hashes the bytes it freezes the text of (issue #639), and a DUT
    translator stamps the digest of the netlist it translates (issue #629). A
    digest taken from one read and a text from another could carry one file's
    digest above a replaced file's text, so both come from the same read
    here. The digest is of the bytes themselves, CRLF included; the text is
    what ``Path.read_text`` makes of them: the default encoding, strict
    errors and universal newlines.
    """
    data = source.read_bytes()
    with io.TextIOWrapper(io.BytesIO(data)) as stream:
        return hashlib.sha256(data).hexdigest(), stream.read()


class RepeatedKeyError(ValueError):
    """One JSON object writes a key twice.

    The message names the key and no file: each reader says which file it
    read, in its own words.
    """


def unique_object(members: Iterable[tuple[str, object]]) -> dict:
    """One JSON object's ``members``, in the order written, as a dictionary
    that refuses a key the object repeats (issues #2031, #2165).

    JSON leaves the meaning of a repeated key to the reader, and readers
    differ: ``json.loads`` keeps the last member and says nothing, SQLite's
    ``json_extract`` the first. Two ``min`` entries in one check decided
    which floor graded every reading by their order alone, and a second
    ``name`` in one stored-evidence entry gave one corner log a different
    name in each reader, under checks that passed either way. Uniqueness is
    scoped to the one object: ``name`` in two entries is two objects'
    members, and legal.
    """
    mapping: dict = {}
    for key, value in members:
        if key in mapping:
            raise RepeatedKeyError(f"object repeats key {key!r}")
        mapping[key] = value
    return mapping


def decode_json(text: str) -> object:
    """``json.loads`` of ``text``, every object built by :func:`unique_object`.

    ``json`` decodes a key's escapes before the object is built, so
    ``n\\u0061me`` repeats ``name``. Raises :class:`RepeatedKeyError` where
    the first such object closes, which can be before the rest of ``text``
    has parsed.
    """
    return json.loads(text, object_pairs_hook=unique_object)
