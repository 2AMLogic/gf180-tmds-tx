"""SPICE-card parsing, schematic-boundary and translation-check helpers
shared by the extracted-DUT test suites.

`test_pad_ring_assembly_dut.py` and `test_tmds_final_mux_dut.py` differ in which DUT (and which generator) they
exercise; the instance-card regexes, the SPICE scalar parser, the repo-root
resolution, the wrapper pin-order assertion, and the regeneration, pin-map,
topology-fold and device-binding checks they each carried as a private copy
live here so a fix lands once -- the same call the generator layer already
made in `layout/scripts/_dut_translator_cli.py`.
"""

from __future__ import annotations

import contextlib
import io
import re
import sys
import tempfile
from collections import defaultdict
from collections.abc import Callable, Iterable
from pathlib import Path
from types import ModuleType
from unittest import TestCase, mock

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "layout" / "scripts"

# The generators' shared CLI layer is where `sha256` and `--check` live; the
# test modules put layout/scripts on sys.path only after importing this module.
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from _dut_translator_cli import sha256  # noqa: E402

#: The schematic-boundary netlist every extracted DUT is checked against:
#: the ``cml_driver`` pin list it declares is the contract the post-layout
#: wrappers must present.
SCHEMATIC_DUT = (
    REPO_ROOT / "sim" / "cml-driver-eye" / "testbench" / "cml_driver_dut.spice"
)

_X_RE = re.compile(
    r"^X(?P<name>\S+)\s+(?P<d>\S+)\s+(?P<g>\S+)\s+(?P<s>\S+)\s+(?P<b>\S+)\s+"
    r"(?P<model>\S+)\s*(?P<params>.*)$",
    re.IGNORECASE,
)
_M_RE = re.compile(
    r"^M(?P<name>\S+)\s+(?P<d>\S+)\s+(?P<g>\S+)\s+(?P<s>\S+)\s+(?P<b>\S+)\s+"
    r"(?P<model>\S+)\s*(?P<params>.*)$",
    re.IGNORECASE,
)
_D_RE = re.compile(
    r"^D(?P<name>\S+)\s+(?P<a>\S+)\s+(?P<c>\S+)\s+(?P<model>\S+)\s*(?P<params>.*)$",
    re.IGNORECASE,
)
_UNITS = {"u": 1e-6, "n": 1e-9, "p": 1e-12, "f": 1e-15, "m": 1e-3}

#: The per-finger geometry every translated MOSFET must state explicitly.
#: `klt extract --pdk` drops AS/AD/PS/PD and nfet_03v3 defaults them to zero
#: -- i.e. no drain-junction capacitance on the outputs, the post-layout
#: loading term an eye measurement most depends on.
_JUNCTION_GEOMETRY_KEYS = ("as", "ad", "ps", "pd", "w", "l")


def _logical_cards(path: Path) -> list[str]:
    """Non-comment, non-blank cards with `+` continuations folded in."""
    out: list[str] = []
    for line in path.read_text().splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("*"):
            continue
        if stripped.startswith("+"):
            out[-1] = f"{out[-1]} {stripped[1:].strip()}"
            continue
        out.append(stripped)
    return out


def _cards(path: Path, pattern: re.Pattern) -> list[re.Match]:
    return [m for m in (pattern.match(c) for c in _logical_cards(path)) if m]


def _params(text: str) -> dict[str, str]:
    return {
        key.lower(): value
        for key, value in (item.split("=", 1) for item in text.split() if "=" in item)
    }


def _value(text: str) -> float:
    """SPICE scalar -> float ('2U' -> 2e-6, '0.42P' -> 4.2e-13)."""
    text = text.strip().lower()
    if text and text[-1] in _UNITS:
        return float(text[:-1]) * _UNITS[text[-1]]
    return float(text)


def subckt_pins(text: str, name: str) -> list[str]:
    """The pin list of the `.subckt <name>` definition in `text`."""
    match = re.search(
        rf"^\.subckt\s+{re.escape(name)}\s+(.*)$", text, re.IGNORECASE | re.MULTILINE
    )
    assert match is not None, f"no '.subckt {name}' definition in the deck"
    return match.group(1).split()


def xcore_pin_map(test: TestCase, text: str, inner_subckt: str) -> dict[str, str]:
    """Assert the wrapper instantiates `inner_subckt` as `xcore` with one net
    per pin; return the resulting `{pin: net}` map."""
    core_pins = subckt_pins(text, inner_subckt)
    call = re.search(
        rf"^xcore\s+(.*)\s+{re.escape(inner_subckt)}\s*$",
        text,
        re.IGNORECASE | re.MULTILINE,
    )
    test.assertIsNotNone(call, f"the wrapper must instantiate {inner_subckt}")
    nets = call.group(1).split()
    test.assertEqual(len(nets), len(core_pins))
    return dict(zip(core_pins, nets))


