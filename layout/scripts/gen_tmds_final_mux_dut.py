#!/usr/bin/env python3
"""Derive a simulatable DUT fragment from the PDK-bound extraction of the
final mux.

`layout/gds/tmds_final_mux_pdk.spice` is `klt extract --deck gf180mcu --pdk
gf180mcuD` run on `layout/gds/tmds_final_mux.gds`: the same
schematic-equivalent, LVS-verified cell the deck-only extraction
`layout/gds/tmds_final_mux.spice` (issue #177) describes, with every device
already bound to the gf180mcu PDK subcircuit it simulates as. The deck-only
file is not touched -- it stays the LVS signoff artifact -- but it is no
longer the simulation input, because of one difference between the two forms
(issue #842):

    # klt extract --deck gf180mcu                (LVS signoff artifact)
    R$659 OUTP TOP vsubs 103.25 ppolyf_u
    # klt extract --deck gf180mcu --pdk gf180mcuD   (this script's input)
    X$659 OUTP TOP vsubs ppolyf_u r_length=5.9U r_width=20U

The deck-only form prices each drawn poly body at the deck's own sheet
resistance (`rsh = 350 ohm/sq`, `res_typical`) and reports ohms alone, so a
DUT built from it -- `layout/sim/tmds_final_mux_dut.spice` as issue #311
wrote it -- holds `RC`/`RLP`/`RLN`/`RREF` at their typical-corner value in
every corner. That is not a neutral simplification for this cell:
`design/tmds-final-mux-sizing.md` section 3's process-invariance argument
(that the output levels are `rsh`-invariant because the load and the bias
reference share one `rsh_ppolyf_u`) only holds while all four resistors move
together, and a fixed-resistor DUT decouples them from the PDK's
`res_typical`/`res_ss`/`res_ff` sections (350/420/280 ohm/sq). Measured at
the 270 Mbps fallback rate, `ss`, 125 C, 2.97 V, the fixed-resistor DUT read
both `sim/tmds-final-mux-eye` swing checks below the 0.8 V floor while the
schematic and the PDK-bound extraction read above it (issue #842;
`layout/README.md`'s final-mux section records the repeat on this
toolchain). The PDK-bound form carries each body's drawn `r_length` and
`r_width`, which is all the geometry-parameterized `ppolyf_u` subcircuit
needs to track `rsh_ppolyf_u` across corners.

This script -- and only this script -- turns that extraction into the
simulatable fragment. Nothing here is a hand edit: run it and diff.

1. **MOS cards pass through, checked.** The PDK-bound extraction already
    names `nfet_03v3` on every `X`-card:

        X$1 OUTP D0P SA vsubs nfet_03v3 L=0.28U W=2U AS=1P AD=0.58P PS=5U
        + PD=2.58U

    Each card is carried through unchanged apart from having its `+`
    continuation folded, after two checks. The body must be the
    deck-synthesized `vsubs` net (3 below). And the card must state
    `L`/`W`/`AS`/`AD`/`PS`/`PD` explicitly and positively: `--pdk` binding
    used to drop the junction geometry that the deck-class `M`-card form
    carries (klayout-tools#695, `layout/README.md`'s `tmds_final_mux` section),
    and `nfet_03v3` defaults those parameters to zero -- a card without them
    simulates with no drain-junction capacitance and still converges. The
    build this extraction was taken on carries them; a build that does not
    is refused here rather than recorded.

2. **Poly resistors pass through, checked.** Each `ppolyf_u` body is an
    `X`-card against the PDK subcircuit with exactly `r_length` and
    `r_width` (both positive), body on `vsubs`. Anything else -- ohms with no
    geometry, an extra parameter, another resistor class -- is an error: a
    card that silently stopped tracking `rsh_ppolyf_u` is the defect this
    input exists to remove.

3. **Body/bulk net.** gf180mcu has no distinct substrate-tap layer, so klt's
    extraction deck ties every NMOS body and every resistor bulk terminal to
    one deck-synthesized global net, `vsubs`, and exposes it as an extra
    pin -- the same documented tool limitation `layout/lvs/
    tmds_final_mux.ref.spice` works around for LVS (there it surfaces as
    klt's `device.body_unverified` warning). The physically-intended tie is
    VSS: this is an NMOS-only cell in the common p-substrate and the sized
    schematic (`design/netlist/tmds_final_mux.spice`) wires every body and
    every poly body terminal to VSS. The wrapper below ties `vsubs` to `VSS`
    **explicitly, in one place**.

4. **Cell boundary, and a name collision the driver core does not have.**
    The extracted subcircuit is `tmds_final_mux CLKN CLKP D0N D0P D1N D1P
    IBIAS OUTN OUTP SA SB TAIL TOP VDD VSS vsubs` -- 16 pins in alphabetical
    order, comprising the schematic's 10 plus the internal nodes that carry a
    label in the layout and so promote to pins (`IBIAS`/`SA`/`SB`/`TAIL`/
    `TOP`) and the body net. The schematic cell boundary is
    `tmds_final_mux OUTP OUTN D0P D0N D1P D1N CLKP CLKN VDD VSS`.

    Here the extracted cell and the schematic cell **share one name** -- where
    the driver core's two (`cml_driver_core` extracted, `cml_driver`
    wrapper) differ. Emitting a wrapper that kept both would put two
    `.subckt tmds_final_mux` definitions in one deck, which ngspice resolves
    silently rather than erroring. The inner extracted subcircuit is
    therefore renamed to `tmds_final_mux_extracted`, so this fragment defines
    `tmds_final_mux` exactly once.

    `SA`, `SB`, `TAIL`, `TOP` and `IBIAS` stay wrapper-internal nodes of
    unchanged name, which is what makes `sim/tmds-final-mux-eye`'s
    `v(xmux_m.sa)` / `v(xmux_m.tail)` measurements resolve unchanged.

Handing this script the deck-only extraction is an error, not a fallback:
that input would reintroduce the fixed resistors through the same path that
now removes them.

What the fragment does and does not model (the record must say so;
`sim/README.md`, `measurements/characterization.md`'s coverage-honesty
requirement):

- **Poly sheet-rho corner dependence is modelled.** The four bodies are the
  PDK's `ppolyf_u`, so `RC`/`RLP`/`RLN`/`RREF` move together with
  `rsh_ppolyf_u` and the multi-corner run exercises sizing section 3's
  cancellation argument rather than assuming its conclusion. The model is
  not `rsh * r_length / r_width`: it applies a width delta, two end
  resistances and a temperature coefficient, so a body stands 4-13 % above
  the deck's ohms at `res_typical`, 25 C (most on the shortest body, where
  the end resistances weigh most) and 24-31 % above them at `res_ss`,
  125 C. The sized schematic's `ppolyf_u` calls are the same model on the
  same geometry and read the same; the deck's ohms are the outlier. That is
  the model, not a layout change.
- **No parasitic RC.** The source extraction is schematic-equivalent
  (devices + connectivity); `klt extract --parasitics` was not used for it.
  Interconnect resistance and capacitance inside the cell are absent.
- **No NRD/NRS.** The extraction carries AS/AD/PS/PD but no diffusion sheet
  counts, so `nfet_03v3`'s defaults (0) apply. This is a real
  schematic-vs-extracted difference, not a translation choice.
- **No drawn body-tap geometry.** `vsubs` is the deck's synthesized global,
  not a net read off the taps (3 above), so substrate resistance between
  taps is not modelled.

The tool version and deck the committed extraction was taken with are in its
report, `layout/drc_reports/tmds_final_mux_pdk.extract.json`, and in
`layout/README.md`'s final-mux section; `sim/tests/test_tmds_final_mux_dut.py`
asserts that report names the committed netlist and the committed GDS.

This fragment is **not** a drop-in `--dut` for `sim/tmds-final-mux-eye`:
that testbench's `tb.json` consumes the composite
`layout/sim/tmds_output_stage_dut.spice` (`gen_tmds_output_stage_dut.py`),
which inlines this file beside the schematic `cml_driver`. This fragment is
the mux half only.

Usage (from the repo root, or `cd layout` and drop the `layout/` prefixes):

    klt extract gds/tmds_final_mux.gds --deck gf180mcu --top tmds_final_mux \
        --pdk gf180mcuD -o gds/tmds_final_mux_pdk.spice --format json \
        > drc_reports/tmds_final_mux_pdk.extract.json
    python3 layout/scripts/gen_tmds_final_mux_dut.py

The committed output is checked against a fresh regeneration by
`sim/tests/test_tmds_final_mux_dut.py` and by `.github/scripts/lint.sh`, so
a hand edit to either file fails CI.
"""

