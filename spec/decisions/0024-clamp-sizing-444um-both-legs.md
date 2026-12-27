# DR-0024: Size both output-pad clamp legs at 444 µm — DR-0011's clamp sizing, carried by a successor record

**Status: Proposed.** Sizing decision under DR-0011
(`spec/decisions/0011-pad-esd-strategy.md`), which left the clamp "sized
for this pad's own capacitance budget" without a width. DR-0011's clamp
device, two-leg topology, pad pitch and ring depth, ring-continuity and
substrate-tap requirements, HBM/CDM targets and the **≤ 2 pF per-pad budget
are all carried forward unrelaxed**; only the width is decided here. Needs
the usual ratification.

**Provenance of the choice.** The width was **auto-selected** by the
attended `/fleet:decide --yolo` round `20261222-r47` (question `r47-d08`,
confidence 72 %) on issue #859, from the four ranked options below, and
recorded on the issue by the fleet on 2026-12-22. It is **not an operator
ruling**. To reverse it before ratification: re-add `loom:operator` to #859
and withdraw this record. Ratification of this record makes the width a
decision; until then it is a proposal with a drawn, measured candidate
behind it.

## Context

DR-0011 decides the clamp device (the `diode_nd2ps_06v0` /
`diode_pd2nw_06v0` pair, verified extractable) and defers its size to
`design/esd-capacitance-budget.md`. That document's §2b sizes an HBM clamp
from a **literature** failure-current density of 2–6 mA/µm, giving a window
of 222–667 µm of clamp width per leg for the 2 kV target. The density is
quoted for grounded-gate NMOS and reused for the diodes; the PDK supplies
no figure for either (§2a), which is the limitation DR-0015 records.

Issue #210 gave every output pad a second, equally sized leg, and issue
#850 then measured **both** legs as they are drawn — folded arrays of the
2.0 × 1.0 µm finger, A = 2 µm² and P = 6 µm each — across that window
(budget §10.5b, records `20261221-183056-1363542`,
`20261221-194457-1363542`, `20261221-195609-d1d3a61`). Two things followed:

- **The window's conservative end does not fit the pad.** At 668 µm per leg
  the two junctions alone are 2.086 pF at the binding corner
  `ss_125c_2.97v` with the pad at the receiver rail's 3.3 V, and the total
  2.223 pF against a lower-bound metal figure.
- **Pad = VDD is not the VDD-side leg's worst case.** The eye benches hold
  the pad at the receiver's 3.3 V while this block's supply runs its own
  axis; at 2.97 V that forward-biases the `diode_pd2nw_06v0` junction by
  0.33 V and raises the leg by 24 %.

