"""Post-layout DUT translation tests for `tmds_final_mux` -- no PDK, no
ngspice, no klt required.

    python3 -m unittest discover -s sim/tests -v

`layout/sim/tmds_final_mux_dut.spice` is the simulatable form of the
PDK-bound extraction `layout/gds/tmds_final_mux_pdk.spice`, produced by
`layout/scripts/gen_tmds_final_mux_dut.py` (issues #311, #842).

That translation is exactly the kind of step that fails *silently*. Three of
its steps have a plausible-looking wrong answer that still converges in
ngspice: a wrong MOS model binding, a body terminal left on the wrong net, a
wrapper pin order that transposes OUTP/OUTN or D0P/D0N. The fourth is worse
-- because the extracted cell and the schematic cell share the name
`tmds_final_mux`, a wrapper that failed to rename the inner subcircuit would
emit two `.subckt tmds_final_mux` definitions in one deck, and ngspice
resolves that silently rather than reporting it. And the input itself has a
wrong answer that converges and *grades*: the deck-only extraction prices the
cell's four poly bodies as fixed ohms, which reads the 270 Mbps `ss`, 125 C,
2.97 V swing below the 0.8 V floor where the PDK-bound resistors read above
it (issue #842). Nothing else in this repo's automated checks would catch any
of these: `sim/check_records.py` lints record format, not circuit correctness.

So the translation is asserted here, against the files it must agree with:

- `layout/gds/tmds_final_mux_pdk.spice` -- the PDK-bound extraction it is
  derived from (regeneration is byte-exact, every device is carried over
  unchanged, every card states its drawn geometry);
- `layout/drc_reports/tmds_final_mux_pdk.extract.json` -- klt's report of
  that extraction, which must name the committed netlist and hash to the
  committed GDS;
- `layout/gds/tmds_final_mux.spice` -- the deck-only extraction the LVS
  signoff was taken on (unchanged by #842): its 658 MOS cards must be the
  same devices, terminal for terminal and parameter for parameter, and its
  four poly bodies the same node pairs, with the drawn geometry pricing to
  the deck's ohms at the typical sheet resistance;
- `design/netlist/tmds_final_mux.spice` -- the sized schematic, whose own
  10-pin `**.subckt` boundary and order the wrapper must present and whose
  four `ppolyf_u` cards must carry the same drawn geometry, body for body;
- `layout/lvs/tmds_final_mux.ref.spice` -- the LVS reference the layout was
  signed off against, whose four `ppolyf_u` resistors the DUT's bodies must
  match node-pair for node-pair.

The DUT is deliberately *not* a drop-in for `sim/tmds-final-mux-eye`, whose
`tb.json` consumes the composite `layout/sim/tmds_output_stage_dut.spice`.
What that testbench does constrain is node naming: its `v(xmux_m.sa)` /
`v(xmux_m.tail)` measurements only resolve if those stay wrapper-internal
nodes of unchanged name, which `TestbenchProbeTests` below asserts against the
measurement expressions the harness loads from `tb.json`.
"""

from __future__ import annotations

import json
import re
import sys
import unittest
from collections import Counter
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from _dut_netlist import (  # noqa: E402
    REPO_ROOT,
    SCRIPTS_DIR,
    RegenerationMixin,
    _M_RE,
    _X_RE,
    _cards,
    _logical_cards,
    _params,
    _value,
    assert_junction_geometry_present,
    assert_terminals_and_params_preserved,
    subckt_pins,
    xcore_pin_map,
)
from _harness_fixtures import tb_mod  # noqa: E402

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import gen_tmds_final_mux_dut as gen  # noqa: E402
from _dut_translator_cli import sha256  # noqa: E402