from __future__ import annotations

import re
from pathlib import Path

from _dut_translator_cli import (
    TranslationError,
    ends_card,
    run_cli,
    subckt_header,
)

REPO_ROOT = Path(__file__).resolve().parents[2]

DEFAULT_INPUT = REPO_ROOT / "layout" / "gds" / "tmds_final_mux_pdk.spice"
DEFAULT_OUTPUT = REPO_ROOT / "layout" / "sim" / "tmds_final_mux_dut.spice"

#: The gf180mcu PDK subcircuits the PDK-bound extraction names, one per
#: device class this cell contains. Any other model is an error -- silently
#: passing an unknown device through would produce a deck that either fails
#: to parse or, worse, simulates the wrong device.
FET_PDK_SUBCKT = "nfet_03v3"
RESISTOR_PDK_SUBCKT = "ppolyf_u"

#: The junction geometry every MOS card must state (header, 1), and the
#: drawn geometry every resistor card must state and nothing more (2).
FET_REQUIRED_PARAMS = ("l", "w", "as", "ad", "ps", "pd")
RESISTOR_PARAMS = ("r_length", "r_width")

#: The klt extraction-deck class labels the deck-only extraction carries:
#: `M$1 ... nfet ...` and `R$659 ... ppolyf_u`. Either on a card means the
#: deck-only extraction was handed to this script (module docstring).
_DECK_MOS_RE = re.compile(
    r"^M\S+\s+\S+\s+\S+\s+\S+\s+\S+\s+(?P<cls>\S+)", re.IGNORECASE
)
_DECK_RES_RE = re.compile(
    r"^R\S+\s+\S+\s+\S+\s+\S+\s+\S+\s+(?P<cls>\S+)\s*$", re.IGNORECASE
)

