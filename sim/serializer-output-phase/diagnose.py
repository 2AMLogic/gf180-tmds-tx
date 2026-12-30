#!/usr/bin/env python3
"""One-corner diagnostic for DR-0022: does the serializer's output phase reach the pad?

The serializer hands the custom 2:1 multiplexer two words, and the
multiplexer passes D0 while its clock is high and D1 while it is low. Before
DR-0022, `rtl/tmds_serializer.v` launched both words on the same rising edge,
so D0 moved a clock-to-Q after the edge that started selecting it. The analog
benches that verify the cell never saw that: they stagger the two words by
half a period. This script puts the three launch styles through the real
schematic output stage -- `sim/dut/tmds_output_stage.spice`'s `tmds_final_mux`
driving its `cml_driver` into 50 ohm and 1 pF per pad, the same cells and load
`sim/cml-driver-eye-realmux` uses -- at ONE corner, and reads the pad
differential:

  bench-stagger  D0 moves on the clock's falling edge, D1 on its rising edge,
                 as the analog benches drive them (DR-0022's contract)
  same-edge      both move a clock-to-Q after the rising edge, as the RTL
                 launched them before DR-0022
  rtl-stagger    DR-0022's contract with that same clock-to-Q behind it: D1
                 a clock-to-Q after the rising edge, D0 a clock-to-Q after
                 the falling edge

For each: zero crossings of the pad differential against the ideal count,
the peak-to-peak displacement of the edges from the ideal bit grid, and the
shortest pulse between consecutive crossings. A word that moves while it is
selected shows up as extra crossings and short pulses where the wire should
have held its level.

This is a DIAGNOSTIC, not evidence of record (sim/README.md): one schematic
corner (ss, 125 C, 2.97 V, 270 Mbps -- DR-0013's slow point at the 480p rate),
run locally with one `ngspice -b` per case. It establishes nothing across PVT
and nothing is written under sim/*/records. It is committed so the numbers a
decision record quotes can be re-run:

    python3 sim/serializer-output-phase/diagnose.py

Exit status is non-zero if the PDK or ngspice cannot be found, or a run
fails.
"""

from __future__ import annotations

import argparse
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
TEMPLATE = HERE / "serializer_output_phase.spice"
DUT = REPO_ROOT / "sim" / "dut" / "tmds_output_stage.spice"
WORK_ROOT = REPO_ROOT / "sim" / ".work" / "serializer-output-phase"

# The one corner: DR-0013's slow point at the 480p rate (spec/tmds-tx.md #1).
CORNER = "ss"
TEMP_C = 125.0
VDD = 2.97
RATE_MBPS = 270.0
TBIT_S = 1e-6 / RATE_MBPS

#: The pattern on the wire, bit 0 first: a 32-bit mix of long runs, isolated
#: pulses and alternating pairs. 27 bits are analysed (the first 5 let the
#: stage settle from its t = 0 state).
PATTERN = "11111000101001011100000111100011"
assert len(PATTERN) == 32
SKIP_BITS = 5

#: The clock-to-Q the launch styles put behind their edge. 1.5 ns stands in
#: for the slow-corner flip-flop with nothing after it, as issue #849's own
#: table did; the library's own figure is flow/serializer_rate_feasibility.py's.
TCQ_BENCH_S = 0.0
TCQ_RTL_S = 1.5e-9
TEDGE_D_S = 200e-12

#: Stimulus levels: the analog benches' own data and clock levels
#: (sim/cml-driver-eye-realmux), or rail-to-rail CMOS on both.
LEVELS = {
    "bench": {"vih_d": 0.85 * VDD, "vil_d": 0.55 * VDD, "vih_c": 0.60 * VDD, "vil_c": 0.30 * VDD},
    "cmos": {"vih_d": VDD, "vil_d": 0.0, "vih_c": VDD, "vil_c": 0.0},
}


def _launch_s(k: int, style: str) -> float | None:
    """When the word carrying bit `k` starts to move, or `None` if it never does.

    Bit `k` is on the wire over [k, k+1) x tbit; even bits ride D0 (clock
    high), odd bits D1 (clock low); the clock rises at even bit boundaries
    and falls at odd ones. A launch must precede the bit's own interval for
    the multiplexer to pass a settled word.
    """
    tcq = TCQ_BENCH_S if style == "bench-stagger" else TCQ_RTL_S
    if k == 0:
        return None
    if style == "same-edge" and k % 2 == 0:
        # D0 launched with the pair, on the rising edge that opens its own
        # high half.
        return k * TBIT_S + tcq
    # On the edge one bit earlier: the rising edge for D1, the falling edge
    # for D0 -- in both the bench's stagger and DR-0022's.
    return (k - 1) * TBIT_S + tcq


