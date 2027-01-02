"""Post-layout DUT translation tests for the assembled driver+pad-ring+ESD
block -- no PDK, no ngspice, no klt required.

    python3 -m unittest discover -s sim/tests -v

`layout/sim/gf180_tmds_pad_ring_assembly_dut.spice` is the simulatable form
of the LVS-signed-off, **parasitics-extracted** netlist `layout/gds/
gf180_tmds_pad_ring_assembly.spice` (`klt extract --deck gf180mcu
--parasitics`), produced by `layout/scripts/gen_pad_ring_assembly_dut.py`
(issue #154 / Epic #542 Phase 3A). It is what `sim/cml-driver-eye`'s
post-layout records for the *assembled block* (as opposed to the bare
`cml_driver_core` cell) are taken against, via `run_corners.py --dut`.

The translation is exactly the kind of step that fails silently (a wrong
diode-parameter rename, a body net left floating, a wrapper pin order that
transposes OUTP/OUTN would all still converge in ngspice and still produce
plausible-looking numbers). This extraction is already bound to real PDK
subcircuits, it carries real ESD clamp diodes needing their own parameter
rename, and its
substrate net is DC-tied internally rather than exposed as a wrapper pin.
"""

from __future__ import annotations

import re
import sys
import unittest
from collections import defaultdict
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from _dut_netlist import (  # noqa: E402
    REPO_ROOT,
    SCRIPTS_DIR,
    RegenerationMixin,
    _D_RE,
    _X_RE,
    _cards,
    _params,
    _value,
    assert_folded_widths_match_lvs_ref,
    assert_terminals_and_params_preserved,
    assert_wrapper_pin_order,
    fold_mos_widths,
    subckt_pins,
    xcore_pin_map,
)

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import gen_pad_ring_assembly_dut as gen  # noqa: E402
from pad_ring_wrapper import wrapper_cards  # noqa: E402

EXTRACTED = REPO_ROOT / "layout" / "gds" / "gf180_tmds_pad_ring_assembly.spice"
DUT = REPO_ROOT / "layout" / "sim" / "gf180_tmds_pad_ring_assembly_dut.spice"
LVS_REF = REPO_ROOT / "layout" / "lvs" / "gf180_tmds_pad_ring_assembly.ref.spice"