LAYOUT = REPO_ROOT / "layout"
GDS = LAYOUT / "gds" / "tmds_final_mux.gds"
EXTRACTED = LAYOUT / "gds" / "tmds_final_mux_pdk.spice"
EXTRACT_REPORT = LAYOUT / "drc_reports" / "tmds_final_mux_pdk.extract.json"
DECK_ONLY = LAYOUT / "gds" / "tmds_final_mux.spice"
DECK_ONLY_REPORT = LAYOUT / "drc_reports" / "tmds_final_mux.extract.json"
DUT = LAYOUT / "sim" / "tmds_final_mux_dut.spice"
SCHEMATIC = REPO_ROOT / "design" / "netlist" / "tmds_final_mux.spice"
LVS_REF = LAYOUT / "lvs" / "tmds_final_mux.ref.spice"
TB_JSON = REPO_ROOT / "sim" / "tmds-final-mux-eye" / "testbench" / "tb.json"
PDK_CONFIG = REPO_ROOT / "sim" / "pdk.json"

#: The klt extraction deck's `ppolyf_u` sheet resistance, which is the PDK's
#: own `res_typical` value (design/tmds-final-mux-sizing.md section 2's
#: "Committed netlist values" table) and the one the deck-only extraction
#: prices its ohms at.
RSH_TYPICAL_OHM_SQ = 350.0

#: PDK-bound poly resistor: `X<name> <n1> <n2> <body> ppolyf_u r_length= r_width=`.
#: The same shape in the DUT and in the schematic netlist, where the body is
#: the real VSS and an `m=1` rides along.
_R_PDK_RE = re.compile(
    r"^X(?P<name>\S+)\s+(?P<n1>\S+)\s+(?P<n2>\S+)\s+(?P<b>\S+)\s+"
    r"(?:ppolyf_u)\s+(?P<params>\S.*)$",
    re.IGNORECASE,
)
#: Deck-only extraction / LVS-reference resistor. The LVS reference, and the
#: deck-only extraction up to klayout-tools 0.5.0, spell a body
#: `R<name> <n1> <n2> <body> <ohms> ppolyf_u`; the 0.10.0 deck writes it
#: PDK-bound, `X<name> <n1> <n2> <body> ppolyf_u r=<ohms> L=<l> W=<w>`. Both
#: carry the node pair and the deck's ohms, which is all these tests read.
_R_DECK_RE = re.compile(
    r"^[RX](?P<name>\S+)\s+(?P<n1>\S+)\s+(?P<n2>\S+)\s+(?P<b>\S+)\s+"
    r"(?:"
    r"(?P<ohms_r>\S+)\s+ppolyf_u"
    r"|"
    r"ppolyf_u\s+r=(?P<ohms_x>\S+)(?:\s+\S+=\S+)*"
    r")\s*$",
    re.IGNORECASE,
)

#: The schematic cell boundary, so a silently-reordered `**.subckt` line in
#: design/netlist/ cannot make the pin-order assertion pass vacuously.
EXPECTED_WRAPPER_PINS = [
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
]


def _schematic_pins() -> list[str]:
    """The 10 pins of the sized schematic's own boundary.

    xschem writes the subcircuit boundary *commented* (`**.subckt ...`), so a
    test grepping `^\\.subckt` on design/netlist/tmds_final_mux.spice matches
    nothing and would pass vacuously. This parses the `**.` form deliberately;
    `sim/dut/tmds_output_stage.spice`'s header documents the same
    un-commenting convention.
    """
    match = re.search(
        r"^\*\*\.subckt\s+tmds_final_mux\s+(?P<pins>.*)$",
        SCHEMATIC.read_text(),
        re.IGNORECASE | re.MULTILINE,
    )
    assert match is not None, (
        f"no '**.subckt tmds_final_mux' line in {SCHEMATIC} -- xschem writes the "
        "boundary commented; see this function's docstring"
    )
    return match.group("pins").split()


def _mos_cards(path: Path) -> list[re.Match]:
    """The `nfet_03v3` X-cards of a PDK-bound deck (the shared `_X_RE` also
    matches a resistor card, with its first parameter read as the model)."""
    return [m for m in _cards(path, _X_RE) if m.group("model").lower() == "nfet_03v3"]


