"""CLI/IO and SPICE-card scaffolding shared by the extracted-netlist -> DUT
translators.

`gen_pad_ring_assembly_dut.py` and `gen_tmds_final_mux_dut.py` share the CLI,
source provenance and freshness checks, logical card reader, MOS geometry
validation, and subcircuit and wrapper pin checks.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import sys
from collections.abc import Callable, Container, Iterator
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SIM_DIR = REPO_ROOT / "sim"
if str(SIM_DIR) not in sys.path:
    sys.path.insert(0, str(SIM_DIR))

from harness.provenance import digest_and_text  # noqa: E402


class TranslationError(RuntimeError):
    """The extracted netlist is not the shape the translator knows how to bind."""


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


_PARAM_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_SCALAR_RE = re.compile(
    r"(?P<number>[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)(?P<suffix>[a-zA-Z]*)",
    re.ASCII,
)
#: SPICE scale suffixes by first letter. `meg` is 1e6 where bare `m` is 1e-3.
_SCALE = {
    "t": 1e12,
    "g": 1e9,
    "k": 1e3,
    "m": 1e-3,
    "u": 1e-6,
    "n": 1e-9,
    "p": 1e-12,
    "f": 1e-15,
}


def spice_value(text: str) -> float:
    """SPICE scalar -> float ('5.9U' -> 5.9e-6, '1P' -> 1e-12).

    A number this parser cannot read is a `TranslationError`: the checks
    below must not pass on a parameter they skipped.
    """
    match = _SCALAR_RE.fullmatch(text.strip())
    if match is None:
        raise TranslationError(f"cannot read SPICE scalar {text!r}")
    value = float(match.group("number"))
    suffix = match.group("suffix").lower()
    if suffix.startswith("meg"):
        return value * 1e6
    if suffix:
        scale = _SCALE.get(suffix[0])
        if scale is None:
            raise TranslationError(f"unknown scale suffix in SPICE scalar {text!r}")
        value *= scale
    return value


def parse_params(
    tokens: list[str], card: str, *, positive_keys: Container[str]
) -> dict[str, str]:
    """Check every scalar and require positive values for the given geometry keys.

    Preserve scalar spelling and assignment order. Even optional parameters
    must be single scalars since an inline comment can hide later geometry
    from ngspice or a comma can introduce another assignment.
    """
    out: dict[str, str] = {}
    for token in tokens:
        key, sep, value = token.partition("=")
        if not sep or not _PARAM_NAME_RE.fullmatch(key) or not value:
            raise TranslationError(
                f"cannot read parameter token {token!r} on card {card!r}"
            )
        key = key.lower()
        if key in out:
            raise TranslationError(f"duplicate parameter {key!r} on card {card!r}")
        try:
            number = spice_value(value)
        except TranslationError as exc:
            raise TranslationError(f"{exc} on card {card!r}") from exc
        if key in positive_keys and number <= 0.0:
            raise TranslationError(
                f"card {card!r} states non-positive {key.upper()}={value}"
            )
        out[key] = value
    return out


def validate_fet_geometry(param_tokens: list[str], stripped: str) -> None:
    """Require positive dimensions and junction geometry on a PDK-bound MOS card."""
    geometry = ("l", "w", "as", "ad", "ps", "pd")
    params = parse_params(param_tokens, stripped, positive_keys=geometry)
    for key in geometry:
        if key not in params:
            raise TranslationError(
                f"MOS card {stripped!r} states no {key.upper()}: the PDK binding "
                "dropped the junction geometry this cell's post-layout loading "
                "rests on (klayout-tools#695); nfet_03v3 would default it to 0"
            )


def fold_continuations(text: str) -> list[tuple[str, list[str]]]:
    """Pair each logical SPICE card with its original lines.

    Both translators check the whole card. The mux emits it folded, while the
    pad ring keeps the extraction's line breaks for cards it copies verbatim.
    Comments stand alone and do not interrupt a continuation.
    """
    folded: list[tuple[str, list[str]]] = []
    last_card: int | None = None

    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped:
            continue
        if stripped.startswith("+"):
            if last_card is None:
                raise TranslationError(
                    f"continuation line with no card to continue: {stripped!r}"
                )
            card, lines = folded[last_card]
            lines.append(raw)
            folded[last_card] = (f"{card} {stripped[1:].strip()}".rstrip(), lines)
            continue

        if not stripped.startswith("*"):
            last_card = len(folded)
        folded.append((raw.rstrip(), [raw]))

    return folded


_SUBCKT_RE = re.compile(r"^\.SUBCKT\s+(?P<name>\S+)\s+(?P<pins>.*)$", re.IGNORECASE)
_ENDS_RE = re.compile(r"^\.ENDS\b", re.IGNORECASE)


def parse_subckt_card(stripped: str) -> tuple[str, list[str]] | None:
    """Return the declared cell name and ordered pins of a stripped `.SUBCKT` card."""
    match = _SUBCKT_RE.match(stripped)
    if match is None:
        return None
    return match.group("name"), match.group("pins").split()


def iter_subckt_headers(text: str) -> Iterator[tuple[str, list[str]]]:
    """Yield complete `.SUBCKT` declarations in source order, including duplicates."""
    for line, _ in fold_continuations(text):
        card = parse_subckt_card(line.strip())
        if card is not None:
            yield card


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
        label = str(source.relative_to(REPO_ROOT))
    except ValueError:
        label = source.name

    source_sha256, text = digest_and_text(source)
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
                f"  python3 {script.relative_to(REPO_ROOT)}",
                file=sys.stderr,
            )
            return 1
        print(f"ok: {args.output} matches a fresh regeneration")
        return 0

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(rendered)
    print(f"wrote {args.output}")
    return 0
