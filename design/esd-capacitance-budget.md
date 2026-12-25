# ESD clamp sizing vs. the DR-0005/DR-0011 capacitance budget — a measurement study

Status: measurement study, originally for issue #12 (2026-08-14 operator
ruling on that issue), **redesigned and re-measured for issue #87**
(2026-08-19) against DR-0011's ratified pad/ESD strategy. **Not a decision
record and makes no change to `spec/`.** Per the original operator
guardrail (still honoured here — issue #87's own guardrails restate it: "no
spec edits"), this document reports whatever the real, measured numbers say
and does not revise DR-0005/DR-0011 to make them work; it happens that,
once a real-size pad and a real DR-0011-ratified diode clamp are actually
drawn and measured (Sec.9), the numbers close the budget on their own —
that is a measurement result, not a relaxation. **For the pad with both
clamp legs across the HBM-sizing window, read Sec.10.5b**, which supersedes
Sec.9.5's and Sec.10.3's window verdicts for that pad (issue #850).

**2026-08-19 (issue #87) headline correction, read this first**: Sec.4b's
original "realistic 25×25 µm pad" figure below — reported as **6.36–7.13
pF**, driving the document's original **7.95 pF** total and its "no
intersection" verdict — carried a **units-label error**: the arithmetic
itself (in `aF`, the PDK tech file's own native unit) was correct, but its
final line divided by 1,000 (`aF`→`fF`) and then wrote the answer as
**`pF`** instead of `fF`, overstating every headline figure in Sec.4b/5 by
**exactly 1000×**. **Sec.9.1** below shows the correct arithmetic and an
independent, real `klt extract --parasitics` measurement against an
actually-drawn 25×25 µm Metal5 pad (not available when this document was
first written) that confirms the corrected value to within 0.02%: the real
figure is **6.36–7.13 fF** (0.00636–0.00713 pF), not pF — roughly three
orders of magnitude *under* the 2 pF budget, not 3.2–3.6× over it. Sections
0–8 below are preserved verbatim as the historical record of that
measurement study and its (mistaken) conclusion; they are superseded by
Sec.9's correction and redesign, not deleted, per this directory's
evidentiary conventions. **Sec.9 is this document's current, authoritative
verdict** — read it for the issue #87 redesign result.

## 0. What this document answers, and what it does not

DR-0005 (`spec/tmds-tx.md`) sets two targets and explicitly declines to
show they are simultaneously achievable:

- **ESD**: HBM ≥ 2 kV (JEDEC JS-001), CDM ≥ 500 V (JEDEC JS-002).
- **Pad capacitance**: ≤ 2 pF per data/clock pad, *"ESD diodes + pad
  parasitic combined"*.

The 2026-08-14 operator ruling on issue #12 narrows the original four-part
architect proposal to exactly this: size the ESD clamp **that is actually
drawn** on the real pad cell from issue #2
(`layout/gds/gf180_tmds_pad_min.gds`) against the HBM/CDM targets, measure
the resulting pad-node capacitance (clamp + real Metal5 pad) against the
2 pF budget, and report a verdict. The clamp on that cell is a
grounded-gate NMOS (GGNMOS), not the diode primitives DR-0005's original
text named — `spec/pad-ring-esd-survey.md` §4 explains why (`klt`'s
gf180mcu extraction deck has no diode device class,
[2AMLogic/klayout-tools#541](https://github.com/2AMLogic/klayout-tools/issues/541)),
and the operator ruling settles the device-family question directly from
the real, already-built cell rather than waiting on a separate
decision-record issue.

**Out of scope here** (per the ruling): a `gf180mcuC`-vs-`gf180mcuD` metal-
stack comparison curve, a formally uncertainty-budgeted pad-parasitic
estimate, and redesigning the clamp device family. This document does not
attempt any of those.

**Verdict, up front** (derived in §5): the ESD side of the budget is easy
to satisfy — a clamp sized generously past JEDEC JS-001's 2 kV target costs
well under 1 pF at every PVT corner measured. The budget is not closed by
the clamp. It is closed, decisively, by the **pad's own parasitic
capacitance once any realistic bond-pad size is used** — a plain Metal5
plate at the PDK's own established 25×25 µm bond-pad-opening size already
costs 6.4–7.1 pF, more than three times the entire 2 pF budget, before any
clamp capacitance is added. Under the literal as-drawn pad geometry (a
0.62×1.00 µm via-landing square, not a real bond pad — `spec/pad-ring-esd-
survey.md` §4 flags this explicitly), the two targets *do* coexist with
large margin. **The honest, realistic-pad-size reading is a "no
intersection" result, and per the guardrail it is reported here rather
than used to revise DR-0005.**

> **Superseded 2026-08-19 (issue #87) — this verdict was a units-label bug,
> not a real result.** "6.4–7.1 pF" above should read "6.4–7.1 **fF**"; see
> the header correction and Sec.9.1 for the arithmetic and an independent
> real-tool measurement confirming it. The realistic-pad-size reading is,
> correctly measured, a **large-margin PASS**, not a "no intersection" —
> Sec.9 is the current verdict.

## 1. Establishing the simulatable device (blocking step, per the issue)

### 1a. Sizing interpretation

The real pad cell's clamp is drawn at `L=0.4U W=2U`
(`layout/gds/gf180_tmds_pad_min.spice`, `layout/lvs/gf180_tmds_pad_min.ref.spice`)
— below the PDK's own `ESD.pl` rule, a 0.8 µm minimum gate length for a
"5V/6V gate NMOS" ESD device (`spec/pad-ring-esd-survey.md` §2, citing
`libs.tech/klayout/tech/drc/rule_decks/esd.drc`). The cell also draws no
`Dualgate` implant layer at all (`layout/scripts/gen_pad_min.py` only
touches `Comp`/`Poly2`/`Nplus`/`Contact`/`Metal1-5`) — i.e. as drawn today
it is a plain 3.3 V-core-device-scaled NMOS wired as a GGNMOS, not a real
5V/6V ESD-implant device at all. `ESD.pl` strictly speaking governs the
latter, not the former.

**Interpretation used here**: re-size the clamp freely (both `W` and `L`),
keeping its topology (drain=`PAD`, gate=source=body=`VSS`) and its device
family (3.3 V core NMOS — see §1b for why no 5/6V-implant alternative is
available), but **grow `L` to the `ESD.pl` floor (0.8 µm)** as the closest
available PDK guidance for an ESD-role NMOS gate length, even though this
device does not carry the ESD-implant layer that rule technically
addresses. This is the more conservative of the two readings the issue's
curated body offered (either is acceptable) — it does not just accept the
under-`ESD.pl` `L=0.4 µm` as-drawn value for the sizing exercise. Every
device swept in this study (§3) other than the literal as-drawn baseline
uses `L=0.8 µm` for this reason.

### 1b. Model-card mapping

`layout/gds/gf180_tmds_pad_min.spice`'s extracted netlist and
`layout/lvs/gf180_tmds_pad_min.ref.spice`'s LVS reference both call the
device model `nfet` — `klt`'s internal LVS device-class label, not a
citable ngspice model card.

**Mapping used here: `nfet` → `nfet_03v3`**
(`libs.tech/ngspice/sm141064.ngspice:47042`, the PDK's 3.3 V core NMOS
subcircuit). Rationale:

- The cell as drawn carries no `Dualgate` layer (§1a), so electrically it
  is built from 3.3 V core-device layers, not the PDK's 5V/6V devices
  (`nfet_05v0`/`nfet_06v0`, `sm141064.ngspice:47099`/`:47125`) — mapping it
  to the 3.3 V model is the mapping that matches what is actually drawn,
  not an arbitrary default.
- `design/netlist/cml_driver.spice` (issue #11) already uses `nfet_03v3` at
  a comparable `L` scale for this block's other custom silicon, so this is
  a reused mapping decision, not a new one.
- The PDK ships **no** dedicated ESD-implant/ESD-clamp SPICE model at all —
  confirmed by grepping `sm141064.ngspice` for `esd`/`ggnmos`/`clamp`/
  `snapback`/`trigger`: zero matches. There is no more-specific citable
  model to prefer over `nfet_03v3` even if the sizing interpretation in
  §1a had gone the other way.

This mapping decision, and the `ESD.pl`-floor gate length from §1a, are
what every simulated result in §3 is measured against — stated and sourced
before any sweep result, per the issue's blocking-step requirement.

## 2. ESD sizing, honestly bounded (design-margin estimate, not qualification)

**This section is a design-margin estimate, not an ESD qualification.**
This repo has no tester and no parts; `measurements/` stays empty by
design until tape-out, per CLAUDE.md and the issue's own framing. Every
number below is either cited to a file/line in the installed PDK or
explicitly marked as drawn from general ESD-design literature, not the
PDK.

### 2a. What the PDK's own sources say (and are silent on)

- `libs.tech/klayout/tech/drc/rule_decks/esd.drc`'s `ESD.*` rules
  (`spec/pad-ring-esd-survey.md` §2) are real, checkable geometry rules for
  an ESD-implant-based device (minimum implant width/area, gate length,
  overlaps) — but say nothing about failure current, breakdown voltage, or
  snapback/trigger behavior.
- `libs.tech/ngspice/sm141064.ngspice` (the PDK's ngspice model library)
  has zero ESD-specific device models or parameters (§1b). Its BSIM4
  `nfet_03v3` model cards do carry a gate-oxide thickness
  (`toxe=8e-9` m, `sm141064.ngspice:795` in the `nfet_03v3.0` bin) usable
  for an order-of-magnitude gate-oxide-rupture estimate (§2c), but no
  drain-junction avalanche/secondary-breakdown current-density data, no
  TLP (transmission-line-pulse) I-V data, and no parasitic-BJT
  snapback/holding-voltage parameters — all of which a real GGNMOS ESD
  sizing exercise needs and which this PDK does not provide.
- **The PDK source is silent on ESD device failure behavior.** This
  extends explicitly to the GGNMOS clamp actually in use, per this issue's
  plan.

### 2b. HBM sizing (quantitative, current-density-based)

**Network**: JEDEC JS-001 human-body-model network — 100 pF charged to the
target voltage, discharged through a 1500 Ω series resistor into the DUT.
**Not sourced from the gf180mcu PDK** (which defines no ESD test networks
at all) — this is the JEDEC JS-001 standard's own fixed network, external
to this PDK.

**Peak current** (first-order estimate): `I_pk = V_HBM / R = 2000 V /
1500 Ω = 1.333 A`. This is the standard textbook first-order estimate
(peak of the idealized double-exponential HBM discharge waveform); a real
tester's waveform typically peaks somewhat below `V/R` because of finite
rise time, so `V/R` is the more conservative (larger, hence larger
required clamp width) of the two figures a first-order analysis would
produce.

**Failure threshold / current density**: the gf180mcu PDK is silent on
this (§2a). **Explicitly unsourced from the PDK**: this document adopts a
commonly cited range from general ESD-design literature for a salicided-
drain grounded-gate NMOS *without* a dedicated ESD implant — roughly
**2–6 mA/µm of drain width** HBM failure-current density (a range
frequently cited in ESD-design references such as Amerasekera & Duvvury,
*ESD in Silicon Integrated Circuits*, and Voldman, *ESD: Circuits and
Devices*; no specific edition/page is cited here because this document has
no access to page-level citation and is deliberately marking this as an
external, not-PDK-sourced assumption rather than presenting it as if it
had one). The clamp as drawn carries no ESD implant (§1a), so the
lower-robustness end of this range (without the ESD-implant improvement a
real `ESD.*`-compliant device would add) is the more defensible one to
design against.

**Required width**: `W = I_pk / density`:

| Assumed density | Required total width `W` |
|---|---|
| 6 mA/µm (favorable end) | 222 µm |
| 3 mA/µm (mid-range) | 444 µm |
| 2 mA/µm (conservative end) | 667 µm |

§3 simulates capacitance at 222 µm and 444 µm directly and reports 667 µm
by linear extrapolation (the simulated curve is effectively linear in
width — see §3c) rather than re-running the matrix a third time.

### 2c. Secondary constraint: clamping voltage (qualitative)

A complete first-order sizing also has to check that the clamp's *on-state
voltage drop* during the 1.33 A HBM pulse keeps the pad below the
breakdown voltage of whatever it protects (here: the gate oxide of any
other device tied to the same pad net). This requires the clamp's
on-resistance/holding-voltage during ESD conduction (parasitic-BJT
snapback behavior) — data this PDK does not provide (§2a). As an
order-of-magnitude cross-check only: `nfet_03v3`'s own `toxe=8 nm` gate
oxide, combined with a commonly cited SiO2 breakdown field of roughly
8–10 MV/cm (**general dielectric-breakdown literature, not the gf180mcu
PDK**), implies a rupture voltage on the order of 6.4–8 V for a directly
stressed gate — comfortably above a well-sized GGNMOS's typical few-volt
snapback holding voltage, but this document cannot verify the actual
clamping voltage without on-resistance/holding-voltage data the PDK does
not supply. **Marked explicitly as an unverified design-margin note, not a
result.**

### 2d. CDM — a turn-on/di-dt requirement, not a second peak-current number

Per the issue's plan, CDM 500 V (JEDEC JS-002) is treated as a different
kind of problem: a fast (sub-nanosecond), package- and tester-dependent
discharge that stresses the clamp's **turn-on speed** (how fast the
parasitic-BJT snapback triggers) far more than its average current
handling. A GGNMOS's CDM robustness is governed by trigger voltage and
turn-on delay, which require either TLP characterization or mixed-mode
TCAD data — neither of which the open gf180mcu PDK provides (§2a: zero
snapback/trigger parameters in `sm141064.ngspice`; no `ESD.*` electrical
data, only geometry rules, in the DRC deck). **This document reports no
CDM-driven width number.** "The source is silent" is the finding here,
exactly as the issue's plan anticipated as a legitimate outcome.

## 3. Clamp capacitance vs. size, at 0 V and at the TMDS operating bias, full PVT

### 3a. Testbench

`sim/esd-clamp-cv/testbench/esd_clamp_cv.spice` (manifest:
`sim/esd-clamp-cv/testbench/tb.json`). Twelve independent branches — six
device sizes × two DC bias states — each its own AC voltage source driving
its own `nfet_03v3` instance (drain=probed node, gate=source=body=`VSS`),
so one ngspice invocation per PVT point measures the whole curve with no
cross-loading between branches.

**Devices simulated**:

| Label | `L` | Total `W` | `nf` (finger count) | Note |
|---|---|---|---|---|
| `base` | 0.4 µm | 2 µm | 1 | as-drawn today, verbatim `AS`/`AD`/`PS`/`PD` from `layout/lvs/gf180_tmds_pad_min.ref.spice` |
| `w2` | 0.8 µm | 2 µm | 1 | `ESD.pl`-floor `L`, as-drawn `W` |
| `w20` | 0.8 µm | 20 µm | 10 | |
| `w100` | 0.8 µm | 100 µm | 50 | |
| `w222` | 0.8 µm | 222 µm | 111 | 6 mA/µm HBM-density estimate (§2b) |
| `w444` | 0.8 µm | 444 µm | 222 | 3 mA/µm HBM-density estimate (§2b) |

Every device's per-finger width is held at 2 µm (matching the drawn cell)
so every device sits in the same BSIM4 model bin (`nfet_03v3.9`, `L`
∈[0.5,1.2) µm × `W` ∈[1.2,10) µm, `sm141064.ngspice`) across the whole
sweep — this avoids a bin-boundary discontinuity artifact in the curve and
keeps every finger inside the model's own characterized width range
(`wmax`=100 µm per bin; a naive single-finger `W=444 µm` instance is
outside every bin and ngspice refuses to resolve a model for it — confirmed
directly by trying it before adopting the multi-finger form).
`AS`/`AD`/`PS`/`PD` scale linearly with total width from the drawn cell's
own per-µm source/drain diffusion depth (1 µm): `AS=AD=W×1µm`,
`PS=PD=2×(W+1µm)` — i.e. total diffusion area/perimeter as one equivalent
non-fingered strip, not a specific real many-finger layout (a real
interdigitated layout could read higher or lower than this depending on
how much source/drain diffusion adjacent fingers share — this is a
reasonable first-order estimate, not a layout deliverable, and is not
claimed to be a bound in either direction).

**Bias**: `DC=0` is the "easy to quote" reference point on every device.
`DC='vdd_val'` reuses the harness's own supply-tolerance PVT axis
(2.97/3.30/3.63 V) as the TMDS operating-bias proxy. This is a direct,
sourced choice, not an arbitrary stand-in: DR-0006 (`spec/tmds-tx.md`)
already establishes that this driver's DC-coupled, open-drain-to-`AVCC`
topology makes the pad's common-mode voltage track the supply rail at
approximately 1:1 (confirmed directly against `design/cml-driver-
sizing.md` §8 and `sim/cml-driver-eye/records/20260810-041436-a2c358b.md`'s
own `vcm_avcclo`/`vcm_avcchi` columns) — so sweeping `vdd_val` across the
mandated ±10 % supply corners *is* sweeping the pad's real operating bias
across its DR-0006-ratified 2.711–3.384 V envelope (which itself brackets
DR-0002's nominal 2.8–3.3 V window), at every PVT point, using the same
grid axis the harness already runs for every other record.

**Extraction method**: small-signal AC analysis, single point at 100 MHz
(`ac lin 1 100meg 100meg`), `C = |Im(I)| / (2π·f·1V)` from each branch's
1 V AC probe current. 100 MHz is far below any intrinsic RC pole of these
devices — `klt`'s own extracted parasitic resistance for the drawn cell's
`PAD` net is 0.145 Ω (§4a), and even the largest simulated capacitance
(≈0.93 pF) against gate/diffusion resistances of order tens of ohms
implies a pole in the multi-GHz range, so the measured value is the
device's incremental capacitance, not a frequency-dependent artifact.

### 3b. Results (full PVT matrix)

Record: `sim/esd-clamp-cv/records/20260814-193222-dd48630.md`. Corner
matrix: process ∈ {tt, ff, ss, fs, sf} (the `mos` corner set — same subset
choice `sim/cml-driver-eye`'s record for issue #11 already used as its
"full PVT matrix" reading; see that record's own "Corner matrix run"
field) × temperature ∈ {−40, 27, 125} °C × supply ∈ {2.97, 3.30, 3.63} V —
45 points, 45/45 `ok`. All twelve measurements at every corner in the
record; summarized here:

| Device | 0 V, min–max (binding corner) | Operating bias, min–max (binding corner) |
|---|---|---|
| `base` (as-drawn) | 3.856–4.544 fF (min `ff_-40c`, max `ss_125c`) | 2.416–2.748 fF (min `ff_-40c_3.63v`, max `ss_125c_2.97v`) |
| `w2` | 3.856–4.540 fF | 2.416–2.748 fF |
| `w20` | 35.85–42.41 fF | 21.87–24.92 fF |
| `w100` | 178.1–210.7 fF | 108.4–123.4 fF |
| `w222` | 394.9–467.4 fF | 240.2–273.7 fF |
| `w444` | 789.6–934.4 fF | 480.2–547.1 fF |

**Binding corner (worst-case, i.e. largest capacitance) across every
device and both bias points: `ss` process, 125 °C, 2.97 V supply**
(`ss_125c_2.97v`) — slow/high-temperature widens junction capacitance, and
the lowest supply corner minimizes the operating-bias device's reverse
bias, both pushing capacitance up together. This is the single corner-id
this document cites for every "worst-case" number below.

**Which bias point the budget is graded on, and why**: the operating-bias
number, not the 0 V number. DR-0005's 2 pF budget exists *"to preserve
742.5 Mbps eye margin"* — i.e. it is a constraint on the capacitance the
driver's edges see while driving data, which is the pad sitting near its
DR-0006 operating common-mode point, not near 0 V. 0 V would only be
physically relevant to an actual ESD strike transient, a completely
separate regime this document does not model (§2). Every "the clamp costs
X pF" figure in §5's verdict uses the operating-bias, `ss_125c_2.97v`
column.

### 3c. Linear extrapolation to the 2 mA/µm (667 µm) HBM case

The curve above is effectively linear in total width (junction area,
perimeter, and gate overlap all scale linearly with a fixed per-finger
geometry replicated `nf` times) — confirmed directly: `w444`'s
operating-bias worst-case value (547.1 fF) is `444/222 = 2.0×` `w222`'s
(273.7 fF) to within 0.03 %. Linearly extrapolating `w444`'s worst-case
values by `667/444 = 1.502×`:

- 0 V, worst case: 934.4 fF × 1.502 ≈ **1.404 pF** (extrapolated, not simulated).
- Operating bias, worst case: 547.1 fF × 1.502 ≈ **0.822 pF** (extrapolated, not simulated).

Both remain under the entire 2 pF budget on their own, at the most
pessimistic HBM-density assumption in §2b's range.

## 4. Pad parasitic capacitance

DR-0005's 2 pF budget is *"ESD diodes + pad parasitic combined"* — §3
covers the clamp; this section covers the Metal5 pad itself, separately.

### 4a. Literal drawn geometry — `klt`-extracted (not an analytic estimate)

**Correction to the issue's own inherited framing**: the original
architect proposal text (preserved at the bottom of issue #12) states
*"Parasitic extraction is not available in the toolchain today"* and
`spec/pad-ring-esd-survey.md` §7/§8 (written for issue #2) likewise
describes no such capability. **That is no longer accurate against the
installed `klt` 0.2.0** — `klt extract --parasitics` (added by
`2AMLogic/klayout-tools#217`, closed 2026-08-01, before this issue's own
2026-08-14 curation pass) exists and works against this exact cell:

```
$ klt extract --deck gf180mcu --parasitics --pdk gf180mcuD \
    layout/gds/gf180_tmds_pad_min.gds --format json
...
"parasitics": {
  "nets": [
    {"net": "PAD", "resistance_ohm": 0.1452, "capacitance_ff": 0.146356},
    {"net": "VSS", "resistance_ohm": 43.466, "capacitance_ff": 0.534782}
  ]
}
```

**The real, `klt`-extracted `PAD`-net parasitic capacitance of the literal
as-drawn cell is 0.146 fF (0.000146 pF)** — negligible against the 2 pF
budget, five orders of magnitude below it, regardless of process corner.
This is a first-order lumped estimate (`klt`'s own curated sheet-
resistance/capacitance table), not a full field solve, but it is a real
tool-measured number against the real drawn geometry, not the analytic
estimate the issue anticipated might be necessary. `spec/pad-ring-esd-
survey.md` §4 is explicit that this shape — `0.62×1.00 µm`, the via-landing
square only — is *"sized generously above every rule `klt`'s gf180mcu deck
checks... not proving area efficiency"* and is **not a real bond-pad
footprint**; that caveat is restated here in full per the issue's explicit
instruction not to report this number without it.

**Cross-check**: computing the same quantity by hand from the PDK's own
`libs.tech/magic/gf180mcuD.tech` `defaultareacap`/`defaultperimeter`
coefficients for Metal1 (the layer dominating this tiny via-stack's
capacitance to substrate, being the closest layer: nominal corner
`29.304 aF/µm²` area, `39.431 aF/µm` perimeter — file citation, "taken
directly from the source document PDS_035_03, in units of aF/um^2 for area
caps and aF/um for perimeter and sidewall caps" per that file's own header
comment at line 3175) against the drawn `0.62×1.00 µm` footprint:
`0.62×1.00×29.304 + 2×(0.62+1.00)×39.431 ≈ 18.2 + 127.8 = 146.0 aF` —
**0.146 fF, matching the `klt`-extracted value to within 0.3 %.** This
agreement is a real, independent cross-validation of both methods, and is
why §4b below reuses the same magic-tech-file coefficients (rather than a
fresh, unvalidated method) for the case `klt` cannot extract directly.

### 4b. Realistic bond-pad-sized assumption — analytic (PDK-cited coefficients)

`klt` can only extract capacitance from geometry that is actually drawn;
`gf180_tmds_pad_min.gds` draws only the tiny via-landing square, not a real
bond pad, so there is no larger real-pad geometry to run `klt` against
without drawing new layout (out of scope for this measurement-only issue —
see the issue's explicit exclusion of "a separate, formally-uncertainty-
budgeted analytic estimate," which this is not: it is a single,
PDK-cited coefficient lookup against one stated, precedented area, not a
new uncertainty model).

**Area assumption**: 25×25 µm² — the gf180mcu_fd_io I/O library's own
established bond-pad opening size (`spec/pad-ring-esd-survey.md` §1, citing
`libs.ref/gf180mcu_fd_io/lef/gf180mcu_fd_io__bi_t.lef`'s `PAD` pin: `RECT
25.000 20.000 50.000 45.000`). This is explicitly the **stated realistic
bond-pad-sized assumption** option the issue's curated body names as
acceptable (as an alternative to the literal drawn shape), cited directly
to the PDK's own shipped library rather than invented.

**Method**: the same `defaultareacap`/`defaultperimeter` Metal5
coefficients validated in §4a, applied to a 25×25 µm² (625 µm² area,
100 µm perimeter) Metal5-only plate — a **lower bound** for a real bond
pad, since the PDK's own reference bond-pad structure
(`Bondpad_5LM`, `spec/pad-ring-esd-survey.md` §1) is a redundant
Metal1-through-Metal5 via lattice, not a Metal5-only plate; the lower
metals in a real structure sit much closer to substrate (Metal1's own
area-cap coefficient is over 5× Metal5's, per §4a) and would only add
capacitance, not remove it. **Explicitly marked analytic, not extracted**,
per `libs.tech/magic/gf180mcuD.tech`'s three named process corners:

| Corner (`gf180mcuD.tech` block) | Metal5 area coeff. | Metal5 perimeter coeff. | 25×25 µm² pad capacitance |
|---|---|---|---|
| Minimum (`hrlc`/`lrlc`) | 5.414 aF/µm² | 29.752 aF/µm | 625×5.414 + 100×29.752 = 6358.95 aF ≈ **6.36 pF** |
| Nominal | 5.798 aF/µm² | 30.386 aF/µm | 625×5.798 + 100×30.386 = 6662.9 aF ≈ **6.66 pF** |
| Maximum (`hrhc`/`lrhc`) | 6.240 aF/µm² | 32.259 aF/µm | 625×6.240 + 100×32.259 = 7125.9 aF ≈ **7.13 pF** |

**A realistic 25×25 µm bond pad on Metal5 alone costs 6.4–7.1 pF** —
**3.2–3.6× the entire 2 pF DR-0005 budget, before adding any clamp
capacitance at all**, and this is a lower bound against the PDK's own
reference multi-layer bond-pad structure.

> **Correction, 2026-08-19 (issue #87): units-label error, not a real
> result.** Every number in the table and the paragraph above is
> mislabelled by exactly 1000×. The arithmetic is right *in `aF`* — e.g.
> "625×5.798 + 100×30.386 = 6662.9 aF" is correct — but the line then
> divides by 1,000 (the correct `aF`→`fF` step) and writes the result as
> **`pF`**. `6662.9 aF ÷ 1000 = 6.6629 **fF**` (0.0066629 pF), not "6.66
> pF". The same slip repeats for all three corners and for the "6.4–7.1
> pF"/"3.2–3.6×" summary above: it should read **6.4–7.1 fF**, roughly
> **300×  *under*** the 2 pF budget, not 3.2–3.6× over it. Confirmed two
> independent ways in Sec.9.1: by re-deriving the same `aF`→`fF` arithmetic
> `klt` used correctly one paragraph earlier in Sec.4a's own cross-check
> (which this table's final line failed to copy), and by an actual
> `klt extract --parasitics` run against a real, drawn 25×25 µm Metal5
> square (not available to draw against when this section was first
> written, since no realistic-size pad geometry existed yet) —
> `6.66235 fF`, matching the corrected nominal-corner hand figure to
> 0.02%.

## 5. Budget split and verdict

Total pad-node capacitance = clamp (§3, operating-bias-graded,
`ss_125c_2.97v` binding corner) + pad parasitic (§4).

Clamp figures below span the §2b HBM-sizing window (222–667 µm total
width, i.e. the 6/3/2 mA/µm density range), operating-bias-graded,
`ss_125c_2.97v` binding corner throughout: **0.240 pF** (222 µm, best-case
corner low end) up to **0.822 pF** (667 µm extrapolated, worst-case corner
high end). The as-drawn `base` device (2 µm, which does not come close to
meeting HBM ≥ 2 kV — that is the entire reason to grow it) costs an
even smaller 0.00242–0.00275 pF and is not part of the sizing window.

| Pad-area reading | Clamp (§3, 222–667 µm HBM window) | Pad parasitic (§4) | Total (worst case) | vs. 2 pF budget |
|---|---|---|---|---|
| Literal drawn (0.62×1.00 µm) | 0.240–0.822 pF | 0.000146 pF | 0.822 pF | **Fits, large margin (1.18 pF headroom, 59 %)** |
| Realistic bond pad (25×25 µm) | 0.240–0.822 pF | 6.36–7.13 pF | 7.95 pF | **Fails by 5.95 pF (4.0× over budget)** |

**Verdict: the ESD and capacitance targets do not coexist under any
realistic bond-pad size, and this document reports that shortfall rather
than revising DR-0005, per the operator's guardrail.**

The two readings above are both computed honestly and both cited; they
disagree by roughly four orders of magnitude in the pad term because the
literal drawn geometry is not a real bond pad (§4a explicitly restates this
caveat) and the realistic reading is. Per the issue's own framing, *"a
positive result obtained by... measuring the pad's literal 0.62×1.00 µm
via-landing shape as if it were a real bond pad, is not"* a valid outcome
— so the literal-geometry row is reported for completeness and cross-
validation, but the **graded, honest verdict is the realistic-bond-pad
row: no intersection.**

This is a materially different finding than DR-0005's original framing
anticipated. DR-0005 frames the tension as *"larger ESD diodes buy more
HBM/CDM margin at the cost of capacitance that closes the eye"* — i.e. a
clamp-sizing trade-off. §3 shows the clamp side of that trade-off is not
actually tight: even the most conservative HBM-density assumption in this
document's range costs under 0.85 pF, leaving over 1 pF of the 2 pF budget
unused by the clamp alone. **The budget is closed by the pad's own
parasitic capacitance, not by clamp sizing** — a different problem than
the one DR-0005 poses, and one this document recommends the operator weigh
directly: DR-0005's ≤2 pF figure may need to be revisited against what a
real bond pad actually costs, independent of any ESD-clamp trade-off,
rather than as a clamp-vs-capacitance trade-off. That recommendation is
offered here as input; per the guardrail, this document does not act on it.

> **Correction, 2026-08-19 (issue #87): the "Fails by 5.95 pF" row above
> inherits Sec.4b's units-label bug.** With the pad-parasitic term corrected
> to fF (Sec.4b's callout, Sec.9.1), the realistic-bond-pad row's total is
> **0.240–0.822 pF** (dominated entirely by the clamp; the pad-parasitic
> term, 0.0000064–0.0000071 pF, is negligible against it) — comfortably
> *inside* the 2 pF budget, with 1.18–1.76 pF of headroom (59–88%), not a
> "no intersection". The two DR-0005 targets *do* coexist at a realistic
> pad size, on this GGNMOS clamp's own already-real, already-PVT-swept
> numbers (Sec.3) — no clamp resizing or GGNMOS-vs-diode substitution
> needed to reach that conclusion; §3's own numbers already supported it,
> it was Sec.4b's arithmetic-label error alone that hid it. Sec.9 re-derives
> this cleanly against the issue #87 redesign (a real 25×25 µm pad, DR-0011's
> ratified diode clamp instead of this GGNMOS, and a real substrate tap) and
> is this document's authoritative, current verdict.

## 6. `klt` coverage limitations relevant to this result

Restated here per the issue's requirement that a verdict's blind spots
travel with it, not be left to the reader:

- **`klt drc --deck gf180mcu` implements none of the `ESD.*` rules**
  (`spec/pad-ring-esd-survey.md` §5) — the curated deck's own module
  docstring describes itself as covering poly2/comp/contact/metal1
  (extended to metal2/3/5/metaltop and the MiM stack) plus one Nwell and
  one BJT rule, explicitly not Pplus/Nplus implant rules, LVPWELL/DNWELL,
  or any 5V/6V/dualgate/ESD-implant variant. A "DRC-clean" result against
  this deck for an ESD-implant-based device (not applicable to the clamp
  actually in use, which carries no ESD implant at all — §1a) would not
  mean clean against the PDK's real ESD design rules.
- **`klt extract --deck gf180mcu` has no diode device class**
  (`spec/pad-ring-esd-survey.md` §7 item 2,
  [2AMLogic/klayout-tools#541](https://github.com/2AMLogic/klayout-tools/issues/541)) —
  irrelevant to this document's GGNMOS clamp directly, but is *why* the
  clamp is a GGNMOS rather than DR-0005's originally named diode
  primitives in the first place, so it is load-bearing context for every
  number in this document.
- **`klt extract --parasitics` (§4a) is a first-order lumped-RC estimate**
  (one series R + one ground C per net, from a curated sheet-resistance/
  capacitance table), not a full field solve — appropriate for the
  order-of-magnitude cross-check this document uses it for, but not a
  signoff-grade parasitic extraction. It also only ever measures geometry
  that is actually drawn; it cannot answer the §4b realistic-bond-pad
  question directly, which is why that number is analytic instead (and
  explicitly marked as such).
- **The `gf180mcu` deck curates no lateral (same-layer, sidewall) coupling
  coefficient for any metal level** — its `PARASITICS.metal_sidewalls`
  table is empty, so `klt extract --critical-net` reports zero lateral
  coupling for every requested net regardless of geometry, as the run's own
  `warnings[]` state
  ([2AMLogic/klayout-tools#5742](https://github.com/2AMLogic/klayout-tools/issues/5742),
  closed by [PR #6309](https://github.com/2AMLogic/klayout-tools/pull/6309),
  which curates the coefficients for later `klt` runs). The committed
  pad-pitch critical-net reports
  (`layout/drc_reports/pad_pitch_fit_n{20,334}.parasitics_critical_net.json`,
  produced by `klt` 0.3.0) therefore do **not** measure pad-to-strap
  lateral coupling: their `cc_count: 0` /
  `total_coupling_capacitance_ff: 0.0` is an artifact of the missing
  coefficients, not a measurement of zero. §10.3 reading 1's 20-finger
  agreement with §9.3 is accordingly agreement within the same extraction
  model, not a lateral-coupling cross-check.
- **No PDK/tool source in this repository's reach characterizes ESD
  failure current density, breakdown voltage, or snapback/trigger
  behavior for any device family** (§2a) — every number in §2 is either a
  PDK-geometry citation or an explicitly external, not-PDK-sourced
  literature assumption. No new `2AMLogic/klayout-tools` issue is filed
  for this: it is a PDK/model-content gap, not a `klt` tool gap (§2a).

## 7. Links

- Design doc: this file.
- Sizing/HBM inputs: `spec/pad-ring-esd-survey.md` §1–§3, §8; `spec/tmds-
  tx.md` DR-0002, DR-0005, DR-0006.
- Real pad cell: `layout/gds/gf180_tmds_pad_min.gds`,
  `layout/scripts/gen_pad_min.py`, `layout/lvs/gf180_tmds_pad_min.ref.spice`.
- Clamp capacitance testbench: `sim/esd-clamp-cv/testbench/esd_clamp_cv.spice`,
  `sim/esd-clamp-cv/testbench/tb.json`.
- Clamp capacitance record: `sim/esd-clamp-cv/records/20260814-193222-dd48630.md`.
- Eye-margin precedent (cited, not re-derived): `design/cml-driver-
  sizing.md` §5/§7/§8, `sim/cml-driver-eye/records/20260810-041436-a2c358b.md`.
- Model-card mapping precedent: `design/netlist/cml_driver.spice`.
- Friction-protocol citations: `2AMLogic/klayout-tools#541` (diode device
  class), `2AMLogic/klayout-tools#217` (parasitics capability this
  document uses and which corrects the issue's inherited "not available"
  framing).

## 8. Guardrail compliance

**No file under `spec/` is touched by this change.** The verdict in §5 is
a "no intersection under a realistic pad-size assumption" result, reported
with its full evidence per the operator's 2026-08-14 guardrail ruling on
issue #12. This document does not revise DR-0005, does not open a new
decision-record issue on its own authority, and explicitly recommends (§5)
that the pad-vs-clamp trade-off this finding implies be routed back to the
operator as input, not decided here.

*(Sections 0–8 above are the original issue-#12 measurement study and are
preserved verbatim as historical evidence, per this repository's
append-only-evidence convention — corrected in place only where a callout
is inserted, never silently rewritten. Section 9 below is issue #87's
redesign against DR-0011 and supersedes Sections 0–8's verdict; it does
not touch `spec/` either.)*

## 9. Issue #87 redesign: a real 25×25 µm pad, DR-0011's diode clamp, and the corrected verdict

DR-0010 (`spec/decisions/0010-pdk-variant.md`, PDK variant `gf180mcuD`) and
DR-0011 (`spec/decisions/0011-pad-esd-strategy.md`, clamp device
`diode_nd2ps_06v0`/`diode_pd2nw_06v0`, 350/75 µm pad pitch, ring continuity
and a real substrate tap required) both ratified 2026-08-19 via #9/PR #122,
closing the blocker this issue previously carried. This section redesigns
the pad/ESD structure against those rulings and re-measures the capacitance
budget the same way Sections 1–5 above did (clamp capacitance via SPICE AC
sweep at 0 V/operating bias across the full PVT matrix; pad/interconnect
parasitic capacitance via `klt extract --parasitics` against real, drawn
geometry) — reproducing the existing methodology at a corrected geometry,
not inventing a new one.

### 9.1. The units-label correction, independently confirmed

Sec.4b's original analytic "realistic 25×25 µm pad" figure (6.36–7.13 pF)
was computed correctly in `aF` (the PDK tech file's own native unit,
confirmed in Sec.4a's own already-correct cross-check) but its final line
divided by only 1,000 (`aF`→`fF`) while labelling the result `pF` — a
1000× overstatement. Two independent checks confirm the corrected value:

1. **Re-derived arithmetic**, same coefficients, same method: for the
   nominal corner, `625 µm² × 5.798 aF/µm² + 100 µm × 30.386 aF/µm =
   6662.9 aF = 6.6629 fF` (not `6.66 pF`).
2. **A real `klt extract --parasitics` measurement** against an actually
   drawn 25×25 µm Metal5 square (a bare plate, no clamp, no via stack —
   `/tmp/capcheck/test_pad25.gds` in this run, reproducible from any
   25×25 µm Metal5 rectangle):

   ```
   $ klt extract --deck gf180mcu --parasitics --pdk gf180mcuD test_pad25.gds --format json
   ...
   "parasitics": {"nets": [{"net": "PAD", "capacitance_ff": 6.66235, ...}]}
   ```

   `6.66235 fF` against the corrected hand figure of `6.6629 fF` — a 0.02%
   agreement, the same kind of cross-validation Sec.4a already used to
   validate the coefficient table in the first place. Re-run against
   `--pdk gf180mcuD` returns the same `6.66235 fF` — confirming DR-0010's
   claim that the two PDK variants' parasitic-capacitance coefficients are
   byte-identical (only Metal5 width/space/sheet-resistance *DRC*
   thresholds differ between them, not this SPICE/parasitics-relevant
   table).

This alone flips Sec.5's headline verdict from "fails by 5.95 pF" to
"passes with 1.18–1.76 pF of headroom" **without changing the clamp or the
pad geometry at all** — see the Sec.0/4b/5 correction callouts. The
remainder of this section goes further: it draws the real pad and the
DR-0011-ratified clamp DR-0005 originally specified, rather than resting
the redesign on a units correction to someone else's drawing.

### 9.2. Redesigned cell: `gf180_tmds_pad_v2`

`layout/scripts/gen_pad_v2.py` → `layout/gds/gf180_tmds_pad_v2.gds`. Three
changes relative to `gf180_tmds_pad_min` (issue #2) and
`gf180_tmds_pad_diode_draft` (issue #9/DR-0011's verification draft):

1. **A real 25×25 µm Metal5 bond pad** — the `gf180mcu_fd_io` I/O
   library's own established bond-pad-opening size (Sec.4b's own citation),
   drawn for real for the first time (both prior cells drew a
   via-landing-sized or placeholder-sized pad only), with a `pad.enclosing.
   metal5.1`-clearing 2.5 µm opening margin.
2. **A `diode_nd2ps_06v0` clamp**, per DR-0011's ratified device choice —
   a 20-finger array (each finger 2.0×1.0 µm, DR-0011's own draft finger
   geometry), all 20 cathodes tied to `PAD` through a shared Metal1 bus, all
   20 anodes sharing the deck's `substrate_net` global. This is a real,
   DRC/LVS-provable multi-finger structure, not yet the final HBM-2kV-sized
   clamp — Sec.9.4 sizes the full clamp the same way Sec.1–3 sized the
   GGNMOS (a SPICE sweep over total periphery, not a bigger drawn layout),
   which is why the committed cell's own aggregate periphery (120 µm) is
   smaller than the 222–667 µm HBM-sizing window discussed below.
3. **A real substrate tap** (`Pplus`-covered `Comp` outside every `Nwell`,
   tied to Metal1 and labelled `VSS`) — addressing DR-0011's flagged gap
   (both prior cells carry an LVS `device.body_unverified` warning for
   lack of one). Confirmed working, not just drawn: `klt extract`'s
   `nets` list on this cell is `[{"name": "PAD", ...}, {"name": "VSS",
   ...}]` — the diode's anode reports as `VSS`, a real net, not the
   anonymous `vsubs` global `gf180_tmds_pad_min`/`gf180_tmds_pad_diode_draft`
   both still carry; `klt extract`'s own warning list for this cell has no
   `body_unverified`/`unbiased_pmos_body_nets`/`single_terminal_nets`
   entries at all.

Ring continuity (DVDD/DVSS straps at DR-0011's 350/75 µm pitch) and a
second (P-toward-VDD) clamp leg are **not** drawn here — both are
block-level pad-ring *assembly* concerns (issue #86's scope, which this
issue's own body says to coordinate with, not duplicate). This cell answers
"does a real-size pad plus a real diode ESD clamp fit the ≤2 pF budget",
not "is this the final integrated pad".

**Signoff** (`klt` 0.2.0, `klayout-tools` commit `9c71bb6741f20be19bf94b847832803505042ec6`,
`gf180mcu` deck content hash `sha256:6a323622d93c1b4716a7874c37ee3d825bd08398c3c030c85175e44e2cc229a3`
— the same build DR-0011's own verification used):

- **`klt drc --deck gf180mcu`**: `status: clean`, `0` violations
  (`layout/drc_reports/gf180_tmds_pad_v2.drc.{json,txt}`) — including the
  `pad.enclosing.metal5.1`/`via*.width.1` rules DR-0011 flagged as a
  regression against the *older* `gf180_tmds_pad_min` cell; this new cell
  is sized to clear both from the start.
- **`klt extract --deck gf180mcu`**: `status: extracted`, `devices: 20`,
  `device_counts: {diode_nd2ps_06v0: 20}`, `nets: 2` (`PAD`, `VSS`, both
  real pins) (`layout/drc_reports/gf180_tmds_pad_v2.extract.json`).
- **`klt lvs`** against a hand-written, combined-device reference netlist
  (`layout/lvs/gf180_tmds_pad_v2.ref.spice`: one `D1 VSS PAD
  diode_nd2ps_06v0 A=40P P=120U` card, aggregate area/perimeter across all
  20 fingers, folded via `options.combine_devices` the same way
  `layout/lvs/cml_driver_core.ref.spice` already folds per-finger MOS
  devices): **`status: match`** (`layout/lvs_reports/gf180_tmds_pad_v2.lvs.
  {json,txt}`) — 2/2 nets, 1/1 devices (after folding), 2/2 pins matched;
  the only reported mismatches are 3 benign `topology` warnings (unused
  device classes present in the deck's vocabulary but instantiated on
  neither side — the same class of informational warning every other
  cell's LVS match in this repo already carries).
- **Negative control** (`gf180_tmds_pad_v2_shorted.gds` —
  `--shorted`, one extra Metal1 bridge shorting `PAD` to `VSS`): DRC-clean,
  but `klt lvs` against the same unshorted reference correctly reports
  **`status: mismatch`** (`device.unmatched`/`net.unmatched`/`topology`
  findings — `layout/lvs_reports/gf180_tmds_pad_v2_shorted.lvs.{json,txt}`),
  confirming the check actually distinguishes connected from disconnected,
  same convention `gf180_tmds_pad_min_shorted`/`cml_driver_core_shorted`
  already established.

**Re-signed-off (issue #420, 2026-11-24)** — the GDS pair was regenerated
(one stale `PAD` label restored to match the generator's output; polygons
XOR-clean) and every report cited above re-run, so the hash pins track the
current files. Extraction, both LVS verdicts, and the 12.185218 fF `PAD`-net
capacitance below reproduce exactly; the `PAD` net's lumped resistance
moved 10.38 → 10.36 Ω (engine-version rounding, klayout 0.30.10 → 0.30.13).
The DRC `clean` verdict above does **not** reproduce: every deck now
available reports 17 violations (13× `comp.tap_distance.psub.mv.1`, 4×
`via{1..4}.width.1`), identically on the pre-regeneration GDS — deck
coverage gained after signoff, not a geometry change. Full account in
`layout/README.md`'s pad_v2 regeneration episode; the geometry findings are
tracked in #422 and do not affect this section's capacitance numbers.

**Re-signed-off (issue #422, 2026-11-24)** — the #422 geometry redraw
(via cuts back to the deck-fixed 0.26 µm square, substrate taps
distributed along the finger row) restored the DRC `clean` verdict above
under both the installed and the CI-pinned deck, and re-measured the
`PAD`-net parasitic capacitance at the same **12.185218 fF** (0.00 %
delta; the redraw's only parasitic movement is on the `VSS` rail itself,
not a term of this budget). Full account in `layout/README.md`'s pad_v2
redraw episode.

### 9.3. Real pad-plate + interconnect parasitic capacitance

`klt extract --parasitics` against the actual assembled
`gf180_tmds_pad_v2.gds` (25×25 µm Metal5 pad, the Metal1–Metal5 via stack,
and the ~54 µm Metal1 cathode bus tying all 20 diode fingers to that via
stack — i.e. real interconnect, not an idealized zero-length wire):

```
$ klt extract --deck gf180mcu --parasitics --pdk gf180mcuD gds/gf180_tmds_pad_v2.gds --format json
...
"nets": [
  {"net": "PAD", "resistance_ohm": 10.36, "capacitance_ff": 12.185218},
  {"net": "VSS", "resistance_ohm": 0.09,  "capacitance_ff": 0.109321}
]
```

(Values per the #420 re-run, 2026-11-24 — klayout 0.30.13. The original
signoff run, klayout 0.30.10, reported the identical capacitances and
`PAD` resistance 10.38 Ω; only that rounding moved.)

**`PAD`-net parasitic capacitance: 12.185 fF** — byte-identical against
`--pdk gf180mcuD` (`layout/drc_reports/gf180_tmds_pad_v2.parasitics.json`),
again confirming DR-0010's byte-identical-coefficients claim. This is
higher than the bare-25×25-plate figure in Sec.9.1 (6.662 fF) because it
also includes the real Metal1 bus/via-stack routing this cell actually
draws — a more complete, more honest number than Sec.4b's plate-only
analytic estimate, at the cost of being specific to this cell's own
(deliberately compact, 20-finger) routing footprint. A much larger,
HBM-sized clamp (Sec.9.4) would need a somewhat longer/wider Metal1 bus to
gather current from more fingers, which would add some additional routing
capacitance beyond this figure — bounded well within the budget's margin
(Sec.9.5) even under generous assumptions, but not literally re-measured
at every clamp size in this issue's scope (drawing a full HBM-qualified
clamp layout is explicitly deferred to Sec.9.4's own note and to #86,
consistent with how Sec.1–3 never drew the GGNMOS at its full sized width
either).

This is a genuinely new capability against Sec.4b's original constraint
("there is no larger real-pad geometry to run `klt` against without
drawing new layout") — that layout now exists, drawn by this issue.

### 9.4. Diode clamp capacitance: real, PVT-swept, and reproducing Sec.3's method

`sim/esd-diode-clamp-cv/testbench/esd_diode_clamp_cv.spice` — the diode
counterpart of `sim/esd-clamp-cv` (Sec.3's GGNMOS testbench): three device
sizes (`base` — the 20-finger array `gf180_tmds_pad_v2.gds` actually draws,
`A=40 µm² P=120 µm` aggregate; `w222`/`w444` — the same 222/444 µm
HBM-sizing-window total widths Sec.2b/3b already used, applying that same
document's own `A=W×1µm, P=2×(W+1µm)` convention so the two clamp
families' numbers sit on the same total-periphery axis) × two DC bias
states (0 V, and the operating-bias proxy `vdd_val`, cathode=`PAD` positive
— this diode is reverse-biased at the operating point, correct for a
diode-to-ground ESD clamp under normal operation), same AC-probe method
(100 MHz, `C = |Im(I)|/(2π·f·1 V)`), same full PVT matrix (`mos` corner set
× 3 temperatures × 3 supplies = 45 points, 45/45 `ok`).

**Record**: `sim/esd-diode-clamp-cv/records/20260819-053140-72b44e8.md`.
Binding corner (worst-case, largest capacitance), same as Sec.3b's GGNMOS
study: `ss_125c_2.97v`. Operating-bias-graded results (the same bias point
Sec.3b grades the budget on, for the same reason — DR-0005's budget exists
to preserve eye margin while driving data, not at 0 V):

| Device | 0 V, min–max | Operating bias, min–max (binding corner) |
|---|---|---|
| `base` (20×2.0/1.0 µm fingers, as drawn) | 44.94–65.83 fF | 31.27–45.03 fF |
| `w222` (222 µm total width, 6 mA/µm HBM density) | 226.27–327.51 fF | 150.80–213.14 fF |
| `w444` (444 µm total width, 3 mA/µm HBM density) | 452.32–654.67 fF | 301.39–425.94 fF |

**Linear extrapolation to 667 µm (2 mA/µm, the conservative end of Sec.2b's
density window)**, same justification Sec.3c used (the curve is linear in
total width; `w444`/`w222` ratio matches `444/222` to within rounding):
`425.94 fF × (667/444) ≈ 640.0 fF` operating-bias worst case (not
simulated).

The diode clamp costs *less* than the GGNMOS did at comparable total
periphery (Sec.3b's GGNMOS `w444` operating-bias worst case was 547.1 fF
vs. this diode's 425.9 fF) — expected, since a diode junction has no gate-
overlap capacitance term the way a MOSFET drain does; not a claim this
document treats as load-bearing, since the two devices' own uncertainty
(literature-only ESD current-density figures, Sec.2b, reused unchanged
here since no diode-specific density citation is available in this PDK's
reach either) is wide enough that a small percentage difference between
device families is not itself a distinguishing result.

### 9.5. Verdict: real pad + real diode clamp vs. the 2 pF budget

Total pad-node capacitance = real pad-plate/interconnect parasitic
(Sec.9.3, fixed, PDK-variant-independent) + diode clamp (Sec.9.4,
operating-bias-graded, `ss_125c_2.97v` binding corner, across the
222–667 µm HBM-sizing window):

| Reading | Pad + interconnect (Sec.9.3) | Clamp (Sec.9.4) | Total | vs. 2 pF budget |
|---|---|---|---|---|
| As-drawn (20 fingers, not yet HBM-sized) | 12.185 fF | 45.03 fF | 57.2 fF (0.057 pF) | Fits; not itself an HBM-qualified size — same caveat Sec.5 gave the GGNMOS `base` device |
| 222 µm (6 mA/µm HBM density) | 12.185 fF | 213.14 fF | 225.3 fF (0.225 pF) | **Fits, 1.775 pF headroom (89%)** |
| 444 µm (3 mA/µm HBM density) | 12.185 fF | 425.94 fF | 438.1 fF (0.438 pF) | **Fits, 1.562 pF headroom (78%)** |
| 667 µm (2 mA/µm HBM density, extrapolated) | 12.185 fF | 640.0 fF | 652.2 fF (0.652 pF) | **Fits, 1.348 pF headroom (67%)** |

**Verdict: at a realistic 25×25 µm pad size and DR-0011's ratified diode
clamp, sized anywhere across Sec.2b's entire HBM-sizing window, the design
comfortably fits the ≤2 pF budget — 0.652 pF worst case, 67% headroom.**
This both corrects Sec.5's original (units-bug-driven) "fails by 5.95 pF"
verdict and goes beyond the units correction alone (Sec.9.1) by drawing and
measuring a real DR-0011-ratified pad/clamp rather than resting on a
correction to someone else's drawing. The two DR-0005/DR-0011 targets
(HBM/CDM robustness, Sec.2, and the ≤2 pF capacitance budget) do coexist at
a realistic pad size — the original "no intersection" framing (Sec.0/5,
inherited by every downstream reference to the 7.95 pF figure, including
DR-0011's own citation of it as "untouched by this record") does not
survive the corrected arithmetic or the new measurement.

> **Single-leg reading (issue #850, 2026-12-21).** Every clamp figure in
> this table is the VSS-side `diode_nd2ps_06v0` leg alone, on the stripe
> geometry, and the pad has carried an equally sized `diode_pd2nw_06v0` leg
> since issue #210. With both legs as drawn finger arrays the window does
> not fit at its conservative end: §10.5b.

### 9.6. Acceptance criteria and #65 item 5

- **Redesigned pad/ESD structure achieves ≤2 pF at a realistic pad size,
  measured the same way**: yes — Sec.9.2's `gf180_tmds_pad_v2` (DRC-clean at its
  original `klt` 0.2.0 signoff — a 2026-11-24 deck-drift re-run reported 17
  violations on the unchanged pre-redraw geometry, see Sec.9.2 and #422;
  resolved by the #422 redraw (2026-11-24), which restored DRC `clean` — 0
  violations on the redrawn geometry under the current deck, per Sec.9.2's
  re-signoff; LVS-matched, real 25×25 µm pad, DR-0011's diode clamp, real
  substrate tap) plus Sec.9.4's PVT-swept SPICE sizing sweep total 0.225–0.652 pF
  across the full HBM-sizing window (Sec.9.5), reproducing Sec.1–5's own
  split methodology (real-tool pad/interconnect measurement +
  PVT-swept SPICE clamp sweep, summed) rather than inventing a new one.
- **`design/esd-capacitance-budget.md` updated, citing the ratified PDK
  variant and clamp device**: this section — DR-0010 (`gf180mcuD`, Sec.9.1
  and Sec.9.3's byte-identical-coefficient re-confirmation) and DR-0011
  (`diode_nd2ps_06v0`, Sec.9.2) are both cited directly against real
  measurements taken this issue.
- **`sim/pdk.json` and layout artifacts both cite `gf180mcuD`**:
  re-verified — `sim/pdk.json` pins `gf180mcuD`, per DR-0010 as corrected by
  the operator's amendment ruling (2026-08-19T04:35:28Z); `gf180_tmds_pad_v2`
  (and every other `layout/` deliverable) has now been regenerated and
  re-signed-off against `gf180mcuD` (issue #127) — this section's own
  `klt extract --parasitics` invocations above now cite `--pdk gf180mcuD`
  directly, and the byte-identical cross-check against `--pdk gf180mcuC`
  (Sec.9.3) still holds against the regenerated cell, so the measured
  numbers are unchanged either way.
- **How #65 item 5's analog-capacitance sub-part would grade on a fresh
  re-read**: #65's 2026-08-15 checklist (HEAD `f4de03b`) marked item 5's
  analog partition FAIL because "`design/esd-capacitance-budget.md` reports
  7.95 pF ... ~4.0× over budget ... reported not revised." On a fresh
  re-read against this PR's HEAD, that specific finding no longer holds:
  the 7.95 pF figure was a units-label bug (Sec.9.1) — the real number, on
  the exact same GGNMOS clamp #65 was looking at, was always ≤0.822 pF —
  and a real, DRC/LVS-clean, PVT-measured redesign against the DR-0011-
  ratified diode clamp independently confirms a comfortably-in-budget
  0.225–0.652 pF. Item 5's analog capacitance sub-part should read **PASS**
  on a fresh re-read, not FAIL — with the caveat (stated plainly, not
  hidden) that this is still a **design-margin estimate** (Sec.2's own
  framing, unchanged): no tester, no parts, no PDK-sourced ESD
  failure-current-density/breakdown data for either device family (Sec.2a,
  reused unchanged for the diode in Sec.9.4), so "0.652 pF worst case" is a
  measured capacitance against a literature-sized clamp, not an ESD
  qualification claim. #65's *other* items (synthesis, STA, P&R,
  post-layout, characterization rollup, and #86's separate block-level
  assembly work) are unaffected by this correction and are out of this
  issue's scope.

### 9.7. Links (issue #87)

- Redesigned cell: `layout/gds/gf180_tmds_pad_v2.gds`,
  `layout/gds/gf180_tmds_pad_v2_shorted.gds`,
  `layout/scripts/gen_pad_v2.py`.
- Signoff artifacts: `layout/drc_reports/gf180_tmds_pad_v2.{drc,extract,
  parasitics}.json`, `layout/lvs/gf180_tmds_pad_v2.ref.spice`,
  `layout/lvs/gf180_tmds_pad_v2.lvs_request{,_shorted}.json`,
  `layout/lvs_reports/gf180_tmds_pad_v2{,_shorted}.lvs.{json,txt}`.
- Diode clamp capacitance testbench:
  `sim/esd-diode-clamp-cv/testbench/esd_diode_clamp_cv.spice`,
  `sim/esd-diode-clamp-cv/testbench/tb.json`.
- Diode clamp capacitance record:
  `sim/esd-diode-clamp-cv/records/20260819-053140-72b44e8.md`.
- Decision records consumed (not re-litigated): `spec/decisions/
  0010-pdk-variant.md` (DR-0010), `spec/decisions/0011-pad-esd-strategy.md`
  (DR-0011).
- Prior art this section corrects/extends: Sections 0–8 of this document
  (issue #12), `layout/gds/gf180_tmds_pad_min.gds` (issue #2),
  `layout/gds/gf180_tmds_pad_diode_draft.gds` (issue #9/DR-0011).
- Epic/checklist context: #65 (2026-08-15 T1/bronze checklist re-read,
  item 5 analog partition), #81 (decomposition), #17 (epic tracker), #86
  (sibling — block-level pad-ring assembly, coordinated not duplicated).

## 10. Issue #143: the same budget, at block level, at DR-0011's ratified pad pitch

Section 9 closed the ≤ 2 pF question at **cell** level: a real 25×25 µm bond
pad plus DR-0011's ratified `diode_nd2ps_06v0` clamp measures 0.225–0.652 pF
across §2b's whole HBM-sizing window, 67–89 % inside budget. Section 9.2
states its own boundary plainly — ring continuity and pad-pitch tiling were
"block-level pad-ring *assembly* concerns", deliberately not drawn.

That boundary left two things unmeasured, and issue #143 measured them:

1. Whether that geometry **fits** DR-0011's ratified 350 µm pad pitch / 75 µm
   ring depth at all, once the DVDD/DVSS straps, a substrate tap and an
   HBM-sized clamp array are competing for the same slot.
2. What the pad-node capacitance actually is **in** that slot, rather than
   standing alone — including §9.3's own open caveat that an HBM-sized clamp
   "would need a somewhat longer/wider Metal1 bus … which would add some
   additional routing capacitance beyond this figure … not literally
   re-measured at every clamp size".

### 10.1. Method

`layout/scripts/pad_pitch_fit_study.py` draws a two-slot block-level ring tile
at DR-0011's ratified pitch carrying everything that competes for the slot:
DVDD/DVSS Metal3/Metal4/Metal5 straps drawn continuously across the full
two-slot span and via-stitched every 50 µm, a Pplus/Comp substrate tap wired
into the DVSS strap, and per slot `gen_pad_v2.py`'s production pad geometry
verbatim — 25×25 µm Metal5 plate, 20×20 µm opening (a 2.5 µm margin over
`pad.enclosing.metal5.1`'s 2.0 µm floor), Metal1–Metal5 via stack, and a
`diode_nd2ps_06v0` finger array (2.0 × 1.0 µm fingers on a 2.6 µm pitch)
gathered onto a shared Metal1 bus.

Each finger contributes 2.0 µm of clamp width, so `--clamp-fingers`
111 / 222 / 334 are §2b/§9.4's 222 / 444 / 667 µm sizing points (334 fingers is
668 µm — the nearest integer above 667, i.e. marginally conservative), and 20
reproduces `gf180_tmds_pad_v2`'s own as-drawn array. Capacitance is measured
the same way §9.3 measured it — `klt extract --parasitics --pdk gf180mcuD`
against the drawn geometry — and summed against §9.4's unchanged, PVT-swept
clamp sweep at its binding `ss_125c_2.97v` corner, operating-bias-graded. No
new SPICE work: this section re-measures the interconnect term at block level
and re-uses §9.4's clamp term as-is.

Artifacts: `layout/gds/pad_pitch_fit_n{20,111,222,334}.gds`,
`layout/gds/pad_pitch_fit_n334_wide_bus.gds`, and their
`layout/drc_reports/pad_pitch_fit_*.{fit,drc,extract,parasitics,components}.json`
reports. Full walkthrough in `layout/README.md` § "`pad_pitch_fit_*`".

### 10.2. The fit: yes, with two required changes

Every tile is `klt drc --deck gf180mcu` **`status: clean`, 0 violations**.

| Clamp | Rows | Structure width in the 350 µm slot | Slot margin | DVDD-strap clearance |
|---|---|---|---|---|
| 20 fingers (40 µm) | 1 | 65.4 µm | 284.6 µm | 2.0 µm |
| 111 fingers (222 µm) | 1 | 302.0 µm | 48.0 µm | 2.0 µm |
| 222 fingers (444 µm) | 2 | 325.4 µm | 24.6 µm | 2.8 µm |
| 334 fingers (668 µm) | 3 | 325.4 µm | 24.6 µm | 3.6 µm |

The two changes, neither visible before drawing:

- **The clamp array must fold into rows above ~125 fingers.** A single row of
  334 fingers plus the via stack and plate spans **881.8 µm — 2.5×** the
  ratified pitch. Folding at 120 fingers/row holds every point in the window
  to 325.4 µm.
- **The pad structure must sit higher in the ring depth.** The 25 µm-tall
  plate is centred on the clamp array; at the block assembly's current
  y-origin its lower edge would land at y = 13.0 µm, through the DVDD strap
  band (y 12–16). At y = 30 µm the plate sits at 18.0–43.0 µm, clearing the
  strap by 2.0 µm and leaving 30–32 µm of the 75 µm ring depth unused.

**Ring continuity survives the larger pad, checked mechanically.**
`klt components` over the M3/M4/M5 stack with via3/via4 declared reports
exactly four components on the largest tile: the DVSS strap as one connected
component spanning x 0→700 µm, the DVDD strap likewise, and the two pad plates
as their own separate components — the pads neither bridge the two supply
straps nor interrupt either one.

**DR-0011 is met, not amended.** Its ratified 350 µm pitch, 75 µm depth,
ring-continuity requirement and real-substrate-tap requirement are all
satisfied by the production geometry as drawn. No decision record is opened,
narrowed or relaxed by this section.

### 10.3. Block-level capacitance vs. the 2 pF budget

Per pad (`OUTP` and `OUTN` measure identically). Clamp column is §9.4's,
unchanged; only the interconnect column is new.

| Reading | Pad + interconnect (block-level, §10.1) | Clamp (§9.4) | Total | vs. 2 pF budget |
|---|---|---|---|---|
| As-drawn (20 fingers, not HBM-sized) | 12.185 fF | 45.03 fF | 57.2 fF (0.057 pF) | Fits; not an HBM-qualified size — same caveat §9.5 gives |
| 222 µm (6 mA/µm HBM density) | 34.251 fF | 213.14 fF | 247.4 fF (0.247 pF) | **Fits, 1.753 pF headroom (88 %)** |
| 444 µm (3 mA/µm HBM density) | 65.752 fF | 425.94 fF | 491.7 fF (0.492 pF) | **Fits, 1.508 pF headroom (75 %)** |
| 668 µm (2 mA/µm HBM density, clamp term extrapolated) | 95.071 fF | 640.0 fF | 735.1 fF (0.735 pF) | **Fits, 1.265 pF headroom (63 %)** |
| 668 µm with a 4 µm Metal1 gather bus | 195.627 fF | 640.0 fF | 835.6 fF (0.836 pF) | **Fits, 1.164 pF headroom (58 %)** |

**Verdict: DR-0005's ≤ 2 pF budget holds at block level, at DR-0011's
ratified pad pitch, across §2b's entire HBM-sizing window — 0.735 pF worst
case at the drawn gather-bus width, 0.836 pF with an 8.3× wider one.** The
cell-level PASS §9.5 recorded is now an integrated-geometry PASS as well, and
the "no capacitance-budget number has ever been measured against a
block-level pad ring carrying production-sized pads" gap
(`measurements/characterization.md` §3 item 4) is closed on the measurement
side.

Three readings worth stating rather than leaving implicit:

1. **The 20-finger row reproduces §9.3's 12.185 fF exactly.** The same
   geometry measures the same pad-node capacitance in a 350 µm ring slot
   beside the straps as it does standing alone — agreement between two runs
   of the same extraction model, not an independent one. The critical-net
   re-run (`--critical-net OUTP --critical-net OUTN`, committed as
   `layout/drc_reports/pad_pitch_fit_n{20,334}.parasitics_critical_net.json`,
   `klt` 0.3.0) returns `cc_count: 0`,
   `total_coupling_capacitance_ff: 0.0`, and per-net figures identical to
   the table above — but that zero is **unmeasured**, not a measured
   absence: the `gf180mcu` deck curates no lateral (same-layer, sidewall)
   coupling coefficient for any metal level, so the pass reports zero for
   every requested net regardless of geometry, as those reports' own
   `warnings[]` record (§6). An earlier version of this reading explained
   the zero geometrically — the Metal5 pad plate 2.0 µm from the Metal5
   supply straps, outside the lateral pass's minimum-spacing lookback;
   that explanation is retired (issue #326's operator ruling), since the
   pass never ran a geometric test on this deck. Vertical (crossover)
   coupling, which the deck does support and `klt` computes
   unconditionally, genuinely contributed nothing here. Whether a physical
   ring has pad-to-strap lateral coupling is therefore not settled by
   these runs; §6's coverage limitations record the missing coefficients,
   and a fuller field solve — or a re-run on a deck carrying the sidewall
   coefficients upstream added in klayout-tools PR #6309 — would only add
   to these numbers.
2. **§9.3's wider-gather-bus caveat is now a number, not a caveat.** An 8.3×
   wider (4.0 µm) Metal1 gather bus at the top of the window costs **+100.6 fF**
   of pad-node capacitance and buys an **8.1× lower** gather-bus resistance
   (176.0 Ω → 21.6 Ω). Both endpoints fit with ≥ 58 % headroom, so gather-bus
   width is an ESD-current-density decision, not a capacitance-budget one.
3. **The default 0.48 µm bus is not a defensible HBM current path**, and this
   section does not claim it is. 176 Ω in series with the clamp is a
   clamping-voltage problem (§2c), not a capacitance problem; sizing it
   properly is part of the clamp design §2a still flags as literature-bounded
   rather than PDK-bounded. What §10.3 establishes is that doing so does not
   put the capacitance budget at risk.

> **Single-leg reading (issue #850, 2026-12-21).** The clamp column is
> §9.4's VSS-side leg alone, extrapolated at 668 µm, and the tiles draw no
> VDD-side clamp (§10.1), so their interconnect figures omit that leg's
> metal too. With both legs as drawn finger arrays the window does not fit
> at its conservative end: §10.5b restates it, and re-uses this section's
> interconnect figures as the metal lower bound.

### 10.4. What this section does not establish

- **It is not the block-level assembly.** `pad_pitch_fit_study.py` draws no
  CML driver, no driver→pad routing and no LVS negative control — it answers a
  geometric-fit and parasitic-capacitance question. There is no `klt lvs`
  signoff for these tiles and none is claimed.
- **Resolved (issue #149): the block-level assembly now carries the
  production pad.** `layout/gds/gf180_tmds_pad_ring_assembly.gds` was
  redrawn on `gen_pad_v2.py`'s 25×25 µm plate / 20-finger clamp geometry
  once the `klt lvs` `Netlist.combine_devices()` regression
  (klayout-tools#1370) that blocked the redraw was fixed upstream
  ([klayout-tools#1380](https://github.com/2AMLogic/klayout-tools/pull/1380),
  merged). §10.5 below reports the integrated (driver-included) capacitance
  measurement against the landed geometry; full DRC/LVS evidence is in
  `layout/README.md`'s `gf180_tmds_pad_ring_assembly` section.
- **It is still a design-margin estimate on the ESD side**, exactly as §9.6
  says: the *capacitance* is measured, but the clamp *width* it is graded at
  comes from literature-sourced HBM current density (§2a), not PDK data. No
  tester, no parts, no qualification claim.

### 10.5. Issue #149: the landed, integrated (driver-included) measurement

§10.3 measured `pad_pitch_fit_study.py`'s idealized two-slot tile — ring
straps, substrate tap, and production pads, but **no CML driver and no
driver→pad routing**. Issue #149 folded the production pad geometry into
`gen_pad_ring_assembly.py` itself, which draws all of that; `klt extract
--parasitics --pdk gf180mcuD` against the landed
`gf180_tmds_pad_ring_assembly.gds` (20-finger clamp, `gf180_tmds_pad_v2`'s
own as-drawn size) measures each output net's *own* interconnect
capacitance — now including `cml_driver_core`'s internal M1/M2 output
routing on that net, since the net spans the whole path from driver drain to
bond pad, not just the pad structure:

| Net | Pad + interconnect + driver routing (§10.5) | Clamp, `ss_125c_2.97v`, operating bias (§9.4) | Total | vs. 2 pF budget |
|---|---|---|---|---|
| `OUTP` | 48.733 fF | 45.03 fF | 93.76 fF (0.094 pF) | **Fits, 1.906 pF headroom (95 %)** |
| `OUTN` | 30.453 fF | 45.03 fF | 75.48 fF (0.075 pF) | **Fits, 1.925 pF headroom (96 %)** |

`OUTP`/`OUTN` no longer measure identically the way §10.3's idealized tile
did: the two driver→pad routes differ in length (`_route`'s Manhattan jog
geometry in `gen_pad_ring_assembly.py`), so their interconnect capacitance
differs too. Both are still small relative to §10.3's own as-drawn (20
fingers) reading (12.185 fF pad-only) — the driver's own internal routing
adds tens of fF, not hundreds — and both comfortably clear the 2 pF budget
with headroom exceeding every reading in §10.3's own table. This is,
consistent with #143's own framing, a confirmation at the as-drawn 20-finger
clamp size, not a re-measurement of the full HBM-sizing window: an
HBM-sized clamp folded into this assembly (via `N_FINGERS`) would need its
own `klt extract --parasitics` run to confirm the interconnect term at that
size, though §10.3's tile-level sweep already bounds it (≤ 95.071 fF
pad-only at 668 µm) well inside the budget.

Artifacts: `layout/drc_reports/gf180_tmds_pad_ring_assembly.parasitics.json`.

### 10.5a. Issue #210: the VDD-side clamp leg's effect on the pad node

Issue #210 added DR-0011's symmetric `diode_pd2nw_06v0` clamp (20 fingers, same
geometry as the VSS-side leg) to each output pad, plus the Metal1 spine joining
its anode bus to the pad net. `klt extract --parasitics --pdk gf180mcuD`
(`0.5.0+ge8ca621a6961`) against the regenerated assembly measures the output
nets' own interconnect capacitance:

| Net | §10.5 (before) | §10.5a (after) | Added interconnect |
|---|---|---|---|
| `OUTP` | 48.733 fF | 54.548 fF | +5.815 fF |
| `OUTN` | 30.453 fF | 36.268 fF | +5.815 fF |

That is the metal only. The new leg's *junction* capacitance is now measured
rather than bounded: `sim/esd-diode-clamp-cv/records/20261221-071332-d655221.md`
(issue #222) runs the two `diode_pd2nw_06v0` branches the testbench already
carried — same drawn geometry as the VSS-side leg (A = 40 µm², P = 120 µm, 20
fingers), same AC method (`ac lin 1 100meg 100meg`), both ends of the
pad-voltage axis — one PVT point per `klt sim` job on the Spot batch fleet
(`--backend batch --stage-models`, staged models, ngspice-47). The suffixes
name the **pad** voltage, not the junction bias, because this clamp's anode is
the pad and its cathode is VDD: its junction bias is inverted relative to
nd2ps, so this leg is at its *maximum* at the operating end of the axis, where
the nd2ps leg is at its minimum.

**PVT coverage.** 25 of 45 points returned measurements. The other 20 failed
before the capacity wait began. Their logs show subnet resolution failures,
a missing launch template, and failures to resolve AWS credentials or read
S3 and EC2 job data ([#800](https://github.com/2AMLogic/gf180-tmds-tx/issues/800)).
The harness has no local fallback, so those rows have no measured value and
the record's overall status is `ERROR`. Both pd2nw measurements reach their
maximum over the returned points at `ss_125c_2.97v`, §9.4's binding corner.
`cap_pd2nw_base_padopv` is supply-independent by
construction (pad and cathode both at `vdd_val`, so the junction is at 0 V
whatever the supply), and the record confirms it: every process × temperature
pair returned at more than one supply gave bit-identical values.

| `diode_pd2nw_06v0` junction capacitance at the operating bias — `cap_pd2nw_base_padopv`, junction at 0 V, **max C** [fF] | −40 °C | 27 °C | 125 °C |
|---|---|---|---|
| `ff` (`diode_ff`) | 45.691 | 48.653 | 52.985 |
| `tt`, `fs`, `sf` (`diode_typical`) | 50.768 | 54.059 ᵃ | 58.872 |
| `ss` (`diode_ss`) — binding | 55.845 | 59.465 | **64.759** |

The other end of the axis, `cap_pd2nw_base_pad0v` (pad at 0 V, junction
reverse-biased by `vdd_val`, minimum C), spans 32.625 fF (`ff_-40c_2.97v`) to
42.503 fF (`ss_125c_2.97v`) over the returned points — it falls with reverse
bias at every measured corner, so it is never the binding point. ᵃ Measured for
`tt`; `fs`/`sf` name the same `diode_typical` library section at the same
temperature in their request files, so they equal this value by construction,
not by measurement. Points the fleet did not return are left out, not
interpolated.

Summed at the operating bias, binding corner `ss_125c_2.97v`, with all three
terms measured:

| Net | §10.5a metal | nd2ps junction, `cap_base_opv` | pd2nw junction, `cap_pd2nw_base_padopv` | Total | vs. 2 pF budget |
|---|---|---|---|---|---|
| `OUTP` | 54.548 fF | 45.030 fF | 64.759 fF | **164.337 fF (0.164 pF)** | **Fits, 1.836 pF headroom (92 %)** |
| `OUTN` | 36.268 fF | 45.030 fF | 64.759 fF | **146.057 fF (0.146 pF)** | **Fits, 1.854 pF headroom (93 %)** |

The nd2ps term is this record's own reading, not §9.4's carried forward: its
six nd2ps measurements reproduce `sim/esd-diode-clamp-cv/records/20260819-053140-72b44e8.md`
with **zero delta** at every shared corner (`python3 sim/compare_records.py
esd-diode-clamp-cv 20260819-053140-72b44e8 20261221-071332-d655221`), so the
fleet run and the two added branches perturb nothing already measured. The
earlier bound — "about 144.6 fF (`OUTP`) / 126.3 fF (`OUTN`) *if* the pd2nw
junction equalled the nd2ps one" — is retired: at 0 V junction bias the pd2nw
junction is 64.76 fF, 1.44× the reverse-biased nd2ps leg at the same geometry
and corner. The measured totals exceed those estimates by 13.6 % for `OUTP`
and 15.6 % for `OUTN`, with 92–93 % headroom against DR-0005's budget.
Once the fleet repairs in #800 pass a single-point probe,
a complete 45/45 re-run can supersede this record. The 20 missing measurements
cannot raise the binding figure, which is already the maximum over temperature
of the slowest diode section at zero junction bias.

**Post-clamp eye probes.** Four trapezoidal `sim/cml-driver-eye` fleet probes
aborted near the first switching edge after the nine-bit run, across two rates
(270 and 742.5 Mbps) and two supplies (2.97 and 3.30 V). All four reported
`timestep too small … trouble with node "v.xzb.vvdd_rail#branch"`. Three used
the committed DUT. The fourth ran at `tt_27c_3.30v_742p5mbps` with
`.GLOBAL vsubs` removed. Separately, the local probe at that nominal point
reached its 300 s timeout. Comparing abort times requires a matched nominal
trapezoidal fleet run with `.GLOBAL vsubs` present.
The declaration's effect on convergence and eye metrics remains open.

The job first cited here as a gear pass at the nominal point
(`klt-sim-07b8b3fa5115`, 66 s, 52 measurements) ran the default trapezoidal
rule on a DUT with its 40 `diode_pd2nw_06v0` cards removed
([#900](https://github.com/2AMLogic/gf180-tmds-tx/issues/900) read the job's
staged inputs). It shows that the abort needs the VDD-side clamps. It does
not show that gear cures it: seven fleet probes with `method=gear` on the
intact DUT aborted or timed out.

The cause is in the simulator. ngspice-47's diode model steps the stored
charge at the sidewall junction's forward-bias boundary (0.25 V at 27 °C for
`diode_pd2nw_06v0`), and a VDD-side clamp whose pad sits above the ring
crosses that boundary on every bit. At the eye bench's specified tolerances,
both the default trapezoidal rule and gear produced timestep aborts at the
first switching edge on the intact DUT.
`sim/clamp-diode-charge-step/README.md` has the measurement and the evidence
chain. The ringing hypothesis about the ideal `vvdd_rail` source is
withdrawn: with the model defect fixed, the intact DUT completes under the
trapezoidal rule with the ideal rail and `.GLOBAL vsubs` both present.

The committed eye records for this assembly
(`sim/cml-driver-eye/records/20260905-*`) use the pre-#210 VDD-less DUT and
trapezoidal integration. The remedy is an engine fix on the fleet
(2AMLogic/2am#10063). The post-clamp eye records wait on it and are tracked
in #900 and
[#222](https://github.com/2AMLogic/gf180-tmds-tx/issues/222).

Artifacts: `layout/drc_reports/gf180_tmds_pad_ring_assembly.parasitics.json`;
junction capacitance `sim/esd-diode-clamp-cv/records/20261221-071332-d655221.md`
(raw logs named by `manifests/artifacts/esd-diode-clamp-cv-20261221-071332-d655221.manifest.json`).

### 10.5b. Issue #850: the two-leg pad across the HBM-sizing window

§9.4, §9.5 and §10.3 state the window verdict for one clamp leg. The sweep
and the tiles they build on carry the VSS-side `diode_nd2ps_06v0` array
alone, on a stripe geometry (A = W × 1 µm, P = 2(W + 1 µm)), and their
667 µm point is extrapolated rather than simulated. Since issue #210 every
output pad also carries an equally sized `diode_pd2nw_06v0` leg (§10.5a),
and an HBM-sized clamp would be drawn as folded fingers of the as-drawn
geometry (§10.2). This section restates the window with both legs on that
geometry. It changes no limit, clamp or decision record.

**Records**: `sim/esd-diode-clamp-cv/records/20261221-183056-1363542.md` is
the 45-point `mos` grid, one `klt sim` job per PVT point on the Spot batch
fleet (`--backend batch --stage-models`,
staged models, ngspice-47), manifest-forward. 36 of its 45 points
returned; the fleet refused the other 9 for capacity
(`batch_no_capacity`, the 600 s wait exhausted), and they stand as `ERROR`
rows in it. `sim/esd-diode-clamp-cv/records/20261221-194457-1363542.md`
(the `ss` points at 27 and 125 °C) and
`sim/esd-diode-clamp-cv/records/20261221-195609-d1d3a61.md` (the `fs`
points at −40 and 27 °C) re-run the process × temperature groups that
carry those points, from the same testbench and with each group's full
three-supply axis, so between them the records measure all 45 points; a
value below is read from whichever record measured its point. The
testbench gained fifteen branches,
electrically independent of the eight already there: `cap_f{111,222,334}_{0v,opv}`
is the nd2ps leg as N parallel fingers of A = 2 µm², P = 6 µm (222, 444 and
668 µm of clamp width), and `cap_pd2nw_f{111,222,334}_{pad0v,padopv,padnom}`
is the pd2nw leg on the same geometry at three pad voltages. `padnom` is the
new bias point: the pad at `avcc_nom` = 3.3 V, the receiver termination
rail's nominal (`sim/cml-driver-eye/testbench/cml_driver_eye.spice`), while
the cathode sits at `vdd_val`. The pre-existing measures keep their names
and their readings: the six nd2ps probes equal
`sim/esd-diode-clamp-cv/records/20260819-053140-72b44e8.md` at all 45
corners and all eight equal `sim/esd-diode-clamp-cv/records/20261221-071332-d655221.md`
at every point the grid record returned, with zero delta
(`python3 sim/compare_records.py esd-diode-clamp-cv 20260819-053140-72b44e8 20261221-183056-1363542`,
and likewise from `20261221-071332-d655221`; the subset records agree with
it bit for bit at the 3 points they share). The grid record supersedes
that 25/45 one, and with `20261221-194457-1363542` and
`20261221-195609-d1d3a61` it put the complete-grid pd2nw C-V issue #222
had open on file. Every window probe is at its maximum over the 45
measured points at `ss_125c_2.97v`, §9.4's binding corner.

**Junctions, both legs, binding corner.** Measures are `cap_{base,f*}_opv`
and `cap_pd2nw_{base,f*}_padopv` at `ss_125c_2.97v` unless a note moves
them.

| Clamp width per leg | Fingers per leg | nd2ps, pad = `vdd_val` | pd2nw, pad = `vdd_val` | Both legs | nd2ps, pad = 3.3 V ᵃ | pd2nw, pad = 3.3 V (`padnom`) | Both legs, pad = 3.3 V |
|---|---|---|---|---|---|---|---|
| 40 µm (drawn) | 20 | 45.030 fF | 64.759 fF | 109.8 fF (0.110 pF) | 44.341 fF | not measured ᵇ | — |
| 222 µm | 111 | 249.919 fF | 359.415 fF | 609.3 fF (0.609 pF) | 246.094 fF | 447.180 fF | 693.3 fF (0.693 pF) |
| 444 µm | 222 | 499.837 fF | 718.830 fF | 1218.7 fF (1.219 pF) | 492.187 fF | 894.359 fF | 1386.5 fF (1.387 pF) |
| 668 µm | 334 | 752.008 fF | 1081.484 fF | 1833.5 fF (1.833 pF) | 740.498 fF | 1345.568 fF | **2086.1 fF (2.086 pF)** |

ᵃ The same `cap_f*_opv` read at `ss_125c_3.30v`, where `vdd_val` is itself
3.3 V. This leg's junction sees only the pad (its anode is VSS), so that
reading is the pad-at-3.3 V value — by construction, the two points sharing
a process section and a temperature. ᵇ The receiver-rail bias is measured
on the window arrays only. A drawn 20-finger array is 20/334 of
`cap_pd2nw_f334_padnom` by the linearity the record shows (the three
`padnom` readings stand 1 : 2 : 3.009, the finger counts), about 80.6 fF —
a scaling, not a recorded reading, so it is left out of the table.

Three things follow.

1. **The window fits on its junctions to 444 µm per leg and not clearly at
   668 µm.** The two legs are 0.609, 1.219 and 1.833 pF at the three
   widths with the pad at `vdd_val`. The first two leave 1.39 and 0.78 pF
   for metal. The last leaves 167 fF, and §10.3's VSS-only tile alone
   already measures 95.071 fF of pad metal at that width.
2. **Pad = VDD is not the VDD-side leg's worst case.** §10.5a grades this
   leg with the pad at `vdd_val`, its junction at 0 V, as its maximum. That
   holds only while the pad never rises above VDD. The eye benches hold the pad's
   high level at the receiver's 3.3 V while this block's supply runs its
   own axis, so at the 2.97 V corner the junction is 0.33 V forward, not at
   0 V: `cap_pd2nw_f334_padnom` is 1345.568 fF, 1.244× `cap_pd2nw_f334_padopv`.
   With the pad at 3.3 V the two junctions at 668 µm are 2.086 pF, over
   the budget before any metal. The same bias at 3.63 V reverses the
   junction by 0.33 V and lowers the leg (`cap_pd2nw_f334_padnom` 967.133 fF),
   so the binding point for this bias is the 2.97 V corner too. The nd2ps
   leg moves the other way and by less: 740.498 fF at 3.3 V against
   752.008 fF at 2.97 V.
3. **The stripe figures undercount the drawn fingers.** `cap_f111_opv`
   reads 249.919 fF where §9.4's `cap_w222_opv` has 213.137 fF (+17.3 %),
   and `cap_f222_opv` 499.837 fF against `cap_w444_opv`'s 425.939 fF
   (+17.3 %): a folded finger carries P/A = 3/µm, the stripe 2/µm. §9.4's
   640.0 fF extrapolation for 667 µm is 752.008 fF as drawn (+17.5 %), now
   simulated rather than extrapolated.

**Pad totals against the 2 pF budget.** Junctions from the table above;
metal as noted.

| Clamp width per leg | Metal, lower bound ᶜ (`OUTP` / `OUTN`) | Total, pad = `vdd_val` (`OUTP` / `OUTN`) | vs. 2 pF | Total, pad = 3.3 V (`OUTP` / `OUTN`) | vs. 2 pF |
|---|---|---|---|---|---|
| 40 µm (drawn), §10.5a's measured metal | 54.548 / 36.268 fF | 164.3 / 146.1 fF (0.164 / 0.146 pF) | Fits, 92–93 % headroom | — ᵇ | — |
| 222 µm | 76.6 / 58.3 fF | 685.9 / 667.7 fF (0.686 / 0.668 pF) | Fits, 66–67 % headroom | 769.9 / 751.6 fF (0.770 / 0.752 pF) | Fits, 61–62 % headroom |
| 444 µm | 108.1 / 89.8 fF | 1326.8 / 1308.5 fF (1.327 / 1.309 pF) | Fits, 34–35 % headroom | 1494.7 / 1476.4 fF (1.495 / 1.476 pF) | Fits, 25–26 % headroom |
| 668 µm | 137.4 / 119.2 fF | 1970.9 / 1952.6 fF (1.971 / 1.953 pF) | 1.5–2.4 % headroom, on a lower bound | 2223.5 / 2205.2 fF (2.223 / 2.205 pF) | **Exceeds by 10–11 %** |
| 668 µm with a 4 µm Metal1 gather bus (§10.3) | 238.0 / 219.7 fF | 2071.5 / 2053.2 fF (2.071 / 2.053 pF) | **Exceeds by 3–4 %** | — | — |

ᶜ The metal column is a lower bound, not a measurement of a two-leg pad.
It adds §10.3's block-level pad + interconnect for the VSS-only tile
(34.251, 65.752, 95.071 and 195.627 fF) to the increment the drawn assembly
adds over its own bare pad: §10.5a's 54.548 / 36.268 fF less §10.3's
12.185 fF, i.e. 42.363 / 24.083 fF of driver routing and the 20-finger
VDD-side spine. At window size the VDD-side array's own metal — bus, spine
and well at 111 to 334 fingers — is drawn nowhere, because
`layout/scripts/pad_pitch_fit_study.py` has no `pd2nw` branch. The 668 µm
totals are higher than the table's, and the pad-at-`vdd_val` row's 29 fF of
headroom on `OUTP` is not margin a real pad could count on.

**Verdict: with both legs the pad fits the ≤ 2 pF budget up to 444 µm of
clamp per leg at either pad voltage — 1.33 pF with the pad at `vdd_val`,
1.50 pF with it at the receiver rail — and does not fit at the
conservative end of §2b's window.** At 668 µm per leg the junctions alone
are 1.833 pF at `vdd_val` and 2.086 pF at 3.3 V. §9.5's "0.652 pF worst
case, 67 % headroom" and §10.3's "0.735 pF" are VSS-side-leg readings on
the stripe geometry; they are not the window verdict for the pad issue #210
made. The drawn pad is unaffected: at 20 fingers per leg §10.5a's 0.164 pF
total stands, and the receiver-rail bias would add about 16 fF to its pd2nw
term by the scaling of note ᵇ.

**What this does not establish.**

- **Whether two window-sized arrays fit the slot at all.** §10.2's fold
  holds one leg to 325.4 µm of the 350 µm pitch with 24.6 µm to spare; a
  second array of the same size has not been drawn beside it.
- **The metal of a window-sized two-leg pad** (note ᶜ).
- **What the receiver-rail bias costs in current.** `padnom` is a
  small-signal reading at one forward bias, 0.33 V; the DC current that
  bias drives through the leg is issue #848's question.

**Filed as a design finding, #859.** Per the issue's own step 5,
the 668 µm end exceeding 2 pF goes to the operator: narrowing the window,
sizing the two legs differently or changing the clamp topology is a
DR-0011 question, and this section does not answer it. DR-0015's statement
that the existing HBM sizing is "already measured against the >=2 pF
capacitance budget across the full window" rests on §9.5's single-leg
figures; correcting it takes a correction record, which this section does
not write.

Artifacts: `sim/esd-diode-clamp-cv/records/20261221-183056-1363542.md`
(raw logs named by `manifests/artifacts/esd-diode-clamp-cv-20261221-183056-1363542.manifest.json`);
testbench `sim/esd-diode-clamp-cv/testbench/esd_diode_clamp_cv.spice`,
`sim/esd-diode-clamp-cv/testbench/tb.json`. Metal terms re-used unchanged
from §10.3 and §10.5a.

### 10.5c. Issue #859: the 444 µm two-leg candidate, drawn and measured (2026-12-22)

§10.5b left the window verdict open at its conservative end and sent the
choice to a decision: #859. The fleet's attended `--yolo` round
`20261222-r47` auto-selected `size-444` — keep the 2 pF budget and the
2 kV HBM target and size both legs at 444 µm (3 mA/µm) — which is recorded
as **DR-0024 (Proposed)**,
`spec/decisions/0024-clamp-sizing-444um-both-legs.md`, with the margin it
gives up at the 2 mA/µm end; DR-0025 (Proposed) corrects DR-0015's
"across the full window" statement. This section measures that candidate:
it is the drawn-and-extracted counterpart of §10.5b's lower-bound metal,
and it changes no limit. The committed 20-finger assembly is untouched.

**The candidate.** `layout/scripts/gen_pad_ring_assembly.py` gained
`--n-fingers`, and the same generator that draws the signed-off assembly
draws the sized one, both legs per pad, as a separate stream
(`gf180_tmds_pad_ring_assembly_n222`; the default 20-finger streams
re-draw `klt diff`-`equivalent`). Its 222 fingers per leg are
`clamp_rows(222)` = `[120, 102]`, the fold of §10.2. Everything below was
produced under the pinned grading build `klayout-tools==0.10.0` (deck
`gf180mcu` `sha256:09232d1d…`, `released: true`; PDK `gf180mcuD` at
open_pdks `f6eeac7dad08`), from
`layout/gds/gf180_tmds_pad_ring_assembly_n222.gds`, sha256
`0c359202c2141928b0348eccdf3d5f84367c422ea09851439c281beaebfbb980` —
the `provenance.input.content_hash` of all three reports, each
`status: match` under `klt drc --check` / `klt extract --check`. Commands:
`layout/README.md`, "The 444 µm two-leg candidate".

**The whole structure against the slot.** `--n-fingers` prints each slot's
whole two-leg extent from the flattened GDS — every shape above the supply
straps, both clamp arrays with their implants and markers, contacts, gather
buses and spines, both tap rows and their bars, the Nwell and its landing
tap, the via stack and the Metal5 plate and opening:

| | along the ring (x) | depth (y) |
|---|---|---|
| 222-finger candidate, per slot | **329.500 µm** of the 350 µm slot (x 8.200–337.700; 8.2 µm west, 12.3 µm east spare) | 18.800–45.900 µm above the straps (27.1 µm); with the straps at y 2–16, the slot's content ends 29.1 µm short of the 75 µm depth |
| committed 20-finger assembly, per slot | 69.500 µm (x 138.200–207.700) | 18.000–43.000 µm (25.0 µm) |

329.5 µm is `require_fits_pad_pitch(222)`'s 325.4 µm plus the 4.1 µm the
Nwell tap and margin add west of the array — the term the one-leg
arithmetic does not carry, and why the structure sits 8.2 µm from one slot
edge and 12.3 µm from the other. The two slots' structures sit 20.5 µm
apart across the slot boundary, Nwell to Nwell 33.8 µm (the west pad's ends
at x = 324.4, the east pad's begins at x = 358.2). **Under DR-0019
(Proposed)** the stock cell is 75 µm along
the ring and 350 µm deep; a 329.5 µm structure does not fit one 75 µm
slot, and the depth is not what limits it. A pass against 350 µm therefore
does not show this pad fits the ring as DR-0019 reads it; the committed
20-finger structure, at 69.5 µm, still does. Which reading the ring takes
is DR-0019's follow-up, not this section's.

**DRC and extraction.** `klt drc --deck gf180mcu`: `status: clean`, 0
violations, 76 rules checked, the same rule set the signed-off assembly
is clean on. `klt extract --deck gf180mcu --pdk gf180mcuD`:
`diode_nd2ps_06v0: 444`, `diode_pd2nw_06v0: 444`, `nfet: 338`; every
clamp finger extracts at `area_um2 = 2.0`, `perimeter_um = 6.0`, the
geometry the #850 records simulate, so per leg 444 µm² and 1332 µm.
Polarity and connectivity, per pad: 222 `diode_nd2ps_06v0` with anode
`VSS` and cathode `OUTP` (resp. `OUTN`), and 222 `diode_pd2nw_06v0` with
anode `OUTP` (resp. `OUTN`) and cathode `VDD`. 8 nets, 8 pins, no dead
metal, no merged or split net labels. No failure to report. LVS and ERC
were not run on the candidate: their request documents and reference
netlists exist for the 20-finger stream only, and the candidate is not a
signed-off cell.

**Metal, measured.** `klt extract --deck gf180mcu --parasitics --pdk
gf180mcuD`, each output net's own `capacitance_ff`:

| Net | Metal1 (`metal0`) | Metal2 | Metal3 | Metal4 | Metal5 plate | **Total** | 20-finger assembly, same pin | §10.5b's lower bound |
|---|---|---|---|---|---|---|---|---|
| `OUTP` | 130.136 fF | 26.923 fF | 0.159 fF | 0.146 fF | 6.662 fF | **164.027 fF** | 56.893 fF | 108.1 fF |
| `OUTN` | 130.136 fF | 5.625 fF | 0.159 fF | 0.146 fF | 6.662 fF | **142.728 fF** | 35.595 fF | 89.8 fF |

`by_layer` is indexed over the deck's metals, `metal0` = Metal1 through
`metal4` = Metal5; every other term is the 20-finger assembly's own, and
the whole growth is Metal1: +82.5 fF, both arrays' gather buses at a
311.4 µm row span against 51.4 µm and the tap bars with them. §10.5b's
metal was **55.9 fF (`OUTP`) / 52.9 fF (`OUTN`) too low** — it carried
the VDD-side array's metal as the 20-finger spine's increment — which is
why its totals were a lower bound and are superseded here for 444 µm.

*Junction capacitance is not counted twice.* The deck's parasitic table
covers Metal1–Metal5 only; there is no diffusion entry in `by_layer`, so
the junction enters these totals once, from the ngspice records. *Model
coverage.* The extraction is a first-order lumped R-C (§6): the deck
curates no lateral, same-layer sidewall coupling coefficient for any
metal level, so every coupled pair reports `lateral_levels: []`, and the
inter-level coupling it does list is the 20-finger assembly's own
(`OUTP`: 2.692 fF to `VSS`, 0.760 fF to `TAIL`, 0.083 fF to `VDD`;
`OUTN`: 0.097 fF to `VSS`, 0.083 fF to `VDD`) although the candidate's
Metal1 capacitance is 2.7× the 20-finger assembly's. Those terms are
bias-dependent and are listed,
not added; the lateral coupling a 329 µm bus beside its supply straps
would add is not modelled by this tool.

**Per-pad totals over PVT.** Metal as measured above (PVT-independent);
junctions from the three #850 records of §10.5b on the same finger
geometry — `20261221-183056-1363542` (the grid),
`20261221-194457-1363542` (the `ss` points at 27 and 125 °C) and
`20261221-195609-d1d3a61` (the `fs` points at −40 and 27 °C) — a point
read from whichever record measured it:

- pad = VDD: `cap_f222_opv` + `cap_pd2nw_f222_padopv` from the same point.
- pad = 3.3 V: `cap_f222_opv` from the same process and temperature on the
  3.30 V supply + `cap_pd2nw_f222_padnom` from the target point.

Reproduce with `python3 layout/scripts/pad_cap_totals.py --parasitics
layout/drc_reports/gf180_tmds_pad_ring_assembly_n222.parasitics.json
--fingers 222`; the last column names the records each row reads.

| corner-id | OUTP, pad = VDD [fF] | OUTN, pad = VDD [fF] | OUTP, pad = 3.3 V [fF] | OUTN, pad = 3.3 V [fF] | records |
|---|---|---|---|---|---|
| `tt_-40c_2.97v` | 1125.099 | 1103.800 | 1188.114 | 1166.815 | 183056 |
| `tt_-40c_3.30v` | 1118.824 | 1097.526 | 1118.824 | 1097.526 | 183056 |
| `tt_-40c_3.63v` | 1113.183 | 1091.885 | 1077.594 | 1056.296 | 183056 |
| `tt_27c_2.97v` | 1187.185 | 1165.887 | 1273.717 | 1252.418 | 183056 |
| `tt_27c_3.30v` | 1180.594 | 1159.296 | 1180.594 | 1159.296 | 183056 |
| `tt_27c_3.63v` | 1174.685 | 1153.387 | 1130.390 | 1109.091 | 183056 |
| `tt_125c_2.97v` | 1271.907 | 1250.608 | 1424.522 | 1403.224 | 183056 |
| `tt_125c_3.30v` | 1264.952 | 1243.654 | 1264.952 | 1243.654 | 183056 |
| `tt_125c_3.63v` | 1258.743 | 1237.444 | 1195.856 | 1174.557 | 183056 |
| `ff_-40c_2.97v` | 1028.992 | 1007.693 | 1085.705 | 1064.407 | 183056 |
| `ff_-40c_3.30v` | 1023.344 | 1002.046 | 1023.344 | 1002.046 | 183056 |
| `ff_-40c_3.63v` | 1018.268 | 996.969 | 986.237 | 964.939 | 183056 |
| `ff_27c_2.97v` | 1084.869 | 1063.571 | 1162.748 | 1141.449 | 183056 |
| `ff_27c_3.30v` | 1078.937 | 1057.639 | 1078.937 | 1057.639 | 183056 |
| `ff_27c_3.63v` | 1073.619 | 1052.321 | 1033.753 | 1012.455 | 183056 |
| `ff_125c_2.97v` | 1161.119 | 1139.820 | 1298.472 | 1277.174 | 183056 |
| `ff_125c_3.30v` | 1154.859 | 1133.561 | 1154.859 | 1133.561 | 183056 |
| `ff_125c_3.63v` | 1149.271 | 1127.973 | 1092.673 | 1071.375 | 183056 |
| `ss_-40c_2.97v` | 1221.206 | 1199.908 | 1290.522 | 1269.224 | 183056 |
| `ss_-40c_3.30v` | 1214.304 | 1193.005 | 1214.304 | 1193.005 | 183056 |
| `ss_-40c_3.63v` | 1208.099 | 1186.801 | 1168.951 | 1147.652 | 183056 |
| `ss_27c_2.97v` | 1289.501 | 1268.202 | 1384.686 | 1363.387 | 194457 |
| `ss_27c_3.30v` | 1282.251 | 1260.953 | 1282.251 | 1260.953 | 194457 |
| `ss_27c_3.63v` | 1275.751 | 1254.453 | 1227.026 | 1205.728 | 194457 |
| `ss_125c_2.97v` | **1382.695** | **1361.396** | **1550.573** | **1529.275** | 194457 |
| `ss_125c_3.30v` | 1375.044 | 1353.746 | 1375.044 | 1353.746 | 194457 |
| `ss_125c_3.63v` | 1368.214 | 1346.916 | 1299.039 | 1277.740 | 183056, 194457 |
| `fs_-40c_2.97v` | 1125.099 | 1103.800 | 1188.114 | 1166.815 | 183056, 195609 |
| `fs_-40c_3.30v` | 1118.824 | 1097.526 | 1118.824 | 1097.526 | 195609 |
| `fs_-40c_3.63v` | 1113.183 | 1091.885 | 1077.594 | 1056.296 | 195609 |
| `fs_27c_2.97v` | 1187.185 | 1165.887 | 1273.717 | 1252.418 | 183056, 195609 |
| `fs_27c_3.30v` | 1180.594 | 1159.296 | 1180.594 | 1159.296 | 183056 |
| `fs_27c_3.63v` | 1174.685 | 1153.387 | 1130.390 | 1109.091 | 183056, 195609 |
| `fs_125c_2.97v` | 1271.907 | 1250.608 | 1424.522 | 1403.224 | 183056 |
| `fs_125c_3.30v` | 1264.952 | 1243.654 | 1264.952 | 1243.654 | 183056 |
| `fs_125c_3.63v` | 1258.743 | 1237.444 | 1195.856 | 1174.557 | 183056 |
| `sf_-40c_2.97v` | 1125.099 | 1103.800 | 1188.114 | 1166.815 | 183056 |
| `sf_-40c_3.30v` | 1118.824 | 1097.526 | 1118.824 | 1097.526 | 183056 |
| `sf_-40c_3.63v` | 1113.183 | 1091.885 | 1077.594 | 1056.296 | 183056 |
| `sf_27c_2.97v` | 1187.185 | 1165.887 | 1273.717 | 1252.418 | 183056 |
| `sf_27c_3.30v` | 1180.594 | 1159.296 | 1180.594 | 1159.296 | 183056 |
| `sf_27c_3.63v` | 1174.685 | 1153.387 | 1130.390 | 1109.091 | 183056 |
| `sf_125c_2.97v` | 1271.907 | 1250.608 | 1424.522 | 1403.224 | 183056 |
| `sf_125c_3.30v` | 1264.952 | 1243.654 | 1264.952 | 1243.654 | 183056 |
| `sf_125c_3.63v` | 1258.743 | 1237.444 | 1195.856 | 1174.557 | 183056 |

`183056` = `20261221-183056-1363542`, `194457` =
`20261221-194457-1363542`, `195609` = `20261221-195609-d1d3a61`. A row
names two records when its own point came from a re-run and the 3.30 V
point its pad-at-3.3 V VSS-side leg is read from came from the grid, or
the reverse.

**Worst case against 2 pF.** Every column's maximum is at
`ss_125c_2.97v`, §9.4's binding corner, where the metal-free junction
sums reproduce §10.5b's table to the fF (1382.695 − 164.027 = 1218.668
against 1218.7; 1550.573 − 164.027 = 1386.546 against 1386.5):

| | `OUTP` | `OUTN` |
|---|---|---|
| pad = VDD | **1.383 pF**, 617.3 fF (30.9 %) headroom | **1.361 pF**, 638.6 fF (31.9 %) headroom |
| pad = 3.3 V | **1.551 pF**, 449.4 fF (22.5 %) headroom | **1.529 pF**, 470.7 fF (23.5 %) headroom |

All 180 totals of the table are below 2 pF. The tightest margin is
`OUTP` with the pad at the receiver rail: 449.4 fF, 22.5 %.

**Verdict.** With both legs at 444 µm and its metal measured rather than
bounded, the pad fits the ≤ 2 pF budget at every one of the 45 PVT points
at both pad voltages, with 22.5 % to spare in the worst case — against
the 25–26 % the lower-bound metal of §10.5b implied, and 31–32 % with the
pad at VDD. The structure fits DR-0011's 350 µm slot with 8.2 µm to
spare, and is DRC-clean and extracts as 444 + 444 fingers of the simulated
geometry. This is the evidence for DR-0024's width; it is not a
qualification (DR-0015), and no ratified text changes until that record
is ratified.

**What this does not establish.**

- **Adoption.** The signed-off assembly still draws 20 fingers per leg;
  moving it to 222 is DR-0024's follow-up, with the LVS/ERC re-sign-off
  and the post-layout evidence taken on the new DUTs.
- **The pitch as DR-0019 reads it.** The candidate fits a 350 µm
  along-ring slot; it does not fit a 75 µm one.
- **The current the forward-biased VDD-side leg returns** (#848) at 222
  fingers per leg, where the leg has 11.1× the drawn area.
- **HBM and CDM robustness.** The width rests on a literature density the
  PDK does not source; 3 mA/µm is the middle of its range, and the 2 kV
  target is not covered if the true density is 2 mA/µm (DR-0024, "What
  this gives up").

Artifacts: `layout/gds/gf180_tmds_pad_ring_assembly_n222.gds`,
`layout/drc_reports/gf180_tmds_pad_ring_assembly_n222.{drc.json,drc.txt,extract.json,parasitics.json}`,
`layout/scripts/pad_cap_totals.py`; junction records and testbench as in
§10.5b. No new simulation was run for this section.

### 10.5d. Issue #834: the drawn pad graded against 2 pF (2026-12-23)

`sim/pad-cap-budget` measures each output pad's total capacitance in one AC
circuit and limits it to 2 pF (DR-0013 row 10), where the tables above add
separate readings by hand. **The geometry is the committed assembly's, 20
fingers per clamp leg.** It is not an HBM-sized pad, so row 10 stays a
declared gap in `signoff/analog-spec.json`.

**Envelope**: `sim/pad-cap-budget/envelopes/20261223-085436-b183dbc.json`,
all 45 points of the `mos` grid, every one passing (fleet job
`klt-sim-b233a955edd5`, ngspice-47). Each pad is biased twice: at `vdd_val`,
and at the receiver rail's nominal 3.3 V. All four totals, and every
junction reading, peak at `ss_125c_2.97v`:

| Pad | Pad voltage | Metal | nd2ps leg | pd2nw leg | Worst total | Headroom to 2 pF |
|---|---|---|---|---|---|---|
| `OUTP` | `vdd_val` (2.97 V) | 56.893 fF | 45.030 fF | 64.759 fF | 166.683 fF | 1833.3 fF (91.7 %) |
| `OUTP` | 3.3 V | 56.893 fF | 44.341 fF | 80.573 fF | **181.807 fF** | 1818.2 fF (90.9 %) |
| `OUTN` | `vdd_val` (2.97 V) | 35.595 fF | 45.030 fF | 64.759 fF | 145.384 fF | 1854.6 fF (92.7 %) |
| `OUTN` | 3.3 V | 35.595 fF | 44.341 fF | 80.573 fF | **160.509 fF** | 1839.5 fF (92.0 %) |

The 3.3 V case binds because it puts the pd2nw junction 0.33 V forward at
the 2.97 V corner (§10.5b, item 2). Read the worst totals from the report's
`max` field. Its `worst_case` field gives the reading closest to any limit,
which here is the smallest one, next to the near-zero floor that catches a
dead probe.

**This replaces §10.5a's totals.** Its 164.337 fF (`OUTP`) and 146.057 fF
(`OUTN`) used the metal extracted before PR #889 re-signed off the assembly:
54.548 and 36.268 fF, now 56.893 and 35.595 fF. The junction readings have
not moved. They match the three records of §10.5b within 5e-7 at all 45
points, with the 334-finger `padnom` reading scaled by 20/334. That scaled
value, about 80.6 fF in §10.5b's note ᵇ, is now measured at 80.573 fF.

**Left out: net-to-net coupling.** The metal term is the extraction's
net-to-ground `capacitance_ff`. Naming the two pads as critical nets makes
the extractor add their same-layer sidewall coupling to the crossover
coupling it always reports. Run on a copy of the committed GDS (sha256
`375d3fe2…`), which reproduces both metal terms exactly:

```
uvx --from "klayout-tools==0.10.0" klt extract --deck gf180mcu --parasitics \
    --pdk gf180mcuD --critical-net OUTP --critical-net OUTN --format json \
    -o out.spice gf180_tmds_pad_ring_assembly.gds
```

| Pad | Crossover only | With sidewall coupling | Largest partner | Share of 2 pF |
|---|---|---|---|---|
| `OUTP` | 3.535 fF | 10.780 fF | `TAIL`, 7.988 fF | 0.54 % |
| `OUTN` | 0.180 fF | 7.424 fF | `TAIL`, 7.228 fF | 0.37 % |

Counted in full as load to ground, it would raise the worst totals to 192.6
and 167.9 fF.

**Also not covered.** The driver's drain junctions share the pad net but are
outside row 10's budget. The receiver rail's ±10 % is `Proposed` in DR-0013
and is not graded.

When the assembly adopts another pad, `sim/tests/test_pad_cap_budget.py`
fails until `tb.json` carries the new extraction's metal and clamp sizes and
the grid is re-run.

### 10.6. Links (issues #143, #149)

- Fit-study generator: `layout/scripts/pad_pitch_fit_study.py`.
- Drawn tiles: `layout/gds/pad_pitch_fit_n{20,111,222,334}.gds`,
  `layout/gds/pad_pitch_fit_n334_wide_bus.gds`.
- Evidence: `layout/drc_reports/pad_pitch_fit_*.fit.json` (computed fit
  margins), `*.drc.{json,txt}` (DRC), `*.extract.json` (device recognition),
  `*.parasitics.json` (capacitance/resistance), `*.components.json` (ring
  continuity).
- Clamp capacitance re-used unchanged from §9.4:
  `sim/esd-diode-clamp-cv/records/20260819-053140-72b44e8.md`.
- Landed block-level assembly generator (issue #149):
  `layout/scripts/gen_pad_ring_assembly.py`.
- Evidence: `layout/drc_reports/gf180_tmds_pad_ring_assembly*.{drc,extract}.json`,
  `layout/drc_reports/gf180_tmds_pad_ring_assembly.parasitics.json`,
  `layout/lvs_reports/gf180_tmds_pad_ring_assembly*.lvs.{json,txt}`.
- Decision records consumed, not re-litigated: `spec/decisions/0011-pad-esd-strategy.md`
  (DR-0011, the 350/75 µm pitch and ring-continuity requirements this is
  checked against), `spec/decisions/0010-pdk-variant.md` (DR-0010).
- Tool gap filed under CLAUDE.md's friction protocol:
  [klayout-tools#1370](https://github.com/2AMLogic/klayout-tools/issues/1370).
- Follow-up implementation issue: #149 (adopt this geometry in
  `gf180_tmds_pad_ring_assembly`). Parent decomposition: #142.