def _device_signature(match: re.Match) -> tuple:
    """One MOS card as the device it is: terminals, and every parameter by
    value -- so `L=0.28U` and `L=0.28u` are one device, as they should be."""
    params = _params(match.group("params"))
    return (
        match.group("d").upper(),
        match.group("g").upper(),
        match.group("s").upper(),
        match.group("b").upper(),
        tuple(sorted((key, _value(value)) for key, value in params.items())),
    )


def _pair(match: re.Match) -> tuple[str, str]:
    """A resistor's two ohmic terminals as an unordered pair."""
    return tuple(sorted((match.group("n1").upper(), match.group("n2").upper())))


def _geometry(match: re.Match) -> tuple[float, float]:
    params = _params(match.group("params"))
    return _value(params["r_length"]), _value(params["r_width"])


def _deck_ohms(match: re.Match) -> float:
    """The deck's ohms on either `_R_DECK_RE` spelling."""
    return _value(match.group("ohms_r") or match.group("ohms_x"))


class RegenerationTests(RegenerationMixin, unittest.TestCase):
    """The committed DUT is exactly what the generator produces today."""

    gen = gen
    extracted = EXTRACTED
    dut = DUT

    def test_header_records_the_source_sha256(self):
        # An evidence record taken against this DUT cites it, so a
        # re-extraction not followed by a regeneration must be detectable.
        self.assertIn(f"source sha256 : {sha256(EXTRACTED)}", DUT.read_text())


class ExtractionReportTests(unittest.TestCase):
    """klt's report binds the committed netlist to the committed layout, and
    records the tool and PDK it was taken with (issue #842 asks for both)."""

    def setUp(self):
        self.report = json.loads(EXTRACT_REPORT.read_text())

    def test_report_is_the_pdk_bound_extraction_of_the_committed_gds(self):
        self.assertEqual(self.report["status"], "extracted")
        self.assertEqual(self.report["deck"], "gf180mcu")
        self.assertEqual(self.report["pdk"]["variant"], "gf180mcuD")
        self.assertEqual(
            self.report["device_counts"], {"nfet": 658, "ppolyf_u": 4}
        )
        self.assertEqual(
            self.report["file"]["path"], GDS.relative_to(REPO_ROOT).as_posix()
        )
        # `netlist_path` is the `-o` argument as the build recorded it: the
        # 0.10.0 release writes it verbatim (relative to `layout/`, where the
        # README recipe runs); the development build that first produced this
        # report resolved it to a repo-scoped path object. Both must name
        # the committed PDK-bound netlist.
        netlist_path = self.report["netlist_path"]
        if isinstance(netlist_path, dict):
            self.assertEqual(
                netlist_path["path"], EXTRACTED.relative_to(REPO_ROOT).as_posix()
            )
        else:
            self.assertEqual(
                (LAYOUT / netlist_path).resolve(), EXTRACTED.resolve(), netlist_path
            )

    def test_report_hashes_match_the_files_on_disk(self):
        provenance = self.report["provenance"]
        self.assertEqual(
            provenance["input"]["content_hash"], f"sha256:{sha256(GDS)}"
        )
        self.assertEqual(self.report["netlist_sha256"], sha256(EXTRACTED))

    def test_lvs_reference_and_simulation_input_are_the_same_layout(self):
        # The deck-only extraction the LVS signoff was taken on is retained
        # unchanged; its report and the PDK-bound one must hash one GDS.
        deck_only = json.loads(DECK_ONLY_REPORT.read_text())
        self.assertEqual(
            deck_only["provenance"]["input"]["content_hash"],
            self.report["provenance"]["input"]["content_hash"],
        )

    def test_pdk_variant_is_the_one_the_benches_simulate_with(self):
        # DR-0010's pin: a body extracted against one variant and simulated
        # against another is the discrepancy issue #9 closed for the benches.
        pinned = json.loads(PDK_CONFIG.read_text())["variant"]
        self.assertEqual(self.report["pdk"]["variant"], pinned)
        self.assertEqual(self.report["provenance"]["pdk"]["name"], pinned)

    def test_tool_versions_are_recorded(self):
        # The record cites these by name; an empty or missing field is a
        # report that cannot say which build produced the netlist.
        provenance = self.report["provenance"]
        for field in ("klt_version", "klayout_version"):
            self.assertTrue(provenance[field], f"provenance.{field} is empty")
        self.assertTrue(provenance["pdk"]["version"])
        self.assertTrue(
            provenance["deck"]["content_hash"].startswith("sha256:")
        )


