# DR-0027: Power-sequencing contract — standby is the rail present with the bias off, and a powered sink with the rail down is excluded

**Status: Proposed.** Writes down the operator ruling on issue #893
(2026-12-23, attended `/fleet:decide` round `20261223-r49`, `r49-q54`;
option `sequence-contract`). Changes no layout, no clamp topology
(DR-0011's implementation note stands) and no ratified row of DR-0013.
Needs the usual ratification.

## Context

Each output pad carries a VDD-side clamp: a 20-finger `diode_pd2nw_06v0`
array with its anode on the pad and its cathode on this block's own VDD
ring (DR-0011, implementation note, issue #210). In the extracted assembly
that ring reaches the 40 clamp cathodes and four capacitors, and nothing
else draws DC current from it. A DVI receiver returns each line to its own
3.3 V rail, `AVCC`, through 50 Ω per leg — a different supply in a
different device (DR-0002). Whenever `AVCC` sits about a diode drop above
the block's rail, the clamps conduct and the receiver's terminations feed
the block's ring through the signal pads.

DVI 1.0 section 2.4 describes standby the other way round from the
block's supply. In the Intermediate and the Active-Off power state,
"Transmitter should be powered down. Receiver remains powered." The
standard does not say whether "powered down" removes the supply. Issue
#893 measured what the supply-removed reading does to this assembly: with
the sink at 3.30 V and the block's rail at 0 V, one lane's two pads sit
2.26 V below the sink rail and feed 90.56 mA into the ring (`ff`, 125 °C),
12.6 times the continuous current the 40 anode contacts allow at 125 °C
(7.2 mA: 40 × 0.18 mA, GF180 design manual, Table 14.4). Before this
record, no document on `main` stated a power sequence.

The operator ruled for a sequencing contract over two alternatives that
would have changed the ring ("Alternatives considered"). The ruling left
the contract itself to be written and its claims to be measured. Standby
had been measured with the two rails tracking only, and a start-up or
shut-down in which the sink leads had not been measured at all.

## Decision

### 1. The supported standby state

**This block's standby is its 3.3 V rail present, within DR-0013's window
of 2.97–3.63 V, with `IBIAS` at 0.** With the bias off the tail device is
off, no level on `INP`/`INN` carries current, and both pads rest on the
receiver's terminations.

### 2. The exclusion

**A powered sink must not be on this block's pads while the block's rail
is below that window**, unless the integration isolates the outputs. A
powered sink is a receiver whose terminations are returned to a live
`AVCC`. At every instant an integration keeps one of two things true:

- the block's rail is in its window, and sections 1 and 4 apply; or
- no powered sink is on the pads: the cable is not connected, a series
  switch or other isolation stands between the pads and the lines, or the
  sink's own rail is down.

Anything else is a broken contract, and section 5 says what it does. A
sink already powered when its cable is plugged into an unpowered source
is the common way to break the rule, and is outside the contract.

### 3. The order through start-up and shut-down

**Start-up:**

1. The block's rail rises to its window, with no powered sink on the pads.
2. The sink becomes live — its rail is applied, or its cable is connected
   — with `IBIAS` still at 0. This is the standby state of section 1, and
   the two rails must already be within the skew of section 4.
3. `IBIAS` is applied last.

**Shut-down** is the reverse: `IBIAS` to 0 first, then the sink made not
live (cable disconnected, outputs isolated or its rail removed), and only
then the block's rail falls.

The bias is last on and first off because the states this decision rests
on are bias-off states. The record below measures the rails moving with
the bias off and nothing else; a driver steering current while a rail
moves is not characterized ("Not measured"). With `IBIAS` at 0 no input
level carries current, so the contract places no requirement on
`INP`/`INN` during a transition.

### 4. The permitted skew, `AVCC − VDD`

**With a powered sink on the pads and the bias off, `AVCC` may sit at
most 0.495 V above the block's rail.** The block's rail may exceed `AVCC`
without limit from this contract: that reverse-biases the VDD-side clamp
and the pad rests on its termination.

0.495 V is the most two in-spec rails can differ by: the top of DVI 1.0
Table 4-2's `AVCC` window (3.465 V; the table gives 3.3 V, ±5 %) against
the bottom of DR-0013's window for this block (2.97 V, −10 %). An
integration meets the bound by keeping each rail in its own window.

The record measures standby at five positive skews and three negative
ones: the bias off, the block rail on the supply axis, the sink at a fixed
rail. Each cell is the worst of the 45 grid points, and every maximum is
at 125 °C.

| `AVCC − VDD` | measured with (sink over block) | each pad below `AVCC` | lane current into the ring |
|---|---|---|---|
| 0 | 2.97, 3.30 and 3.63 V, tracking | ≤ 0.41 µV | within ±33 fA |
| +0.165 V | 3.135 V over 2.97 V; 3.465 V over 3.30 V | ≤ 0.45 µV | ≤ 1.6 nA |
| +0.33 V | 3.30 V over 2.97 V; 3.63 V over 3.30 V | ≤ 5.2 µV | ≤ 0.19 µA |
| **+0.495 V, the bound** | 3.465 V over 2.97 V | **≤ 0.51 mV** | **≤ 20.6 µA** |
| +0.66 V, outside the bound | 3.63 V over 2.97 V | ≤ 24.4 mV | ≤ 0.98 mA |
| −0.165 V to −0.495 V | 3.135, 3.30 and 3.465 V under 3.30 and 3.63 V | ≤ 0.41 µV | ≤ 34 pA, out of the ring |

The two pads of a lane agree within 0.04 % wherever the drop exceeds
1 µV. The clamp's current is steep in temperature as well as in skew: at
+0.495 V it is 12–16 nA at 27 °C and 0.02 nA at −40 °C, against 15–21 µA
at 125 °C; at +0.66 V, 6.2–8.3 µA at 27 °C.

**What the bound buys.** Inside it the standby pads stay within 0.51 mV
of `AVCC`, and the lane puts at most 20.6 µA into the ring, 0.3 % of the
7.2 mA contact allowance. DVI 1.0 Table 4-3 gives the standby output as
`AVCC ± 10 mV`. No ratified row of this spec carries that figure
(DR-0023 row 13 proposes it; PR #868 was open when this was drafted), and
this record neither adopts it nor depends on it. The measured level is
inside it at every point up to +0.495 V and outside it at +0.66 V.

**Outside the bound**, up to +0.66 V, the ring is not harmed: 0.98 mA is
14 % of the contact allowance. But the pads then sit 24.4 mV below `AVCC`
at 125 °C, so it is not a standby state the contract delivers. That point
is the one this repository's own ±10 % working assumption for the receiver
rail (DR-0013 §2) allows against a 2.97 V block rail, and the record
measures it so that the assumption is not mistaken for support. Skews
between +0.495 V and +0.66 V are not measured.

### 5. A grounded, part-raised or open rail

If the contract is broken and a powered sink is on the pads while the
block's rail is down:

- **Rail at 0 V.** Each pad sits 1.80–2.56 V below the sink rail and the
  lane puts **72.1–102.3 mA into the ring**, 10.0–14.2 times the 7.2 mA
  contact allowance. The current is each pad's drop over 50 Ω, and the two
  drops reproduce the ring current to five digits.
- **Rail partway up, sink up**: a start-up the sink leads, or a shut-down
  the block leads. The record samples it at nine operating points, at
  eighths of the block rail (the table below). The lane is above the
  contact allowance at every grid point up to half the rail and at 40 of
  45 at five eighths. At three quarters it is 0.62 µA to 7.34 mA: within
  the allowance at every point but `ff`, 125 °C, 3.63 V, and on it
  (6.9–7.3 mA) at the 125 °C points of the 3.63 V supply. From seven
  eighths it is at most 6.5 µA.
- **Rail open.** No DC current can flow, by KCL at the open node, and the
  ring floats to within 0.37 mV of the sink rail: whatever else is
  connected to that rail is powered from the receiver through the signal
  pads. In this extraction nothing else is.

| block rail, × its supply | sink − rail at 3.30 V | lane current into the ring | each pad below the sink rail | grid points above 7.2 mA |
|---|---|---|---|---|
| 0 | 3.30 V | 72.1–102.3 mA | 1.80–2.56 V | 45 of 45 |
| 1/8 | 2.89 V | 58.8–86.2 mA | 1.47–2.15 V | 45 of 45 |
| 1/4 | 2.48 V | 45.5–70.0 mA | 1.14–1.75 V | 45 of 45 |
| 3/8 | 2.06 V | 32.2–54.0 mA | 0.81–1.35 V | 45 of 45 |
| 1/2 | 1.65 V | 19.1–38.0 mA | 0.48–0.95 V | 45 of 45 |
| 5/8 | 1.24 V | 6.46–22.3 mA | 0.16–0.56 V | 40 of 45 (the five −40 °C points at 2.97 V are under) |
| 3/4 | 0.83 V | 0.62 µA–7.34 mA | 15.5 µV–0.18 V | 1 of 45 (`ff`, 125 °C, 3.63 V) |
| 7/8 | 0.41 V | 15 fA–6.5 µA | 13 nV–0.16 mV | 0 of 45 |
| 1 | 0 | within ±33 fA | 12 nV–0.41 µV | 0 of 45 |

The current falls steeply only in the last quarter of the rise. The
sequence of section 3 exists to keep a powered sink off the pads until
then.

## Evidence

**Record.** `sim/pad-clamp-sink-powered/records/20261224-022738-3a5c979.md`
is the 45-point `mos` grid (5 process corners × −40/27/125 °C ×
2.97/3.30/3.63 V, DR-0013) on the committed extraction
`layout/sim/gf180_tmds_pad_ring_assembly_dut.spice` (sha256 `b3bc0ef3…`),
with 24 copies of the assembly in one deck per point: the 13 of the
superseded record, unchanged; four standby copies with the sink fixed at
3.135, 3.30, 3.465 and 3.63 V against the block rail on the supply axis;
and seven with the block rail at eighths of its supply and the sink at
the full supply. The grid ran as one `repo-script` job on the Spot batch
fleet (`sim/run_spot_campaign.py`, job `rs-20261224T020900Z-3a5c9790-s00`)
on ngspice-47 and `gf180mcuD` at open_pdks `f6eeac7d…`, from a clean tree
at `3a5c9790`; 45 of 45 points returned.

**Method for the transitions: quasi-static operating points, not a
ramp.** Each eighth of the block rail is a DC operating point with the
sink's rail at its full value and the bias off. A start-up in which the
sink leads passes through them from 0 V to the full rail; a shut-down in
which the block's rail falls first passes through them the other way. A
ramp is not simulated. It would add a displacement current, `C × dV/dt`,
on the ring's 0.21 pF of extracted capacitance to substrate (`CVDD`) and
on the clamp junctions: about 0.2 µA per volt per microsecond of ramp for
the extracted part alone. That current is not measured.

**The superseded record, unchanged where it is shared.** Against
`20261222-134452-bd7da55`
(`python3 sim/compare_records.py pad-clamp-sink-powered 20261222-134452-bd7da55 20261224-022738-3a5c979`),
at all 45 shared points the 0 V-rail drops and current, the open-rail
readings and most ring currents are bit-identical and no verdict changed.
The open ring's own voltage is a floating node at the solver's tolerance:
it moved by at most 88 µV and still reads within 0.37 mV of the sink rail.
Every other shared reading moved by at most 0.096 %.

**What holds the record to this decision.** `sim/tests/test_pad_clamp_sink_powered.py`
reads it without a PDK or ngspice and fails unless every standby point
inside the +0.495 V bound rests within 10 mV of the sink rail on under
7.2 mA, the tracking-sink copy duplicates `biasoff` at 3.30 V, and the
lane current and the pad drop fall at every eighth of the rail. The
bench itself grades no spec row: DR-0013 has none for standby, and this
record adds none. Its two checks, `ivdd_rail0` and `ivdd_rail25`, are
sanity bands that catch a dead probe.

**DVI's own range.** Table 4-2 gives an operating temperature range of 0
to 70 °C. The record's maxima are at 125 °C, on this block's own matrix;
no point between 27 °C and 125 °C was run.

**Not measured.**

- A sink whose own rail is at 0 V while its terminations are on the pads.
  The terminations then pull the pads toward 0 V through 50 Ω with the
  bias off; this record does not read that state.
- Skews between +0.495 V and +0.66 V.
- A ramp, and a driver steering current while a rail moves.
- A block rail outside its window, or a sink rail above 3.63 V.
- More than one lane. The assembly is one lane; four lanes would draw
  four times the current by arithmetic only.
- The other continuous-current limits on the path: the cathode-side
  contacts, the ring's metal and vias, and the junction itself. 7.2 mA is
  the anode-contact allowance alone.

## Alternatives considered

- **Contract now, and require one measured rail-off candidate before the
  HBM-sized pad is ratified.** Not chosen by the ruling: the design
  effort is discarded if rail-off is never required, it widens the
  DR-0011 successor that issue #859 is drafting, and it needs a second
  ruling.
- **Require rail-off tolerance now: a DR-0011 successor that moves the
  VDD-side clamp return, and a redrawn and requalified ring.** Not chosen
  by the ruling: it reopens the #210 return with no remedy designed or
  measured. The 40 clamp cathodes are the only devices on the VDD ring in
  the extracted assembly, so moving them reopens the supply proof behind
  T1 item 11; the ESD path cannot be qualified before silicon (DR-0015);
  and the current assembly still needs the sequencing rule until a new
  ring is qualified.
- **A tighter bound: permit tracking rails only.** Rejected: at +0.495 V
  the clamp conducts 20.6 µA and moves the pad half a millivolt. Nothing
  is bought by excluding two in-spec rails.
- **A wider bound: +0.66 V, both rails at ±10 %.** Rejected: it puts the
  standby pad 24.4 mV below `AVCC` at 125 °C, outside DVI's standby
  figure, and no sink inside Table 4-2 needs it.

## Consequences

- **DVI 1.0 section 2.4's supply-removed reading is not supported.** A
  receiver that stays powered while this block's supply is removed puts
  72–102 mA per lane into the block's ring.
- **Every integration carries a standing burden.** The pad rail stays up,
  or the outputs are isolated, whenever a sink can be attached, and the
  order of section 3 is kept through every start-up and shut-down.
- **No layout changes.** DR-0011's implementation note and the VDD-side
  clamp return stand, and with them the post-layout evidence chain
  (issues #222, #230 and #834).
- `sim/pad-clamp-sink-powered` gains eleven copies. Its thirteen earlier
  copies and their measurement names are unchanged.
- The bring-up steps in `docs/chipalooza/challenge-5-proposal.md` and
  the pad-clamp row of `measurements/characterization.md` state the
  contract and the consequence of breaking it.
- No ratified row changes. A standby row for DR-0013 remains DR-0023's
  to propose (issue #843).
- **A rail-off-tolerant clamp remains open by choice, not by omission.**
  Should an integration need one, it is a DR-0011 successor with its own
  measured candidate.
- **Reopens on**: a sink that must stay powered across this block's power
  cycle; a rail-off remedy measured on the HBM-sized pad (#859); or
  silicon evidence that the anode-contact allowance is not the binding
  limit.

## Status

**Proposed.**
