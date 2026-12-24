"""The cml-driver-mismatch campaign's deck constants, seed schedule and DC
probes, defined once (issues #789, #798).

``run_yield.py`` (the ``klt yield`` evidence for T1 item 6) builds its decks
and ``klt sim`` requests from this module. The definition is the one the
committed Markdown mismatch records under ``records/`` ran from -- the same
DUT, operating point, seeded defect, nominal draws and measured quantities
-- so the yield campaign stays comparable to them. Those records were
written by ``run_mc.py``, a Monte Carlo sweep driver since retired
(issue #865) and kept in git history (``signoff/README.md``, item 6). The
directory name carries a hyphen, so the driver puts it on ``sys.path`` and
``from campaign import ...``.
"""

from __future__ import annotations

TEMP_C = 27.0
VDD_V = 3.30

# Nominal Pelgrom-area scale for each device (nf*m -- see
# cml_driver_dut_mismatch.spice's header for why this is the standard
# multi-finger/multi-copy mismatch-averaging convention, and why it is
# decoupled from the transistor's real electrical width/current).
PAR_PAIR_NOMINAL = 64
PAR_TAIL_NOMINAL = 200
PAR_MIRROR_NOMINAL = 10

# Negative control: an artificially tiny par_tail_val on the SAME unmodified
# nfet_03v3_dss mismatch machinery (~1/2,000,000th of the nominal Pelgrom
# area term on the tail-mirror device), at a fixed seed empirically verified
# (see the record) to push swing_dc/vcm_dc outside DR-0002's window.
NEG_CTRL_PAR_TAIL = 1e-4

#: Deterministic base seed of the nominal draw, the one the Markdown
#: mismatch records cite; ``run_yield.py`` offsets its control seeds from it.
BASE_SEED = 20260814

#: gf180mcu's vendor deck is HSPICE-style; the pre-migration record ran with
#: ngspice's `hs a` compatibility mode from the host's ~/.spiceinit. Request it
#: explicitly so the run does not depend on any host's init file.
NGSPICE_INIT = ("set ngbehavior=hsa",)

#: The campaign's two DC probes over the ``.op`` result, each as its `klt sim`
#: measurement name and SPICE expression: the statically steered driver's
#: single-ended swing and common mode. ``run_yield.py`` attaches each row's
#: spec-row metadata and limits.
DC_PROBES = (
    ("swing_dc", "v(outn)-v(outp)"),
    ("vcm_dc", "(v(outn)+v(outp))/2"),
)


def param_lines(*, par_pair: float, par_tail: float, par_mirror: float) -> list[str]:
    """The deck's supply and Pelgrom-area ``.param`` lines -- the campaign's
    operating point and device scaling, the same in every deck."""
    return [
        f".param vdd_val={VDD_V!r}",
        f".param par_pair_val={par_pair!r}",
        f".param par_tail_val={par_tail!r}",
        f".param par_mirror_val={par_mirror!r}",
    ]


def switch_param(sw_stat_mismatch: int) -> str:
    """The mismatch switch's ``.param`` line, separate from ``param_lines``
    because its place in the deck is the driver's: gf180mcu's
    ``design.ngspice`` defaults ``sw_stat_mismatch`` to 0, so the switch
    must come after that file. ``run_yield.py`` leaves the file to the
    request's ``models.param_file`` and sets the switch after the parameter
    lines."""
    return f".param sw_stat_mismatch={sw_stat_mismatch}"


def first_sample_seed(base_seed: int, corner_index: int) -> int:
    """The seed of process corner ``corner_index``'s first Monte Carlo sample:
    ``base_seed + k*1000 + 1``. With ``seed_mode: sequential`` sample ``j``
    (0-based) runs ``.options seed=`` that seed + j, so sample ``i`` (1..N)
    keeps the ``base_seed + k*1000 + i`` seed the 20260815 record states.
    The yield writer numbers its nominal draws with it at ``BASE_SEED`` and
    its control draws at the offset from it."""
    return base_seed + corner_index * 1000 + 1
