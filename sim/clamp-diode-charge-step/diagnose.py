#!/usr/bin/env python3
"""Is a pad-clamp diode's stored charge a continuous function of its bias?

`sim/cml-driver-eye` aborts with `timestep too small` on the assembly DUT
that carries the VDD-side `diode_pd2nw_06v0` clamps (issues #796, #900),
under the trapezoidal rule and under gear alike. The abort is not an
integration-method problem. On ngspice-47 the diode model adds the bottom
junction's constant F1 to the SIDEWALL depletion charge once the bias passes
`fcs * php`, so the stored charge steps there while the capacitance stays
continuous. A transient whose clamp swings through that bias has to move a
finite charge at one voltage: Newton flips between the two sides and the
step size collapses, whatever the method or tolerances.

This script reads that step directly, with no transient at all. For each
(model, temperature) it sweeps the forced bias of ONE diode instance at DC --
the geometry of the clamp cards in
`layout/sim/gf180_tmds_pad_ring_assembly_dut.spice` -- and compares, between
neighbouring sweep points, the charge the model reports having moved with
the charge its own capacitance accounts for over the junction voltage V the
model reports:

    excess = (Q[i+1] - Q[i]) - (C[i] + C[i+1]) / 2 * (V[i+1] - V[i])

For a charge that is a function of the junction voltage the excess is a
small fraction of the step (the trapezoid error of a smooth capacitance);
where the model's charge is discontinuous it is many times the step.

This is a DIAGNOSTIC, not evidence of record (sim/README.md): one device, a
DC sweep, run locally with one short `ngspice -b` per case. Nothing is
written under sim/*/records. It is committed so the root cause #900 names
can be re-read on any engine:

    python3 sim/clamp-diode-charge-step/diagnose.py
    python3 sim/clamp-diode-charge-step/diagnose.py --ngspice /path/to/ngspice

Exit status: 0 when every case's charge is continuous, 1 when any case steps,
3 when the PDK or ngspice cannot be found, ngspice cannot be started, or a
run fails or leaves a sweep that is short or holds a value that is not finite.
1 is a measured step and nothing else.
"""

from __future__ import annotations

import argparse
import math
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from sim.harness.corners import CORNERS  # noqa: E402
from sim.harness.pdk import (  # noqa: E402
    GF180_NGSPICE_INIT,
    Pdk,
    PdkConfigError,
    PdkNotFound,
    find_pdk,
)

HERE = Path(__file__).resolve().parent
TEMPLATE = HERE / "clamp_diode_charge_step.spice"
WORK_ROOT = REPO_ROOT / "sim" / ".work" / "clamp-diode-charge-step"

#: The two clamp families of the assembly DUT: `diode_pd2nw_06v0` from each
#: pad up to the VDD ring (issue #210) and `diode_nd2ps_06v0` from VSS up to
#: each pad.
MODELS = ("diode_pd2nw_06v0", "diode_nd2ps_06v0")

#: Geometry of every clamp card in the assembly DUT (`area=2P pj=6U`).
AREA = "2P"
PJ = "6U"

#: DR-0013's temperature axis.
TEMPS_C = (-40.0, 27.0, 125.0)

#: The sweep. `sim/cml-driver-eye` puts at most avcc +10 % (3.63 V) on a pad
#: against the core rail -10 % (2.97 V) on the VDD ring, 0.66 V of forward
#: bias across a VDD-side clamp, so 0..0.70 V covers every bias that bench
#: can reach.
V_START = 0.0
V_STOP = 0.70
V_STEP = 0.001

#: A neighbouring-point charge move is a step when it exceeds what the
#: capacitance accounts for by more than this multiple of that amount. A
#: continuous charge sits orders of magnitude below it (the residual is the
#: trapezoid error of a smooth capacitance over 1 mV); the ngspice-47 step
#: is ten to fifty times the amount at this sweep step.
STEP_RATIO = 0.5


@dataclass(frozen=True)
class ChargeStep:
    """The largest charge move the capacitance does not account for."""

    bias_v: float       # junction voltage midway between the two sweep points
    excess_c: float     # signed: charge moved beyond capacitance x step
    accounted_c: float  # what the capacitance accounts for over that step

    @property
    def ratio(self) -> float:
        return abs(self.excess_c) / abs(self.accounted_c)

    @property
    def is_step(self) -> bool:
        return self.ratio > STEP_RATIO