#: The extracted cell, the name it is renamed to so the schematic-level name
#: is defined exactly once, and the schematic cell boundary the wrapper
#: presents (`design/netlist/tmds_final_mux.spice`'s own `**.subckt` order).
EXTRACTED_SUBCKT = "tmds_final_mux"
CORE_SUBCKT = "tmds_final_mux_extracted"
WRAPPER_SUBCKT = "tmds_final_mux"
WRAPPER_PINS = (
    "OUTP",
    "OUTN",
    "D0P",
    "D0N",
    "D1P",
    "D1N",
    "CLKP",
    "CLKN",
    "VDD",
    "VSS",
)

#: The deck-synthesized body net the extraction exposes as an extra pin.
BODY_NET = "vsubs"

#: `X<name> <nets...> <model> <params...>` -- the two device kinds differ in
#: arity (a MOS card has four nets, a resistor three), so the model is the
#: last non-parameter token rather than a counted position.
_X_RE = re.compile(r"^X(?P<name>\S+)\s+(?P<rest>.*)$", re.IGNORECASE)

#: Nets before the model token, per PDK subcircuit: `d g s b` and `a b w`.
_ARITY = {FET_PDK_SUBCKT.lower(): 4, RESISTOR_PDK_SUBCKT.lower(): 3}

