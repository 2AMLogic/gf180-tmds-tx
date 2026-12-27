# DR-0025: Correction — the HBM clamp sizing is measured against the ≤ 2 pF budget to 444 µm per leg, not across the full window

**Status: Proposed.** Corrects one statement of DR-0015's "Decision"
(`spec/decisions/0015-esd-hbm-cdm-qualification-tracking.md`), whose
second bullet calls the existing HBM sizing "already measured against the
>=2 pF capacitance budget across the full window". Relaxes no ratified
number and changes no requirement or tracking disposition; it records what
the measurement actually covered. Needs the usual ratification. DR-0015's
decision text is not edited (it is accepted); its Status line gains a
pointer here.

## Context

DR-0015 records DR-0013 row 11 as an accepted, non-closing, pre-silicon
limitation, and supports that by noting the clamp sizing is already
checked against the pad-capacitance budget. The measurement it relied on
(`design/esd-capacitance-budget.md` §9.5 for the cell and §10.3 for the
block tile, from `measurements/characterization.md`'s DR-0005 table)
counted the **VSS-side `diode_nd2ps_06v0` leg alone**, on a stripe
geometry, and extrapolated rather than simulated its 667 µm point.

The pad does not have one leg. Since issue #210 every output pad carries
an equally sized `diode_pd2nw_06v0` leg toward VDD, and an HBM-sized clamp
is drawn as folded fingers of a fatter geometry (P/A = 3/µm against the
stripe's 2/µm). Issue #850 measured **both** legs as drawn at 111, 222 and
334 fingers per leg — 222, 444 and 668 µm — across the 45-point PVT grid
(budget §10.5b; records `20261221-183056-1363542`,
`20261221-194457-1363542`, `20261221-195609-d1d3a61`).

## Evidence

Read 2026-12-22 from budget §10.5b and the three records on `main`, at the
binding corner `ss_125c_2.97v`, where every window probe is at its maximum
over the 45 points. Metal is §10.5b's lower bound for a two-leg pad.

| Clamp per leg | Both junctions, pad = VDD | Both junctions, pad = 3.3 V | Total, pad = VDD | Total, pad = 3.3 V | Against 2 pF |
|---|---|---|---|---|---|
| 222 µm | 609.3 fF | 693.3 fF | 0.686 / 0.668 pF | 0.770 / 0.752 pF | fits |
| 444 µm | 1218.7 fF | 1386.5 fF | 1.327 / 1.309 pF | 1.495 / 1.476 pF | fits |
| 668 µm | 1833.5 fF | 2086.1 fF | 1.971 / 1.953 pF | 2.223 / 2.205 pF | **exceeds by 10–11 %** |

`OUTP` / `OUTN` where two figures are given. At 668 µm per leg with the
pad at the receiver rail's 3.3 V the two junctions alone are over the
budget, before any metal. With the pad at VDD the total is 1.5–2.4 %
under it on a metal figure that is a lower bound, and over it once a
4 µm gather bus is drawn (2.071 / 2.053 pF).

DR-0024 (`spec/decisions/0024-clamp-sizing-444um-both-legs.md`, Proposed)
sizes both legs at 444 µm and measures the drawn candidate's metal rather
than bounding it: 1.383 / 1.361 pF with the pad at VDD and 1.551 / 1.529 pF
with it at 3.3 V, at the binding corner, and below 2 pF at all 45 points.

## Decision

Correct the statement only:

- The HBM clamp sizing is measured against the ≤ 2 pF pad-capacitance
  budget **with both clamp legs, up to 444 µm per leg** — the 3 mA/µm point
  of §2b's 222–667 µm window — **and not across the full window**. At its
  conservative end (2 mA/µm, 667 µm per leg) the pad does not fit the
  budget.
- The window's lower end is therefore not covered by the capacitance
  evidence DR-0015 cites. Under DR-0024 the sizing is fixed at 444 µm, and
  the margin that end would have given is given up knowingly, on a
  density the PDK does not source.
- Everything else in DR-0015 stands as recorded: row 11 is an accepted,
  non-closing, pre-silicon limitation; HBM ≥ 2 kV and CDM ≥ 500 V remain
  ratified and unrelaxed; the row does not block this block's T1/bronze
  tier; the record re-opens on real silicon or a PDK-sourced ESD
  electrical dataset.

**HBM/CDM qualification remains a measured-silicon requirement.** Neither
this record nor DR-0024 simulates, estimates or claims a qualification;
both are capacitance and sizing statements about a clamp whose robustness
is still untested.

## Alternatives considered

- **Edit DR-0015's bullet in place.** Rejected: it is an accepted record;
   the recorded history of what was believed stays, and a Status-line
   pointer carries the correction, as DR-0011's does for DR-0019.
- **Leave the statement and let budget §10.5b's text stand as the
   correction.** Rejected: DR-0015 is what the tracker disposition rests
   on, and as written it cites coverage the measurement does not have.
- **Re-open DR-0015's tracking disposition** (make row 11 schedulable or
   blocked work again). Not done: the disposition turns on qualification
   needing silicon, which this finding does not change. What changes is
   the clamp width the estimate is made at, which is DR-0024's decision.

## Consequences

- DR-0015's Status line points here; its decision text is unchanged.
- `measurements/characterization.md`'s rows for budget §9 and §10 already
  end with a "Single-leg reading (issue #850)" note naming this gap; its
  §10.5a row (the VDD-side leg) does not, and none of them is edited by
  this record.
- Any later record that widens the clamp beyond 444 µm per leg, or adds a
  third leg, must re-measure the pad at both pad voltages before it can
  cite the budget.

## Status

**Proposed.**