def fold_mos_widths(
    devices: Iterable[re.Match],
    normalize_net: Callable[[str], str] = lambda net: net,
) -> dict[tuple, float]:
    """Sum W over fingers, keyed by (gate, {channel nodes}, L).

    `normalize_net` maps each device terminal to the net the LVS reference
    names it by: the identity for a schematic-equivalent extraction, the
    hub-net strip for a parasitics extraction's per-terminal star nodes.
    """
    widths: dict[tuple, float] = defaultdict(float)
    for match in devices:
        params = _params(match.group("params"))
        gate = normalize_net(match.group("g"))
        channel = tuple(
            sorted(normalize_net(n) for n in (match.group("d"), match.group("s")))
        )
        key = (gate, channel, round(_value(params["l"]), 12))
        widths[key] += _value(params["w"])
    return dict(widths)


def assert_folded_widths_match_lvs_ref(
    test: TestCase,
    lvs_ref: Path,
    folded: dict[tuple, float],
    expected_names: set[str],
    name_prefix: str = "",
) -> None:
    """Assert `folded` reproduces the `M`-cards of `lvs_ref` exactly.

    The reference (klt lvs's plain-element form) must name exactly the
    devices in `expected_names` -- an `M<name>` card keyed `name_prefix +
    name` -- and each must appear in `folded` under its own (gate, {channel
    nodes}, L) key at its total W, with no folded device left over.
    """
    reference = {}
    for match in _cards(lvs_ref, _M_RE):
        params = _params(match.group("params"))
        reference[name_prefix + match.group("name")] = (
            match.group("g"),
            tuple(sorted((match.group("d"), match.group("s")))),
            round(_value(params["l"]), 12),
            _value(params["w"]),
        )
    test.assertEqual(set(reference), expected_names)
    test.assertEqual(
        len(folded),
        len(reference),
        f"expected {len(reference)} folded devices, got {sorted(folded)}",
    )
    for name, (gate, nodes, length, width) in reference.items():
        with test.subTest(device=name):
            test.assertIn((gate, nodes, length), folded)
            test.assertAlmostEqual(folded[(gate, nodes, length)], width, places=12)


def assert_terminals_and_params_preserved(
    test: TestCase,
    extracted: list[re.Match],
    translated: list[re.Match],
    strip_prefix: str = "",
) -> None:
    """Assert every extracted device reaches the DUT verbatim, by name.

    Each extracted card must have a same-named translated card -- `strip_prefix`
    removed from the translated name, for the generators that re-emit an
    `M`-card as an `X`-card named `M<name>` -- carrying the same `(d, g, s, b)`
    nets and the same parameter map; no two translated devices may share a
    name.
    """
    by_name = {m.group("name").removeprefix(strip_prefix): m for m in translated}
    test.assertEqual(len(by_name), len(translated))
    for src in extracted:
        dst = by_name[src.group("name")]
        test.assertEqual(
            (src.group("d"), src.group("g"), src.group("s"), src.group("b")),
            (dst.group("d"), dst.group("g"), dst.group("s"), dst.group("b")),
        )
        test.assertEqual(_params(src.group("params")), _params(dst.group("params")))


def assert_junction_geometry_present(
    test: TestCase, devices: Iterable[re.Match]
) -> None:
    """Assert every device states its junction geometry (`_JUNCTION_GEOMETRY_KEYS`)
    explicitly and positively."""
    for match in devices:
        params = _params(match.group("params"))
        for key in _JUNCTION_GEOMETRY_KEYS:
            test.assertIn(key, params, match.group(0))
            test.assertGreater(_value(params[key]), 0.0, match.group(0))


def _generate(test: TestCase, gen: ModuleType, source: Path) -> str:
    """Run `gen -i <source> -o dut.spice` beside the source; return the
    fragment it wrote."""
    output = source.with_name("dut.spice")
    sink = io.StringIO()
    with contextlib.redirect_stdout(sink):
        status = gen.main(["-i", str(source), "-o", str(output)])
    test.assertEqual(status, 0, sink.getvalue())
    return output.read_text()


def _expected_source_label(source: Path) -> str:
    if source.is_relative_to(REPO_ROOT):
        return str(source.relative_to(REPO_ROOT))
    return source.name