def read_sweep(wrdata: Path) -> tuple[list[float], list[float], list[float]]:
    """Junction voltage, stored charge and capacitance of the sweep's `wrdata`.

    Each row is `v vd v charge v cd`: the forced bias before each of the
    three saved vectors. The junction voltage is the abscissa, not the
    forced bias -- the model's charge and capacitance are functions of it,
    and it falls behind the forced bias by the series-resistance drop once
    the diode conducts. A sweep that stopped early, or a row that does not
    parse, is refused: an analysis of half a sweep would report "continuous"
    for a bias range it never reached. So is a value that is not finite,
    which `float` reads without complaint: it is not a measurement.
    """
    bias: list[float] = []
    charge: list[float] = []
    cap: list[float] = []
    for number, line in enumerate(wrdata.read_text().splitlines(), start=1):
        if not line.strip():
            continue
        fields = line.split()
        if len(fields) != 6:
            raise RuntimeError(f"{wrdata}:{number}: expected 6 columns, found {len(fields)}")
        values = [float(field) for field in fields]
        if not all(math.isfinite(value) for value in values):
            raise RuntimeError(f"{wrdata}:{number}: a value is not finite: {line.strip()}")
        _, vd, _, q, _, c = values
        bias.append(vd)
        charge.append(q)
        cap.append(c)
    expected = round((V_STOP - V_START) / V_STEP) + 1
    if len(bias) != expected:
        raise RuntimeError(f"{wrdata}: {len(bias)} sweep points, expected {expected}")
    return bias, charge, cap


def largest_excess(bias: list[float], charge: list[float], cap: list[float]) -> ChargeStep:
    """The neighbouring-point move with the largest excess over capacitance x step."""
    if not (len(bias) == len(charge) == len(cap)) or len(bias) < 2:
        raise RuntimeError("need at least two sweep points with a charge and a capacitance each")
    worst: ChargeStep | None = None
    for i in range(len(bias) - 1):
        dv = bias[i + 1] - bias[i]
        accounted = 0.5 * (cap[i] + cap[i + 1]) * dv
        excess = (charge[i + 1] - charge[i]) - accounted
        # NaN compares false with everything. Ranked, a NaN ratio in the
        # first interval is never beaten and one anywhere else is passed
        # over, so a step beside it would read "continuous".
        if not (math.isfinite(accounted) and math.isfinite(excess)):
            raise RuntimeError(
                f"sweep points {i} and {i + 1}: a junction voltage, charge or "
                "capacitance is not finite: nothing to compare"
            )
        if accounted == 0.0:
            raise RuntimeError(f"zero capacitance x step at {bias[i]:g} V: nothing to compare with")
        candidate = ChargeStep(
            bias_v=0.5 * (bias[i] + bias[i + 1]),
            excess_c=excess,
            accounted_c=accounted,
        )
        if worst is None or candidate.ratio > worst.ratio:
            worst = candidate
    assert worst is not None
    return worst


def compose_deck(pdk: Pdk, model: str, temp_c: float, out_name: str) -> str:
    """The template with every field filled, for one (model, temperature)."""
    fields = {
        "DESIGN_INCLUDE": pdk.design_include,
        "LIB_LINES": "\n".join(
            f'.lib "{pdk.model_lib}" {section}' for section in CORNERS["tt"].sections
        ),
        "TEMP_C": f"{temp_c:g}",
        "MODEL": model,
        "AREA": AREA,
        "PJ": PJ,
        "VSTART": f"{V_START:g}",
        "VSTOP": f"{V_STOP:g}",
        "VSTEP": f"{V_STEP:g}",
        "OUT": out_name,
    }
    text = TEMPLATE.read_text()
    for key, value in fields.items():
        text = text.replace(f"@@{key}@@", str(value))
    assert "@@" not in text, "unfilled placeholder in the deck template"
    return text


def find_ngspice(explicit: str | None) -> str:
    """The engine to read, as an absolute path to an executable file.

    `explicit` is a path, relative to the caller's working directory like
    any other. Each case runs from its own work directory, so the path is
    anchored here: left relative it would be looked up again from there,
    and a bare name would be searched on PATH, either way naming a file
    other than the one checked. Nothing else about it is rewritten. A `..`
    or a symlink in it is left for the system to follow, as it would have
    from the caller's directory.
    """
    path = explicit or shutil.which("ngspice")
    if not path:
        raise RuntimeError("ngspice not found (on PATH)")
    path = str(Path(path).absolute())
    if not os.path.isfile(path) or not os.access(path, os.X_OK):
        raise RuntimeError(f"ngspice not found, or not an executable file ({path})")
    return path