So the HBM sizing and the ≤ 2 pF budget cannot both hold across the whole
window on the pad as built, and which gives is a DR-0011 question (#859).

## Decision

- **Each output pad carries 444 µm of clamp on each leg**: 222 fingers of
  the as-drawn geometry (A = 2 µm², P = 6 µm per finger; 444 µm² and
  1332 µm per leg) as `diode_nd2ps_06v0` from the pad to VSS and the same
  again as `diode_pd2nw_06v0` from VDD to the pad, equally sized as DR-0011
  and #210 draw them.
- **444 µm is the 3 mA/µm point of §2b's window**: the 2 kV HBM target
  draws 1.33 A into the 1.5 kΩ tester source, and 1.33 A / 3 mA/µm is
  444 µm. The 2 mA/µm end (667 µm) and the 6 mA/µm end (222 µm) are not
  chosen.
- **Nothing else changes.** HBM ≥ 2 kV (JEDEC JS-001), CDM ≥ 500 V
  (JEDEC JS-002), MM not targeted, and pad capacitance ≤ 2 pF per
  data/clock pad (ESD diodes + pad parasitic combined) stand as DR-0005 and
  DR-0011 ratified them. No limit is relaxed to fit this result.
- **The committed 20-finger assembly is not changed by this record.** The
  sized clamp exists as a separate candidate stream
  (`layout/gds/gf180_tmds_pad_ring_assembly_n222.gds`) pending
  ratification. Adopting it in the signed-off assembly — the default clamp
  size, the LVS/ERC re-sign-off, the regenerated DUT fragments and the
  post-layout evidence taken on them — is a subsequent step, not this
  record's.

## Evidence

The candidate is drawn by `layout/scripts/gen_pad_ring_assembly.py
--n-fingers 222` (the same generator as the committed assembly, both legs
per pad) and measured on 2026-12-22 under the pinned grading build
`klayout-tools==0.10.0`, deck `gf180mcu` `sha256:09232d1d…` (`released:
true`), PDK `gf180mcuD` at open_pdks `f6eeac7dad08`. Commands and hashes
are in `layout/README.md`; the per-point table is budget §10.5c.

| Measurement | Result |
|---|---|
| Candidate stream sha256 | `0c359202c2141928b0348eccdf3d5f84367c422ea09851439c281beaebfbb980` |
| DRC, `klt drc --deck gf180mcu` | `status: clean`, 0 violations, 76 rules checked |
| Extracted devices | `diode_nd2ps_06v0`: 444, `diode_pd2nw_06v0`: 444, `nfet`: 338; every finger A = 2.0 µm², P = 6.0 µm |
| Polarity and connectivity | per pad 222 nd2ps (a = VSS, c = OUTP or OUTN) and 222 pd2nw (a = OUTP or OUTN, c = VDD); 8 nets, 8 pins, no dead metal, no merged or split net labels |
| Whole two-leg structure per slot, along the ring | x 8.200–337.700 µm: **329.500 µm of the 350 µm slot** (8.2 µm west, 12.3 µm east spare) |
| Its depth | y 18.800–45.900 µm above the supply straps (27.1 µm); with the straps at y 2–16 the slot's content ends at 45.9 µm of the 75 µm depth |
| Metal, `klt extract --parasitics` | **`OUTP` 164.027 fF, `OUTN` 142.728 fF** (Metal1–Metal5; §10.5b's lower bound was 108.1 / 89.8 fF) |
| Both junctions, binding corner `ss_125c_2.97v` | 1218.668 fF with the pad = VDD, 1386.546 fF with the pad at 3.3 V (budget §10.5b, reproduced) |
| **Pad total, pad = VDD** | **1.383 pF (`OUTP`) / 1.361 pF (`OUTN`)** — 30.9 % / 31.9 % headroom |
| **Pad total, pad = 3.3 V** | **1.551 pF (`OUTP`) / 1.529 pF (`OUTN`)** — 22.5 % / 23.5 % headroom |
| Over all 45 PVT points | every total of both pads at both pad voltages is below 2 pF; the binding point of each is `ss_125c_2.97v` |

Reproduce the table with `python3 layout/scripts/pad_cap_totals.py
--parasitics layout/drc_reports/gf180_tmds_pad_ring_assembly_n222.parasitics.json
--fingers 222`.

## Assumptions

- **3 mA/µm is a literature figure, not a PDK one.** It is quoted for
  grounded-gate NMOS and reused for the diode clamps. No PDK or tool source
  characterizes ESD failure current density for any device family in this
  process (budget §2a).
- **The junction terms are schematic measurements** of ideal finger arrays
  at the same geometry (the #850 records, ngspice-47, PDK junction models);
  the metal is a first-order lumped extraction of the drawn candidate.
- **Coupling is not in the totals.** The deck curates no lateral
  (same-layer sidewall) coupling coefficient for any metal level, so the
  extraction reports none (`lateral_levels: []` for every coupled pair);
  the inter-level coupling it does report (`OUTP` to VSS 2.692 fF, to VDD
  0.083 fF, to `TAIL` 0.760 fF; `OUTN` to VSS 0.097 fF, to VDD 0.083 fF) is
  bias-dependent and is listed, not added.
- **Junction capacitance is counted once.** The deck's parasitic table
  covers Metal1–Metal5 only; the junction enters from the records alone.
- **HBM and CDM robustness are not simulated or qualified here.** Per
  DR-0015 that is a measured-silicon requirement and stays one.

## What this gives up

- **Cover for the 2 mA/µm end of an unsourced range.** If the true
  failure density is 2 mA/µm, 444 µm carries 0.89 A, the 1.5 kΩ source
  delivers that at 1.33 kV, and the clamp is sized short of the 2 kV
  target; at 3 mA/µm it meets it, and at 6 mA/µm it has 2× margin. The
  667 µm width that would have covered the conservative end costs 2.223 pF
  of pad capacitance, which the budget does not have.
- **The larger `diode_pd2nw_06v0` leg returns more current** when a
  powered sink holds the pads up while this block's rail is low (#848's
  case). That record measured the 20-finger assembly; the candidate's leg
  has 11.1× the fingers, and its return current has not been measured.

## Alternatives considered

1. **Keep both legs at 667 µm and raise the 2 pF budget through a decision
   record.** Rejected: it relaxes a ratified limit to suit a result, and
   the driver's eye and edge-rate evidence (#816) is taken at 2 pF.
2. **Keep 667 µm on the VSS-side leg and size the VDD-side leg smaller.**
   Rejected: the VDD-side leg is the larger capacitance per micron (718.8
   against 499.8 fF at 444 µm) and its worst case is the forward bias, so
   this does not clearly help; it needs a basis for the smaller leg's ESD
   current that does not exist, and no mixed size has been drawn or
   measured.
3. **Keep both limits and the 2 mA/µm end, and change the clamp
   topology.** Not chosen: no candidate topology has been designed or
   measured, so its cost and outcome are open; it remains open to a later
   record if silicon or a PDK dataset shows 3 mA/µm to be optimistic.

## Consequences

- **Adoption is a follow-up.** Once ratified, the signed-off assembly
  takes this width: the default clamp size, DRC/LVS/ERC re-sign-off under
  the pin, the `layout/sim/` DUT fragments and the post-layout records
  taken on them. Until then the committed assembly stays at 20 fingers per
  leg and its 0.164 pF total stands.
- **DR-0015's "across the full window" statement is corrected** by DR-0025
  (`spec/decisions/0025-esd-window-capacitance-correction.md`).
- **The pitch question is not answered here.** The 329.5 µm structure fits
  DR-0011's 350 µm slot as this repository reads it. DR-0019 (Proposed)
  reads the `gf180mcu_fd_io` cell as 75 µm along the ring and 350 µm deep;
  a 329.5 µm structure does not fit one 75 µm slot, so a pass against
  350 µm does not show this pad fits the ring. Whether a custom pad spans
  several slots or argues for a different pitch is DR-0019's follow-up.
- **The receiver-rail bias is now a sizing input.** The pad is graded at
  both pad voltages, and the 3.3 V case is the tighter one (22.5 % against
  30.9 % headroom).
- **Nothing in `measurements/` or any evidence record is re-labelled.**
  The 20-finger rows keep their figures; this record adds a candidate's.

## Status

**Proposed.**
