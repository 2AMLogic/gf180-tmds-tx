# DR-0023: Sourcing the rise/fall, eye and jitter rows from DVI 1.0 chapter 4

**Status: Proposed.** Supplies the citations DR-0013 §3 says are missing for
its rise/fall row (row 5), passing-eye row (row 6) and total-jitter row
(row 3), and lists what DVI 1.0 chapter 4 requires that DR-0013 has no row
for. The operator rules on the proposed changes, including a new measure
for ratified row 3, a looser ceiling and a new floor for row 5, and the
withdrawal of ratified row 7 (Decision §7). Accepting the record adopts the
citations and the scope decisions only. Each TP2 row is adopted separately,
once the evidence it needs is on record (Decision §9).
Numbered 0023 because 0021 is reserved by #831 (PR #856) and
0022 by #849 (PR #864) at the time of drafting.

## Context

DR-0013 §3 marks row 5 (10–90 % rise/fall ≤ 20 % of the UI) and row 6
(eye ≥ 200 mV and ≥ 0.75 UI) `Proposed` because no formal DVI 1.0 rise/fall
or eye-mask figure "is cited anywhere in this repository"
(`spec/decisions/0013-operating-conditions.md:113-114`), and carries row 3's
0.25 UI as "not independently re-derived from a formal DVI 1.0 citation"
(`:111`). `signoff/analog-spec.json` records rows 5 and 6 as
`ratified: false`; the grader lists them under `unratified_rows` and holds
T1 item 5 (analog) at `partial_coverage` whatever the envelopes show
(`signoff/README.md`, "#5 corner verification — analog").

The citation exists. *Digital Visual Interface (DVI) Specification*,
Revision 1.0, Digital Display Working Group, 2 April 1999, is the public
text DR-0016 already cites for the encoder's algorithm
(`spec/decisions/0016-dvi-mode-framing-and-data-island-boundary.md:69-70`).
Its chapter 4, "T.M.D.S. Electrical Specification", is the transmitter's
electrical specification. DR-0002 dates the block's electrical definition
(DC-coupled, 50 Ω to 3.3 V, ~10 mA sink) to it without naming a clause.