class TranslationErrorTests(unittest.TestCase):
    """A malformed input raises rather than emitting a partial deck."""

    FIRST_FET = "X$1 OUTP D0P SA vsubs nfet_03v3 L=0.28U W=2U AS=1P"
    FIRST_RES = "X$659 OUTP TOP vsubs ppolyf_u r_length=5.9U r_width=20U"

    def _refused(self, old: str, new: str) -> None:
        """Assert the extraction with its first `old` replaced by `new` is
        refused. `old` must be there to replace: a mutation that silently
        matched nothing would make the refusal pass vacuously."""
        text = EXTRACTED.read_text()
        self.assertIn(old, text)
        mutated = text.replace(old, new, 1)
        self.assertNotEqual(mutated, text)
        with self.assertRaises(gen.TranslationError):
            gen.translate(mutated, "synthetic", "0" * 64)

    def test_unknown_mos_model_is_an_error(self):
        self._refused(" vsubs nfet_03v3", " vsubs pfet_03v3")

    def test_deck_class_on_a_mos_card_is_an_error(self):
        # The extraction-deck class `nfet` is not a model any PDK ships.
        self._refused(" vsubs nfet_03v3", " vsubs nfet")

    def test_deck_only_extraction_is_refused(self):
        # The deck-only form's `M`/`R` cards are the fixed-resistor input
        # issue #842 removed; handed that file, the generator must not fall
        # back to emitting it.
        with self.assertRaises(gen.TranslationError):
            gen.translate(DECK_ONLY.read_text(), "synthetic", "0" * 64)

    def test_mos_card_missing_junction_geometry_is_an_error(self):
        # `--pdk` binding has dropped AS/AD/PS/PD before (klayout-tools#695);
        # nfet_03v3 would default them to zero and still converge.
        self._refused(self.FIRST_FET, self.FIRST_FET[: -len(" AS=1P")])

    def test_mos_card_with_zero_junction_geometry_is_an_error(self):
        self._refused(self.FIRST_FET, self.FIRST_FET[: -len("AS=1P")] + "AS=0")

    def test_mos_card_with_commented_out_geometry_is_an_error(self):
        self._refused(self.FIRST_FET, self.FIRST_FET + "\n+ M=1;")

    def test_mos_body_on_an_unexpected_net_is_an_error(self):
        # If any finger's body were extracted onto some other net, tying
        # vsubs to VSS in the wrapper would silently leave it floating.
        self._refused("X$1 OUTP D0P SA vsubs", "X$1 OUTP D0P SA VSS")

    def test_unknown_resistor_model_is_an_error(self):
        self._refused(" vsubs ppolyf_u", " vsubs nplus_u")

    def test_resistor_without_its_drawn_geometry_is_an_error(self):
        # An ohms-only body is the fixed-resistor form: it would simulate,
        # and would read typical-corner resistors in every corner.
        self._refused(self.FIRST_RES, self.FIRST_RES[: -len(" r_width=20U")])

    def test_resistor_with_zero_width_is_an_error(self):
        self._refused("r_width=20U", "r_width=0")

    def test_resistor_with_a_parameter_this_script_does_not_know_is_an_error(self):
        self._refused(self.FIRST_RES, self.FIRST_RES + " m=1")

    def test_resistor_body_on_an_unexpected_net_is_an_error(self):
        self._refused("X$659 OUTP TOP vsubs", "X$659 OUTP TOP VSS")

    def test_wrong_arity_on_a_resistor_card_is_an_error(self):
        # Four terminals on a three-terminal model: the wrapper would wire
        # the extra node in place of the body.
        self._refused(
            "X$659 OUTP TOP vsubs ppolyf_u", "X$659 OUTP TOP SA vsubs ppolyf_u"
        )

    def test_unhandled_card_is_an_error(self):
        self._refused(".ENDS tmds_final_mux", "C1 OUTP VSS 1f\n.ENDS tmds_final_mux")

    def test_missing_body_net_pin_is_an_error(self):
        # Drop `vsubs` from the boundary: the wrapper's one explicit body tie
        # would otherwise silently leave every device's bulk floating.
        self._refused("+ VDD VSS vsubs", "+ VDD VSS")

    def test_missing_schematic_pin_is_an_error(self):
        # Drop VDD: the wrapper cannot present the schematic boundary.
        self._refused("+ VDD VSS vsubs", "+ VSS vsubs")

    def test_wrong_extracted_cell_name_is_an_error(self):
        self._refused(".SUBCKT tmds_final_mux ", ".SUBCKT some_other_cell ")

    def test_extracted_cell_name_is_case_sensitive(self):
        self._refused(".SUBCKT tmds_final_mux ", ".SUBCKT TMDS_FINAL_MUX ")

    def test_orphan_continuation_line_is_an_error(self):
        with self.assertRaises(gen.TranslationError):
            gen.translate("+ VDD VSS vsubs\n", "synthetic", "0" * 64)