def _pwl(bits: dict[int, int], style: str, vih: float, vil: float) -> str:
    """One PWL source body for the word carrying `bits` ({bit index: value})."""
    points: list[tuple[float, float]] = []
    current = None
    for k in sorted(bits):
        level = vih if bits[k] else vil
        if current is None:
            points.append((0.0, level))
            current = level
            continue
        if level == current:
            continue
        t = _launch_s(k, style)
        assert t is not None
        points.append((t, current))
        points.append((t + TEDGE_D_S, level))
        current = level
    assert len(points) >= 2
    return " ".join(f"{t:.6e} {v:.6f}" for t, v in points)


def _find_ngspice() -> str:
    path = shutil.which("ngspice")
    if not path:
        raise RuntimeError("ngspice not found on PATH")
    return str(Path(path).absolute())


def run_case(case_dir: Path, ngspice: str, style: str, levels: str, pdk: Pdk) -> Path:
    """Write the deck for one case, run it once, return the wrdata path."""
    case_dir.mkdir(parents=True, exist_ok=True)
    (case_dir / ".spiceinit").write_text("\n".join(GF180_NGSPICE_INIT) + "\n")

    lv = LEVELS[levels]
    even = {k: int(c) for k, c in enumerate(PATTERN) if k % 2 == 0}
    odd = {k: int(c) for k, c in enumerate(PATTERN) if k % 2 == 1}
    data = {
        "d0p": _pwl(even, style, lv["vih_d"], lv["vil_d"]),
        "d0n": _pwl(even, style, lv["vil_d"], lv["vih_d"]),
        "d1p": _pwl(odd, style, lv["vih_d"], lv["vil_d"]),
        "d1n": _pwl(odd, style, lv["vil_d"], lv["vih_d"]),
    }
    n_bits = len(PATTERN)
    tstop = (n_bits + 1) * TBIT_S
    out_data = case_dir / "pad.dat"
    timing_notes = {
        "bench-stagger": (
            "D0 moves on the clock's falling edge, D1 on its rising edge -- the "
            "half-period stagger the analog benches drive."
        ),
        "same-edge": (
            "Both words move a clock-to-Q after the rising edge, as the serializer "
            "launched them before DR-0022: D0 moves inside its own high half."
        ),
        "rtl-stagger": (
            "DR-0022: D1 a clock-to-Q after the rising edge, D0 a clock-to-Q after "
            "the falling edge, so each settles before the half-period that selects it."
        ),
    }
    fields = {
        "case": f"{style}/{levels}",
        "temp_c": f"{TEMP_C:g}",
        "vdd": f"{VDD:g}",
        "rate_mbps": f"{RATE_MBPS:g}",
        "tbit_ps": f"{TBIT_S * 1e12:.1f}",
        "pdk_variant": pdk.variant,
        "pdk_version": pdk.version,
        "timing_note": timing_notes[style],
        "levels_note": (
            "the analog benches' own (data 0.85/0.55 x vdd, clock 0.60/0.30 x vdd)"
            if levels == "bench"
            else "rail-to-rail complementary data and clock"
        ),
        "design_include": pdk.design_include,
        "lib_lines": "\n".join(f'.lib "{pdk.model_lib}" {s}' for s in CORNERS[CORNER].sections),
        "vih_d": f"{lv['vih_d']:.6f}",
        "vil_d": f"{lv['vil_d']:.6f}",
        "vih_c": f"{lv['vih_c']:.6f}",
        "vil_c": f"{lv['vil_c']:.6f}",
        "dut": DUT,
        "d0p": data["d0p"],
        "d0n": data["d0n"],
        "d1p": data["d1p"],
        "d1n": data["d1n"],
        "tstep_s": "10e-12",
        "tmax_s": "20e-12",
        "tstop_s": f"{tstop:.6e}",
        "out_data": out_data,
    }
    deck = case_dir / "deck.spice"
    text = TEMPLATE.read_text()
    for key, value in fields.items():
        text = text.replace(f"@@{key}@@", str(value))
    assert "@@" not in text, "unfilled placeholder in the deck template"
    deck.write_text(text)
    # A trace left by an earlier run must not stand in for this one.
    out_data.unlink(missing_ok=True)

    log = case_dir / "ngspice.log"
    with log.open("w") as handle:
        proc = subprocess.run(
            [ngspice, "-b", "deck.spice"],
            cwd=case_dir,
            stdout=handle,
            stderr=subprocess.STDOUT,
            check=False,
        )
    text = log.read_text()
    if proc.returncode != 0 or "there aren't any circuits" in text.lower() or not out_data.exists():
        tail = "\n".join(text.splitlines()[-15:])
        raise RuntimeError(f"ngspice failed for {style}/{levels} (exit {proc.returncode}):\n{tail}")
    return out_data


