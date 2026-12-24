# Chipalooza Challenge #5 (GF180MCU / Wafer.Space) — TMDS transmitter proposal

Submission target: Open Circuit Design's Chipalooza Challenge #5 (GF180MCU
test chip fabricated through Wafer.Space), 3.3 V digital / 5.0 V analog rail
structure, same as Challenge #3 unless that challenge's own rules page states
otherwise. This repository has not observed a published, dated submission
deadline for Challenge #5 as of this document's writing — none is asserted
here; the operator submitting this proposal should confirm the current
deadline directly against the challenge's own rules page before emailing it.

**Source repository**: `2AMLogic/gf180-tmds-tx` (public, Apache-2.0 — see
§8). Every number in §5 is transcribed from this repository's own
append-only `sim/` evidence, with a dated citation to the record it came
from — nothing here is asserted without a re-runnable testbench, per
`CLAUDE.md`'s "no claim without a testbench."

This document is written to be emailed verbatim as the block's public
proposal. It contains no personal or institutional identifiers; a designer
CV and a test-equipment list, if needed, are separate attachments the
submitting operator supplies outside this repository. Per this repository's
own `CLAUDE.md`, this is a **DVI-mode TMDS transmitter**: TMDS/DVI signaling
is unencumbered, and nothing here is described as HDMI-branded, HDMI-
certified, or implies HDMI compliance.

**Maturity note, stated up front rather than left for a reader to
discover.** This repository has **two separately mature partitions whose
join is designed but has not been verified end-to-end**: the digital TMDS
encoder is RTL-verified, synthesized, placed-and-routed, and timing-closed
at 720p60; the analog current-mode (CML) output driver with its integrated
diode-clamped ESD/pad-ring is schematic-captured, PVT-swept, laid out,
DRC/LVS-clean, and — as of this proposal — has its first post-layout
electrical/PVT record as an assembled block (§5, §6; taken on the assembly
revision that preceded issue #210's VDD-side clamp, and not yet re-run on
the current one). Between them sit the two stages that join them, both in
this repository: the 10:1→2:1 serializer (DR-0003, DR-0012, DR-0014; RTL
only — functionally verified, with no synthesis or timing analysis
recorded) and the custom final 2:1 multiplexer (DR-0003; sized, simulated
at schematic level across all five process corners, laid out and
DRC/LVS-clean, with no post-layout electrical record). **The three stages
have never been simulated as one chain**: every driver eye, jitter and
swing number in §5 was taken with an ideal differential source standing in
for the serializer and the multiplexer, a stated, conditional assumption,
not a measured interface. This document reports both partitions, and the
stages between them, honestly at their real, current maturity and does not
imply the join has been verified.

---

## 1. Type of IP block

A DVI-mode TMDS transmitter: a synthesized 8b/10b-style TMDS encoder
(transition-minimized, DC-balanced, `rtl/tmds_encoder.v`) feeding, through a
10:1→2:1 serializer (`rtl/tmds_serializer.v`, DR-0003/DR-0012/DR-0014) and a
custom final 2:1 multiplexer (`design/tmds_final_mux.sch`, DR-0003) — both
present in this repository, neither yet verified as part of the complete
chain (§3, §7) — a custom current-mode (CML), open-drain differential line
driver (`design/cml_driver.sch`) integrated with a drawn diode-clamped
ESD/pad-ring structure
(`layout/gds/gf180_tmds_pad_ring_assembly.gds`, DR-0011). Target
spec: [`spec/tmds-tx.md`](../../spec/tmds-tx.md) (**RATIFIED**, unlike the
draft specs some sibling proposals cite). Architecture and sizing derivation
in [`design/cml-driver-sizing.md`](../../design/cml-driver-sizing.md),
[`design/esd-capacitance-budget.md`](../../design/esd-capacitance-budget.md)
and [`design/tmds-final-mux-sizing.md`](../../design/tmds-final-mux-sizing.md).

**480p is the first proposed integrated operating point.** DR-0017 uses
a 135 MHz clock from the sibling `2AMLogic/gf180-pll` for 270 Mbps per lane.
The amendment awaits two-key ratification. The 74.25 MHz timing result
applies to the encoder, and the 742.5 Mbps eye simulations characterize
the driver. Integrated 720p60 operation awaits a clock source (§7).

---

## 2. I/O list, including test ports

### 2.1 Rails: this design is 3.3 V-only; the Challenge's 5.0 V analog rail is not exercised