class RegenerationTests(RegenerationMixin, unittest.TestCase):
    """The committed DUT is exactly what the generator produces today."""

    gen = gen
    extracted = EXTRACTED
    dut = DUT

    def test_unknown_x_model_is_an_error(self):
        text = EXTRACTED.read_text().replace(
            " nfet_03v3 L=0.5U", " pfet_03v3 L=0.5U", 1
        )
        with self.assertRaises(gen.TranslationError):
            gen.translate(text, "synthetic", "0" * 64)

    def test_unknown_diode_model_is_an_error(self):
        # Target the D-card's own model field, not the preceding
        # "* device instance ... diode_nd2ps_06v0" comment line that names
        # the same string first (str.replace(..., 1) takes the first
        # occurrence in the file, which is that comment).
        text = EXTRACTED.read_text().replace(
            " diode_nd2ps_06v0 A=2P", " diode_nw2ps_06v0 A=2P", 1
        )
        with self.assertRaises(gen.TranslationError):
            gen.translate(text, "synthetic", "0" * 64)

    def test_unknown_diode_parameter_is_an_error(self):
        text = EXTRACTED.read_text().replace(
            "diode_nd2ps_06v0 A=2P P=6U", "diode_nd2ps_06v0 X=2P P=6U", 1
        )
        with self.assertRaises(gen.TranslationError):
            gen.translate(text, "synthetic", "0" * 64)

    def test_exposed_vsubs_pin_is_an_error(self):
        # This extraction's whole premise (module docstring point 3') is
        # that vsubs is *not* a pin -- if that ever changed (e.g. a future
        # redraw removes the real substrate tap), the generator must refuse
        # rather than silently wrap a floating body net.
        header = f".SUBCKT {gen.CORE_SUBCKT} IBIAS INN INP OUTN OUTP TAIL VDD VSS"
        source = EXTRACTED.read_text()
        self.assertIn(header, source)
        for suffix in (" vsubs", "\n+ vsubs"):
            with self.subTest(suffix=suffix), self.assertRaisesRegex(
                gen.TranslationError, "exposes a 'vsubs' pin"
            ):
                text = source.replace(header, header + suffix, 1)
                gen.translate(text, "synthetic", "0" * 64)

    def _with_card(self, card: str) -> str:
        """The committed extraction with `card` added as the cell's last card."""
        ends = f".ENDS {gen.CORE_SUBCKT}"
        text = EXTRACTED.read_text()
        self.assertEqual(text.count(ends), 1)
        return text.replace(ends, f"{card}\n{ends}")

    def _assert_card_refused(self, card: str, *, reason: str | None = None) -> None:
        with self.subTest(card=card):
            with self.assertRaises(gen.TranslationError) as caught:
                gen.translate(self._with_card(card), "synthetic", "0" * 64)
            # The refusal names the added card, so it is this card that was
            # refused and not the insertion that broke the deck.
            self.assertIn(repr(card.replace("\n+ ", " ")), str(caught.exception))
            if reason is not None:
                self.assertIn(reason, str(caught.exception))

    def test_orphan_continuation_is_an_error(self):
        text = "* no preceding card\n+ AD=1P\n" + EXTRACTED.read_text()
        with self.assertRaisesRegex(gen.TranslationError, "no card to continue"):
            gen.translate(text, "synthetic", "0" * 64)

    def test_wrapped_mos_card_is_copied_verbatim(self):
        card = (
            "X$900 OUTP INP TAIL VSS nfet_03v3 L=0.28U W=2U\n"
            "+ AS=1P M=1 SA=0 AD=0.58P\n+ PS=5U PD=2.58U"
        )
        out = gen.translate(self._with_card(card), "synthetic", "0" * 64)
        self.assertEqual(out.splitlines()[-4:-1], card.splitlines())

    def test_mos_parameter_cannot_hide_geometry(self):
        # ngspice stops reading at the semicolon, losing AD, PS and PD.
        first = "X$900 OUTP INP TAIL VSS nfet_03v3 L=0.28U W=2U AS=1P"
        for token in ("M=1;", ";M=1", "$M=1", "M=1//", "M=1,AS=0", "M=1=2"):
            self._assert_card_refused(first + f"\n+ {token} AD=0.58P PS=5U PD=2.58U")

    def test_missing_or_nonpositive_mos_geometry_is_an_error(self):
        # A lost continuation drops AD, PS and PD. The PDK would silently
        # default them to zero and the eye simulation could still converge.
        first = "X$900 OUTP INP TAIL VSS nfet_03v3 L=0.28U W=2U AS=1P"
        self._assert_card_refused(first)
        self._assert_card_refused(first + " AD=0.58P PS=5U")
        self._assert_card_refused(first + "\n+ AD=0 PS=5U PD=2.58U")
        self._assert_card_refused(first + "\n+ AD=0.58P PS=-5U PD=2.58U")
        self._assert_card_refused(first + " AD=0.58P PS=5U PD=0")
        self._assert_card_refused(first + " AD=0 PS=5U PD=2.58U\n+ ad=1P")

    def test_diode_requires_exactly_area_and_perimeter(self):
        diode = "D$900 VSS OUTP diode_nd2ps_06v0"
        self._assert_card_refused(diode + " A=2P")
        self._assert_card_refused(diode + "\n+ P=6U")
        self._assert_card_refused(diode + " A=2P P=6U\n+ M=2")
        self._assert_card_refused(diode + " A=2P P=6U\n+ p=1U")

    def test_each_diode_requires_positive_area_and_perimeter(self):
        for diode in (
            "D$900 VSS OUTP diode_nd2ps_06v0",
            "D$900 OUTP VDD diode_pd2nw_06v0",
        ):
            for bad, other in (
                ("A=0P", "P=6U"),
                ("A=-2P", "P=6U"),
                ("P=0U", "A=2P"),
                ("P=-6U", "A=2P"),
            ):
                for sep in (" ", "\n+ "):
                    self._assert_card_refused(
                        f"{diode} {other}{sep}{bad}", reason=f"non-positive {bad}"
                    )

    def test_diode_parameters_must_be_single_scalars(self):
        diode = "D$900 VSS OUTP diode_nd2ps_06v0"
        for params in (
            "A=2P\n+ P=6U,M=1000",
            "A=2P\n+ P=6U,PJ=0",
            "A=unknown\n+ P=6U",
            "A=2P\n+ P=6Z",
        ):
            self._assert_card_refused(f"{diode} {params}")

    def test_wrapped_diode_parameters_are_renamed(self):
        diode = "D$900 VSS OUTP diode_nd2ps_06v0"
        text = self._with_card(diode + " A=2P\n+ P=6U")
        out = gen.translate(text, "synthetic", "0" * 64)
        self.assertEqual(out.splitlines()[-2], f"{diode} area=2P pj=6U")

    def test_diode_preserves_parameter_order_and_scalar_spelling(self):
        diode = "D$900 OUTP VDD diode_pd2nw_06v0"
        text = self._with_card(diode + " p=+6.00u\n+ a=2.0e-12")
        out = gen.translate(text, "synthetic", "0" * 64)
        self.assertEqual(out.splitlines()[-2], f"{diode} pj=+6.00u area=2.0e-12")

    def test_added_ideal_passive_and_global_cards_pass_through(self):
        # The control for the refusal tests below: a card of a kind the
        # extraction already carries, added the same way, is copied verbatim
        # and changes nothing else.
        source = EXTRACTED.read_text()
        baseline = gen.translate(source, "synthetic", "0" * 64).splitlines()
        for card in (
            "R$900 OUTP VSS 12.5",
            "C$900 OUTP VSS 3.30551e-16",
            "C$900 OUTP VSS\n+ 3.30551e-16",
            "Rextra_dctie vsubs 0 1e+12",
            ".GLOBAL vsubs",
        ):
            with self.subTest(card=card):
                out = gen.translate(self._with_card(card), "synthetic", "0" * 64)
                self.assertEqual(
                    out.splitlines(), baseline[:-1] + card.splitlines() + [baseline[-1]]
                )

    def test_unrecognised_device_card_is_an_error(self):
        # Issue #2026: each of these was copied into the DUT unchanged. The
        # first names a real PDK subcircuit (`.subckt pnp_10p00x10p00 c b e`).
        for card in (
            "X$900 OUTP VSS VDD pnp_10p00x10p00",
            "M$900 OUTP INP VDD VDD pfet L=0.28U W=2U",
            "Q$900 VSS VDD OUTP VSS pnp AE=100P",
        ):
            self._assert_card_refused(card)

    def test_bare_deck_class_card_is_an_error(self):
        # The klt extraction-deck class labels `nfet` and `diode`: on a
        # deck-only MOS card (the form layout/gds/cml_driver_core.spice
        # carries), and as the model or value of an X, D, R or C card.
        for card in (
            "M$900 TAIL IBIAS VSS vsubs nfet L=0.5U W=2U",
            "X$900 TAIL IBIAS VSS vsubs nfet L=0.5U W=2U",
            "D$900 VSS OUTP diode A=2P P=6U",
            "R$900 OUTP VSS nfet",
            "C$900 OUTP VSS diode",
        ):
            self._assert_card_refused(card)

    def test_passive_card_naming_a_model_is_an_error(self):
        # Only an ideal R/C passes through: two nets and one numeric value.
        # With a model or parameters the card is a device.
        for card in (
            "R$900 OUTP VSS ppolyf_u_1k",
            "R$900 OUTP VSS 350 ppolyf_u L=2U W=1U",
            "R$900 OUTP VSS 350\n+ ppolyf_u L=2U W=1U",
            "C$900 OUTP VSS 1e-15 cap_mim_2f0fF",
            "C$900 OUTP VSS 1e-15 M=2",
            "C$900 OUTP VSS 1e-15\n+ M=2",
        ):
            self._assert_card_refused(card)

    def test_x_card_naming_a_diode_model_is_an_error(self):
        # The clamp diodes are D-cards; their models are not subcircuits an
        # X-card can instantiate.
        for model in gen.KNOWN_D_MODELS:
            self._assert_card_refused(f"X$900 VSS OUTP VSS VSS {model}")