@dataclass(frozen=True)
class PadResult:
    """What the pad differential did over the analysed bits."""

    crossings: int
    ideal_crossings: int
    displacement_ui: float
    shortest_pulse_ui: float
    swing_v: float


def analyse_pad(wrdata: Path) -> PadResult:
    """Zero crossings, edge displacement and shortest pulse at the pad."""
    times: list[float] = []
    vd: list[float] = []
    with wrdata.open() as handle:
        for line in handle:
            parts = line.split()
            if len(parts) < 2:
                continue
            times.append(float(parts[0]))
            vd.append(float(parts[1]))

    t_a = SKIP_BITS * TBIT_S
    t_b = len(PATTERN) * TBIT_S
    # An interrupted transient still exits 0 and writes what it reached.
    if not times or times[0] > t_a or times[-1] < t_b:
        span = f"{times[0] * 1e9:.3f} to {times[-1] * 1e9:.3f} ns" if times else "empty"
        raise RuntimeError(
            f"incomplete trace {wrdata}: {span}, need {t_a * 1e9:.3f} to {t_b * 1e9:.3f} ns"
        )
    lo = min(v for v, t in zip(vd, times) if t_a <= t < t_b)
    hi = max(v for v, t in zip(vd, times) if t_a <= t < t_b)
    threshold = 0.5 * (lo + hi)

    crossings: list[float] = []
    for i in range(1, len(times)):
        if times[i] < t_a or times[i - 1] >= t_b:
            continue
        a, b = vd[i - 1] - threshold, vd[i] - threshold
        if a == 0.0:
            continue
        if (a < 0.0) != (b < 0.0):
            frac = -a / (b - a)
            crossings.append(times[i - 1] + frac * (times[i] - times[i - 1]))

    ideal = [
        k * TBIT_S
        for k in range(SKIP_BITS, len(PATTERN))
        if PATTERN[k] != PATTERN[k - 1]
    ]
    displacements = []
    for t in crossings:
        nearest = min(ideal, key=lambda b: abs(b - t))
        d = (t - nearest) / TBIT_S
        if abs(d) < 0.5:
            displacements.append(d)
    disp_pp = (max(displacements) - min(displacements)) if displacements else 0.0
    pulses = [(b - a) / TBIT_S for a, b in zip(crossings, crossings[1:])]
    return PadResult(
        crossings=len(crossings),
        ideal_crossings=len(ideal),
        displacement_ui=disp_pp,
        shortest_pulse_ui=min(pulses) if pulses else float("nan"),
        swing_v=hi - lo,
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__.split("\n\n")[0],
        epilog="Runs one ngspice -b per case, sequentially, under the git-ignored "
        f"{WORK_ROOT.relative_to(REPO_ROOT)}/.",
    )
    parser.add_argument(
        "--styles",
        nargs="+",
        default=["bench-stagger", "same-edge", "rtl-stagger"],
        choices=["bench-stagger", "same-edge", "rtl-stagger"],
    )
    parser.add_argument("--levels", nargs="+", default=["bench", "cmos"], choices=sorted(LEVELS))
    args = parser.parse_args()

    try:
        pdk = find_pdk()
    except (PdkConfigError, PdkNotFound) as exc:
        print(str(exc), file=sys.stderr)
        return 3
    if not DUT.exists():
        print(f"ERROR: {DUT} not found", file=sys.stderr)
        return 3
    try:
        ngspice = _find_ngspice()
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 3

    rows: list[tuple[str, str, PadResult]] = []
    try:
        for levels in args.levels:
            for style in args.styles:
                case_dir = WORK_ROOT / f"{style}-{levels}"
                trace = run_case(case_dir, ngspice, style, levels, pdk)
                rows.append((style, levels, analyse_pad(trace)))
    except (RuntimeError, AssertionError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    print(
        f"Serializer output phase at the pad -- {CORNER}, {TEMP_C:g} C, {VDD:g} V, "
        f"{RATE_MBPS:g} Mbps (UI = {TBIT_S * 1e12:.1f} ps); {pdk.variant} "
        f"(open_pdks {pdk.version[:8]}); real tmds_final_mux + cml_driver, "
        "50 ohm and 1 pF per pad"
    )
    print(f"pattern (bit 0 first): {PATTERN}; bits {SKIP_BITS}..{len(PATTERN) - 1} analysed")
    print(f"clock-to-Q behind each launch: bench 0 ps, RTL styles {TCQ_RTL_S * 1e12:.0f} ps")
    print()
    print("| Launch style | Levels | Pad zero crossings | Edge displacement, p-p | Shortest pulse |")
    print("| --- | --- | ---: | ---: | ---: |")
    for style, levels, r in rows:
        print(
            f"| {style} | {levels} | {r.crossings} (ideal {r.ideal_crossings}) "
            f"| {r.displacement_ui:.3f} UI | {r.shortest_pulse_ui:.2f} UI |"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
