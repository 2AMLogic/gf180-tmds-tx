"""The single-read input provenance contract (stdlib only).

Shared by the testbench manifest loader, the publication's input snapshot and
the extracted-netlist DUT translators in ``layout/scripts``.
"""

from __future__ import annotations

import hashlib
import io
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
