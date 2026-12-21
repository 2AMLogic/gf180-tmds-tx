#!/usr/bin/env python3
"""Tests for layout/scripts/pad_ring_wrapper.py (issue #695).

Stdlib ``unittest``, no PDK, no ``klt`` -- run by ``python3 -m unittest
discover -s layout/tests`` and by CI's PDK-free ``test`` job.

The renderer holds the four active cards both post-clamp simulations of the
assembled driver+pad-ring+ESD block wrap it in: the standalone extracted DUT
(``gen_pad_ring_assembly_dut.py``) and the ``klt pex`` request bodies
(``sim/pex/gen_requests.py``). Those two suites each pin that their output
carries exactly these cards, byte for byte, in their own pin order. What is
pinned here is the renderer itself: the boundary it presents, the source it
holds the assembly's VDD ring with, and that the inner pin sequence is
positional and carried through verbatim.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "layout" / "scripts"))

import pad_ring_wrapper as wrapper  # noqa: E402

#: The order ``klt extract --pins IBIAS,INN,INP,OUTN,OUTP,VDD,VSS`` writes.
SEVEN_PIN = ["IBIAS", "INN", "INP", "OUTN", "OUTP", "VDD", "VSS"]
HEADER = ".subckt cml_driver OUTP OUTN INP INN IBIAS VSS"
RAIL = "vvdd_rail VDD 0 dc {vdd_val}"
CORE = "gf180_tmds_pad_ring_assembly"


class WrapperCardsTests(unittest.TestCase):
    def test_four_active_cards_in_order(self):
        self.assertEqual(
            wrapper.wrapper_cards(SEVEN_PIN),
            [HEADER, RAIL, f"xcore {' '.join(SEVEN_PIN)} {CORE}", ".ends"],
        )

    def test_inner_pin_sequence_is_positional_and_verbatim(self):
        """Only the ``xcore`` card depends on the argument, and it lists the
        sequence exactly as given -- the extraction's declared order (its
        promoted ``TAIL`` pin included) for the standalone DUT, the schematic
        DUT's fixed order for the pex bodies."""
        cards = wrapper.wrapper_cards(("OUTP", "TAIL", "A1"))
        self.assertEqual(cards, [HEADER, RAIL, f"xcore OUTP TAIL A1 {CORE}", ".ends"])

    def test_cards_carry_no_comments(self):
        """Comments are the callers': every card is active SPICE, which is why
        each caller's surrounding comments -- and its committed bytes -- are
        unchanged by sharing the renderer."""
        for card in wrapper.wrapper_cards(SEVEN_PIN):
            self.assertFalse(card.startswith("*"), card)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
