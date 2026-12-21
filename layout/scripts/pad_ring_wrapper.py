#!/usr/bin/env python3
"""The six-pin ``cml_driver`` adapter around ``gf180_tmds_pad_ring_assembly``.

The CML driver has no VDD pin, but the assembled driver+pad-ring+ESD block
does: its VDD-side clamp cathodes and Nwell tap ride an internal DVDD ring
(issue #210). Both post-clamp simulations of that block (issues #222 and
#230) instantiate the schematic cell's six-pin boundary, so each wraps the
assembly in the same ``cml_driver``-named subcircuit:

- ``layout/scripts/gen_pad_ring_assembly_dut.py`` closes the standalone
  extracted DUT (``layout/sim/gf180_tmds_pad_ring_assembly_dut.spice``)
  around it, and
- ``sim/pex/gen_requests.py`` inlines it into every ``klt pex`` body, beside
  the one DUT include ``klt pex`` swaps, so both legs share it.

:func:`wrapper_cards` renders the wrapper's four active cards from the inner
pin sequence a caller has already validated -- the one place the wrapper's
interface and its VDD rail source are spelled out (issue #695). The sequence
is positional: the standalone DUT passes the extraction's declared order
(promoted ``TAIL`` pin included), the pex bodies the schematic DUT's fixed
seven-pin order. Each caller keeps its own comments around the cards.
"""

from __future__ import annotations

from collections.abc import Sequence

#: The assembled block the wrapper instantiates, as ``xcore``.
CORE_SUBCKT = "gf180_tmds_pad_ring_assembly"

#: The schematic-level cell the wrapper presents -- same wrapper name and
#: pin-order convention as gen_cml_driver_core_dut.py, so sim/cml-driver-eye's
#: testbench (which `.include`s whichever DUT fragment tb.json/--dut names)
#: runs unchanged against the assembly too.
WRAPPER_SUBCKT = "cml_driver"
WRAPPER_PINS = ("OUTP", "OUTN", "INP", "INN", "IBIAS", "VSS")

#: The assembly's DVDD ring net. The CML driver has no VDD pin, so the
#: wrapper (which keeps the schematic cell's six-pin boundary) holds it at the
#: testbench's own core rail -- `vdd_val`, which the harness hands every PVT
#: point -- through an ideal source, instead of leaving the VDD-side clamps'
#: cathodes floating.
VDD_NET = "VDD"


def wrapper_cards(inner_pins: Sequence[str]) -> list[str]:
    """The wrapper's four active cards, the assembly wired positionally in
    ``inner_pins``: the ``.subckt`` header, the ideal ``vvdd_rail`` source on
    the assembly's VDD ring, the ``xcore`` instantiation and ``.ends``.

    Comments are the caller's: a card here is active SPICE and nothing else.
    """
    return [
        f".subckt {WRAPPER_SUBCKT} {' '.join(WRAPPER_PINS)}",
        f"vvdd_rail {VDD_NET} 0 dc {{vdd_val}}",
        f"xcore {' '.join(inner_pins)} {CORE_SUBCKT}",
        ".ends",
    ]