class ModelBindingTests(unittest.TestCase):
    """Every extracted transistor reaches the PDK device, unchanged, with its
    drawn geometry -- and is the device the LVS reference signed off."""

    @classmethod
    def setUpClass(cls):
        cls.extracted = _mos_cards(EXTRACTED)
        cls.translated = _mos_cards(DUT)

    def test_device_count_is_preserved(self):
        self.assertEqual(len(self.extracted), 658)
        self.assertEqual(len(self.translated), len(self.extracted))

    def test_no_bare_deck_class_survives_on_a_card(self):
        cards = _logical_cards(DUT.read_text())
        for card in cards:
            self.assertNotRegex(
                card,
                r"\bnfet\b(?!_)",
                "the klt extraction-deck class label 'nfet' is not a model any "
                "PDK ships; every device must bind to nfet_03v3",
            )
        # The deck's resistor class label shares its name with the PDK
        # subcircuit, so the card shape is what tells them apart: it may
        # appear only as the model of an X-card, never on a plain R element.
        for card in cards:
            if re.search(r"\bppolyf_u\b", card, re.IGNORECASE):
                self.assertRegex(
                    card,
                    r"(?i)^X\S+\s+\S+\s+\S+\s+\S+\s+ppolyf_u\s+r_length=",
                    "ppolyf_u must be an X-card against the PDK subcircuit",
                )
        self.assertFalse(
            [c for c in cards if c.startswith(("R", "r"))],
            "the DUT holds plain R elements: the poly bodies are fixed-ohm "
            "again (issue #842)",
        )

    def test_every_device_binds_to_the_pdk_subcircuit(self):
        self.assertTrue(self.translated)
        for match in self.translated:
            self.assertEqual(match.group("model"), "nfet_03v3")

    def test_terminals_and_parameters_are_carried_over_verbatim(self):
        assert_terminals_and_params_preserved(self, self.extracted, self.translated)

    def test_junction_geometry_is_present_on_every_device(self):
        assert_junction_geometry_present(self, self.translated)

    def test_every_device_body_is_the_deck_synthesized_net(self):
        # If any finger's body were extracted onto some other net, tying
        # vsubs to VSS in the wrapper would silently leave it floating.
        for match in self.translated:
            self.assertEqual(match.group("b"), "vsubs", match.group(0))

    def test_every_card_is_one_line(self):
        # The extraction wraps its long cards; the DUT folds them, so a
        # snapshot reader grepping one line per device finds every device.
        self.assertFalse(
            [line for line in DUT.read_text().splitlines() if line.startswith("+")]
        )

    def test_devices_are_the_lvs_references_devices(self):
        # The LVS signoff was taken on the deck-only extraction, under an
        # earlier klt build and deck. That file is retained unchanged; this
        # is the check that the deck drift between the two did not move a
        # device: the same 658 cards, terminal for terminal, parameter for
        # parameter.
        reference = _cards(DECK_ONLY, _M_RE)
        self.assertEqual(len(reference), 658)
        self.assertEqual(
            Counter(map(_device_signature, self.translated)),
            Counter(map(_device_signature, reference)),
        )


