"""gf180-tmds-tx simulation harness.

Reproducible ngspice + gf180mcu PVT (and, for a transient bench, bit-rate)
corner running, ported from `2AMLogic/gf180-bandgap` per CLAUDE.md's
"Verification is the product" mandate and this issue's instruction to reuse
the sim-harness pattern rather than reinventing it, adapted for this repo's
single-rail (DR-0002/DR-0003: driver and synthesized digital domain both on
gf180mcu's 3.3 V core devices) high-speed transient claims. See
sim/README.md.
"""

from pathlib import Path

HARNESS_VERSION = "0.1.0"

#: Checkout root -- ``sim/harness/__init__.py`` -> ``<repo>``. How deep the
#: package sits below the checkout is stated here and nowhere else: a module
#: that needs either path reads it with ``from . import ...`` and does not
#: count up from its own ``__file__`` (``sim/tests/test_harness_paths.py``).
REPO_ROOT = Path(__file__).resolve().parents[2]

#: The ``sim/`` tree: the benches, their records, ``pdk.json`` and the
#: git-ignored ``.work/`` scratch.
SIM_DIR = REPO_ROOT / "sim"
