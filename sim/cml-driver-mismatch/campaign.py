"""The cml-driver-mismatch campaign's deck constants, seed schedule and DC
probes, defined once (issues #789, #798).

``run_mc.py`` (the record-producing Monte Carlo sweep) and ``run_yield.py``
(the ``klt yield`` evidence for T1 item 6) must describe the same DUT,
operating point, seeded defect, nominal draws and measured quantities:
``run_yield.py`` turns ``run_mc.py``'s campaign into ``klt yield`` evidence
unchanged. Both drivers build their decks and ``klt sim`` requests from this
module, so a retuned Pelgrom scale, control defect, supply, seed base or
schedule, or a corrected probe expression cannot land in one driver without
the other. Each driver keeps its own header comment, include paths and
request fields. The directory name carries a hyphen, so the drivers put
it on ``sys.path`` and ``from campaign import ...``.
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

#: Deterministic base seed both campaigns draw from: ``run_mc.py``'s
#: ``--base-seed`` default, and the nominal draw ``run_yield.py`` offsets its
#: control seeds from.
BASE_SEED = 20260814

#: gf180mcu's vendor deck is HSPICE-style; the pre-migration record ran with
#: ngspice's `hs a` compatibility mode from the host's ~/.spiceinit. Request it
#: explicitly so the run does not depend on any host's init file.
NGSPICE_INIT = ("set ngbehavior=hsa",)

#: The campaign's two DC probes over the ``.op`` result, each as its `klt sim`
#: measurement name and SPICE expression: the statically steered driver's
#: single-ended swing and common mode. ``run_mc.py`` submits them as they
#: are; ``run_yield.py`` attaches each row's spec-row metadata and limits.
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
    ``design.ngspice`` defaults ``sw_stat_mismatch`` to 0, so a body that
    carries that include (``run_mc.py``) must set the switch after it, and
    one that leaves it to the request's ``models.param_file``
    (``run_yield.py``) sets it after the parameter lines."""
    return f".param sw_stat_mismatch={sw_stat_mismatch}"


def first_sample_seed(base_seed: int, corner_index: int) -> int:
    """The seed of process corner ``corner_index``'s first Monte Carlo sample:
    ``base_seed + k*1000 + 1``. With ``seed_mode: sequential`` sample ``j``
    (0-based) runs ``.options seed=`` that seed + j, so sample ``i`` (1..N)
    keeps the ``base_seed + k*1000 + i`` seed the 20260815 record states.
    Both drivers number their nominal draws with it: the sweep at its
    ``--base-seed``, the yield writer at ``BASE_SEED`` (its control at the
    offset from it), so neither can draw nominal samples the other did not."""
    return base_seed + corner_index * 1000 + 1