class ResistorTests(unittest.TestCase):
    """The four ppolyf_u bodies are the PDK's geometry-parameterized model on
    the drawn geometry: the same bodies the LVS reference and the schematic
    state, now tracking rsh_ppolyf_u across corners."""

    @classmethod
    def setUpClass(cls):
        cls.extracted = _cards(EXTRACTED, _R_PDK_RE)
        cls.translated = _cards(DUT, _R_PDK_RE)

    def test_resistor_count_is_preserved(self):
        self.assertEqual(len(self.extracted), 4)
        self.assertEqual(len(self.translated), 4)

    def test_cards_are_carried_over_verbatim_with_the_body_kept(self):
        # Unlike the deck-only form, the body terminal is not dropped: the
        # PDK model's third node is where its parasitic capacitance lands,
        # and it reaches VSS through the wrapper's vsubs tie.
        by_name = {m.group("name"): m for m in self.translated}
        self.assertEqual(len(by_name), 4)
        for src in self.extracted:
            dst = by_name[src.group("name")]
            self.assertEqual(
                (src.group("n1"), src.group("n2"), src.group("b")),
                (dst.group("n1"), dst.group("n2"), dst.group("b")),
            )
            self.assertEqual(_params(src.group("params")), _params(dst.group("params")))
            self.assertEqual(dst.group("b").upper(), "VSUBS")

    def test_every_resistor_binds_to_the_pdk_model_on_its_drawn_geometry(self):
        for match in self.translated:
            params = _params(match.group("params"))
            self.assertEqual(sorted(params), ["r_length", "r_width"], match.group(0))
            length, width = _geometry(match)
            self.assertGreater(length, 0.0, match.group(0))
            self.assertGreater(width, 0.0, match.group(0))

    def test_drawn_geometry_is_the_committed_schematic_geometry(self):
        # design/netlist/tmds_final_mux.spice's XRC/XRLP/XRLN/XRREF, found by
        # node pair rather than by instance name (the extraction's names are
        # its own), must carry the same r_length and r_width.
        schematic = {_pair(m): _geometry(m) for m in _cards(SCHEMATIC, _R_PDK_RE)}
        dut = {_pair(m): _geometry(m) for m in self.translated}
        self.assertEqual(len(schematic), 4)
        self.assertEqual(len(dut), 4)
        self.assertEqual(dut, schematic)

    def test_the_extraction_values_are_the_committed_sizing(self):
        # design/tmds-final-mux-sizing.md's "Committed netlist values" table
        # at the res_typical corner (rsh = 350 ohm/sq): RC 46.375, RLP/RLN
        # 103.25, RREF 4340 -- here recovered from the drawn geometry.
        ohms = sorted(
            RSH_TYPICAL_OHM_SQ * _geometry(m)[0] / _geometry(m)[1]
            for m in self.translated
        )
        for got, want in zip(ohms, sorted([46.375, 103.25, 103.25, 4340.0])):
            self.assertAlmostEqual(got, want, places=9)

    def test_resistors_fold_onto_the_deck_only_extraction(self):
        # The deck-only extraction is the LVS signoff artifact. Same node
        # pairs, and the deck's ohms are exactly this geometry at its own
        # rsh -- so the two extractions describe one set of drawn bodies.
        deck_only = _cards(DECK_ONLY, _R_DECK_RE)
        self.assertEqual(len(deck_only), 4)
        by_pair = {_pair(m): m for m in self.translated}
        self.assertCountEqual(by_pair, [_pair(m) for m in deck_only])
        for deck in deck_only:
            length, width = _geometry(by_pair[_pair(deck)])
            self.assertAlmostEqual(
                _deck_ohms(deck),
                RSH_TYPICAL_OHM_SQ * length / width,
                places=9,
                msg=deck.group(0),
            )

    def test_resistors_fold_onto_the_lvs_reference_network(self):
        # The LVS reference the layout was signed off against carries the same
        # four bodies as plain R-elements (RC/RLP/RLN/RREF). Matching it as an
        # unordered node-pair -> ohms multiset catches a resistor landing on
        # the wrong net, which would still converge and still look plausible.
        def network(matches, ohms):
            return sorted((_pair(m), ohms(m)) for m in matches)

        def drawn(match):
            length, width = _geometry(match)
            return RSH_TYPICAL_OHM_SQ * length / width

        reference = _cards(LVS_REF, _R_DECK_RE)
        self.assertEqual(len(reference), 4)
        self.assertEqual(
            [p for p, _ in network(self.translated, drawn)],
            [p for p, _ in network(reference, _deck_ohms)],
        )
        for (_, dut_ohms), (_, ref_ohms) in zip(
            network(self.translated, drawn),
            network(reference, _deck_ohms),
        ):
            self.assertAlmostEqual(dut_ohms, ref_ohms, places=9)


