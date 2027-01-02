"""Standard-cell Verilog shared by the digital flow and the LVS reference."""

from __future__ import annotations

import re
from collections.abc import Iterator

# Standard-cell library, per spec/tmds-tx.md DR-0003 (the 3.3 V corner family).
STD_CELL_LIB = "gf180mcu_fd_sc_mcu9t5v0"
CELL_PREFIX = f"{STD_CELL_LIB}__"

# A cell type anywhere on a line, and the start of any `#` parameter override.
# `header` marks a module being defined rather than instantiated.
_CELL_TYPE_RE = re.compile(
    r"(?P<header>\b(?:macro)?module\s+(?:(?:automatic|static)\s+)?\\?)?"
    rf"\b(?P<cell>{CELL_PREFIX}\w+)\b\s*(?P<override>#\s*[`\w.]*\s*)?"
)
# An instance name (possibly a macro), an optional array range, then `(`.
_INSTANCE_NAME_RE = re.compile(r"\s*(\\\S+|`?[A-Za-z_][^\s(]*)(?:\s*\[[^\]]*\])?\s*\(")
# Escaped identifiers may contain parentheses, so they are matched whole.
_PAREN_RE = re.compile(r"\\\S+|[()]")
# Strings and escaped identifiers can themselves contain comment markers.
_COMMENT_OR_OPAQUE_RE = re.compile(
    r'(?P<comment>//[^\n]*|/\*.*?\*/)|(?P<string>"(?:\\.|[^"\\\n])*")|\\\S+', re.DOTALL
)


def _mask_comments_and_strings(text: str) -> str:
    """Treat comments as whitespace and hide string contents from netlist scans."""
    return _COMMENT_OR_OPAQUE_RE.sub(
        lambda m: " " if m["comment"] else '""' if m["string"] else m[0], text
    )


def _skip_parens(text: str, pos: int) -> int:
    """Return the offset after the parenthesized group at `pos`."""
    depth = 0
    for token in _PAREN_RE.finditer(text, pos):
        if token[0] == "(":
            depth += 1
        elif token[0] == ")":
            depth -= 1
            if depth == 0:
                return token.end()
    return len(text)


def _instance_headers(text: str) -> Iterator[tuple[str, str, int]]:
    """Yield cell type, instance name and pin list start in the masked text."""
    pos = 0
    while cell := _CELL_TYPE_RE.search(text, pos):
        pos = cell.end()
        if cell["header"]:
            continue
        if cell["override"] and text.startswith("(", pos):
            pos = _skip_parens(text, pos)
        if name := _INSTANCE_NAME_RE.match(text, pos):
            pos = name.end()
            yield cell["cell"], name[1], pos


def instance_declarations(text: str) -> list[tuple[str, str]]:
    """Return standard-cell (cell type, instance name) pairs in source order."""
    text = _mask_comments_and_strings(text)
    return [(cell, name) for cell, name, _ in _instance_headers(text)]


# Yosys and OpenROAD write one instance per statement, sometimes with no
# pins (filler cells). Restrict the pin matches to its own parentheses.
_CARD_END_RE = re.compile(r"\s*;")
_PIN_RE = re.compile(r"\.\s*(?P<name>\w+)\s*\(\s*(?P<net>\\\S+|[^)]*?)\s*\)")


def iter_named_instances(text: str) -> Iterator[tuple[str, str, Iterator[re.Match[str]]]]:
    """Yield each cell type, instance name and its named pin matches in file order."""
    text = _mask_comments_and_strings(text)
    for cell, name, start in _instance_headers(text):
        end = _skip_parens(text, start - 1)
        if _CARD_END_RE.match(text, end):
            yield cell, name, _PIN_RE.finditer(text, start, end - 1)