Per DR-0002, the CML driver's output devices are gf180mcu's **3.3 V core
devices** (`nfet_03v3`), chosen explicitly over the 6 V thick-oxide I/O
devices (`nfet_06v0`) because the 6 V devices carry more parasitic
capacitance — capacitance this design's 742.5 Mbps eye budget cannot
absorb (DR-0002's own "Alternatives considered"). The digital domain runs
at the same 3.3 V corner of `gf180mcu_fd_sc_mcu9t5v0` (DR-0003), so no
level shifter exists anywhere in this design. **This is the single most
load-bearing disclosure in this proposal, stated the same way the sibling
`gf180-pll` proposal states its own**: the Challenge #5 brief asks that
"analog blocks should operate across 3.3–5.0 V," and this design, as it
exists today, does not. §5's supplementary check found that running the
receiver-side termination rail (`AVCC`) at 5.0 V does not even reach a
converged transient solution within a generous timeout against the
extracted assembly — it is not simply untested, it is measured to behave
pathologically outside its characterized 3.3 V ± 10 % operating region, and
no row in §5 is stated as "met" against a 5.0 V condition.

### 2.2 Pad table, mapped to the Challenge #5 slot budget

The digital encoder's port list (`rtl/tmds_encoder.v`: `clk`, `rst`, `data
[7:0]`, `ctrl[1:0]`, `de` in; `tmds[9:0]` out) and the analog assembly's
pin list (`layout/gds/gf180_tmds_pad_ring_assembly.gds`,
`.SUBCKT gf180_tmds_pad_ring_assembly IBIAS INN INP OUTN OUTP TAIL VSS`) map
onto the Challenge #5 budget (per Epic #542: one bandgap-referenced bias
voltage, up to 2 bandgap-referenced current sources, up to 24 digital
control inputs, up to 12 digital test outputs, up to 4 shared analog lines,
up to 4 dedicated pads, SPI control documented in the harness) as follows.

| Signal(s) | Dir | Challenge slot | Count used | Notes |
|---|---|---|---|---|
| `clk` (encoder test) | in | digital control input (budget ≤ 24) | 1 of 24 | The bench drives this pixel clock for the encoder-only test (§4). In the proposed integrated 480p lane, the transmitter's local ÷5 drives the encoder at 27 MHz from the PLL's single 135 MHz output. [Clock hookup (§7)](#7-proposed-480p-clock-hookup) |
| `rst` | in | digital control input | 1 of 24 | Synchronous, active-high |
| `data[7:0]` | in | digital control input | 8 of 24 | 8-bit active-video pixel data |
| `ctrl[1:0]` | in | digital control input | 2 of 24 | `{C1, C0}` control pair, sampled during blanking |
| `de` | in | digital control input | 1 of 24 | Data-enable: 1 = active video, 0 = blanking |
| `INP`, `INN` | in, **proposed as test pins** | shared analog line (budget ≤ 4) | 2 of 4 | Differential full-rate data input to the CML driver. In the finished chip these are internal nets driven by the final 2:1 multiplexer that follows the serializer (§1, §3, §7) — mapped here as bring-up/DC-level test pins so the driver can be characterized on its own, with a bench source in place of that chain, per the note below |
| `IBIAS` | in | bandgap-referenced current source (budget ≤ 2) | 1 of 2 | 500 µA nominal, mirrored 1:20 onto the driver's tail device (`design/cml-driver-sizing.md` §0/§2) — a fixed DC bias current is exactly the kind of resource this slot category describes, not a generic control input; whether the harness's own supplied magnitude matches 500 µA exactly, or needs an on-die mirror/scale stage, is a harness-integration detail this proposal does not resolve |
| `OUTP`, `OUTN` | out, **dedicated** | dedicated pad (budget ≤ 4) | 2 of 4 | The block's actual TMDS lane output. **Needs a low-resistance, low-capacitance dedicated path, not a shared mux line** — DR-0005's ≤ 2 pF/pad capacitance budget exists specifically to preserve the 742.5 Mbps eye (§5), and any added mux-line series R/C directly narrows that eye; a shared line is not electrically compatible with this signal at rate |
| `tmds[9:0]` | out, **proposed as test outputs** | digital test output (budget ≤ 12) | 10 of 12 | Encoder's registered 10-bit TMDS character, exposed as diagnostic taps so encoder-only correctness can be bench-verified independently of the serializer/multiplexer/driver chain downstream of it (§3, §4) — proposed, not load-bearing; a minimal test plan could omit these and rely on the cited RTL-level verification evidence instead |
| `VSS` | supply | ground (rail, not a slot) | — (rail) | Driver/pad-ring ground; also the substrate-tap net (DR-0011) |
| digital 3.3 V rail (`vdd_val` in `sim/`) | supply | 3.3 V digital rail | — (rail) | Encoder + driver's core-device supply |
| `AVCC` | — | **not a pin of this block** | — | The receiver's own termination rail, off-block by design (DR-0002) — listed here only to disambiguate it from the digital rail above; see §2.1 and §5 |

**Totals against the Challenge #5 budget**: 0 of 1 bandgap-referenced bias
voltage (this block draws no bandgap-referenced voltage of its own — only a
current, via `IBIAS`), **1 of ≤ 2** bandgap-referenced current sources,
**13 of ≤ 24** digital control inputs, **10 of ≤ 12** digital test outputs
(proposed; 0 required at minimum), **2 of ≤ 4** shared analog lines
(`INP`/`INN`, test-only), **2 of ≤ 4** dedicated pads (`OUTP`/`OUTN` — the
load-bearing item this document's filing context specifically asked to
check). **Every category fits inside budget with headroom**, unlike some
sibling proposals' current-source shortfall — this design's single
bandgap-current need (`IBIAS`) is comfortably inside the harness's ≤ 2
supply.

### 2.3 What's dropped, multiplexed, substituted, or new relative to this repo's own port lists

- **Nothing is dropped.** Every pin either RTL module exposes
  (`tmds_encoder`) or the signed-off analog assembly exposes
  (`gf180_tmds_pad_ring_assembly`) is mapped to a slot above.
- **`INP`/`INN` are proposed, not committed, as Challenge test pins.** In
  the finished, integrated chip they are internal nets between the final
  2:1 multiplexer and the driver (§1, §3) — this proposal exposes them at
  the block boundary specifically so the driver can be
  bench-characterized and brought up on the shared test chip on its own,
  with a bench source in place of the serializer/multiplexer chain that
  drives it in the integrated lane, using the harness's shared analog mux
  (§2.1's low-speed/DC framing: `sim/`'s own eye/jitter evidence, not a
  repeat bench measurement at rate through the mux, is what substantiates
  the 742.5 Mbps claims in §5).
- **`tmds[9:0]` are proposed, not committed, digital test outputs**, for the
  same encoder-standalone-bring-up reason — a genuinely new addition
  relative to what has been simulated (the RTL/gate-level verification
  evidence cited in §5 already exercises `tmds` as an internal register; no
  change to the RTL itself is implied by exposing it as a pin).
- **`TAIL`** (the driver's internal tail node, promoted to a pin only by
  `klt`'s parasitic extraction, §6) is internal — not exposed here.
- **`SPI control` does not apply to the configuration inputs.** This
  block's digital control inputs (`clk`/`rst`/`data`/`ctrl`/`de`) are a
  real-time, per-pixel-clock data bus, not a slow configuration register —
  nothing in `design/`/`rtl/` implies an SPI-addressable state to program.

---

## 3. Functional description

The digital partition (`rtl/tmds_encoder.v`) transition-minimizes and
DC-balances each 8-bit pixel word (or passes one of four fixed control
characters during blanking) into a registered 10-bit TMDS character,
`tmds[9:0]`, one per `clk`, with four-clock-cycle registered latency
(module header comment). This is the well-understood DVI/HDMI-class
TMDS 8b/10b-style coding — unencumbered signaling, per `CLAUDE.md`'s "On
HDMI, and what may be said."

The analog partition (`design/cml_driver.sch`) is a DC-coupled,
open-drain, current-mode differential pair: two `nfet_03v3` switching
devices with commoned sources at a `TAIL` node, sunk by a tail device
mirrored 1:20 from the 500 µA `IBIAS` reference (`design/cml-driver-sizing.md`
§0/§2), driving `OUTP`/`OUTN` into the receiver's own 50 Ω/leg termination
to its 3.3 V rail (`AVCC`, off-block). The assembly
(`layout/gds/gf180_tmds_pad_ring_assembly.gds`, DR-0011) integrates this
driver core with two 25×25 µm Metal5 bond pads, each with a 20-finger
`diode_nd2ps_06v0` ESD clamp array and a real drawn substrate tap wired
into the DVSS ring strap, at the 350 µm pad pitch / 75 µm ring depth
`gf180mcu_fd_io`'s own library establishes (DR-0011).

**The join between the two partitions exists as two stages, verified
separately but never together as one chain.** The 10:1→2:1
serializer (DR-0003, DR-0012, DR-0014) is RTL only: `rtl/tmds_serializer.v`
reduces each 10-bit character to 2-bit words at the half rate, and its
function is verified in simulation against the encoder's own output at both
operating points, with a negative control (`verification/tmds_serializer/`).
No synthesis, place-and-route or timing analysis of it is recorded:
DR-0014 found that it cannot close timing in the synthesized domain at
720p60 on this standard-cell library, so at that rate it is the reference
model for a custom stage. The custom final 2:1 multiplexer (DR-0003) is one
step further along. `design/tmds_final_mux.sch` is sized
(`design/tmds-final-mux-sizing.md`); it passes its own output checks, and
the driver's rows with the real cell substituted for the ideal source, at
18 temperature/supply/rate points in each of the five process corners — at
schematic level (`sim/tmds-final-mux-eye/`, `sim/cml-driver-eye-realmux/`,
records dated 2026-09-06) — and it is laid out DRC-clean and LVS-matched
(`layout/gds/tmds_final_mux.gds`), with no post-layout electrical record.
**What has not been measured is the chain as a whole.** The multiplexer's
benches drive its data and clock inputs from ideal sources, and every driver
eye, jitter and swing record in §5 models the driver's input as an ideal
differential source (single-ended levels `0.85·vdd_val`/`0.55·vdd_val`, an
80 ps linear edge, zero source impedance, zero jitter —
`sim/cml-driver-eye/testbench/cml_driver_eye.spice`'s own module header), a
stated requirement levied on the upstream stages
(`design/cml-driver-sizing.md` §4.1), not a measured interface. No testbench
co-simulates the serializer, the multiplexer and the driver, and the
serializer's output has never been measured against the multiplexer's input
assumption. This is disclosed here exactly as it is in this repository's own
`README.md` and `measurements/characterization.md` — it is a known, tracked
gap (§8 items 2 and 8–10), not an oversight discovered while writing this
proposal.

---

## 4. Bench test plan

All measurements below use only the pads/lines in §2.2 — `clk`, `rst`,
`data[7:0]`, `ctrl[1:0]`, `de`, `INP`/`INN`, `IBIAS`, `OUTP`/`OUTN`, and
(optionally) `tmds[9:0]`.

1. **Digital bring-up / encoder-only functional check.** Supply a 27 MHz
   pixel clock on the §2.2 test input. Drive `rst`/`data`/`ctrl`/`de` per
   `verification/tmds_encoder/`'s test vectors and compare `tmds[9:0]`
   against the golden model. This check can run independently of the PLL.
2. **Analog DC bring-up.** Apply power in the order DR-0027
   requires: the block's 3.3 V rail first, with the receiver's `AVCC`
   off or the `OUTP`/`OUTN` lines isolated; then `AVCC`, with `IBIAS`
   still at 0; and `IBIAS` last. Then apply a static
   differential level on `INP`/`INN` through the shared analog mux and
   confirm `OUTP`/`OUTN`'s DC swing and common mode against §5's
   `swing_dc`/`vcm_dc` rows.
3. **AC eye/jitter characterization.** Drive `INP`/`INN` at rate (bypassing
   the mux, or using the mux only if its added parasitic loading is
   confirmed negligible at 742.5 Mbps — an open bench question, not
   resolved by this document) and measure `OUTP`/`OUTN`'s eye height/width,
   rise/fall time, and deterministic jitter against §5's PRBS7 eye-mask row
   and PVT-corner jitter rows. This is the one measurement most likely to
   need the daughterboard's own high-speed fixture rather than the
   harness's shared/multiplexed lines.
4. **Device-stress / reliability spot check.** With `AVCC` at its nominal
   3.3 V ± 10 %, confirm no anomalous current draw or thermal behavior
   consistent with the `vgs`/`vgd`/`vds` stress margins §5 reports;
   **do not** apply `AVCC` = 5.0 V to real silicon — §5's supplementary
   check found that condition does not even converge in simulation, a sign
   of operation well outside this design's characterized 3.3 V core-device
   region.
5. **ESD clamp sanity (non-destructive).** Confirm the clamp diodes'
   leakage/off-state behavior at the bench is consistent with
   `sim/esd-diode-clamp-cv`'s simulated capacitance-vs-bias curve; full
   HBM/CDM qualification (JEDEC JS-001/JS-002 pulse testing) is a
   dedicated-fixture measurement this document does not plan in detail —
   see §8 item 3.
6. **Standby and power-sequence check (DR-0027).** With both rails up
   and `IBIAS` at 0, confirm `OUTP`/`OUTN` rest at `AVCC`: in simulation
   they stay within 0.51 mV of it with `AVCC` up to 0.495 V above the
   block's rail, the largest skew the contract permits. Confirm that no
   powered receiver is on the pads at any point while the block's rail is
   down or rising: a receiver at 3.3 V against a grounded block rail puts
   72–102 mA per lane into the block's VDD ring in simulation, 10–14 times
   what the clamp's contacts allow continuously. On shut-down remove
   `IBIAS` first, then `AVCC` or the line connection, and the block's rail
   last. A receiver that must stay powered across this block's power cycle
   is outside the contract.
7. **Repeat steps 2–4 and 6 across the daughterboard's available supply/
   temperature range** and record any deviation from §5's simulated PVT
   grid as a genuine silicon finding requiring a new, dated `sim/` record —
   not folded silently into this document, per this repository's
   evidence-trail convention.

---

## 5. Target specification at the Challenge #5 rails (3.3 V; the 5.0 V rail is unexplored)

### 5.0 Citation convention

Every row cites a specific, dated `sim/` record or `flow/` record from this
repository, or `spec/tmds-tx.md`'s own ratified decision records (DR-NNNN).
`spec/tmds-tx.md` was ratified on 2026-08-05. The clock amendment in §7
is proposed. Min/typ/max are re-derived directly from the underlying
evidence, per `measurements/characterization.md`'s own rollup, which this
table summarizes rather than duplicates independently.

**Stimulus and provenance of the analog rows.** Every driver eye, jitter,
swing and eye-mask figure below was taken with the driver's `INP`/`INN`
driven by an ideal differential source (`sim/cml-driver-eye/` and
`sim/cml-driver-eye-mask/`: single-ended levels `0.85·vdd_val`/
`0.55·vdd_val`, an 80 ps linear edge, zero source impedance, zero jitter),
not by the serializer and final multiplexer that drive it in the integrated
lane (§3). Those rows therefore characterize the driver alone, conditional
on the input `design/cml-driver-sizing.md` §4.1 levies on the upstream
stages. The real-multiplexer records (`sim/cml-driver-eye-realmux/`,
2026-09-06) exist and are summarized in §3 and §8 item 9; they are
schematic-level and are not the basis of any row here. The
assembly-extracted rows — the five `sim/cml-driver-eye/records/20260905-*`
records and the eye-mask record — were taken on 2026-09-05 against the
assembly as it stood before issue #210 (2026-10-15) added the VDD-side
clamp, and have not been re-run on the current assembly (issue #222); they
are reported here as the measurement of that earlier revision. The DRC and
LVS rows' own 2026-09-05 re-run predates the same revision; the reports
committed for the current assembly read `clean` and `match`
(`layout/drc_reports/gf180_tmds_pad_ring_assembly.drc.json`,
`layout/lvs_reports/gf180_tmds_pad_ring_assembly.lvs.json`).

| Parameter | Spec target (DR) | Measured (3.3 V, full PVT unless noted) | Verdict | Source (dated) |
|---|---|---|---|---|
| Rate per lane | 270 Mbps (proposed 480p hookup), 742.5 Mbps (deferred 720p60 target) | Driver simulations swept both rates with an ideal input source | — | `spec/tmds-tx.md` §§1–2, §6 records below |
| Single-ended swing | 400–600 mV (DR-0002) | Schematic 481.2–518.9 mV; core-extracted 481.2–519.0 mV; **assembly-extracted 480.5–517.8 mV (§6, full 5-corner `mos` set)** | **MET** | `sim/cml-driver-eye/records/20260810-041436-a2c358b.md`, `.../20260815-072956-34e5253.md`, `.../20260905-193624-231b75c.md` (`tt`), `.../20260905-213837-a2b1051.md` (`ff`), `.../20260905-222410-a2b1051.md` (`ss`), `.../20260905-225202-a2b1051.md` (`fs`), `.../20260905-232931-a2b1051.md` (`sf`) |
| Common mode at nominal AVCC | 2.8–3.3 V (DR-0002, nominal-supply reading per DR-0006) | 3.041–3.054 V (schematic and core-extracted, unchanged); **3.0403–3.0543 V (assembly-extracted, full 5-corner `mos` set)** | **MET** | Same records |
| Common mode across ±10 % AVCC | Tracks AVCC ~1:1 (DR-0006's qualified reading) | 2.711 V / 3.384 V (schematic/core); **2.7108–2.7245 V / 3.3704–3.3840 V (assembly-extracted, full 5-corner `mos` set)** at AVCC = 2.97 V / 3.63 V | **MET against DR-0006**, not against DR-0002's original unqualified window | Same records |
| Device stress (`vds`/`vgs`/`vgd`) vs. 3.3 V core-device ceiling | Positive margin to the adopted 3.63 V ceiling (DR-0002, deferred to driver design) | Worst 2.761 V (`vds_sw_max`, schematic); 2.757 V (core-extracted); **2.75438 V (assembly-extracted, full 5-corner `mos` set, `ss_-40c_2.97v_742p5mbps`)** | **MET** | Same records |
| Deterministic jitter (driver contribution) | ≤ 0.15 UI p-p shared by serializer, driver and board (§7) | ≤ 5.79×10⁻⁵ UI (core-extracted, worst corner) and **≤ 1.0395×10⁻⁴ UI (assembly-extracted, full 5-corner `mos` set, `ff` corner)** | Driver alone is within the allocation under ideal-source stimulus | Same records |
| Combined swing+jitter eye mask (DR-0013 row 6) | Height ≥ 200 mV AND width ≥ 0.75 UI, simultaneously, no fixed sampling instant | Schematic: worst 0.871–1.033 V margin, ≥ 4× the floor; **post-layout (extracted assembly): worst 0.859–1.033 V margin, ≥ 4.29× the floor** — both full PVT × both rates × 0/1/2 pF pad cap | **MET, at both schematic and post-layout (extracted)** | `sim/cml-driver-eye-mask/records/20260825-040412-4b0c9f6.md`, `.../20260905-222646-a2b1051.md` |
| Pad capacitance budget | ≤ 2 pF/pad, ESD diodes + pad parasitic combined (DR-0005/DR-0011) | **0.094 pF (`OUTP`) / 0.075 pF (`OUTN`)**, 95–96 % headroom, at the landed block assembly, 20-finger clamp | **MET** — closed, not relaxed; corrects an earlier self-reported ~4× "over budget" figure that was a units-label bug (§9 of `design/esd-capacitance-budget.md`), not a redesign | `design/esd-capacitance-budget.md` §10.5, backed by `layout/drc_reports/gf180_tmds_pad_ring_assembly.parasitics.json` |
| ESD HBM ≥ 2 kV / CDM ≥ 500 V | JEDEC JS-001/JS-002 | No PDK source characterizes ESD failure current density or breakdown/snapback behavior for any gf180mcu device family; sizing is literature-estimated, not PDK-sourced | **Not evidenced — structurally unaddressable pre-silicon**, not a design gap this repo can close by simulation alone | `design/esd-capacitance-budget.md` §2; open decision, issue #145 |
| DRC (assembly) | 0 violations (`spec/tmds-tx.md` §1 "Signoff") | 0 violations, re-confirmed 2026-09-05 for this proposal | **MET** | `klt drc --deck gf180mcu layout/gds/gf180_tmds_pad_ring_assembly.gds`, this proposal's re-run |
| LVS (assembly) | `status: match`, negative control correctly `mismatch` | `status: match` (2 warning-only findings), `_shorted` negative control `status: mismatch` (5 error-severity findings), re-confirmed 2026-09-05 | **MET** | Same re-run; `layout/scripts/check_lvs_signoff.py` enforces the pair |
| Post-layout PVT, driver core only | Device-level extraction, full PVT × rate | Matches schematic to < 5 % on every DC/timing row (§ above) | **MET**, core-cell scope only | `sim/cml-driver-eye/records/20260815-072956-34e5253.md` |
| **Post-layout PVT, full driver+pad-ring+ESD assembly** | **Electrical/PVT simulation of the assembled block — previously an open gap this proposal exists to close** | **See §6 — full 5-corner `mos` set now landed (90-point grid: full temperature/supply/rate/process sweep), all PASS** | **MET across the full mandated `mos` corner-set** (issue #161 closed the `ff`/`ss`/`fs`/`sf` gap) | `sim/cml-driver-eye/records/20260905-193624-231b75c.md` (`tt`), `.../20260905-213837-a2b1051.md` (`ff`), `.../20260905-222410-a2b1051.md` (`ss`), `.../20260905-225202-a2b1051.md` (`fs`), `.../20260905-232931-a2b1051.md` (`sf`) |
| Digital: RTL functional verification | Exhaustive golden-model equivalence + negative control | Real DUT passes, negative-control DUT correctly fails | **MET** | `verification/tmds_encoder/`, `verification/README.md` |
| Digital: synthesis, P&R, DRC, LVS | Gate-level netlist, routed GDS, clean signoff | 266 cells, 0 unmapped; `status: clean` DRC; `status: match` LVS with a correctly-failing negative control | **MET** | `flow/tmds_encoder/records/20260816-*.md` |
| Digital: setup timing, 720p60 (74.25 MHz) | Met at all corners | Worst-corner Fmax 75.83 MHz (`ss_125C_3v00`); margin +0.2799 ns, 2.1 % of the period — **closed, not comfortable** | **MET, narrow margin** | `flow/tmds_encoder/records/20260817-110611-37e197a.md` |
| Digital: hold timing | Met at all corners, both targets | Worst margin +0.2703 ns | **MET** | Same record |
| Analog rail, **5.0 V** | Challenge #5 asks analog blocks to operate across 3.3–5.0 V | No 5.0 V-class device (`nfet_06v0`) exists in this design; supplementary single-point check at `AVCC` = 5.0 V (not a full PVT record) — see below | **UNMET — measured, not merely asserted**: see the paragraph immediately below | This proposal, §2.1, §6 |

No row above is relaxed, narrowed, or omitted to make it pass — the 5.0 V
rail row, the digital timing row's narrow margin, and the ESD HBM/CDM row
are all reported exactly as the underlying evidence states, per
`CLAUDE.md`'s "agents do not relax the ratified spec to make results pass."

**The 5.0 V row, measured, not just asserted.** `AVCC` (the receiver
termination rail) sets this driver's output common mode by DR-0006's own
closed-form relationship, `vcm ≈ AVCC − I_tail·R_leg/2` — not a curve fit,
a property of the open-drain topology itself — measured as an offset of
0.246–0.259 V below `AVCC` at the ±10 % nominal-3.3 V corners above, across
the schematic, core-extracted, and assembly-extracted records alike.
Extrapolating that same closed-form relationship (not the measured device-
stress figures themselves, which were never swept above `AVCC` = 3.63 V in
any record and so are not safely extrapolated on their own), an `AVCC` =
5.0 V common-mode output would sit around 4.74–4.75 V — already more than
1 V above this design's own adopted 3.63 V device-stress ceiling before
even accounting for the additional swing on top of it. A single-point,
non-PVT supplementary check (`AVCC` = 5.0 V, `tt` corner, 27 °C, nominal
digital rail, 742.5 Mbps, against the same layout-extracted assembly DUT
§6 uses — reproducible by overriding `avcc_nom` in
`sim/cml-driver-eye/testbench/cml_driver_eye.spice` and re-running the
harness, then reverting the edit) went further than that extrapolation: the
transient **did not converge within a 600 s timeout** (against ≈137 s for
the identical deck at the nominal 3.3 V rail) — a genuinely measured, not
merely asserted, sign that this operating point sits well outside the
region the design and its models are characterized for, not just numerically
over a margin line. This is cited here as an informative, explicitly
non-record check (`--no-write`), not a formal PVT-graded `sim/`-evidence
row — the point was to honestly characterize the gap, not to mint evidence
for a condition this design was never intended to run at.

---

## 6. Layout, DRC/LVS, and post-layout PVT status

**DRC/LVS-clean GDS exists and was re-confirmed for this proposal**
(`layout/gds/gf180_tmds_pad_ring_assembly.gds`, §5). **This proposal adds
the assembled block's first electrical/PVT simulation** — until now, only
its bare driver-core sub-cell had post-layout electrical evidence
(`sim/cml-driver-eye/records/20260815-072956-34e5253.md`), and the assembly
itself (driver + real diode-clamped ESD pads + real interconnect parasitics)
had structural DRC/LVS signoff only
(`measurements/characterization.md` §3 item 2's stated gap).

`layout/scripts/gen_pad_ring_assembly_dut.py` derives a simulatable DUT
fragment from `klt extract --deck gf180mcu --parasitics`'s full
interconnect-RC extraction of the signed-off GDS (338 extracted per-finger
`nfet_03v3` devices, 40 `diode_nd2ps_06v0` ESD-clamp fingers, real drawn
metal R/C) — a strictly larger-coverage extraction than the core-only
record above, which carried no interconnect parasitics at all
(`measurements/characterization.md` §3 item 2's other named gap). The
generator's own translation is asserted device-by-device and net-by-net
against the LVS reference by `sim/tests/test_pad_ring_assembly_dut.py`
(25 tests: model binding, diode parameter renaming, folded-width/geometry
agreement with `layout/lvs/gf180_tmds_pad_ring_assembly.ref.spice`, no
transposed leg, correct substrate handling).

**Records**: [`sim/cml-driver-eye/records/20260905-193624-231b75c.md`](../../sim/cml-driver-eye/records/20260905-193624-231b75c.md) (`tt`),
[`.../20260905-213837-a2b1051.md`](../../sim/cml-driver-eye/records/20260905-213837-a2b1051.md) (`ff`),
[`.../20260905-222410-a2b1051.md`](../../sim/cml-driver-eye/records/20260905-222410-a2b1051.md) (`ss`),
[`.../20260905-225202-a2b1051.md`](../../sim/cml-driver-eye/records/20260905-225202-a2b1051.md) (`fs`), and
[`.../20260905-232931-a2b1051.md`](../../sim/cml-driver-eye/records/20260905-232931-a2b1051.md) (`sf`)
— the same testbench, manifest, measurements and checks as the two existing
driver-core records, run instead against this assembly DUT, once per process
corner: **18 points each** (3 temperatures × 3 supply points × both rates),
**90/90 PASS** across all five `mos`-set corners (`tt`/`ff`/`ss`/`fs`/`sf`).
Every row these records report is summarized into §5 above. As with the
core-only extraction, `klt extract --parasitics` does not model skin
effect, distributed transmission-line behavior, package, board, or bond
wire — the drawn on-die pad and its real interconnect R/C are what is
captured; anything beyond the die edge is not (each record's own **Claim**
field states this explicitly).

**Scope, disclosed rather than glossed over**: the `tt` record landed first
(issue #154) and, on its own, covered the `tt` process corner only — not
the full 5-corner (`tt`/`ff`/`ss`/`fs`/`sf`) `mos` set this repository's
own PVT-matrix convention (DR-0013) mandates for a complete claim. Its own
**Corner matrix run** field stated this explicitly with a written
justification (the run was minted on contended shared hardware; a full
5-corner invocation risked an unbounded multi-hour run). The remaining four
corners have since landed as four additional appended records (issue #161,
this proposal's own tracked follow-up), each minted the same way — one
corner per invocation, needing no new tooling since the DUT and testbench
already existed — after an initial combined `-j8`/300 s attempt across
`ff`/`ss`/`fs`/`sf` mostly timed out under host contention; the successful
per-corner runs used `-j 2` and a 900 s per-point timeout. Every one of the
five records still individually discloses its own single-corner scope per
`sim/README.md`'s subset-reason convention — the full-matrix, all-PASS
claim above is the union of all five, not any one record's own stated
scope. This is stated here, in §5's table, and in
`measurements/characterization.md`'s own coverage-honesty section, so no
reader has to infer the scope from silence.

**Provenance of the post-layout records, stated rather than left to the
reader**: the five assembly records above and the post-layout eye-mask
record (§5) were taken on 2026-09-05 against the assembly as it stood
before issue #210 (2026-10-15) drew the VDD-side `diode_pd2nw_06v0` clamp
and Nwell tap on the DVDD ring strap. They have not been re-run on the
current assembly; that re-run is tracked as issue #222. The numbers above
are the measurement of that earlier revision, reported unchanged. The
post-layout gap is wider still for the final multiplexer (§3): its layout
is DRC/LVS-signed-off, but `sim/tmds-final-mux-eye/` and
`sim/cml-driver-eye-realmux/` hold no record against the extracted cell, so
every electrical figure for it is schematic-level.

---

## 7. Proposed 480p clock hookup

The PLL comes from the sibling canary `2AMLogic/gf180-pll`, with its internal
architecture outside this repository's scope per `CLAUDE.md`.

The 480p amendment to the [transmitter specification (§2)](../../spec/tmds-tx.md)
awaits two-key ratification. Both transmitter-side dividers below still
require implementation. [DR-0017, decisions 5–6](../../spec/decisions/0017-pll-sourcing-and-135mhz-half-rate-retarget.md)

| Clock | Driver | Destination and use |
|---|---|---|
| 13.5 MHz PLL reference | Transmitter's proposed ÷2 toggle flip-flop, driven by the independent 27 MHz system clock | Drives PLL input `REF` with single-ended CMOS, 50% duty cycle, ±100 ppm. |
| 135 MHz half-rate clock | `gf180-pll` v1 output `pll_top.CLK`, with integer ratio N = 10 | Drives one transmitter clock input with single-ended, rail-to-rail CMOS on `vdd_vco` (45–55% duty target, ≤ 50 fF load). The transmitter uses this half-rate clock directly and converts it to differential form for the final mux. Both edges carry data, giving 270 Mbps per lane. |
| 27 MHz pixel clock | Transmitter's proposed ÷5 counter, driven by the 135 MHz PLL output | Drives encoder `clk` in the integrated lane, one 10-bit character every five PLL cycles. The external `clk` slot in §2.2 is for standalone encoder access. |

The supplier's v1 output band is 10–200 MHz. **720p60 is deferred** until
a successor decision identifies a source for its 371.25 MHz half-rate or
742.5 MHz full-rate clock. The driver simulations in §5 used an independent
742.5 Mbps stimulus. [Reuse lock](../../reuse.lock.json) ·
[Pinned `gf180-pll` specification, rows 1–3, 5 and 13–14](https://github.com/2AMLogic/gf180-pll/blob/db7a0455bdfcf546f0501ee1e0606eca36d1e7fb/spec/pll.md)

**480p jitter still requires measurement.** At 270 Mbps, one unit interval
(UI) is 3.704 ns. Of the 0.25 UI peak-to-peak pad budget, the PLL is
allocated ≤ 0.10 UI (≈ 370 ps) of peak-to-peak time interval error on
each edge of its 135 MHz output. Supplier row 5 specifies RMS period
jitter. A closed-loop measurement of peak-to-peak edge error at 135 MHz
is outstanding. The serializer, driver and board share the remaining
≤ 0.15 UI (≈ 556 ps). Supplier row 13's measured duty cycle spans
44.375–50.696%, missing the 45% lower bound at 7 of 90 points. At 135 MHz,
each percentage point of duty-cycle error changes alternate bit widths in
the DDR mux by 74 ps (0.02 UI), so ±5 percentage points give ±0.10 UI.
DR-0017 decision 6 identifies this additional deterministic jitter term
as unbudgeted in the existing 0.25/0.10/0.15 UI split and requires measured
follow-up before the 0.15 UI allocation can be claimed met. The §5 driver
simulations use an ideal source with zero input jitter.

---

## 8. Open items before this proposal's evidence trail is considered complete

1. **The 5.0 V analog rail is unexplored and, per §5/§6, quantifiably
   incompatible with this design's current device family without a
   redesign** (an on-die 5.0 V→3.3 V regulation stage, thick-oxide output
   devices with a capacitance/bandwidth re-analysis, or a harness
   accommodation to draw the analog rail from the 3.3 V digital supply).
   Nothing here should be read as implying that redesign has started.
2. **The serializer, the final multiplexer and the driver have not been
   verified as one chain** (§1, §3). Every analog eye/jitter/swing
   measurement in §5 is conditional on the ideal-source input model
   `design/cml-driver-sizing.md` §4.1 states as a requirement levied on
   the upstream stages, not a verified interface. Those stages exist and
   are verified piecewise — items 8 to 10 state at what level — but no
   testbench drives the driver from the serializer's own output, and the
   digital and analog partitions have not been verified joined.
3. **ESD HBM ≥ 2 kV / CDM ≥ 500 V qualification is not evidenced** and, per
   `design/esd-capacitance-budget.md` §2, cannot be evidenced from PDK data
   alone pre-silicon — tracked as an open decision at issue #145 (is this
   schedulable work, or a permanent pre-silicon limitation).
4. ~~No post-layout eye-mask (DR-0013 row 6) run exists yet against the
   extracted assembly~~ — **closed by issue #160**: the PRBS7 eye-mask
   testbench has now been run against the extracted driver+pad-ring+ESD
   assembly DUT over the full 90-point PVT × rate × pad-cap grid, 90/90
   PASS, worst-case margin 0.859 V (§5)
   (`sim/cml-driver-eye-mask/records/20260905-222646-a2b1051.md`).
5. ~~The assembly's post-layout PVT record (§6) covers the `tt` process
   corner only~~ — **closed by issue #161**: the full 5-corner `mos` set
   (`tt`/`ff`/`ss`/`fs`/`sf`) now has electrical/PVT evidence for the
   assembled block, 90/90 points PASS across five appended records (§6).
6. **Digital setup-timing margin at 720p60 is narrow** (2.1 % of the
   period at the worst corner, §5) — closed, not comfortable; a process
   shift or a design change elsewhere in the clock path could re-open it.
7. **`INP`/`INN` as a shared-analog-mux test path at 742.5 Mbps is an open
   bench question** (§2.3, §4) — the mux's added parasitic loading at that
   rate has not been characterized against this block's own eye budget;
   §5's rate-accurate claims rest on `sim/` evidence taken with an ideal
   source, not a measurement through the Challenge harness's shared line.
8. **The 10:1→2:1 serializer is verified as RTL only.** Its function is
   checked in simulation against the encoder's own output at both
   operating points, with a negative control (`verification/tmds_serializer/`,
   CI job `tmds-serializer-verification`), and so is `rtl/tmds_tx_lane.v`,
   the per-lane wrapper around encoder and serializer (DR-0018, proposed).
   No synthesis, place-and-route or static timing analysis of either is
   recorded, and the lane's timing closure is open. DR-0014 found the
   serializer cannot close timing in the synthesized domain at 720p60 on
   this standard-cell library; at 480p it is a synthesizable
   implementation of DR-0003, but no synthesis of it has been run.
9. **The final multiplexer is verified at schematic level only.** Its sized
   schematic passes its own output checks (`sim/tmds-final-mux-eye/`) and
   the driver's swing, common-mode, jitter and device-stress rows with the
   real cell substituted for the ideal source
   (`sim/cml-driver-eye-realmux/`) — 18 temperature/supply/rate points in
   each of the five process corners, all PASS, records dated 2026-09-06
   (e.g. `sim/tmds-final-mux-eye/records/20260906-084639-fdb10c5.md`,
   `sim/cml-driver-eye-realmux/records/20260906-084909-fdb10c5.md`) — with
   the multiplexer's own data and clock inputs driven by ideal sources. Its
   layout is DRC-clean and LVS-matched
   (`layout/drc_reports/tmds_final_mux.drc.json`,
   `layout/lvs_reports/tmds_final_mux.lvs.json`), but no record is taken
   against the extracted cell; that campaign is issue #846. The row-5
   edge-rate margin at 742.5 Mbps with the 2 pF pad load is a separate
   open question awaiting an operator decision (issue #816).
10. **The serializer-to-multiplexer interface is unmeasured.** The
    serializer's `ser[1:0]` and `clk_half` are single-ended standard-cell
    outputs; the multiplexer's verification assumes differential data and
    clock inputs at stated levels, edge rates and phase. Nothing measures
    one against the other, and issue #849 tracks a bit-phase mismatch
    between the serializer as written and the stimulus the multiplexer's
    verification assumes.

None of the above items block *submitting* this proposal — consistent with
this program's stated goal for Chipalooza proposals, the aim is to state the
design honestly at its current maturity with every claim traceable to a
dated `sim/` record, not to have already closed every open item by the
submission date.

---

## 9. Licensing and EDA flow

- **License**: this entire repository — spec, decision records, RTL,
  schematics, testbenches, layout, and every evidence record cited above —
  is licensed [Apache-2.0](../../LICENSE), satisfying the Challenge's
  requirement for a standard open license with all modifiable sources
  public.
- **Flow**: fully open-source. Digital: [Icarus
  Verilog](https://github.com/steveicarus/iverilog) + [cocotb](https://www.cocotb.org/)
  for RTL verification, [Yosys](https://github.com/YosysHQ/yosys) for
  synthesis, [OpenROAD](https://github.com/The-OpenROAD-Project/OpenROAD)
  for place-and-route. Analog: [xschem](https://xschem.sourceforge.io/) for
  schematic capture, [ngspice](https://ngspice.sourceforge.io/) for
  simulation. Layout, DRC, LVS, and parasitic extraction (both partitions)
  via [KLayout](https://www.klayout.de/) driven by
  [klayout-tools](https://github.com/2AMLogic/klayout-tools) (`klt`). The
  gf180mcu PDK (`gf180mcuD` variant, DR-0010) resolved via the standard
  `PDK_ROOT`/`PDK` environment convention this repository uses throughout.
  Every cited `sim/`/`flow/` record's own provenance fields state the exact
  pinned toolchain versions that produced it, so any reviewer can re-run the
  cited evidence from a clean checkout (`sim/run_corners.py`, documented in
  `sim/README.md`; `flow/README.md` for the digital side).