class ModelBindingTests(unittest.TestCase):
    """Every extracted device reaches a real PDK model, unchanged."""

    @classmethod
    def setUpClass(cls):
        cls.extracted_x = _cards(EXTRACTED, _X_RE)
        cls.extracted_d = _cards(EXTRACTED, _D_RE)
        cls.translated_x = _cards(DUT, _X_RE)
        cls.translated_d = _cards(DUT, _D_RE)

    def test_nfet_device_count_is_preserved(self):
        self.assertEqual(len(self.extracted_x), 338)
        # +1 for the wrapper's own `xcore` instantiation.
        self.assertEqual(len(self.translated_x), len(self.extracted_x) + 1)

    def test_diode_device_count_is_preserved(self):
        self.assertEqual(len(self.extracted_d), 80)  # 20 fingers x 2 legs x 2 pads
        self.assertEqual(len(self.translated_d), len(self.extracted_d))

    def test_no_bare_deck_class_survives(self):
        for line in DUT.read_text().splitlines():
            stripped = line.strip()
            if stripped.startswith("*") or not stripped:
                continue
            self.assertNotRegex(
                stripped,
                r"\bnfet\b(?!_)",
                "the klt extraction-deck class label 'nfet' is not a model "
                "any PDK ships; every device must bind to nfet_03v3",
            )
            self.assertNotRegex(
                stripped,
                r"\bdiode\b(?!_)",
                "the klt extraction-deck class label 'diode' is not a model "
                "any PDK ships; every clamp must bind to diode_nd2ps_06v0",
            )

    def test_every_nfet_binds_to_the_pdk_subcircuit(self):
        devices = [m for m in self.translated_x if m.group("name") != "core"]
        self.assertTrue(devices)
        for match in devices:
            self.assertEqual(match.group("model"), "nfet_03v3")

    def test_every_diode_binds_to_the_pdk_subcircuit(self):
        self.assertTrue(self.translated_d)
        for match in self.translated_d:
            self.assertIn(match.group("model"), ("diode_nd2ps_06v0", "diode_pd2nw_06v0"))

    def test_diode_parameters_are_renamed_area_pj_not_a_p(self):
        # klt's extraction-deck writes A/P; nfet_03v3's own model recognizes
        # AREA/PJ (see gen_pad_ring_assembly_dut.py's module docstring,
        # point 1'). Assert the renamed form, not the deck-native one.
        for match in self.translated_d:
            params = _params(match.group("params"))
            self.assertIn("area", params, match.group(0))
            self.assertIn("pj", params, match.group(0))
            self.assertNotIn("a", params, match.group(0))
            self.assertNotIn("p", params, match.group(0))

    def test_diode_parameter_values_are_carried_over_unchanged(self):
        by_name = {m.group("name"): m for m in self.translated_d}
        for src in self.extracted_d:
            dst = by_name[src.group("name")]
            src_params = _params(src.group("params"))
            dst_params = _params(dst.group("params"))
            self.assertAlmostEqual(
                _value(src_params["a"]), _value(dst_params["area"]), places=20
            )
            self.assertAlmostEqual(
                _value(src_params["p"]), _value(dst_params["pj"]), places=20
            )
            self.assertEqual(
                (src.group("a"), src.group("c")), (dst.group("a"), dst.group("c"))
            )

    def test_nfet_terminals_and_parameters_are_carried_over_verbatim(self):
        assert_terminals_and_params_preserved(
            self,
            self.extracted_x,
            [m for m in self.translated_x if m.group("name") != "core"],
        )
        # The deck writes L/W/AS on the card and AD/PS/PD on a `+`
        # continuation line, so a non-folding parser silently drops the
        # second half of every device's parameters -- assert the folded
        # set itself, not just that the two sides agree.
        for src in self.extracted_x:
            self.assertEqual(
                sorted(_params(src.group("params"))),
                ["ad", "as", "l", "pd", "ps", "w"],
                src.group(0),
            )