class WrapperTests(unittest.TestCase):
    """The wrapper presents the schematic boundary, body tied to VSS."""

    def setUp(self):
        self.text = DUT.read_text()

    def test_the_schematic_level_name_is_defined_exactly_once(self):
        # The extracted cell and the schematic cell share the name
        # `tmds_final_mux`. Two same-named .subckt definitions in one deck are
        # resolved silently by ngspice, so this is the assertion that the
        # inner subcircuit really was renamed.
        definitions = re.findall(
            r"^\.subckt\s+tmds_final_mux\s", self.text, re.IGNORECASE | re.MULTILINE
        )
        self.assertEqual(len(definitions), 1, "expected exactly one wrapper definition")
        inner = re.findall(
            r"^\.subckt\s+tmds_final_mux_extracted\s",
            self.text,
            re.IGNORECASE | re.MULTILINE,
        )
        self.assertEqual(len(inner), 1, "expected exactly one renamed inner subcircuit")

    def test_wrapper_pin_order_matches_the_schematic(self):
        schematic = _schematic_pins()
        self.assertEqual(schematic, EXPECTED_WRAPPER_PINS)
        self.assertEqual(subckt_pins(self.text, "tmds_final_mux"), schematic)

    def test_core_instantiation_ties_the_body_net_to_vss(self):
        mapping = xcore_pin_map(self, self.text, "tmds_final_mux_extracted")
        self.assertEqual(
            mapping["vsubs"],
            "VSS",
            "the deck-synthesized body net must be tied to VSS -- an NMOS-only "
            "cell in the common p-substrate, matching the sized schematic's B=VSS",
        )
        # Every schematic pin connects to its own same-named wrapper port, so
        # no leg is transposed (OUTP/OUTN or D0P/D0N swapped would still
        # converge and still look plausible).
        for pin in EXPECTED_WRAPPER_PINS:
            self.assertEqual(mapping[pin], pin)

    def test_promoted_internal_nodes_stay_internal(self):
        mapping = xcore_pin_map(self, self.text, "tmds_final_mux_extracted")
        wrapper = subckt_pins(self.text, "tmds_final_mux")
        promoted = [p for p in mapping if p not in wrapper and p != "vsubs"]
        self.assertEqual(promoted, ["IBIAS", "SA", "SB", "TAIL", "TOP"])
        for pin in promoted:
            # Same name, and not a wrapper port: a node of the wrapper.
            self.assertEqual(mapping[pin], pin)
            self.assertNotIn(pin, wrapper)

    def test_the_dut_owns_no_deck_directives(self):
        # The harness sweeps the corner; a DUT that carried its own .lib or
        # .temp would pin it (sim/harness/testbench.py's DUT rule).
        for card in _logical_cards(self.text):
            self.assertNotIn(
                card.split()[0].lower(),
                (".lib", ".temp", ".include", ".end", ".control", ".endc"),
                card,
            )