def engine_banner(ngspice: str) -> str:
    """The engine's own version line, so a result names the engine it read."""
    proc = subprocess.run([ngspice, "-v"], capture_output=True, text=True, check=False)
    match = re.search(r"ngspice-[0-9A-Za-z.+]+", proc.stdout + proc.stderr)
    return f"{match.group(0)} ({ngspice})" if match else f"unknown ngspice ({ngspice})"


def run_case(case_dir: Path, ngspice: str, pdk: Pdk, model: str, temp_c: float) -> ChargeStep:
    """Sweep one (model, temperature) once and analyse it."""
    case_dir.mkdir(parents=True, exist_ok=True)
    (case_dir / ".spiceinit").write_text("\n".join(GF180_NGSPICE_INIT) + "\n")
    out_data = case_dir / "qv.dat"
    (case_dir / "deck.spice").write_text(compose_deck(pdk, model, temp_c, out_data.name))
    # A sweep left by an earlier run must not stand in for this one.
    out_data.unlink(missing_ok=True)
    log = case_dir / "ngspice.log"
    with log.open("w") as handle:
        proc = subprocess.run(
            [ngspice, "-b", "deck.spice"],
            cwd=case_dir,
            stdout=handle,
            stderr=subprocess.STDOUT,
            check=False,
            timeout=120,
        )
    if proc.returncode != 0 or not out_data.exists():
        tail = "\n".join(log.read_text().splitlines()[-15:])
        raise RuntimeError(f"ngspice failed for {model} at {temp_c:g} C (exit {proc.returncode}):\n{tail}")
    return largest_excess(*read_sweep(out_data))


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__.split("\n\n")[0],
        epilog="Runs one short ngspice -b DC sweep per case, sequentially, under the "
        f"git-ignored {WORK_ROOT.relative_to(REPO_ROOT)}/.",
    )
    parser.add_argument("--models", nargs="+", default=list(MODELS), choices=MODELS)
    parser.add_argument("--temps", nargs="+", type=float, default=list(TEMPS_C), metavar="C")
    parser.add_argument(
        "--ngspice",
        default=None,
        metavar="PATH",
        help="the ngspice binary to read (default: the one on PATH), e.g. a build "
        "carrying the upstream fix, to confirm it before the fleet engine changes",
    )
    args = parser.parse_args()

    try:
        pdk = find_pdk()
        ngspice = find_ngspice(args.ngspice)
    except (PdkConfigError, PdkNotFound, RuntimeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 3

    # Every launch of the engine sits in this block. One that cannot be
    # started (OSError) is exit 3 like any other failed run: left to end
    # the script it would exit 1, the status of a measured step.
    rows: list[tuple[str, float, ChargeStep]] = []
    try:
        banner = engine_banner(ngspice)
        for model in args.models:
            for temp_c in args.temps:
                case_dir = WORK_ROOT / f"{model}_{temp_c:g}c"
                rows.append((model, temp_c, run_case(case_dir, ngspice, pdk, model, temp_c)))
    except (RuntimeError, AssertionError, ValueError, OSError, subprocess.TimeoutExpired) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 3

    print(
        f"Clamp diode stored charge against forward bias -- {banner}; "
        f"{pdk.variant} (open_pdks {pdk.version[:8]}); area={AREA} pj={PJ}; "
        f"DC sweep {V_START:g}..{V_STOP:g} V in {V_STEP * 1e3:g} mV"
    )
    print()
    print("| Model | Temp (C) | Largest excess at junction (V) | Excess charge (C) | Capacitance x step (C) | Ratio | Charge |")
    print("| --- | ---: | ---: | ---: | ---: | ---: | --- |")
    for model, temp_c, step in rows:
        verdict = "STEP" if step.is_step else "continuous"
        print(
            f"| `{model}` | {temp_c:g} | {step.bias_v:.4f} | {step.excess_c:.3e} "
            f"| {step.accounted_c:.3e} | {step.ratio:.2e} | {verdict} |"
        )
    return 1 if any(step.is_step for _, _, step in rows) else 0


if __name__ == "__main__":
    sys.exit(main())
