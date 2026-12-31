"""CLI/IO and SPICE-card scaffolding shared by the extracted-netlist -> DUT
translators.

`gen_pad_ring_assembly_dut.py` and `gen_tmds_final_mux_dut.py` differ only in their `translate()`; the argument
parsing, source-label derivation, the one source read every fragment's text
and provenance digest come from, the stale-output check, write path, and the
`.SUBCKT` / `.ENDS` handling every `translate()` starts from and the
required-wrapper-pin check live here so a fix lands once.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import re
import sys
from collections.abc import Callable
from pathlib import Path


class TranslationError(RuntimeError):
    """The extracted netlist is not the shape the translator knows how to bind."""


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_source(path: Path) -> tuple[str, str]:
    """Read `path` once; return `(text, sha256)`, both taken from that buffer.

    `text` is what `Path.read_text()` returns -- the locale's default
    encoding, strict, universal newlines (CRLF and CR read as LF) -- decoded
    from the very bytes the digest is over. Opening the path a second time
    for the hash would let a re-extraction landing between the two reads
    stamp the DUT with the digest of a netlist it never translated.
    """
    raw = path.read_bytes()
    with io.TextIOWrapper(io.BytesIO(raw)) as stream:
        text = stream.read()
    return text, hashlib.sha256(raw).hexdigest()


_SUBCKT_RE = re.compile(r"^\.SUBCKT\s+(?P<name>\S+)\s+(?P<pins>.*)$", re.IGNORECASE)
_ENDS_RE = re.compile(r"^\.ENDS\b", re.IGNORECASE)


def parse_subckt_card(stripped: str) -> tuple[str, list[str]] | None:
    """Return the declared cell name and ordered pins of a stripped `.SUBCKT` card."""
    match = _SUBCKT_RE.match(stripped)
    if match is None:
        return None
    return match.group("name"), match.group("pins").split()


def subckt_header(
    stripped: str, extracted_name: str, emitted_name: str | None = None
) -> tuple[list[str], str] | None:
    """Validate a `.SUBCKT` card; return `(pins, header_line)` for the one
    declaring `extracted_name` (`emitted_name` defaults to it --
    `gen_tmds_final_mux_dut.py` renames the extracted cell), else `None`.
    Any other name is a `TranslationError`: a translator handed the wrong
    extraction must fail loudly, not silently translate a foreign cell."""
    card = parse_subckt_card(stripped)
    if card is None:
        return None
    name, pins = card
    if name != extracted_name:
        raise TranslationError(f"expected .SUBCKT {extracted_name}, found {name!r}")
    return pins, f".SUBCKT {emitted_name or extracted_name} {' '.join(pins)}"


def ends_card(stripped: str, emitted_name: str) -> str | None:
    """Return the `.ENDS` card closing `emitted_name`, if `stripped` is one."""
    if _ENDS_RE.match(stripped):
        return f".ENDS {emitted_name}"
    return None


def require_wrapper_pins(
    core_pins: list[str], wrapper_pins: list[str], wrapper_subckt: str
) -> None:
    """Require every schematic wrapper pin among the extracted cell's pins
    (case-sensitive); missing ones are reported in `wrapper_pins` order.
    Extra extracted pins are each translator's own concern."""
    missing = [pin for pin in wrapper_pins if pin not in core_pins]
    if missing:
        raise TranslationError(
            f"extracted cell is missing pin(s) {missing} needed by "
            f".subckt {wrapper_subckt}; got {core_pins}"
        )


def run_cli(
    translate: Callable[[str, str, str], str],
    argv: list[str] | None,
    *,
    script: Path,
    repo_root: Path,
    doc: str,
    default_input: Path,
    default_output: Path,
    check_test: str,
) -> int:
    """Parse `argv`, translate the extracted netlist, then write or `--check` it.

    `script` is the calling translator (named in the stale-output regeneration
    hint); `check_test` is the test filename its `--check` help string cites.
    """
    parser = argparse.ArgumentParser(
        description=doc.splitlines()[0],
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "-i",
        "--input",
        type=Path,
        default=default_input,
        help=f"extracted netlist to translate (default: {default_input})",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=default_output,
        help=f"DUT fragment to write (default: {default_output})",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="do not write; exit 1 if the existing output differs from a fresh "
        f"regeneration (what sim/tests/{check_test} asserts)",
    )
    args = parser.parse_args(argv)

    source = args.input.resolve()
    try:
        label = str(source.relative_to(repo_root))
    except ValueError:
        label = source.name

    text, source_sha256 = read_source(source)
    try:
        rendered = translate(text, label, source_sha256)
    except TranslationError as exc:
        print(f"error: {source}: {exc}", file=sys.stderr)
        return 1

    if args.check:
        if not args.output.exists():
            print(f"error: {args.output} does not exist", file=sys.stderr)
            return 1
        if args.output.read_text() != rendered:
            print(
                f"error: {args.output} is stale -- regenerate it with\n"
                f"  python3 {script.relative_to(repo_root)}",
                file=sys.stderr,
            )
            return 1
        print(f"ok: {args.output} matches a fresh regeneration")
        return 0

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(rendered)
    print(f"wrote {args.output}")
    return 0
