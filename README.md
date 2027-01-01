# gf180-tmds-tx

A TMDS transmitter on the [gf180mcu](https://github.com/google/gf180mcu-pdk)
open PDK — serializer plus current-mode line driver — designed by AI agents
driving [klayout-tools](https://github.com/2AMLogic/klayout-tools), xschem +
ngspice on the analog side and Yosys/OpenROAD on the digital side.

![fleet burndown](https://raw.githubusercontent.com/2AMLogic/2am/main/fleet-metrics/charts/gf180-tmds-tx.svg)

**Status: spec ratified, driver+pad-ring/ESD assembly signed off DRC/LVS-clean
on both partitions, with T1 item 11 met; its post-layout eye was simulated
across all five process corners on the earlier, pre-#210 (VDD-less) revision
and has not been re-run on the current assembly (#222), so
T1 item 7 (post-layout verification) is graded `unmet` / `no_evidence` on
the analog partition (#230). On the digital partition item 7 is graded
`met` on `flow/tmds_encoder/klt_fv_sdf.json`, the encoder bench run against
the routed gate-level netlist with SDF back-annotated: the annotation is
partial and covers one corner (`typ`), and the envelope's full scope is in
[`signoff/README.md`](signoff/README.md)'s item 7 digital row.
Item 6 (analog, statistical claims) has partial coverage: the
five per-corner Monte Carlo reports in
`sim/cml-driver-mismatch/yield/20261124-101656-6f1607b/` measure swing,
common mode and the sum of the two output termination currents (row 9) at
n = 200 each and every one grades `met`, but DR-0013 ratifies no yield
target, so under the pinned grader they do not close the item.
Item 5 (analog, corner verification) covers every DR-0013 row outside
the declared gaps (rows 3, 7, 10, 11) with passing `klt sim` envelopes.
Rows 5 and 6 are still Proposed (#229). Verdict of record:
[`signoff/signoff.json`](signoff/signoff.json) (read the record for the
current count; project status and next work are in
[`docs/ROADMAP.md`](docs/ROADMAP.md)). The
serializer/final-mux stage joining the digital and analog partitions is
designed, analog-verified across all five process corners, and laid out and
DRC/LVS-signed-off (post-layout re-simulation of this cell remains open).**
The TMDS encoder RTL is
verified (`rtl/`, `verification/`), synthesized, placed-and-routed, and
timing-closed at 720p60 (`flow/`). The 10:1→2:1 serializer/reduction stage
is fed through `rtl/tmds_tx_lane.v`, which selects registered characters
from the encoder or an external 10-bit input at character boundaries.
DR-0016 is accepted with the block remaining DVI-mode only; DR-0018
(Proposed) records the lane interface and source-selection rules. This
lane integration is functionally verified; its timing closure remains open.
The serializer/reduction stage
(DR-0003, sized against timing by DR-0014) is written and verified against
the encoder's own real output (`rtl/tmds_serializer.v`,
`verification/tmds_serializer/`); DR-0014 found it cannot close timing in
the synthesized domain at 720p60 on this standard-cell library, so it moves
to the custom domain there and merges with the DR-0003 custom final 2:1
multiplexer, which is now captured as a schematic and sized
(`design/tmds_final_mux.sch`, `design/tmds-final-mux-sizing.md`) and
analog-verified — its own real output (`sim/tmds-final-mux-eye/`) and the
driver's own rows re-measured with it substituted for their prior
ideal-source assumption (`sim/cml-driver-eye-realmux/`) both PASS across the
full five-process-corner temperature/supply/rate matrix after the load-resistor
sizing correction (issues #169/#173; schematic-level evidence only,
`measurements/characterization.md`). The CML output driver's schematic is
captured, sized, and PVT-swept against the ratified spec's electrical
targets (`design/`, `sim/cml-driver-eye/`), and its core cell is laid out,
DRC-clean, and LVS-matched against that schematic
(`layout/gds/cml_driver_core.gds`); post-layout (extracted-netlist)
simulation of that core cell against the full PVT suite has landed. A
minimal custom pad cell — proving the DRC/LVS flow at the pad boundary, not
the final driver pad — is DRC-clean and LVS-matched, and its ESD-clamp
capacitance has been measured against the spec's budget (`layout/`,
`sim/esd-clamp-cv/`). The driver core cell has since been assembled with a
diode-clamped pad-ring/ESD structure per DR-0011, drawn at the production
25×25 µm pad geometry — the block-level
`layout/gds/gf180_tmds_pad_ring_assembly.gds` — which is DRC-clean and
LVS-matched, and its pad-capacitance budget (≤ 2 pF) **is met**: 0.094 pF
(`OUTP`) / 0.075 pF (`OUTN`), 95–96 % headroom (an earlier self-reported
~4× "over budget" figure was a units-label bug, corrected and re-measured
against the real drawn geometry, not a relaxed target). **The assembled
block now also has its first electrical/PVT simulation** — a full 5-corner
`mos` process-corner sweep (`tt`/`ff`/`ss`/`fs`/`sf`), each an 18-point full
temperature/supply/rate grid, 90/90 PASS, layout-extracted with real
interconnect parasitic R/C and the real diode-clamp ESD array in circuit
with the driver — closing the "no electrical/PVT simulation of its own
yet" gap across the full mandated corner-set (issues #154/#161).
**Supply signoff (issue #210):** the DVDD ring strap is now labelled `VDD` and
tied to a `diode_pd2nw_06v0` VDD-side clamp per output pad plus an Nwell tap,
the LVS reference carries `VDD`, and T1 item 11 analog grades `met` from the
regenerated [ERC report](layout/erc_reports/gf180_tmds_pad_ring_assembly.erc.json)
(zero findings, `VDD` one island, both ties checked). The post-layout eye
records below were taken on the earlier, VDD-less revision of the assembly and
have not been re-run on this one. **Re-signed off under the pin (issue #851):**
the driver core, the final mux and the pad-ring assembly were regenerated and
re-checked under `klayout-tools==0.10.0`, the release the signoff record is
graded with, after the pinned deck reported 74 / 4 / 24 violations on the
streams the committed reports called clean. All six streams are DRC-clean
now, each clamp row carries a distributed tap row, and all four analog
signoff citations pin the new assembly. Every post-layout record that cites a
`layout/sim/` DUT predates this and describes a superseded layout; the old
streams stay reproducible from the pins in
[`layout/README.md`](layout/README.md).
See
`measurements/characterization.md`
for the full, per-row accounting, and
[`docs/chipalooza/challenge-5-proposal.md`](docs/chipalooza/challenge-5-proposal.md)
for the brief-conformant proposal document.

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
→ shuttle seat → measured silicon. **Current position: spec ratified,
encoder verified/synthesized/placed-and-routed/timing-closed, the CML
driver schematic and its core-cell layout both simulated across the full
PVT matrix, and the driver+pad-ring/ESD assembly
(`gf180_tmds_pad_ring_assembly`) DRC-clean, LVS-matched, and now
electrically PVT-simulated post-layout on the pre-#210 (VDD-less) revision
— with real interconnect parasitics
and the real ESD clamp array in circuit — across the full mandated 5-corner
`mos` process-corner set (18 temperature/supply/rate points per corner,
90/90 PASS); that record has not been re-run on the current assembly
(#222), and `signoff/signoff.json` grades T1 item 7 `unmet` / `no_evidence`
on the analog partition (#230). The same record grades item 7 `met` on the
digital partition, on `flow/tmds_encoder/klt_fv_sdf.json` — a partial SDF
annotation at one corner (`typ`), with its scope in
[`signoff/README.md`](signoff/README.md)'s item 7 digital row. The pad-capacitance budget (≤ 2 pF) is met with 95–96 % headroom.
The 10:1→2:1 serializer/final-mux stage joining the digital and analog
partitions is now designed too — RTL verified against the encoder's own
output, and the custom final 2:1 multiplexer captured, sized, and
analog-verified across the full 5-corner (`tt`/`ff`/`ss`/`fs`/`sf`)
process grid and the full temperature/supply/rate matrix (DR-0014, issue
#163). That same PVT sweep initially disclosed genuine, narrow
`vswing_m`/`vswing_s` margin shortfalls at the `ss` and `sf` process
corners' low-supply extremes (issues #169, #171); both are now fixed by
widening the mux's load resistors `RLP`/`RLN` (5.66 µm → 5.90 µm, issue
#169) and re-verified 90/90 PASS across the complete grid (issue #173) —
neither was ever observable at the driver's own output. The custom
final-mux cell is now also laid out and DRC-clean/LVS-matched against that
sized schematic (`layout/gds/tmds_final_mux.gds`, issue #177), mirroring
the `cml_driver_core` generator pattern. What remains open: a post-layout
(extracted-netlist) re-simulation of this cell has not yet been run;
ESD HBM/CDM qualification is not simulated
(no PDK source
characterizes the needed device parameters pre-silicon — see
`measurements/characterization.md`). The post-layout eye-mask run against
the extracted assembly (pre-#210, VDD-less revision; not re-run on the
current assembly, #222) passed the same 90-point PVT/rate/pad-capacitance
grid as its schematic counterpart (issue #160), with a worst-case margin
of 0.859 V against the 0.2 V floor; see the
[record](sim/cml-driver-eye-mask/records/20260905-222646-a2b1051.md).
This covers on-die parasitic R/C, the drawn pad and the ESD clamp in its
operating-point circuit; it excludes package/board/bond-wire parasitics,
HBM/CDM pulses and Monte Carlo eye-mask analysis.
The "shuttle seat" rung and later remain open for the actual block; see
[`docs/chipalooza/challenge-5-proposal.md`](docs/chipalooza/challenge-5-proposal.md)
for the current brief-conformant proposal.**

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
ratification/  spec-ratification review keys + rubrics (ee-key, market-key)
rtl/           encoder and serializer sources
verification/  cocotb testbenches
flow/          synthesis and place-and-route recipes (Yosys, OpenROAD), via klt
design/        analog schematics (driver, CML stages)
sim/           testbenches + PVT corner results (ngspice)
manifests/     manifests for evidence whose bytes live in the artifact store, not git
layout/        GDS + DRC/LVS reports, including the pad cell
measurements/  silicon characterization (empty until tape-out)
signoff/       machine-graded T1 verdict of record (klt signoff) + attestation envelopes
docs/          program-level notes (roadmap, Chipalooza proposal)
scripts/       repo-level checks (artifact-manifest validation) + their tests
```

## License

Apache License 2.0 — see [LICENSE](LICENSE).