class WrapperTests(unittest.TestCase):
    """The wrapper presents the schematic cell boundary."""

    def setUp(self):
        self.text = DUT.read_text()

    def test_wrapper_pin_order_matches_the_schematic_dut(self):
        assert_wrapper_pin_order(
            self,
            self.text,
            "cml_driver",
            ["OUTP", "OUTN", "INP", "INN", "IBIAS", "VSS"],
        )

    def test_core_instantiation_connects_every_pin_by_the_same_name(self):
        mapping = xcore_pin_map(self, self.text, "gf180_tmds_pad_ring_assembly")
        for pin, net in mapping.items():
            self.assertEqual(net, pin)
        # No leg is transposed (OUTP/OUTN or INP/INN swapped would still
        # converge and still look plausible).
        for pin in ("OUTP", "OUTN", "INP", "INN", "IBIAS", "VSS", "TAIL"):
            self.assertIn(pin, mapping)

    def test_no_vsubs_pin_is_exposed(self):
        core_pins = subckt_pins(self.text, "gf180_tmds_pad_ring_assembly")
        self.assertNotIn("vsubs", [p.lower() for p in core_pins])

    def test_substrate_net_is_dc_tied_internally(self):
        self.assertRegex(
            self.text,
            r"(?im)^Rvsubs_dctie\s+vsubs\s+0\s",
            "the extraction's own internal substrate DC-tie "
            "(Rvsubs_dctie vsubs 0 ...) must survive translation unedited "
            "-- this is what makes the missing vsubs pin electrically sound "
            "rather than a floating node",
        )

    def test_wrapper_cards_are_the_shared_renderers_in_the_extraction_pin_order(self):
        """A fresh translation's wrapper carries exactly the shared renderer's
        active cards (`layout/scripts/pad_ring_wrapper.py`, issue #695) for
        the extraction's declared pin order -- `TAIL` promoted and kept --
        with only this DUT's own pin-order note inside the subckt, so this
        DUT and the `klt pex` bodies cannot drift apart."""
        text = gen.translate(EXTRACTED.read_text(), "synthetic", "0" * 64)
        core_pins = subckt_pins(text, "gf180_tmds_pad_ring_assembly")
        self.assertIn("TAIL", core_pins)
        lines = text.splitlines()
        start = lines.index(f".subckt {gen.WRAPPER_SUBCKT} {' '.join(gen.WRAPPER_PINS)}")
        end = lines.index(".ends", start)
        active = [line for line in lines[start : end + 1] if not line.startswith("*")]
        self.assertEqual(active, wrapper_cards(core_pins))


