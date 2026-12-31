# gf180-tmds-tx

A TMDS transmitter on the [gf180mcu](https://github.com/google/gf180mcu-pdk)
open PDK — serializer plus current-mode line driver — designed by AI agents
driving [klayout-tools](https://github.com/2AMLogic/klayout-tools), xschem +
ngspice on the analog side and Yosys/OpenROAD on the digital side.

![fleet burndown](https://raw.githubusercontent.com/2AMLogic/2am/main/fleet-metrics/charts/gf180-tmds-tx.svg)

**Status** is not kept in this README. The verdict of record is
[`signoff/signoff.json`](signoff/signoff.json), the reasons behind each grade
are in [`signoff/README.md`](signoff/README.md), the per-row evidence is in
[`measurements/characterization.md`](measurements/characterization.md), and
where the block stands and what comes next is in
[`docs/ROADMAP.md`](docs/ROADMAP.md).

**Built agent-native.** Every specification, decision record, testbench, and
line of documentation here is produced by AI agents working from a ratified
spec and an append-only evidence trail — not human-authored work that agents
merely assisted with. Verification is the product: every claim traces to a
recorded result under PVT corners. Where the agents hit friction with the
open-source tooling — most often
[klayout-tools](https://github.com/2AMLogic/klayout-tools) — that friction is
filed as a public issue against the tool itself, so the fix benefits everyone
using gf180mcu, not just this repo.

## Why this block, on this node

TMDS is the signaling underneath DVI and HDMI: three data lanes plus a clock,
DC-coupled, each lane terminated 50 Ω to a 3.3 V supply with the driver
sinking roughly 10 mA. That electrical definition dates from 1999 and was
written for the process nodes of that era, which makes gf180mcu's 3.3 V
devices a native fit rather than a retarget. 720p60 needs 742.5 Mbps per
lane — comfortable at 180 nm.

It is also the first block in this program to require a **pad ring**. Every
sibling canary is a core block, so the ESD structures, pad pitch, and the
core-to-pad seam are untested ground for the tools. That is a large part of
why this block exists.

## Scope

- **Target**: 720p60 (742.5 Mbps/lane). 480p is the guaranteed fallback.
  **Clock-path status (DR-0017, Proposed)**: only 480p has a clock path —
  a 135 MHz half-rate clock from `gf180-pll`. 720p60 is **deferred, with no
  clock path** until a successor record names one.
- **Stretch, not promised**: 1080p60 (1.485 Gbps/lane).
- **In scope**: TMDS encoder, 10:1 serializer, current-mode driver, and the
  custom pad cell with its ESD structure.
- **Not in scope**: the PLL. It comes from the sibling canary
  [`gf180-pll`](https://github.com/2AMLogic/gf180-pll) (DR-0017; pinned in
  `reuse.lock.json`); specify the
  interface to it, including the jitter budget, and stop.

The gf180mcu I/O library ships a general-purpose 5 V wide-range GPIO library
and no high-speed cell, so the driver and its ESD protection are custom
pad-ring work. Treat that as the block's central risk, not a detail.

## Target specification

The ratified spec — parameter table, numeric PLL interface (reference
frequency, output frequencies, jitter budget), and pad-cell/ESD decision
record — lives in [`spec/tmds-tx.md`](spec/tmds-tx.md). See
[`spec/README.md`](spec/README.md) for the decision-record convention. This
README does not keep its own copy of the numbers, to avoid a driftable
second source of truth.

Maturity ladder: spec ratified → encoder verified → driver simulated across
PVT → pad cell DRC-clean → assembled and LVS-clean → assembly PVT-verified
→ shuttle seat → measured silicon. The current rung is recorded in
[`docs/ROADMAP.md`](docs/ROADMAP.md).

## Chipalooza

This block is proposed against Open Circuit Design's
[Chipalooza](https://opencircuitdesign.com/chipalooza/) Challenge #5
(GF180MCU / Wafer.Space): see
[`docs/chipalooza/challenge-5-proposal.md`](docs/chipalooza/challenge-5-proposal.md)
for the brief-conformant proposal document — I/O mapped to the slot budget,
functional description, spec table re-derived from `sim/` at the brief's
rails, and bench test plan.

## Repo layout

```
spec/          ratified spec + decision records
rtl/           encoder and serializer sources
verification/  cocotb testbenches
flow/          synthesis and place-and-route recipes (Yosys, OpenROAD), via klt
design/        analog schematics (driver, CML stages)
sim/           testbenches + PVT corner results (ngspice)
layout/        GDS + DRC/LVS reports, including the pad cell
measurements/  silicon characterization (empty until tape-out)
```

## License

Apache License 2.0 — see [LICENSE](LICENSE).
