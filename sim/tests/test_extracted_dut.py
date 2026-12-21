"""Post-layout DUT translation tests -- no PDK, no ngspice, no klt required.

    python3 -m unittest discover -s sim/tests -v

`layout/sim/cml_driver_core_dut.spice` is the simulatable form of the
LVS-signed-off extraction `layout/gds/cml_driver_core.spice`, produced by
`layout/scripts/gen_cml_driver_core_dut.py` (issue #34). It is what
`sim/cml-driver-eye`'s post-layout records are taken against, via
`run_corners.py --dut`.

That translation is exactly the kind of step that fails *silently*: a wrong
model binding, a bulk terminal left on the wrong net, or a wrapper pin order
that transposes OUTP/OUTN all still converge in ngspice and still produce
plausible-looking swing/common-mode numbers. Nothing else in this repo's
automated checks would catch it -- `sim/check_records.py` lints record
format, not circuit correctness. So the translation is asserted here,
against the two files it must agree with:

- `layout/gds/cml_driver_core.spice` -- the extraction it is derived from
  (regeneration is byte-exact, every device is carried over, every extracted
  parameter is preserved);
- `layout/lvs/cml_driver_core.ref.spice` -- the LVS reference the layout was
  signed off against, whose four devices' total widths the per-finger
  extraction must fold back into, on the topology the schematic specifies.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from _dut_netlist import (  # noqa: E402
    REPO_ROOT,
    SCRIPTS_DIR,
    _M_RE,
    _X_RE,
    _cards,
    assert_check_mode_passes,
    assert_crlf_source_hashes_its_raw_bytes,
    assert_folded_widths_match_lvs_ref,
    assert_fresh_regeneration,
    assert_junction_geometry_present,
    assert_source_hash_names_the_bytes_translated,
    assert_terminals_and_params_preserved,
    assert_wrapper_pin_order,
    fold_mos_widths,
    xcore_pin_map,
)

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import gen_cml_driver_core_dut as gen  # noqa: E402

EXTRACTED = REPO_ROOT / "layout" / "gds" / "cml_driver_core.spice"
DUT = REPO_ROOT / "layout" / "sim" / "cml_driver_core_dut.spice"
LVS_REF = REPO_ROOT / "layout" / "lvs" / "cml_driver_core.ref.spice"


class RegenerationTests(unittest.TestCase):
    """The committed DUT is exactly what the generator produces today."""

    def test_committed_dut_matches_fresh_regeneration(self):
        assert_fresh_regeneration(self, gen, EXTRACTED, DUT)

    def test_check_mode_agrees(self):
        assert_check_mode_passes(self, gen)

    def test_source_hash_names_the_bytes_translated(self):
        assert_source_hash_names_the_bytes_translated(self, gen, EXTRACTED)

    def test_crlf_source_hashes_its_raw_bytes(self):
        assert_crlf_source_hashes_its_raw_bytes(self, gen, EXTRACTED)

    def test_unknown_device_class_is_an_error(self):
        text = EXTRACTED.read_text().replace(" nfet L=0.5U", " pfet L=0.5U", 1)
        with self.assertRaises(gen.TranslationError):
            gen.translate(text, "synthetic", "0" * 64)

    def test_unhandled_card_is_an_error(self):
        text = EXTRACTED.read_text().replace(
            ".ENDS cml_driver_core", "R1 OUTP VSS 50\n.ENDS cml_driver_core"
        )
        with self.assertRaises(gen.TranslationError):
            gen.translate(text, "synthetic", "0" * 64)


class ModelBindingTests(unittest.TestCase):
    """Every extracted device reaches a real PDK model, unchanged."""

    def setUp(self):
        self.extracted = _cards(EXTRACTED, _M_RE)
        self.translated = _cards(DUT, _X_RE)

    def test_device_count_is_preserved(self):
        self.assertEqual(len(self.extracted), 338)
        # +1 for the wrapper's own `xcore` instantiation.
        self.assertEqual(len(self.translated), len(self.extracted) + 1)

    def test_no_bare_deck_class_survives(self):
        for line in DUT.read_text().splitlines():
            stripped = line.strip()
            if stripped.startswith("*") or not stripped:
                continue
            self.assertNotRegex(
                stripped,
                r"\bnfet\b(?!_)",
                "the klt extraction-deck class label 'nfet' is not a model any "
                "PDK ships; every device must bind to nfet_03v3",
            )

    def test_every_device_binds_to_the_pdk_subcircuit(self):
        devices = [m for m in self.translated if m.group("name") != "core"]
        self.assertTrue(devices)
        for match in devices:
            self.assertEqual(match.group("model"), "nfet_03v3")

    def test_terminals_and_parameters_are_carried_over_verbatim(self):
        assert_terminals_and_params_preserved(
            self,
            self.extracted,
            [m for m in self.translated if m.group("name") != "core"],
            strip_prefix="M",
        )

    def test_junction_geometry_is_present_on_every_device(self):
        assert_junction_geometry_present(
            self, [m for m in self.translated if m.group("name") != "core"]
        )


class WrapperTests(unittest.TestCase):
    """The wrapper presents the schematic cell boundary, body tied to VSS."""

    def setUp(self):
        self.text = DUT.read_text()

    def test_wrapper_pin_order_matches_the_schematic_dut(self):
        assert_wrapper_pin_order(
            self,
            self.text,
            "cml_driver",
            ["OUTP", "OUTN", "INP", "INN", "IBIAS", "VSS"],
        )

    def test_core_instantiation_ties_the_body_net_to_vss(self):
        mapping = xcore_pin_map(self, self.text, "cml_driver_core")
        self.assertEqual(
            mapping["vsubs"],
            "VSS",
            "the deck-synthesized body net must be tied to VSS -- an NMOS-only "
            "cell in the common p-substrate (design/cml-driver-sizing.md sec 0)",
        )
        # Every schematic pin connects to its own same-named wrapper port, so
        # no leg is transposed (OUTP/OUTN or INP/INN swapped would still
        # converge and still look plausible).
        for pin in ("OUTP", "OUTN", "INP", "INN", "IBIAS", "VSS"):
            self.assertEqual(mapping[pin], pin)
        # TAIL is promoted to a pin by the extraction; it stays an internal
        # node of the wrapper, which is what makes the testbench's device
        # stress measurements (v(xvhi.tail)) resolve unchanged.
        self.assertEqual(mapping["TAIL"], "TAIL")


class TopologyFoldTests(unittest.TestCase):
    """The per-finger extraction folds back onto the LVS reference cell."""

    def setUp(self):
        self.devices = [m for m in _cards(DUT, _X_RE) if m.group("name") != "core"]
        self.folded = fold_mos_widths(self.devices)

    def test_folded_widths_match_the_lvs_reference(self):
        # The four devices the layout was signed off against (issue #22):
        # M1/M2 W=128u L=0.28u, MT W=400u L=0.5u, MB W=20u L=0.5u.
        assert_folded_widths_match_lvs_ref(
            self, LVS_REF, self.folded, {"M1", "M2", "MT", "MB"}, name_prefix="M"
        )

    def test_differential_pair_is_balanced(self):
        m1 = self.folded[("INP", tuple(sorted(("OUTP", "TAIL"))), 0.28e-6)]
        m2 = self.folded[("INN", tuple(sorted(("OUTN", "TAIL"))), 0.28e-6)]
        self.assertAlmostEqual(m1, m2, places=12)

    def test_bias_mirror_ratio_is_one_to_twenty(self):
        tail = self.folded[("IBIAS", tuple(sorted(("TAIL", "VSS"))), 0.5e-6)]
        mirror = self.folded[("IBIAS", tuple(sorted(("IBIAS", "VSS"))), 0.5e-6)]
        self.assertAlmostEqual(tail / mirror, 20.0, places=9)

    def test_every_device_body_is_the_deck_synthesized_net(self):
        # If any finger's body were extracted onto some other net, tying
        # vsubs to VSS in the wrapper would silently leave it floating.
        for match in self.devices:
            self.assertEqual(match.group("b"), "vsubs", match.group(0))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