#: `klt extract --parasitics` distributes each net's parasitic resistance as
#: a star across that net's device terminals (module docstring's "resistance"
#: bullet, `layout/gds/gf180_tmds_pad_ring_assembly.spice`'s own header):
#: every device terminal lands on a *per-terminal* node named
#: `<net>__t<N>`, tied back to the real schematic net (`<net>`, the "hub")
#: by its own spoke resistor -- no device terminal connects to the bare hub
#: node directly. Folding per-finger devices back onto the LVS reference
#: (written against the real schematic nets) therefore needs the hub name,
#: not the raw per-terminal node.
_HUB_RE = re.compile(r"^(?P<hub>.+)__t\d+$")


def _hub(net: str) -> str:
    match = _HUB_RE.match(net)
    return match.group("hub") if match else net


class TopologyFoldTests(unittest.TestCase):
    """The per-finger extraction folds back onto the LVS reference cell."""

    @classmethod
    def setUpClass(cls):
        cls.nfets = [m for m in _cards(DUT, _X_RE) if m.group("name") != "core"]
        cls.diodes = _cards(DUT, _D_RE)
        cls.folded = fold_mos_widths(cls.nfets, normalize_net=_hub)

    def test_every_nfet_terminal_uses_the_per_finger_star_node_form(self):
        # Asserted once, up front, so every other test in this class can
        # rely on _hub() actually stripping something real rather than
        # silently no-op'ing if the extraction's node-naming convention
        # ever changes.
        sample = self.nfets[0]
        for terminal in ("d", "g", "s", "b"):
            self.assertRegex(sample.group(terminal), r"__t\d+$", sample.group(0))

    def test_folded_nfet_widths_match_the_lvs_reference(self):
        # The four driver devices this assembly's LVS reference carries
        # (same four as cml_driver_core.ref.spice): M1/M2 W=128u L=0.28u,
        # MT W=400u L=0.5u, MB W=20u L=0.5u.
        assert_folded_widths_match_lvs_ref(self, LVS_REF, self.folded, {"1", "2", "T", "B"})

    def test_differential_pair_is_balanced(self):
        m1 = self.folded[("INP", tuple(sorted(("OUTP", "TAIL"))), 0.28e-6)]
        m2 = self.folded[("INN", tuple(sorted(("OUTN", "TAIL"))), 0.28e-6)]
        self.assertAlmostEqual(m1, m2, places=12)

    def test_bias_mirror_ratio_is_one_to_twenty(self):
        tail = self.folded[("IBIAS", tuple(sorted(("TAIL", "VSS"))), 0.5e-6)]
        mirror = self.folded[("IBIAS", tuple(sorted(("IBIAS", "VSS"))), 0.5e-6)]
        self.assertAlmostEqual(tail / mirror, 20.0, places=9)

    def test_every_nfet_body_is_the_vss_star(self):
        # Unlike cml_driver_core.spice (no drawn substrate tap -> klt ties
        # every body to the deck-synthesized 'vsubs' global), this assembly
        # draws a real substrate tap wired into the VSS ring strap, so klt
        # ties every body straight to the VSS star instead -- exactly the
        # gap DR-0011 flagged and this assembly closes (layout/lvs/
        # gf180_tmds_pad_ring_assembly.ref.spice's own header: "every nfet
        # device's body net is VSS directly ... no separate vsubs net
        # exists at all"). 'vsubs' still appears in this DUT, but only as
        # the internal DC-tie's own node (see test_substrate_net_is_dc_tied_
        # internally) -- not as any device's actual body connection.
        for match in self.nfets:
            self.assertEqual(_hub(match.group("b")), "VSS", match.group(0))

    def _diode_net(self, match: re.Match) -> tuple[str, str]:
        """(protected output net, clamp model). The VSS-side leg is anode VSS
        / cathode output; the VDD-side leg is anode output / cathode VDD --
        asserted here so a transposed leg fails rather than passes."""
        a, c = _hub(match.group("a")), _hub(match.group("c"))
        model = match.group("model")
        if model == "diode_nd2ps_06v0":
            self.assertEqual(a, "VSS", match.group(0))
            net = c
        else:
            self.assertEqual(model, "diode_pd2nw_06v0", match.group(0))
            self.assertEqual(c, "VDD", match.group(0))
            net = a
        self.assertIn(net, {"OUTP", "OUTN"}, match.group(0))
        return net, model

    def _folded_diode_geometry(self) -> dict[tuple[str, str], tuple]:
        """Sum area/perimeter over fingers, keyed by the protected output
        net (the terminal that is not VSS)."""
        totals: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0])
        for match in self.diodes:
            net = self._diode_net(match)
            params = _params(match.group("params"))
            totals[net][0] += _value(params["area"])
            totals[net][1] += _value(params["pj"])
        return {net: tuple(v) for net, v in totals.items()}

    def test_folded_diode_geometry_matches_the_lvs_reference(self):
        reference = {}
        for match in _cards(LVS_REF, _D_RE):
            model = match.group("model")
            a, c = match.group("a"), match.group("c")
            if model == "diode_nd2ps_06v0":
                self.assertEqual(a, "VSS")
                net = c
            else:
                self.assertEqual((model, c), ("diode_pd2nw_06v0", "VDD"))
                net = a
            params = _params(match.group("params"))
            reference[(net, model)] = (_value(params["a"]), _value(params["p"]))

        expected = {
            (net, model)
            for net in ("OUTP", "OUTN")
            for model in ("diode_nd2ps_06v0", "diode_pd2nw_06v0")
        }
        self.assertEqual(set(reference), expected)
        folded = self._folded_diode_geometry()
        self.assertEqual(set(folded), expected)
        for key, (area, perim) in reference.items():
            with self.subTest(leg=key):
                self.assertAlmostEqual(folded[key][0], area, places=18)
                self.assertAlmostEqual(folded[key][1], perim, places=15)

    def test_diode_finger_count_is_20_per_pad(self):
        folded_counts: dict[tuple[str, str], int] = defaultdict(int)
        for match in self.diodes:
            folded_counts[self._diode_net(match)] += 1
        self.assertEqual(
            folded_counts,
            {
                (net, model): 20
                for net in ("OUTP", "OUTN")
                for model in ("diode_nd2ps_06v0", "diode_pd2nw_06v0")
            },
        )

    def test_vdd_ring_is_held_at_the_testbench_core_rail(self):
        # The six-pin schematic boundary has no VDD pin, so the wrapper holds
        # the VDD-side clamps' cathode net at the harness-supplied vdd_val
        # rather than leaving it floating.
        self.assertRegex(DUT.read_text(), r"(?mi)^vvdd_rail\s+VDD\s+0\s+dc\s+\{vdd_val\}\s*$")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