_SCALAR_RE = re.compile(
    r"^(?P<number>[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)(?P<suffix>[a-zA-Z]*)$"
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


def _value(text: str) -> float:
    """SPICE scalar -> float ('5.9U' -> 5.9e-6, '1P' -> 1e-12).

    A number this parser cannot read is a `TranslationError`: the checks
    below must not pass on a parameter they skipped.
    """
    match = _SCALAR_RE.match(text.strip())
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


def _params(text: str) -> dict[str, str]:
    """`L=0.28U W=2U` -> `{'l': '0.28U', 'w': '2U'}`; a token without `=`
    does not parse and is an error rather than a silently dropped word."""
    out: dict[str, str] = {}
    for token in text.split():
        key, sep, value = token.partition("=")
        if not sep or not key or not value:
            raise TranslationError(f"cannot read parameter token {token!r}")
        out[key.lower()] = value
    return out


def _fold_continuations(text: str) -> list[str]:
    """Join SPICE `+` continuation lines onto the card they continue.

    The PDK-bound extraction wraps both the 16-pin `.SUBCKT` line (`+ VDD
    VSS vsubs`) and every MOS card that runs past the writer's line length
    (`+ PD=2.58U`). Folding here keeps the main loop working in whole
    logical cards and gives the DUT one line per card. Comments are passed
    through untouched; a `+` with no card to continue is an error rather
    than a silent drop.
    """
    folded: list[str] = []
    last_card: int | None = None

    for raw in text.splitlines():
        line = raw.rstrip()
        stripped = line.strip()

        if not stripped:
            continue
        if stripped.startswith("*"):
            folded.append(line)
            continue
        if stripped.startswith("+"):
            if last_card is None:
                raise TranslationError(
                    f"continuation line with no card to continue: {stripped!r}"
                )
            folded[last_card] = f"{folded[last_card]} {stripped[1:].strip()}".rstrip()
            continue

        folded.append(line)
        last_card = len(folded) - 1

    return folded


def _deck_only_input(card: str, cls: str, what: str) -> TranslationError:
    """The error for a deck-only card: `card` is the whole card, `cls` the
    extraction-deck class it names, `what` the card kind."""
    return TranslationError(
        f"{what} {card!r} names the klt extraction-deck class {cls!r}: that is "
        "the deck-only extraction (klt extract --deck gf180mcu with no --pdk), "
        "whose poly bodies are ohms with no r_length/r_width and so cannot "
        "track rsh_ppolyf_u across corners (issue #842). This script's input "
        "is the PDK-bound extraction; re-read its header before adding a "
        "fixed-resistor branch back."
    )


def _body_error(kind: str, stripped: str, body: str) -> TranslationError:
    return TranslationError(
        f"{kind} card {stripped!r} has body terminal {body!r}, not the "
        f"deck-synthesized {BODY_NET!r} this wrapper ties to VSS"
    )


def _fet(nets: list[str], params_text: str, stripped: str) -> str:
    """Validate one PDK-bound MOS card (header, 1); return it unchanged."""
    body = nets[3]
    if body.upper() != BODY_NET.upper():
        raise _body_error("MOS", stripped, body)
    params = _params(params_text)
    for key in FET_REQUIRED_PARAMS:
        if key not in params:
            raise TranslationError(
                f"MOS card {stripped!r} states no {key.upper()}: the PDK binding "
                "dropped the junction geometry this cell's post-layout loading "
                "rests on (klayout-tools#695); nfet_03v3 would default it to 0"
            )
        if _value(params[key]) <= 0.0:
            raise TranslationError(
                f"MOS card {stripped!r} states non-positive "
                f"{key.upper()}={params[key]}"
            )
    return stripped


def _resistor(nets: list[str], params_text: str, stripped: str) -> str:
    """Validate one PDK-bound poly-resistor card (header, 2); return it unchanged."""
    body = nets[2]
    if body.upper() != BODY_NET.upper():
        raise _body_error("resistor", stripped, body)
    params = _params(params_text)
    missing = [key for key in RESISTOR_PARAMS if key not in params]
    if missing:
        raise TranslationError(
            f"resistor card {stripped!r} states no "
            f"{'/'.join(k.upper() for k in missing)}: the PDK's "
            f"{RESISTOR_PDK_SUBCKT} needs the drawn geometry to track "
            "rsh_ppolyf_u across corners, and an ohms-only body is the "
            "fixed-resistor form issue #842 removed"
        )
    extra = sorted(set(params) - set(RESISTOR_PARAMS))
    if extra:
        raise TranslationError(
            f"resistor card {stripped!r} states parameter(s) {extra} this script "
            f"does not know; it only passes {list(RESISTOR_PARAMS)}"
        )
    for key in RESISTOR_PARAMS:
        if _value(params[key]) <= 0.0:
            raise TranslationError(
                f"resistor card {stripped!r} states non-positive "
                f"{key.upper()}={params[key]}"
            )
    return stripped


def translate(text: str, source_label: str, source_sha256: str) -> str:
    """Return the DUT fragment for one PDK-bound `tmds_final_mux` extraction."""
    core_pins: list[str] | None = None
    body: list[str] = []
    devices = 0
    resistors = 0

    for line in _fold_continuations(text):
        stripped = line.strip()

        if stripped.startswith("*"):
            body.append(line)
            continue

        header = subckt_header(stripped, EXTRACTED_SUBCKT, CORE_SUBCKT)
        if header is not None:
            # Renamed: the extracted cell and the schematic cell share one
            # name, so keeping both would define .subckt tmds_final_mux twice
            # in a deck and ngspice would resolve it silently (header, 4).
            core_pins, card = header
            body.append(card)
            continue

        ends = ends_card(stripped, CORE_SUBCKT)
        if ends is not None:
            body.append(ends)
            continue

        deck_mos = _DECK_MOS_RE.match(stripped)
        if deck_mos:
            raise _deck_only_input(stripped, deck_mos.group("cls"), "MOS card")
        deck_res = _DECK_RES_RE.match(stripped)
        if deck_res:
            raise _deck_only_input(stripped, deck_res.group("cls"), "resistor card")

        x = _X_RE.match(stripped)
        if x:
            tokens = x.group("rest").split()
            # The model is the last token that is not a `key=value` parameter:
            # nets never carry `=`, every parameter does, and the model sits
            # between them.
            at = max(
                (i for i in range(3, len(tokens)) if "=" not in tokens[i]), default=None
            )
            if at is None or tokens[at].lower() not in _ARITY:
                named = tokens[at] if at is not None else x.group("rest")
                raise TranslationError(
                    f"unknown X-card model {named!r} on card {stripped!r}; this "
                    f"script only passes {FET_PDK_SUBCKT!r} and "
                    f"{RESISTOR_PDK_SUBCKT!r}"
                )
            model = tokens[at].lower()
            nets, params_text = tokens[:at], " ".join(tokens[at + 1 :])
            if len(nets) != _ARITY[model]:
                raise TranslationError(
                    f"X-card {stripped!r} names {tokens[at]!r} with {len(nets)} "
                    f"terminal(s); expected {_ARITY[model]}"
                )
            if model == FET_PDK_SUBCKT.lower():
                body.append(_fet(nets, params_text, stripped))
                devices += 1
            else:
                body.append(_resistor(nets, params_text, stripped))
                resistors += 1
            continue

        raise TranslationError(f"unhandled card in extracted netlist: {stripped!r}")

    if core_pins is None:
        raise TranslationError(
            f"no .SUBCKT {EXTRACTED_SUBCKT} found in the input netlist"
        )
    if devices == 0:
        raise TranslationError("no devices found in the input netlist")
    if resistors == 0:
        raise TranslationError(
            f"no {RESISTOR_PDK_SUBCKT!r} resistors found in the input netlist -- "
            "this cell's load network and bias reference are drawn poly bodies; "
            "an extraction without them is not this cell"
        )
    missing = [pin for pin in WRAPPER_PINS if pin not in core_pins]
    if missing:
        raise TranslationError(
            f"extracted cell is missing pin(s) {missing} needed by "
            f".subckt {WRAPPER_SUBCKT}; got {core_pins}"
        )
    if BODY_NET not in core_pins:
        raise TranslationError(
            f"extracted cell has no {BODY_NET!r} pin -- the deck-synthesized body "
            "net this wrapper is written to tie to VSS. Re-read this script's "
            "header before changing the wrapper."
        )

    # Map every core pin to the net the wrapper connects it to: its own
    # same-named port for the ten schematic pins, VSS for the synthesized
    # body net, and a wrapper-internal node of the same name for everything
    # else the extraction promoted to a pin (IBIAS/SA/SB/TAIL/TOP).
    connections = ["VSS" if pin == BODY_NET else pin for pin in core_pins]
    internal = [
        pin for pin in core_pins if pin not in WRAPPER_PINS and pin != BODY_NET
    ]

    header = [
        f"* {DEFAULT_OUTPUT.name} -- post-layout DUT fragment for "
        f"{WRAPPER_SUBCKT} (issues #311, #842)",
        "*",
        "* GENERATED by layout/scripts/gen_tmds_final_mux_dut.py -- do not edit.",
        f"* source        : {source_label}",
        f"* source sha256 : {source_sha256}",
        f"* source form   : klt extract --deck gf180mcu --pdk gf180mcuD, devices",
        "*                 already bound to their PDK subcircuits",
        f"* devices       : {devices} extracted per-finger nfet devices bound to "
        f"{FET_PDK_SUBCKT},",
        "*                 each carrying its drawn L/W/AS/AD/PS/PD",
        f"* resistors     : {resistors} extracted {RESISTOR_PDK_SUBCKT} bodies bound "
        f"to the PDK's",
        f"*                 geometry-parameterized {RESISTOR_PDK_SUBCKT} "
        "(r_length/r_width)",
        "*",
        "* Checked and carried through unchanged, all documented in the generator's",
        "* header:",
        f"*   1. {FET_PDK_SUBCKT} MOS X-cards, junction geometry required on every",
        "*      card (a PDK binding that dropped AS/AD/PS/PD is refused);",
        f"*   2. {RESISTOR_PDK_SUBCKT} resistor X-cards, drawn r_length/r_width",
        "*      required and nothing more;",
        f"*   3. the deck-synthesized body net {BODY_NET!r} tied to VSS in the"
        " wrapper below",
        "*      (NMOS-only cell in the common p-substrate -- the sized schematic's",
        "*      own body tie for the devices and the poly resistors);",
        f"*   4. the extracted cell renamed {EXTRACTED_SUBCKT} -> {CORE_SUBCKT}, so"
        " that the",
        f"*      schematic-level name {WRAPPER_SUBCKT} is defined exactly once by"
        " the wrapper",
        "*      below -- two same-named .subckt definitions in one deck are",
        "*      resolved silently by ngspice rather than reported.",
        "*",
        "* Modelled (state this in any record taken against this netlist):",
        f"*   - POLY SHEET-RHO CORNER DEPENDENCE. The {RESISTOR_PDK_SUBCKT} bodies",
        "*     follow the PDK's rsh_ppolyf_u (res_typical/res_ss/res_ff =",
        "*     350/420/280 ohm/sq), so RC/RLP/RLN/RREF move",
        "*     together across corners and design/tmds-final-mux-sizing.md section",
        "*     3's cancellation is exercised, not assumed. The earlier DUT built",
        "*     from the deck-only extraction (issue #311) held them at fixed ohms",
        "*     and did not (issue #842). The model applies its own width delta,",
        "*     end resistances and temperature coefficient, so a body does not",
        "*     read the deck's rsh*r_length/r_width; the schematic's ppolyf_u",
        "*     calls are the same model on the same geometry and read the same.",
        "*",
        "* NOT modelled here (state this too):",
        "*   - no parasitic RC: the source extraction is schematic-equivalent",
        "*     (devices + connectivity); klt extract --parasitics was not used;",
        "*   - no NRD/NRS: the extraction carries no diffusion sheet counts, so",
        "*     nfet_03v3's defaults (0) apply, unlike the schematic DUT;",
        f"*   - no drawn body-tap geometry: {BODY_NET!r} is the deck's synthesized",
        "*     global net, tied to VSS in the wrapper rather than read off the taps.",
        "*",
        "* Not a drop-in --dut for sim/tmds-final-mux-eye: that testbench consumes",
        "*   the composite layout/sim/tmds_output_stage_dut.spice (this mux + a real",
        "*   cml_driver). This fragment is the mux half only.",
        "",
        f".subckt {WRAPPER_SUBCKT} {' '.join(WRAPPER_PINS)}",
        f"* {CORE_SUBCKT} pin order is the extraction's own (alphabetical: the",
        f"* schematic's {len(WRAPPER_PINS)} pins, the promoted internal node"
        f"{'s' if len(internal) != 1 else ''} "
        f"{', '.join(internal) if internal else '(none)'}, and the body net"
        f" {BODY_NET}).",
        f"* {', '.join(internal)} stay wrapper-internal nodes of unchanged name, so",
        "* sim/tmds-final-mux-eye's v(xmux_m.sa) / v(xmux_m.tail) resolve unchanged.",
        f"xcore {' '.join(connections)} {CORE_SUBCKT}",
        ".ends",
        "",
    ]
    return "\n".join(header + body) + "\n"


def main(argv: list[str] | None = None) -> int:
    return run_cli(
        translate,
        argv,
        script=Path(__file__).resolve(),
        repo_root=REPO_ROOT,
        doc=__doc__,
        default_input=DEFAULT_INPUT,
        default_output=DEFAULT_OUTPUT,
        check_test="test_tmds_final_mux_dut.py",
    )


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