**How it was read (2026-12-21).** A 76-page copy of the DDWG release whose
title page reads "Digital Visual Interface (DVI) Specification Version 1.0",
"Revision 1.0", "02 April 1999", author "Digital Display Working Group
(DDWG)". Chapter 4 is pages 33 to 42 and §2.4 is page 19. On the rendered
page 37, Figure 4-6 shows the two tips of the hexagon at (0.15, 0) and
(0.85, 0) and its four shoulders at x = 0.32 and 0.68, y = ±0.25.
The outer limits are at ±0.65. §4.7.6 gives the sampling procedure.
[DVI 1.0, Figure 4-6](https://glenwing.github.io/docs/DVI-1.0.pdf#page=37)

**The copy this record cites.** The PDF is copyrighted and is not committed.
It is pinned by content, so a later reader can tell whether they hold the
same bytes:

- URL: <https://glenwing.github.io/docs/DVI-1.0.pdf>, retrieved 2026-12-22
- Size: 1306373 bytes; 76 pages
- SHA-256: `4a4575086567487c9942fc50cb1f2f1a0b74ec92662e40810f7875ee7eb6a07d`

This is a third-party copy, not a file obtained from the DDWG. Its PDF
metadata carries a 1999-04-02 creation date, the creator "PDFescape
Desktop" and a 2017-08-19 modification date. The hash identifies the copy
read; it does not authenticate it against the original release.

§4.6 says Table 4-9 marks normative values in bold. The numerical entries
in this copy do not clearly show that distinction. The transmitter clock
limit is also explicit in Table 4-4. Bold in the summary below marks this
record's own emphasis.

**What moved while #843 was queued.** The issue quotes the row 5 evidence as
it stood under #816's measure. Two changes have landed since, and this
record uses the current figures throughout:

- #827 (PR #853) re-measured row 5 between 10 % and 90 % of each edge's own
  settled levels. Both driver eye benches now pass at all 90 corners
  (envelopes `20261221-172854-912c5fd`); the real-mux bench's worst point is
  0.1974 UI against the 0.20 UI bound.
- #848 (PR #852) recorded what each output pad's VDD-side clamp does while
  a powered sink holds the pads up and this block's rail is off, at 0 V or
  driving (`sim/pad-clamp-sink-powered/records/20261221-171645-098b891.md`).
  That record bears on the standby row the Architect's comment on #843 asks
  this record to define.

The live rate is 480p, 270 Mbps; 742.5 Mbps is deferred with no clock path
(DR-0017, Proposed). Limits are stated at both rates because evidence
exists at both and the #816 decision is at 742.5 Mbps.

## What chapter 4 says

### Test points, load and units

- **Units (chapter 4 preamble).** `T_pixel` is the clock period. `T_bit` is
  one tenth of it, "also referred to as one Unit Interval, or UI".
- **Test points (Figure 4-4).** TP1, the transmitter's pins, "is not
  utilized for testing". The transmitter is tested at **TP2**, which
  includes the network from the transmitter to the connector and the
  connector to the cable assembly. The receiver is tested at TP3.
- **Load (§4.3, Figure 4-5).** Transmitter testing uses 50 Ω ± 1 % to AVcc
  on each signal line, at TP2.
- **Signal (§4.1).** Current drive develops the signal across the receiver's
  termination; AVcc sets the high level; the differential signal swings
  between +Vswing and −Vswing, twice the single-ended swing.

### Limits

| Where | Item | Limit |
|---|---|---|
| Table 4-1 (maximum ratings, §4.2) | Termination supply `AVcc` | 4.0 V |
| Table 4-1 | Signal voltage on any signal wire; common-mode voltage on any pair | −0.5 to 4.0 V; −0.5 to 4.0 V |
| Table 4-1 | Differential-mode voltage on any pair; termination resistance; storage temperature | ± 3.3 V; 0 Ω to open circuit; −40 to 150 °C |
| Table 4-2 (required operating conditions, §4.2) | `AVcc`; termination resistance; operating temperature range | **3.3 V ± 5 %**; 50 Ω ± 10 %; 0 to 70 °C |
| Table 4-3 (transmitter DC, at TP2) | Single-ended high level, `V_H` | **AVcc ± 10 mV** |
| Table 4-3 | Single-ended low level, `V_L` | AVcc − 600 mV ≤ `V_L` ≤ AVcc − 400 mV |
| Table 4-3 | Single-ended swing, `V_swing` | 400 mV ≤ `V_swing` ≤ 600 mV |
| Table 4-3 | Single-ended standby (off) output voltage, `V_OFF` | **AVcc ± 10 mV** |
| Table 4-4 (transmitter AC, at TP2, §4.3) | Rise/fall time, 20 %–80 % of `V_swing` | **75 ps ≤ t_r, t_f ≤ 0.4 `T_bit`** |
| Table 4-4 | Intra-pair skew at the transmitter connector, max | **0.15 `T_bit`** |
| Table 4-4 | Inter-pair skew at the transmitter connector, max | **0.20 `T_pixel`** |
| Table 4-4 | Clock jitter, max | **0.25 `T_bit`** |
| Figure 4-6 (normalized eye mask, at TP2) | Keep-out inside the eye | Hexagon with corners (0.15, 0), (0.32, ± 0.25), (0.68, ± 0.25) and (0.85, 0), in bit time and average differential swing |
| Figure 4-6 | Overshoot; undershoot, relative to the average differential swing | 15 % max; 25 % max |
| §4.6, Table 4-9 | Total clock jitter at TP2; TP2 to TP3; TP3 | 0.25 UI; 0.165 UI; 0.30 UI |
| Table 4-5 (receiver DC, at TP3, §4.4) | Behaviour when the transmitter is disabled or disconnected | AVcc ± 10 mV |

Three notes on the table:

- **Figure 4-6.** §4.3: the transmitter's output levels at TP2, terminated
  as in Figure 4-5, "shall" meet the normalized eye diagram "for all
  channels under all operating conditions specified in Table 4-2". Time is
  normalized to the bit time at the test frequency and amplitude to the
  average differential swing voltage. The average logic one is at +0.5 and
  the average logic zero at −0.5. The standard's own arithmetic: `V_high`
  is at most 780 mV and at least 200 mV, `V_low` at most −200 mV and at
  least −780 mV, so the minimum opening at the transmitter is 400 mV. The
  text after the figure says the mask "is not used for response time and
  clock jitter specifications, but specifies the clock to data jitter
  indirectly".
- **Table 4-9.** §4.6: "The differential clock of the T.M.D.S. link shall
  meet the total jitter specifications defined in Table 4-9." Clock-to-data
  jitter is not in the table; the system shall produce the receiver's eye
  (Figure 4-7) at TP3. The table carries one footnote, on the assumption of
  a Gaussian distribution behind the TP2-to-TP3 figure. Arithmetically the
  TP3 figure is the root-sum-square of the other two (√(0.25² + 0.165²) =
  0.300), and the TP2 figure is the 0.25 `T_bit` Table 4-4 lists.
- **Not transmitter requirements.** Table 4-5 (receiver at TP3):
  differential input 150 to 1200 mV; input common mode `AVcc − 300` to
  `AVcc − 37` (the row prints no unit; read as mV). Table 4-6 (receiver AC
  at TP3): sensitivity 150 mV, maximum input 1560 mV peak to peak, skew
  allowances 0.4 `T_bit` intra-pair and 0.6 `T_pixel` inter-pair. Table 4-7
  (receiver impedance at TP3): 100 ± 10 Ω at the termination, 100 ± 20 Ω
  through a mated connector, TDR rise time 75 ps, 500 ps exception window.
  Table 4-8 (cable assembly, informative): 0.25 `T_bit` and 0.4 `T_pixel`.

### The same limits in time

| Quantity | 270 Mbps (480p, live) | 742.5 Mbps (720p60, deferred) |
|---|---|---|
| `T_bit` (one UI) | 3.7037 ns | 1.3468 ns |
| `T_pixel` | 37.037 ns | 13.468 ns |
| Rise/fall ceiling, 0.4 UI | 1.481 ns | 538.7 ps |
| Rise/fall floor | 75 ps | 75 ps |
| DR-0013 row 5 today, 0.20 UI | 740.7 ps | 269.4 ps |
| Intra-pair skew, 0.15 UI | 555.6 ps | 202.0 ps |
| Inter-pair skew, 0.20 `T_pixel` | 7.407 ns | 2.694 ns |
| Clock jitter, 0.25 UI | 925.9 ps | 336.7 ps |
| Clock jitter as a standard deviation at ±6 sigma, assuming all jitter is Gaussian random jitter | 77.2 ps | 28.1 ps |

### Measurement procedures (§4.7)

| Clause | What it fixes |
|---|---|
| §4.7.1 | Two patterns: a (2^23 − 1)-bit pseudo-random sequence for pixel-error-rate measurements, and a "half clock" of alternating `0x3FF` and `0x000` characters for the other measurements |
| §4.7.2 | The normalized 1 and 0 levels are the half-clock pattern's average high and low amplitudes, taken where ringing has subsided; they set the swing and normalize the eye |
| §4.7.3 | Eye and jitter measurements trigger on a clock recovered from the transmit stream through a low-pass filter of 20 dB/decade rolloff and a −3 dB point of 4 MHz, which removes the low-frequency jitter the receiver tracks |
| §4.7.4 | Rise/fall: a differential measurement across the pair with the Figure 4-5 load, both edges, half-clock pattern, between the normalized 20 % and 80 % levels; averaging recommended; the instrument's own rise time removed by root-sum-square and required below a third of the signal's |
| §4.7.5 | Skew: the time difference at the normalized 50 % crossover with the Figure 4-5 load, two single-ended probes, the setup's skew calibrated out, every pair measured and the worst case recorded |
| §4.7.6 | Transmitter eye: differential at TP2, 100,000 acquisitions, recovered-clock trigger, pseudo-random data; means and standard deviations at eight locations around the eye, and the eye degraded by ±6 sigma for a 10⁻⁹ pixel error rate |
| §4.7.7 | Jitter: the differential clock's rising edge (`clk+` minus `clk−`) at TP2, recovered-clock trigger, the standard deviation of the 50 % crossings; random jitter at a 10⁻⁹ pixel error rate is ±6 sigma |

## Decision

Proposed. Nothing below takes effect until the operator accepts this
record, and acceptance does not adopt every row at once. §2 to §6 give the
text each row would take. §9 says which parts acceptance adopts and what
evidence each TP2 row waits for.

### 1. Row by row against DR-0013

| DR-0013 | In the repo today | DVI 1.0 chapter 4 | Proposal |
|---|---|---|---|
| §2, receiver rail `AVCC` | 3.3 V ± 10 %, `Proposed`: "no external receiver specification is cited" | Table 4-2: `AVcc` 3.3 V ± 5 %, termination 50 Ω ± 10 %, 0 to 70 °C | Cite Table 4-2 (which states ± 5 %); keep ± 10 % as a local widening (below) |
| Row 1, single-ended swing | 400–600 mV, DR-0002 | Table 4-3: `V_swing` 400–600 mV | Retain the ratified die-pad check into nominal 50 Ω per leg. Cite Table 4-3 for a separate TP2 requirement and qualify the operating tolerance (below) |
| none, absolute low level | No graded check relative to the sink rail | Table 4-3: AVcc − 600 mV ≤ `V_L` ≤ AVcc − 400 mV | New row 16, §6 below |
| Row 2, common mode | 2.8–3.3 V at nominal `AVCC`, DR-0002 and DR-0006 | No transmitter row. Table 4-5 bounds receiver input common mode at TP3 to AVcc − 300 through AVcc − 37 mV | Retain the local DR-0006 nominal-plus-tracking envelope, subject to the simultaneous DC constraints and receiver compatibility discussed below |
| Row 3, total jitter | ≤ 0.25 UI p-p, informative, "at the pad", no bandwidth | Table 4-4: clock jitter ≤ 0.25 `T_bit`, a "shall"; Table 4-9: 0.25 UI at TP2; §4.7.3 and §4.7.7 fix the measure | §4 below |
| Row 4, this block's own jitter | ≤ 0.15 UI p-p, DR-0004 | No counterpart: the standard allocates nothing per block | Retain as a local design constraint, retiring its role as a share of row 3 if §4 is adopted. A new joint budget needs a separate decision (§4) |
| Row 5, rise/fall | 10–90 %, ≤ 0.20 UI, no floor | Table 4-4: 20–80 %, 75 ps ≤ t ≤ 0.4 `T_bit`; §4.7.4 | §2 below |
| Row 6, passing eye | ≥ 200 mV and ≥ 0.75 UI, differential, absolute | Figure 4-6: normalized hexagon, 15 % overshoot, 25 % undershoot; §4.7.6 | §3 below |
| Row 7, output impedance / return loss | "N/A by design"; disposition recorded as undecided (`signoff/analog-spec.json`) | No transmitter requirement. Table 4-7 is the receiver's, at TP3 | §5 below |
| Row 8, device stress | ≤ 3.63 V rated, DR-0002 | No counterpart. Table 4-1 bounds the interface, not the devices | No change |
| Row 9, tail current | 8–12 mA | Internal design target | Retain the internal current range for nominal termination. A tighter range or load-dependent current control is needed to guarantee row 1 across 45–55 Ω (below) |
| Row 10, pad capacitance | ≤ 2 pF per pad, DR-0005/0011 | No counterpart: the load is resistive, and pad and package parasitics are inside the transmitter network that TP2 includes | No change |
| Row 11, ESD | HBM ≥ 2 kV, CDM ≥ 500 V | No counterpart | No change |
| none | — | Table 4-3: `V_H` = AVcc ± 10 mV | New row 12, §6 below |
| none | — | Table 4-3: `V_OFF` = AVcc ± 10 mV | New row 13, §6 below |
| none | — | Table 4-4: intra-pair skew ≤ 0.15 `T_bit` | New row 14, §6 below |
| none | — | Table 4-4: inter-pair skew ≤ 0.20 `T_pixel` | New row 15, §6 below |

**Termination and DC levels.** With ideal current steering and negligible
off-leg leakage, `V_swing ≈ I_tail × R_leg`. The existing 8–12 mA range
gives 400–600 mV into nominal 50 Ω, but 360–660 mV across Table 4-2's
45–55 Ω operating range. To guarantee 400–600 mV with a load-independent
tail current in that ideal model would require
`400 mV / 45 Ω ≤ I_tail ≤ 600 mV / 55 Ω`, or approximately
**8.889–10.909 mA**, before reserving margin for leakage and other
nonidealities. DR-0013's recorded 9.822–10.327 mA at nominal termination
lies inside that interval (an estimated 442–568 mV over 45–55 Ω), but
the benches fix `rterm` at 50 Ω and do not establish that the current
stays there when the load varies.

Proposed: keep row 1's existing 400–600 mV grade explicitly tied to the
nominal 50 Ω die-pad load and row 9's 8–12 mA as the internal current
constraint for that load. The DVI swing limit applies independently at
TP2 with the Figure 4-5 50 Ω ± 1 % fixture. The full 45–55 Ω operating
tolerance also needs qualification, including each leg at its tolerance
endpoints. A row 9 pass does not guarantee it. If the current varies
outside the tighter interval and the swing misses at an allowed load,
the operator must decide on a tighter current specification or driver
design changes, with new evidence, before declaring the operating
range covered.

The `swing_c0/c1/c2` measures in `sim/cml-driver-eye/testbench/tb.json`
subtract the pad minimum from its maximum. A high level of AVcc − 10 mV
and a swing of 600 mV satisfy rows 12 and 1 while putting the low level
at AVcc − 610 mV, outside Table 4-3. Each line needs its own absolute
low-level check at TP2 (new row 16, §6). Rows 1, 12 and 16 apply
simultaneously: passing any two does not stand in for the third.

**Common mode.** For settled levels on a balanced pair,
`V_CM = V_H − V_swing / 2`. At AVcc = 3.3 V, the ideal 8–12 mA and
45–55 Ω extremes give 2.970–3.120 V (AVcc − 330 through AVcc − 180 mV).
Both endpoints satisfy the local row 2, although the 12 mA / 55 Ω case
is 30 mV below Table 4-5's receiver minimum at TP3, even before allowing
for high-level droop or the channel. With rows 1 and 12 satisfied
simultaneously, the settled common mode is constrained to AVcc − 310
through AVcc − 190 mV (2.990–3.110 V at nominal AVcc). Enforcing the
absolute low-level limit as well gives AVcc − 305 through AVcc − 195 mV.
Even these ranges do not by themselves guarantee the receiver minimum.

In particular, row 2's nominal endpoints of 2.8 V and 3.3 V would imply
1.0 V and zero swing respectively with an ideal high level of 3.3 V,
outside row 1. Row 2 is a wider local common-mode/headroom envelope
(DR-0006 tracks it with the sink rail), whose endpoints are not
independently achievable DVI targets. The measured 3.041–3.054 V at
nominal AVcc falls within both row 2 and the receiver's input range.
Keep that design check and assess the high, low and swing limits
together at TP2 across the declared rails and loads. Receiver common
mode needs its own channel/TP3 assessment against Table 4-5; a pass
against row 2 provides no such guarantee.

**The receiver rail.** DR-0013 §2's `AVCC` row is `Proposed` for want of a
receiver specification; Table 4-2 is one, and it states 3.3 V **± 5 %**.
Proposed: the row cites Table 4-2 for that window and keeps ± 10 % as this
block's own, wider, qualification range. The ± 10 % figure is a local
widening and not a value Table 4-2 states or supports. The eye bench's `avcclo` and `avcchi` copies exercise
the wider endpoints used in DR-0006's derating. The #848 active-drive bench
also fixes the sink at 3.30 V, 3.465 V (+5 %) and 3.63 V (+10 %) while
varying the block supply. Keep DR-0013 §1's −40 to 125 °C matrix as well.
Table 4-2 specifies 0 to 70 °C. The sibling sky130 transmitter's proposed
target uses Table 4-2's `AVCC` window of 3.3 V ± 5 %.
[sky130 target spec, E1](https://github.com/2AMLogic/sky130-tmds-tx/blob/e954fc892d8c52742254929e11eb0e6dbef94cb5/spec/target-spec.md#L159)
The wider ± 10 % grid includes the rail-skew combination that produces
the 24.93 mV row 12 miss; at the sampled sink rails inside ± 5 % the
largest drop is 5.24 mV (§6). The sibling's rows are
not ratified, and it states that its electrical values are README targets,
not transcriptions of the DVI text, so agreement with them is not
corroboration. For row 12 the pad-to-`VDD` clamp responds to the rail skew
`AVcc − VDD`. Even with the sink fixed at +10 %, the pad high level falls
within 10 mV of the sink rail when the rails track and misses that limit
when the block rail is at −10 % at 125 °C (§6). Should row 12 cover
independent rail extremes or assume a specified maximum positive skew?

### 2. Row 5 becomes the standard's row

Proposed text: **Rise/fall time — differential, 20 % to 80 % of the settled
swing (§4.7.4), 75 ps ≤ t_r, t_f ≤ 0.4 UI.** Source: DVI 1.0 Table 4-4 and
§4.7.4. The ceiling is 1.481 ns at 270 Mbps and 538.7 ps at 742.5 Mbps; the
floor is 75 ps at both.

Keep the present 10–90 % ≤ 0.20 UI die-pad check graded as a design margin
in the eye benches and documented in `design/cml-driver-sizing.md` §5,
including after the operator adopts a TP2 row. Its number is half the
standard's ceiling and uses wider thresholds, which read longer for the
same edge. In edge-time terms it is about a third of that ceiling (§7).

What is on record, both benches, envelope `20261221-172854-912c5fd`
(90 corners each; 10–90 % of each edge's own settled levels on the
differential output at the die pad, into 50 Ω per leg to `AVCC`):

| Bench | Slowest edge | Fastest edge, 0 pF | Fastest edge, 1 pF | Fastest edge, 2 pF |
|---|---|---|---|---|
| `cml-driver-eye` (ideal source) | 230.6 ps, `ss`, 125 °C, 2.97 V, 2 pF: 0.0623 UI at 270 Mbps, 0.1713 UI at 742.5 Mbps | 43.4 ps, `ff`, 27 °C, 3.63 V | 112.9 ps, `ff`, −40 °C, 3.63 V | 220.3 ps, `ff`, −40 °C, 3.63 V |
| `cml-driver-eye-realmux` (real DR-0003 mux) | 266.6 ps at 270 Mbps and 265.8 ps at 742.5 Mbps, `ss`, 125 °C, 2.97 V, 2 pF: 0.0720 and 0.1974 UI | 35.1 ps, `ff`, −40 °C, 3.63 V | 114.2 ps, `ff`, −40 °C, 3.63 V | 222.3 ps, `ff`, −40 °C, 3.63 V |

- **Against the present bound.** The real-mux bench uses 36 % of 0.20 UI at
  270 Mbps and 98.7 % of it at 742.5 Mbps, where 0.0026 UI (3.5 ps) is left.
- **Against the standard's ceiling.** The slowest edge on record is 18 % of
  it at 270 Mbps and 49 % at 742.5 Mbps, and those are 10–90 % times; the
  20–80 % time of the same edge is shorter.
- **Against the standard's floor.** A 20–80 % interval lies inside the
  10–90 % interval of the same edge, so the 10–90 % time is an upper bound
  on it. At 0 pF the fastest edges, 35.1 ps and 43.4 ps, are under 75 ps
  before the thresholds narrow. At 1 pF the fastest 10–90 % edges are
  114.1929 ps (real mux) and 112.9376 ps (ideal source). A single-time-constant
  edge gives 20–80 % times of 72.05 and 71.26 ps (ratio ln 4 / ln 9).
  At 1 pF the 50 Ω termination gives a 10–90 % RC time of ln(9) × 50 Ω
  × 1 pF = 109.9 ps, close to both measurements. This makes a single pole
  a plausible estimate at that load and puts both fast edges below 75 ps.
  At 2 pF the same estimate gives 139 to 141 ps.

No bench measures 20–80 %, so the floor is unmeasured. The 0 and 1 pF
schematic points are useful sensitivity probes. Their times do not grade
the DVI floor at TP2, where the pad, package, board and connector are
always present. Whether the present driver meets the floor at TP2 depends
on that network. The sibling sky130 transmitter's E4 bounds its local
total pad load at 1.5 pF; its light-load case includes intrinsic/extracted
on-chip capacitance even when no external capacitor is added (§3.1).
E4 already carries the same limits proposed here, 75 ps ≤ t_r, t_f ≤ 0.40 UI
at 20–80 %, marked as a README target with no DVI citation. The two blocks
would then state the same numbers at different reference planes: E4 at the
die pad with `C_load` ≤ 1.5 pF, this row at TP2 over networks still to be
defined. That agreement is not independent corroboration of the DVI text,
and a pass against E4 would not be a pass against this row.
[sky130 target spec, E4](https://github.com/2AMLogic/sky130-tmds-tx/blob/e954fc892d8c52742254929e11eb0e6dbef94cb5/spec/target-spec.md#L162)
· [Test load, §3.1](https://github.com/2AMLogic/sky130-tmds-tx/blob/e954fc892d8c52742254929e11eb0e6dbef94cb5/spec/target-spec.md#L373)

This block has its own 2 pF on-chip pad/ESD budget (row 10) and no
qualified minimum or maximum package/board load. Before ratifying the
replacement, define the supported lightest and heaviest TP2 networks
from the actual extracted pad and the intended package, board and
connector tolerances with the Figure 4-5 termination. Count the extracted
pad capacitance once. The 2 pF pad budget is neither a minimum load nor a
total connector load; importing E4's 1.5 pF total would change that
budget. Measure the settled differential 20–80 % rise and fall times
across PVT and both rates. Apply both bounds on both polarities over the
supported TP2 networks, including the minimum load for the floor and
maximum load for the ceiling. Keep the existing die-pad sweep as design
evidence; a zero-added-capacitance schematic case alone cannot supply
a TP2 pass or fail (§8).

### 3. Row 6 becomes the Figure 4-6 mask

Proposed text: **Transmitter eye — at TP2, with the Figure 4-5 load, the
differential signal shall stay outside the Figure 4-6 hexagon, degraded by
±6 sigma for a 10⁻⁹ pixel error rate, with overshoot (away from the centre)
≤ 15 % and undershoot (back toward the centre) ≤ 25 % of the average
differential swing.** Source: DVI 1.0 §4.3, Figure
4-6, §4.7.2, §4.7.3 and §4.7.6.

What that means, in the standard's own terms:

- **Normalized.** Time in bit times at the test frequency; amplitude in
  average differential swing voltage, the difference between the average
  differential amplitude of a logic one and of a logic zero. The average one
  sits at +0.5 and the average zero at −0.5.
- **The keep-out.** A flat top and bottom at ± 0.25 from x = 0.32 to
  x = 0.68, tapering to the axis at x = 0.15 and x = 0.85. The flat part is
  0.36 UI wide and its opening is half the average differential swing, 400 mV
  differential at the minimum swing by the standard's arithmetic.
- **Overshoot and undershoot.** Both are measured from the average levels,
  ± 0.5. Overshoot is an excursion away from the centre: 15 % puts the outer
  limits at +0.65 and −0.65. Undershoot is a dip from a level back toward the
  centre: 25 % puts the inner limits at +0.25 and −0.25, which are the flat
  top and bottom of the hexagon. A bench must not read the 25 % as an outer
  limit at ± 0.75. In the standard's arithmetic, `V_high` min 200 mV is
  400 mV less 25 % of an 800 mV swing.
- **Statistics and trigger.** 100,000 acquisitions, a recovered-clock
  trigger through the §4.7.3 filter, the (2^23 − 1)-bit pseudo-random
  pattern of §4.7.1, and the means and standard deviations at all eight of
  §4.7.6's locations, degraded by ±6 sigma. A PRBS7 run does not stand in
  for that pattern.

The present row is an absolute rectangle, 200 mV by 0.75 UI on the
differential output, wherever it fits in the eye
(`sim/cml-driver-eye-mask`). The two are not nested. The mask asks for more
amplitude, ± 0.25 of the swing where a 1 V differential swing puts the
present 200 mV at ± 0.10, over a narrower time, 0.36 UI against 0.75 UI.
Adopting the mask tightens the height and loosens the width; which one binds
is for the measurement to say. Keep the rectangle graded at the die pad as
an internal design margin while the TP2 mask awaits its own evidence.
The sibling sky130 transmitter's proposed E7 carries a 0.75 UI minimum
width at zero differential voltage and a 400 mV minimum height at UI
centre, graded separately at the pad. Its rationale identifies it as
an adaptation of this block's existing row 6, which grades the 200 mV
by 0.75 UI opening simultaneously. E7 is a local pad criterion; the
normalized TP2 mask proposed here needs its own recovered-clock and
statistical measurements.
[sky130 target spec, E7](https://github.com/2AMLogic/sky130-tmds-tx/blob/e954fc892d8c52742254929e11eb0e6dbef94cb5/spec/target-spec.md#L165)
· [E7 rationale](https://github.com/2AMLogic/sky130-tmds-tx/blob/e954fc892d8c52742254929e11eb0e6dbef94cb5/spec/target-spec.md#L180)

On record: the eye-mask envelopes `20261124-052138-d358846` at 742.5 Mbps
and `20261124-052139-d358846` at 270 Mbps put the smallest per-window
opening at 0.871 V and 0.962 V differential, both at 2 pF, `ss`, 125 °C,
2.97 V, against the 0.2 V bound. That is consistent with the mask and is not
a measurement of it: the bench does not normalize to the average swing,
triggers on the bench's own reference rather than a recovered clock, and
simulates no noise, so there is no sigma to take off.

### 4. Row 3 cites the standard and states the measure

Proposed text: **Total TMDS clock jitter — the differential clock's rising
edge (`clk+` minus `clk−`) at TP2, against a clock recovered through a
20 dB/decade low-pass with its −3 dB point at 4 MHz, shall not exceed
0.25 UI peak to peak, taken as the deterministic peak-to-peak jitter plus
the random jitter at ±6 sigma (12 sigma) for a 10⁻⁹ pixel error rate.**

What is the standard's and what is this record's:

- **The standard's.** The 0.25 UI limit on total clock jitter (Table 4-4;
  Table 4-9 at TP2; §4.6), the recovered-clock reference (§4.7.3), and
  random jitter read as ±6 sigma of the 50 % crossings (§4.7.7).
- **This record's proposal.** The linear sum of the deterministic and random
  parts. §4.7.7 gives no rule for combining them. It warns that systematic
  components in the measured distribution overestimate sigma and so the
  jitter figure. The sum is a local convention, not a DVI citation, and the
  operator can rule a different one. Applying it requires a measurement
  that separates the two parts before sigma is taken.

If all the jitter is Gaussian random jitter, the ±6 sigma span corresponds
to a standard deviation of 0.0208 UI (77 ps at 270 Mbps and 28 ps at
742.5 Mbps).

The row's "informative" mark and its "not independently re-derived" caveat
then lose their reason: the figure is the standard's and §4.6 makes it a
"shall". The row stays a declared gap in `signoff/analog-spec.json`
unchanged, because it includes the PLL and this repository has no
end-to-end route to measure it.

**What that implies for the 0.10 UI levy on `gf180-pll`.** `spec/tmds-tx.md`
§2 asks the PLL for ≤ 0.10 UI peak to peak per edge of the 135 MHz clock,
with no bandwidth and no error rate; DR-0017 records it as not shown met by
`gf180-pll`'s ratified period-jitter row. The standard's 0.25 UI is a
different quantity from the one that levy divides:

- **Bandwidth.** The standard's measure removes the jitter slower than
  about 4 MHz, because the receiver tracks it; an unfiltered peak-to-peak
  figure counts it in full. A clock that missed the levy only through slow
  jitter would not thereby fail the standard's test.
- **Confidence.** The standard uses ±6 sigma for random jitter at 10⁻⁹.
  DR-0004's RMS approximation is 14.1 × RMS at 10⁻¹². With only Gaussian
  random jitter at the standard's filter and confidence, the 0.10 UI
  share would correspond to 0.0083 UI RMS (31 ps at 270 Mbps), against
  DR-0017's informative 26 ps RMS.
- **Variable.** For the locked PLL, period jitter is the RMS deviation
  of each measured period from the sequence mean. The producer reports
  differences between successive periods separately as cycle-to-cycle
  jitter. Its 1.0 % RMS ceiling (74 ps at 135 MHz) assumes `vdd_vco`
  ripple ≤ 20 mV peak to peak over 100 kHz–100 MHz. The DVI measure uses
  edge time error against the recovered clock. TI's TFP410 quotes jitter
  relative to its input clock, so its figure cannot validate the TP2
  budget either. [Pinned PLL row 5](https://github.com/2AMLogic/gf180-pll/blob/db7a0455bdfcf546f0501ee1e0606eca36d1e7fb/spec/pll.md#period-jitter)
  · [PLL measurement](https://github.com/2AMLogic/gf180-pll/blob/db7a0455bdfcf546f0501ee1e0606eca36d1e7fb/sim/period-jitter/testbench/derive.py#L19)
  · [TFP410, §5.5 footnote 6](https://www.ti.com/lit/ds/symlink/tfp410.pdf#page=7)

The standard therefore neither sets the 0.10 UI number nor acquits or
convicts `gf180-pll` of it. The number is DR-0004's 40 % share of a 0.25 UI
total and it stands: this record changes no figure in `spec/tmds-tx.md` §2
and nothing in DR-0017 or `gf180-pll`. If the PLL is to be judged against
the standard rather than against the levy, a later record has to say which
bandwidth and which error rate the levy is stated in.

**What that breaks in the budget chain.** DR-0004 splits one unfiltered
0.25 UI peak-to-peak total into 0.10 UI for the PLL and 0.15 UI for this
block (ratified row 4). §4's row 3 is filtered at 4 MHz, taken at ±6 sigma
and measured at TP2. Row 4 and the levy stay unfiltered peak-to-peak
figures. **Under this proposal 0.10 + 0.15 = 0.25 no longer holds as a
budget for row 3**: meeting both shares would not show that row 3 is met, and
missing either would not show that it is failed. Both shares would stand as
independent internal design constraints. In particular, retaining row 4
would explicitly retire its original purpose as this block's contribution
to the ratified total-jitter requirement; the 0.15 UI deterministic
die-pad grade would remain a local design check. The operator must
accept that disposition alongside the new row 3, or defer adoption until
a coordinated successor decision can allocate the TP2 total between
the PLL and this block in a common reference, bandwidth and confidence.
That decision must account for both deterministic and random components
and their composition. This record proposes no new allocation figures.

The sibling sky130 transmitter's proposed E8 carries the same split: 0.25 UI
peak to peak at the pad, 0.10 UI for the clock source (its C4) and 0.15 UI
for the block, informative. Its provenance note says it took the split from
this repository's DR-0004, so it is not independent support for it. Adopting
§4 here would leave E8 a local pad criterion whose 0.25 UI total no longer
corresponds to this block's row 3. This record changes nothing in that
repository; the successor allocation decision should be put to it as well.
[sky130 target spec, E8](https://github.com/2AMLogic/sky130-tmds-tx/blob/e954fc892d8c52742254929e11eb0e6dbef94cb5/spec/target-spec.md#L166)

Present row 6 depends on the same total: its 0.75 UI width is DR-0013's
1 − row 3's 0.25 UI. Adopting §4 without §3 would leave that width with no
derivation, so the operator should take the two together or restate the
width.

### 5. Row 7 is withdrawn

**Not accepted: row 7 stays ratified and in force** (see "Status"). The
text below is the proposal.

**§4.5, "Cable Assembly Specifications"** (page 39 of the pinned copy,
read 2026-12-24) is a requirement on the cable assembly. Driven by a
waveform meeting Figure 4-6, the assembly must deliver one meeting the
receiver's Figure 4-7 mask, and it must meet the skew figures of Table 4-8
(0.25 `T_bit` intra-pair, 0.4 `T_pixel` inter-pair; the table is captioned
informative). The clause states no impedance or return-loss figure and
places no requirement on the transmitter's output.

Chapter 4 has no transmitter impedance or return-loss requirement. Its only
impedance table is Table 4-7, the receiver's, at TP3.

Proposed: row 7 is withdrawn as a spec row. Its rationale in DR-0013 stays
true and stays where it is, as a statement about the design: the output is
current-mode and open-drain, deliberately not source-matched, and `ro_leg`
measures at least 220× the termination.

**The ground for withdrawal.** "No chapter-4 counterpart" is not enough by
itself: rows 4 and 8–11 have none either and are retained. Those rows each
state a limit the block is designed to. Row 7 states none ("N/A by design"),
and chapter 4 supplies none for a transmitter.

**The effect on the grade, to be judged separately.** Withdrawal removes a
declared T1 item 5 gap: row 7's `gap` at `spec_rows` → `5.analog[6]` in
`signoff/manifest.json` goes when the manifest is next regenerated. No new
measurement closes it. The question `signoff/analog-spec.json` records as
undecided (whether a row no tool can evidence is a gap or a third
disposition) would no longer need an answer for this row. The operator
should accept the withdrawal only if the ground above holds without that
grade effect.

### 6. New rows for what chapter 4 requires and DR-0013 does not list

Each is `Proposed`. None is graded by a bench today, and none is adopted
before the evidence §9 lists for it.

**Row 12 — single-ended high level at TP2: AVcc ± 10 mV** (Table 4-3). The
row is a leakage budget: 10 mV across 50 Ω is 0.2 mA per line. The
report-only record `sim/pad-clamp-sink-powered/records/20261221-171645-098b891.md`
(#848, extracted pad-ring assembly, 45-point grid) reads the high-level pad
while the block drives. At a fixed sink rail of 3.63 V and 125 °C, the
`vdrop_drv_avcc363_hi` column gives the following drops below the sink rail.

| Block `VDD` (V) | `AVcc − VDD` (V) | `ff` (mV) | `fs` (mV) | `tt` (mV) | `sf` (mV) | `ss` (mV) |
|---|---|---|---|---|---|---|
| 2.97 | 0.66 | 24.93 | 23.24 | 23.75 | 24.64 | 23.51 |
| 3.30 | 0.33 | 0.142 | 0.214 | 0.391 | 0.764 | 1.190 |
| 3.63 | 0.00 | 0.018 | 0.029 | 0.057 | 0.125 | 0.213 |

Positive rail skew forward-biases the pad-to-`VDD` clamp. At 0.66 V skew
all five process corners exceed 10 mV at 125 °C. At the same sink voltage
all five are within 10 mV at 0.33 V skew and with tracking rails. At the
two sampled sink voltages inside the standard's window, 3.465 V and
3.30 V, the largest drops are 5.24 and 5.02 mV respectively (both `ss`,
125 °C, block rail 2.97 V). The grid omits the 3.135 V endpoint,
measures at the die pad, and was taken on the extraction that preceded
#889 (§8). Before claiming row 12, the operator must specify
the supported rail combinations, and both legs of each pair must be
verified across them at TP2, each driven high in turn. The sampled 0.33 V pass
and 0.66 V miss do not establish a maximum allowable skew between them.

**Row 13 — single-ended standby (off) output voltage at TP2: AVcc ± 10 mV**
(Table 4-3). The standard names the state and does not define it. This
block has three candidate readings, and the same record separates them:

| Reading of "off" | Measure | Pad below the sink rail | Against AVcc ± 10 mV |
|---|---|---|---|
| Bias off, block powered, `VDD = AVcc` | `vdrop_biasoff_p`, `vdrop_biasoff_n` | 12.5 nV to 0.41 µV | Met at the pad with tracking rails. Standby with positive rail skew is unverified |
| Block rail open, nothing connected | `vdrop_railopen_p`, `vdrop_railopen_n` | 12.5 nV to 0.41 µV; the ring floats to within 0.62 mV of the sink rail | Met as a voltage; the ring is back-powered to the sink rail |
| Block rail held at 0 V | `vdrop_rail0_p`, `vdrop_rail0_n` | 1.803 V to 2.560 V; 72 to 102 mA into the rail | Not met |

Why the choice matters: §2.4 describes the Intermediate and Active-Off
power states with the receiver remaining powered while the transmitter
"should be powered down", and §2.4.3 makes Active-Off one of the two states
every DVI sink must support. Table 4-5 expects AVcc ± 10 mV at the receiver
when the transmitter is disabled or disconnected. A sink will therefore be
powered while this block is off. When the block rail is held at 0 V,
the present ring misses the voltage limit by roughly two volts. Each pad's
`diode_pd2nw_06v0` clamp has its anode on the pad and its cathode on this
block's own `VDD` ring
(`layout/sim/gf180_tmds_pad_ring_assembly_dut.spice:1146`), so with the rail
down the clamp is forward biased by the sink's termination.

**The rail-off case is also a current stress.** The 72 to 102 mA in the
table is what one lane's two pads drive continuously through their clamps:
about 36 to 51 mA per pad, or 1.8 to 2.6 mA per finger if the 20 fingers
share equally. If all four lanes behave alike, the transmitter total is
about 290 to 410 mA; that is scaling, not a simulated result. A powered
receiver with the transmitter down is a state §2.4.3 requires of sinks, so
where the block's rail is at 0 V this is normal operation and not a fault
transient.

In `layout/gds/gf180_tmds_pad_ring_assembly.gds`, the intersection of
CONTACT, COMP, PPLUS, NWELL and DIODE_MK gives 20 anode contacts per pad.
At 125 °C the GF180 electromigration rule allows 0.18 mA of unidirectional
current per COMP contact. Even with equal sharing, the 40 contacts allow
**7.2 mA per lane**. At `ff`, 125 °C, #848 records 90.5843 mA at a
3.30 V sink (12.6× the allowance) and 102.348 mA at 3.63 V (14.2×).
**Continuous operation with a powered sink and the block rail held at 0 V
violates the contact limit on this layout.** This operating condition
must be excluded by system power sequencing or addressed by a pad-ring
change before it can be supported.

The contact limit is the only continuous-current limit checked here. Two
others are **unassessed**: electromigration in the `VDD`-ring metal (and
vias) that would carry the scaled 290 to 410 mA, and the clamp junction's
continuous current rating. DR-0015 sizes the clamp for an HBM pulse. A
pad-ring change sized to the contacts alone may therefore not suffice; any
remedy has to assess all three.
[GF180 design manual, Table 14.4](https://gf180mcu-pdk.readthedocs.io/en/latest/physical_verification/design_manual/drm_14_2.html#id2)
· [Recorded lane currents](../../sim/pad-clamp-sink-powered/records/20261221-171645-098b891.md)

This record does not choose. It asks the operator to rule which reading or
readings row 13 covers, and records what each choice costs:

- **Bias off with the block powered only.** The #848 `biasoff` deck drives
  both rails from `vdd_val`. Its pad voltage meets the limit there. Only
  active-drive cases vary the two supplies independently, so standby with
  positive `AVcc − VDD` still needs a measurement. A possible companion
  check is disabled-pad leakage. The sky130 transmitter's
  proposed E9 limits its magnitude to 10 µA per pad at 27 °C and 100 µA
  across its corner grid. [sky130 target spec, E9](https://github.com/2AMLogic/sky130-tmds-tx/blob/e954fc892d8c52742254929e11eb0e6dbef94cb5/spec/target-spec.md#L167)
- **The rail removed as well.** An open rail back-powers the ring. Holding
  it at 0 V fails the pad voltage check and exceeds the continuous contact
  allowance above. The current limit applies whatever definition the
  operator chooses for row 13.

The powered, tracking-rail standby case is the only evidenced candidate
for normal standby. Before ratification the operator must decide whether
the system can enforce a sequence that keeps the block powered whenever
a powered sink is connected, or isolates the outputs from the sink before
the block supply collapses, including startup/shutdown transients. If
sink-powered rail-off is required, the pad-ring design must change and
be qualified in that state. A powered-standby-only specification would
leave support for the DVI §2.4 power states with the transmitter genuinely
powered down open.

Proposed condition on row 13: it is not claimed until either an enforceable
sequencing or isolation contract keeps the rail-off state from occurring
with a powered sink, or a redesigned ring is qualified in that state. In
either case the standby level is verified across the supported rail skew
and through the startup and shutdown transitions, not only at settled
tracking rails.

The Architect's comment on #843 reported one unrecorded probe of the same
effect. The #848 record is the recorded evidence; it postdates the comment
and agrees with it in sign and order of magnitude.

**Row 14 — intra-pair skew at the transmitter connector: ≤ 0.15 UI**
(Table 4-4; §4.7.5). 555.6 ps at 270 Mbps, 202.0 ps at 742.5 Mbps.
No bench reports it. The sky130 transmitter's E5 specifies the same
0.15 UI limit in its local pad simulation (200 ps rounded at 742.5 Mbps)
and a 0.10 UI stretch target. This record uses the DVI connector
reference plane; the unratified sibling target supplies no TP2 evidence.
[sky130 target spec, E5](https://github.com/2AMLogic/sky130-tmds-tx/blob/e954fc892d8c52742254929e11eb0e6dbef94cb5/spec/target-spec.md#L163)
TI lists 50 ps in the **typical** column for
`tsk(D)` on the TFP410, measured at the 50 % crossing. At a 165 MHz
pixel clock this is 0.0825 UI, about 55 % of the proposed ceiling.
The datasheet leaves the maximum blank. Row 14 retains Table 4-4's
limit. [TFP410, §5.5](https://www.ti.com/lit/ds/symlink/tfp410.pdf#page=7)

**Row 15 — inter-pair skew at the transmitter connector: ≤ 0.20 `T_pixel`**
(Table 4-4: between any two single-ended data signals that are not a pair).
7.407 ns at 270 Mbps, 2.694 ns at 742.5 Mbps. Unmeasured, and not a
driver-cell measurement: it needs every lane driven from the block's own
clock and serializer. The sky130 transmitter's E6 proposes 0.20 **bit**
periods (269 ps at 742.5 Mbps) and also compares data to clock. It calls
this an internal engineering target. Row 15 uses Table 4-4's 0.20 **pixel**
periods for unpaired data signals. Ten bits per pixel make that interval
ten times E6's.
[sky130 target spec, E6 and its rationale](https://github.com/2AMLogic/sky130-tmds-tx/blob/e954fc892d8c52742254929e11eb0e6dbef94cb5/spec/target-spec.md#L164)

Rows 14 and 15 are measured at the normalized 50 % crossover on both
transition directions: row 14 on every complementary pair, row 15 between
every two unpaired data signals, with the lanes' launches aligned.

**Row 16 — single-ended low level at TP2: AVcc − 600 mV ≤ `V_L` ≤
AVcc − 400 mV** (Table 4-3; levels normalized per §4.7.2). Graded on each
line against that line's sink rail, across the declared rails and loads,
and simultaneously with rows 1 and 12. It cannot be inferred from the swing
(§1). Unmeasured.

### 7. Operator decisions on rows 3, 5 and 7

The operator rules on all three proposals. Two would change rows already
marked `ratified: true` in `signoff/analog-spec.json`. For row 3, adopting
§4 would make the informative 0.25 UI figure a TP2 clock-jitter requirement
with a 4 MHz recovered-clock reference and a 10⁻⁹ pixel error rate. Its
end-to-end measurement gap would remain. The 40/60 split behind row 4 and
the PLL levy would no longer add up to row 3. Adopting §4 requires the
operator to accept row 4 as a standalone allocation in place of its
original budget role, or first re-derive the allocations together.
Present row 6's width would lose its derivation unless §3 is adopted
too (§4). For row 7, adopting §5 would
withdraw the impedance row and remove its declared item 5 gap from the
manifest. The citation alone authorizes neither change.

For proposed row 5, ratification would change both bounds and the measure.

- **The ceiling rises from 0.20 UI to 0.4 UI, on narrower thresholds.** The
  two changes compound. In the present row's 10–90 % terms, 0.4 UI at
  20–80 % is about 0.63 UI for a single-time-constant edge (×ln 9 / ln 4)
  and 0.61 UI for a Gaussian edge (×1.523): a relaxation of about 3.1×, not
  2×. At
  742.5 Mbps the real-mux bench's worst point has 3.5 ps to spare against
  the present bound. The two corners #816 reports, 0.2276 and 0.2147 UI on
  the superseded fixed-threshold measure, sit at 57 % and 54 % of the
  standard's ceiling. #816's decision, defer or resize, is framed against
  the present bound; against the standard's row the gap it weighs is a gap
  to this repository's own figure.
- **The floor is new, and nothing measures it.** The present row has no
  lower bound. At 0 pF even the wider 10–90 % interval falls below 75 ps.
  At 1 pF the RC estimate puts both benches' fastest edges below the floor
  (§2). Directly grade both polarities at the lightest supported TP2
  network before ratification.
- **The measure changes.** 20–80 % of the settled levels, differential, per
  §4.7.4. Retain the existing 90-corner 10–90 % grades as driver evidence
  alongside the new measure. A TP2 verdict requires its own measurements.

This record does not take the #816 decision and does not resize the driver
or the mux.

### 8. The reference plane

The standard tests at TP2: the connector, after the network of package and
board between it and the die, into 50 Ω ± 1 % per line. The §2 records use
the schematic `cml_driver` (the real-mux bench adds `tmds_final_mux`) at the
die pad, into 50 Ω per leg to `AVCC` and a lumped 0, 1 or 2 pF. The 0 to 2 pF
sweep is this block's own pad-and-ESD allowance (DR-0005/0011), not the
standard's load. No bench in `sim/` contains a package or board model.
Five `cml-driver-eye` records (one per process corner) and one
`cml-driver-eye-mask` record used the **pre-#210** extracted assembly on
2026-09-05. Their netlist provenance identifies the assembly before the
VDD-side clamp. The #848 DC record uses the **post-#210** assembly, as it
stood before #889 changed the clamp taps and regenerated the layout; its
voltages and currents have not been re-simulated on the newer one. The 20
anode contacts per pad counted in §6 are the same before and after.

The two extractions differ by content. The #848 record names its DUT by
SHA-256 `7274e8b969881c47630507aeb5e900305b6ef3984ebedeebbad2c5d076ec0e99`.
`layout/sim/gf180_tmds_pad_ring_assembly_dut.spice` after #889 is
`b3bc0ef3c17b36a275a0cb834c3b544224beba34faf335561489a78e98290d1f`. Every
row 12 and row 13 figure in §6 is therefore stale in provenance. Two
single points re-run on the newer DUT with `--no-write` agree with the
record: 90.56 mA against 90.58 mA at `ff`, 125 °C, a 3.30 V sink and the
rail at 0 V (#893), and 24.93 mV against 24.93 mV at `ff`, 125 °C, a
3.63 V sink and a 2.97 V block rail. They are probes, not records.
Re-recording the grid on the current extraction, with a 3.135 V sink point
added, is part of the evidence §9 lists for both rows (#894).

The updated assembly eye runs (#222) and the per-corner comparison between
schematic and extracted circuits requested in `sim/pex/` (#230) are still
owed.
[Five-corner eye record sequence](../../sim/cml-driver-eye/records/20260905-232931-a2b1051.md)
· [Assembly eye-mask record](../../sim/cml-driver-eye-mask/records/20260905-222646-a2b1051.md)

| Row | Can the die-pad benches grade it? | What a conforming measurement needs |
|---|---|---|
| 1, swing | The driver bench grades the pad maximum minus minimum into nominal 50 Ω | Measure swing at TP2 with the Figure 4-5 fixture and Table 4-2 supplies. Qualify operation across the termination tolerance (§1) |
| 2, common mode | The die-pad grade covers the nominal local window with separate AVcc tracking measurements | Check simultaneous high, low and swing levels across the declared rails/loads at TP2 and receiver common mode at TP3 (§1) |
| 16, absolute low level | Owed. Row 1's swing is insufficient to infer either line's low level relative to AVcc | Grade each leg against AVcc − 600 to AVcc − 400 mV at TP2 across the declared rails and loads, together with rows 1 and 12 |
| 12, high level | #848 reads the active high pad on the post-#210 assembly | Measure both legs at TP2, each driven high in turn, across the declared rail combinations, including the missing 3.135 V sink point |
| 13, standby | #848 measures tracking supplies in powered standby, and open and grounded block rails separately | Define the supported standby state and rail skew (§6), then measure at TP2, including the startup and shutdown transitions |
| 5, rise/fall | The die-pad times characterize the driver's own edges at the stated loads | Extracted pad plus the supported lightest through heaviest package/board/connector networks, then both §4.7.4 bounds at TP2 (§2) |
| 6, eye mask | No: same reason, and the bench has neither a recovered clock nor noise | A package and board model, a §4.7.3 clock-recovery filter, and a noise model or silicon for the sigma |
| 3, clock jitter | No. It needs the PLL, which is outside this repository (DR-0017) | The PLL, the package and board model, the §4.7.7 measure at TP2 |
| 14, intra-pair skew | In principle, on one pair, once a bench reports it; the package's pair mismatch is unmodelled | The §4.7.5 measure at the 50 % crossover, both transition directions, every pair, at TP2 |
| 15, inter-pair skew | No. The benches drive one lane from an ideal source | Every lane driven from the block's own clock and serializer with aligned launches, both transition directions, every two unpaired data signals, at TP2 |

**Proposed verification sequence.** Keep grading the 10–90 % edge limit
and the 200 mV × 0.75 UI eye at the die pad. Add the 20–80 % checks at
the lightest through heaviest supported TP2 networks before replacing
row 5. Record TP2 rows 3, 5
and 6 as gaps wherever the connector measurement is unavailable. For
T1 item 5, each needs the package/board path and its specified stimulus
and reference. Rows 3 and 6 also need recovered-clock statistics at the
specified confidence. The existing item 6 Monte Carlo reports cover DC
rows 1, 2 and 9. They provide no distribution for clock jitter or eye
closure. Closing those statistical gaps needs noise-aware measurements
or silicon data. Retain each die-pad grade under its original measure
when the TP2 results are added.

### 9. What acceptance adopts, and what each row waits for

§2 to §6 word the rows as chapter 4 states them. No TP2 row has a
measurement behind it (§8), and for rows 12 and 13 the evidence on record
shows misses. CLAUDE.md allows no claim without a testbench. This record
therefore asks the operator for two things, and the first can be granted
without the second.

**Adopted when the operator accepts this record.** These rest on the
citation or on a scope argument and need no new measurement:

- "What chapter 4 says" is the recorded reading of the standard for each
  quantity. DR-0013 §2's `AVCC` row cites Table 4-2 for 3.3 V ± 5 %, with
  ± 10 % marked as a local widening (§1).
- Row 7 is withdrawn (§5). No measured pass is credited for it. **This
  item is excepted from the 2026-12-23 acceptance** ("Status").
- Rows 1, 2, 4 and 9 are unchanged and keep their die-pad grades into the
  nominal 50 Ω load (§1). Row 4 stays a share of present row 3 until §4's
  row is adopted.
- The requirements in §2, §3, §4 and §6 are on record as targets this
  block has not evidenced. Rows 5 and 6 keep their present text and stay
  `ratified: false`. Row 3 keeps its present text, its informative mark
  and its declared gap. Rows 12 to 16 are `Proposed`.

**Adopted row by row, each by a later operator ruling.** A row below
replaces the present one, or joins the table, when the evidence in its
line is committed with its PVT matrix. Until then the present row is
unchanged and stays graded as it is today.

| Row | Evidence before adoption |
|---|---|
| 5, as Table 4-4's row (§2) | The lightest and heaviest supported TP2 networks defined. 20–80 % rise and fall on both polarities across PVT and both rates, the floor at the lightest network and the ceiling at the heaviest |
| 6, as the Figure 4-6 mask (§3) | The §4.7.6 procedure at TP2: recovered-clock trigger, the (2^23 − 1) pattern, noise, and the means and standard deviations at all eight locations |
| 3, as TP2 clock jitter (§4) | A joint budget ruling for the PLL and this block. A PLL-to-TP2 measurement of the clock crossings against the 4 MHz recovered clock that separates deterministic jitter from random sigma |
| 12, high level (§6) | The supported rail combinations ruled. Both legs, each driven high in turn, re-recorded on the current extraction across those combinations with a 3.135 V sink point, then measured at TP2 |
| 13, standby (§6) | The #893 ruling. Standby re-recorded on the current extraction across the supported rail skew and through start-up and shutdown, or a redesigned ring qualified with the rail off |
| 14 and 15, skew (§6) | A committed TP2 bench: both transition directions, every pair for row 14, every two unpaired data signals with aligned launches for row 15 |
| 16, low level, and the 45–55 Ω range of rows 1 and 9 (§1, §6) | High, low and swing graded together on each leg across the termination tolerance and the rail endpoints |

The 0.20 UI die-pad edge check, the 200 mV by 0.75 UI rectangle, row 4's
0.15 UI and the 0.10 UI levy stay graded under their present measures
before and after each adoption.

None of these measurements is in this record's change: #843 puts new
benches and re-run grids out of scope. Most need a package and board
model, and row 3 needs the PLL (§8). Only two have an issue today: #893
for row 13's decision and #894 for the re-recorded clamp grid.

## Alternatives considered

- **Ratify rows 5 and 6 as written.** Rejected. They have no source, and
  row 5 would bind the design to half the standard's ceiling on different
  thresholds while leaving the standard's floor unstated.
- **Edit the rows in DR-0013.** Rejected. DR-0013 is Accepted; changes go
  through a new record, and its Target cells are matched against
  `signoff/analog-spec.json` by `sim/tests/test_analog_spec.py`.
- **Leave it to the #816 decision.** Rejected. That decision chooses between
  deferring and resizing; neither option questions the bound.
- **Keep the 0.20 UI ceiling and add only the 75 ps floor.** Rejected. It
  keeps an unsourced ceiling at half the standard's on wider thresholds, and
  a row assembled from two sources has no single definition of its measure.
- **Narrow the receiver rail to the standard's ± 5 %.** Rejected here. This
  block's eye benches use both ± 10 % endpoints and #848 also samples
  +5 % during active drive. Narrowing the sink window reduces the
  largest possible skew for a given block-rail range. Qualifying row 12
  requires stating which combinations of the two rails it must cover (§6).
- **Define "off" in row 13 as the bias-off, block-powered state only.**
  Left to the operator. With tracking supplies the pad meets the standby
  voltage. Positive rail skew in powered standby is unmeasured. With the
  sink powered and the block rail held at 0 V the layout exceeds both the
  pad voltage-drop and continuous contact-current limits (§6).
- **Keep row 7 and note that the standard has no counterpart.** Rejected. A
  row with no requirement and no tool to evidence it keeps a declared gap
  that blocks item 5 for a reason that is not missing evidence.
- **Drop row 3 because this repository cannot measure it.** Rejected. The
  standard makes the clock jitter a "shall"; the row stays as a declared gap
  with a cited requirement behind it.
- **Apply the proposals in this record's own change.** Rejected. Agents do
  not relax the ratified spec; ratification is the operator's.
- **Adopt every row on acceptance and measure afterwards.** This is the
  order #843 was written in: take the standard's text now and carry each
  row as a declared gap, as rows 3, 10 and 11 are carried today. Not
  recommended, and the operator's to choose; §2 to §6 serve it unchanged.
  For row 5 it would replace a row the driver is graded against with one
  nothing measures, at a ceiling about three times looser (§7). For rows
  12 and 13 the evidence on record shows misses, which a declared gap
  would understate (§6). §9 gives the order this record recommends.

## Consequences

- `spec/tmds-tx.md` gains this record's index line. The index line changes
  the bytes of a file `signoff/attest/item10.json` inventories, so
  `signoff/envelopes/item10.json` is re-attested under the pinned `klt`
  0.10.0: one hash moves. The manifest pins the inventory's hash, which does
  not move, so `signoff/manifest.json` and `signoff/signoff.json` are
  untouched, as DR-0020's landing also needed (#306).
- No bench, no grid, no DR-0013 row, no `signoff/analog-spec.json` entry and
  no `signoff/signoff.json` changes. The T1 grade does not move on this
  record: rows 5 and 6 stay `ratified: false` until the operator ratifies.
- On acceptance (§9), as follow-up work and not in this record:
  - DR-0013 gains a Status-line note pointing here, per its own "Status
    lines only" convention.
  - `signoff/analog-spec.json` adds rows 12 to 16 as `ratified: false`,
    and drops row 7 only once its exception is cleared ("Status"); `signoff/manifest.json` and `signoff/signoff.json`
    are regenerated with it. Rows 3, 5 and 6 are not re-pointed at that
    step, and rows 5 and 6 stay `ratified: false`.
- As the operator adopts each §9 row, with its evidence, and not in this
  record:
  - `signoff/analog-spec.json` takes that row's text from §2 to §6 and the
    manifest and signoff record are regenerated.
  - Retain the graded die-pad checks and the pre-ratification 20–80 %
    measurements under their stated loads. Grade the TP2 mask, clock
    jitter, edge times, both skews, high and absolute low levels, and
    standby state when the §8 evidence exists.
  - Once row 5 is adopted, #816's decision is taken against 0.4 UI and the
    75 ps floor. Until then it stays framed against the present bound,
    which is this repository's own figure (§7). The floor may open work
    at light load that the present row does not show.
- The rail-at-0 V state with a powered sink exceeds the anode contacts'
  continuous allowance on the committed layout (§6). That holds whatever
  row 13 is ruled to cover. #893 carries the operator's choice between a
  sequencing or isolation contract and a ring change. A `Proposed` record
  binds no integrator, so once #893 is ruled the constraint belongs in
  `spec/tmds-tx.md`'s integration contract. No spec, design or roadmap
  document on `main` states a power sequence today.
- The #848 grid behind rows 12 and 13 predates the current extraction
  (§8). #894 tracks re-recording it there with a 3.135 V sink point.
- For the PLL and row 4, a later joint budget decision must define the
  contribution measures and composition before either can serve as a
  share of the new TP2 limit. Until then DR-0017's finding stands: the
  existing PLL allocation is not shown to be met.
- Adopting §4 also requires `spec/tmds-tx.md` §2, the PLL interface
  contract, to be reconciled at the same time: at minimum it must say that
  its 0.10 UI figure is an unfiltered peak-to-peak allocation and not a
  share of row 3. DR-0004 and DR-0017 go with it. Both local constraints
  (the 0.10 UI levy and row 4's 0.15 UI) stay in force, and row 3 at TP2
  stays open until a PLL-to-connector bench separates the deterministic
  jitter from the random sigma.
- `signoff/README.md`'s item 5 paragraph and `docs/ROADMAP.md` describe rows
  5 and 6 as `Proposed`. That stays correct until ratification and needs no
  edit now.

## Status

**Proposed.**

**Operator ruling, 2026-12-23** (`/fleet:decide` round `20261223-r49`,
`r48-p02`, recorded on PR
[#868](https://github.com/2AMLogic/gf180-tmds-tx/pull/868)): this record is
accepted **except section 5**. Ratified row 7 is not withdrawn until the
record names DVI 1.0 section 4.5 and its content. §5 now does so. That
text is new since the ruling, so this record does not treat the exception
as cleared: row 7 stays in force until the operator says otherwise.

**Since drafting.** `main` now carries DR-0027 (Proposed), which writes down
the #893 ruling on power sequencing, and #894's re-record of the clamp
grid. The statements in §6, §8, §9 and "Consequences" about those two
issues are as of drafting and are not revised here.