class TestbenchProbeTests(unittest.TestCase):
    """`v(xmux_m.<node>)` measurements resolve against this wrapper."""

    def _probed_nodes(self, measure: dict[str, str]) -> list[str]:
        """Every `xmux_m.<node>` in either argument of a `v(...)` call."""
        nodes = set()
        for name, expr in measure.items():
            # ngspice starts an inline comment at `$ `, `;` or `//`, so a
            # probe written after one would be counted but never measured.
            self.assertNotRegex(expr, r"\$|;|//", f"{name}: inline comment")
            for args in re.findall(r"\bv\s*\(([^)]*)\)", expr.lower()):
                for arg in args.split(","):
                    instance, _, node = arg.strip().partition(".")
                    if instance == "xmux_m":
                        nodes.add(node)
        return sorted(nodes)

    def test_probes_are_read_from_both_arguments_of_a_voltage_call(self):
        for expr, nodes in (
            ("vecmax(v(outp_m,xmux_m.outp)*v(win))", ["outp"]),
            ("vecmax(V( XMUX_M.SA , xmux_m.tail ))", ["sa", "tail"]),
            ("TRIG v(xmux_m.sa) VAL=0 RISE=1 TARG v(d0p) VAL=0 RISE=1", ["sa"]),
            ("vecmax(v(outp_m,outn_m))", []),
        ):
            with self.subTest(expr=expr):
                self.assertEqual(self._probed_nodes({"m": expr}), nodes)

    def test_an_inline_comment_is_refused(self):
        for comment in ("$ v(xmux_m.tail)", "; v(xmux_m.tail)", "// v(xmux_m.tail)"):
            with self.subTest(comment=comment):
                with self.assertRaisesRegex(AssertionError, "inline comment"):
                    self._probed_nodes({"m": f"vecmax(v(xmux_m.sa)) {comment}"})

    def test_every_tb_probe_node_is_a_wrapper_internal_node(self):
        # Read the probes out of the loaded measurements, not the manifest
        # text: a node named only in a description is not measured.
        probes = self._probed_nodes(tb_mod.load(TB_JSON).measure)
        self.assertEqual(probes, ["sa", "tail"])

        text = DUT.read_text()
        mapping = xcore_pin_map(self, text, "tmds_final_mux_extracted")
        wrapper = {p.lower() for p in subckt_pins(text, "tmds_final_mux")}
        nodes = {net.lower() for net in mapping.values()}
        for probe in probes:
            # The node exists inside the wrapper...
            self.assertIn(
                probe,
                nodes,
                f"v(xmux_m.{probe}) would not resolve: no such node in the wrapper",
            )
            # ...and is internal to it, not a port (a port would be named
            # from the testbench side as v(<net>), not v(xmux_m.<node>)).
            self.assertNotIn(probe, wrapper)

    def test_tb_json_still_consumes_the_composite_dut(self):
        # This fragment is the mux half only; if tb.json is ever repointed at
        # it directly, that is the deferred composite work landing, and this
        # test's premise (and the generator header's note) needs revisiting.
        self.assertEqual(
            json.loads(TB_JSON.read_text())["dut"], "sim/dut/tmds_output_stage.spice"
        )


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