class RegenerationMixin:
    """The committed DUT is exactly what the generator produces today.

    Mix into a `unittest.TestCase` that binds `gen`, `extracted` and `dut`.
    Deliberately not a `TestCase` itself, so discovery collects each check
    once per concrete suite and never on the unbound base.
    """

    gen: ModuleType
    extracted: Path
    dut: Path

    def test_committed_dut_matches_fresh_regeneration(self) -> None:
        """Assert `dut` is exactly what `self.gen.translate` renders from
        `extracted` today, so a hand edit to either file (or a re-extraction not
        followed by a regeneration) fails here rather than silently in a simulation."""
        rendered = self.gen.translate(
            self.extracted.read_text(),
            str(self.extracted.relative_to(REPO_ROOT)),
            sha256(self.extracted),
        )
        script = Path(self.gen.__file__).resolve().relative_to(REPO_ROOT)
        self.assertEqual(
            self.dut.read_text(),
            rendered,
            f"{self.dut.relative_to(REPO_ROOT)} is stale or hand-edited; "
            f"regenerate with python3 {script}",
        )

    def test_check_mode_agrees(self) -> None:
        """Assert `gen --check` exits 0: the committed DUT matches a fresh
        regeneration, the same check `.github/scripts/lint.sh` runs."""
        with io.StringIO() as sink, contextlib.redirect_stdout(sink):
            status = self.gen.main(["--check"])
        self.assertEqual(status, 0)

    def test_source_hash_names_the_bytes_translated(self) -> None:
        """Assert the generated DUT carries the SHA-256 of the very bytes it
        translated when the source is re-extracted mid-run.

        The shared CLI used to open the source twice -- once as text to translate,
        once as raw bytes to hash -- so a fresh extraction landing between those
        reads stamped the DUT with the digest of a netlist it never translated.
        Here every read of the source after the first sees the replacement, as it
        would after such a re-extraction; the fragment written must still be the
        regeneration of the bytes read first."""
        original = self.extracted.read_bytes()
        replacement = original + b"* re-extracted\n"
        real_read_text, real_read_bytes = Path.read_text, Path.read_bytes

        with tempfile.TemporaryDirectory() as tmp:
            source = (Path(tmp) / self.extracted.name).resolve()
            source.write_bytes(original)
            reads = 0

            def replace_after_first_read(path: Path, data):
                nonlocal reads
                if path == source:
                    reads += 1
                    if reads == 1:
                        source.write_bytes(replacement)
                return data

            def read_text(path: Path, *args, **kwargs):
                return replace_after_first_read(
                    path, real_read_text(path, *args, **kwargs)
                )

            def read_bytes(path: Path):
                return replace_after_first_read(path, real_read_bytes(path))

            with (
                mock.patch.object(
                    Path, "read_text", autospec=True, side_effect=read_text
                ),
                mock.patch.object(
                    Path, "read_bytes", autospec=True, side_effect=read_bytes
                ),
            ):
                rendered = _generate(self, self.gen, source)

            self.assertEqual(
                source.read_bytes(),
                replacement,
                "the simulated re-extraction never landed: the generator did not "
                "read its source through Path",
            )

        self.assertIn(
            f"* source sha256 : {sha256(self.extracted)}",
            rendered,
            "the DUT's provenance digest must name the bytes it translated, not a "
            "later read of the path",
        )
        self.assertEqual(
            rendered,
            self.gen.translate(
                self.extracted.read_text(),
                _expected_source_label(source),
                sha256(self.extracted),
            ),
        )

    def test_crlf_source_hashes_its_raw_bytes(self) -> None:
        """Assert a CRLF-written copy of the extraction translates to the deck the
        committed LF file does, under the digest of the raw CRLF bytes.

        The text handed to `translate` keeps `Path.read_text()`'s decoding -- the
        locale encoding, strict, universal newlines -- while the digest stays
        `sha256(path)`'s, over the bytes as they lie on disk, CR included; hashing
        the decoded text instead would make the header disagree with the file."""
        with tempfile.TemporaryDirectory() as tmp:
            source = (Path(tmp) / self.extracted.name).resolve()
            source.write_bytes(self.extracted.read_bytes().replace(b"\n", b"\r\n"))
            rendered = _generate(self, self.gen, source)
            expected = self.gen.translate(
                self.extracted.read_text(),
                _expected_source_label(source),
                sha256(source),
            )
        self.assertEqual(rendered, expected)


def assert_wrapper_pin_order(
    test: TestCase, dut_text: str, subckt: str, pins: list[str] | None = None
) -> None:
    """Assert a DUT's wrapper presents the schematic cell's pin order.

    Both post-layout DUTs wrap the same schematic cell, so the ``<subckt>``
    pin list `SCHEMATIC_DUT` declares is the shared boundary contract:
    transposed legs (OUTP/OUTN, INP/INN) still converge in ngspice and still
    produce plausible-looking numbers, so order is asserted, not just set
    membership. ``pins``, when given, additionally pins the exact expected
    order for DUTs whose wrapper must carry a specific list.
    """
    schematic = re.search(
        rf"^\.subckt\s+{re.escape(subckt)}\s+(.*)$",
        SCHEMATIC_DUT.read_text(),
        re.IGNORECASE | re.MULTILINE,
    )
    post_layout = re.search(
        rf"^\.subckt\s+{re.escape(subckt)}\s+(.*)$",
        dut_text,
        re.IGNORECASE | re.MULTILINE,
    )
    test.assertIsNotNone(schematic)
    test.assertIsNotNone(post_layout)
    test.assertEqual(schematic.group(1).split(), post_layout.group(1).split())
    if pins is not None:
        test.assertEqual(post_layout.group(1).split(), pins)
