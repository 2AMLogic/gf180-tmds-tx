# Block characterization report

This is the single aggregated, current summary of what this block's recorded
evidence actually substantiates against the ratified spec
(`spec/tmds-tx.md`), per spec row. It is written for Epic #17's T1
sim-validated (bronze) evidence-tier ladder: one artifact, citing every
evidence record against the specific spec row it verifies, and naming what
is not yet covered explicitly rather than leaving it to be inferred from
silence.

Per CLAUDE.md ("Verification is the product: no claim without a
testbench... recorded results are append-only evidence"), every verdict
below cites a specific evidence record — `sim/*/records/*.md` for the analog
CML-driver partition (§1), `flow/tmds_encoder/records/*.md` plus
`verification/tmds_encoder/` for the digital encoder partition (§2). This
document makes no claim beyond what those records already state — it is a
index and rollup, not new measurement work. `measurements/` itself stays
otherwise empty until tape-out (see `measurements/README.md`), consistent
with this being a design/simulation-stage rollup, not a silicon
characterization.

**Convention**: this document is not append-only in the `sim/` sense — it is
expected to be revised in place as evidence accumulates (a new record lands,
a coverage gap closes). Each cited record itself remains the append-only
source of truth; this document only ever needs to be re-pointed at the
latest one.

## 1. Spec-row coverage

`spec/tmds-tx.md` §1's target parameter table and its decision records
(DR-0001 through DR-0006) are the rows below. Only rows with a recorded
`sim/` evidence record are listed as "covered" — a row not listed here has
no simulation evidence at all yet.

### DR-0002 — driver topology and supply (swing, common mode, device stress)

| Sub-claim | Verdict | Evidence record | Notes |
|---|---|---|---|
| Single-ended swing 400–600 mV into 50 Ω/leg, ~10 mA tail | **PASS** | [`sim/cml-driver-eye/records/20260810-041436-a2c358b.md`](../sim/cml-driver-eye/records/20260810-041436-a2c358b.md) | Full PVT × both rates (90 points). Measured 481.2–518.9 mV across every pad-cap point (0/1/2 pF) and both rates — see `design/cml-driver-sizing.md` §7's summary table. |
| Common mode 2.8–3.3 V at nominal AVCC = 3.3 V | **PASS** | same record | 3.041–3.054 V across the full PVT × rate × pad-cap grid at nominal supply. |
| Common mode across the ±10 % supply-corner sweep | **PASS, against DR-0006's qualified reading** | same record | At AVCC = 2.97 V/3.63 V, common mode reaches 2.711 V / 3.384 V — outside DR-0002's original flat 2.8–3.3 V window taken literally, but DR-0006 (`spec/tmds-tx.md` §4) ratifies the window as a nominal-AVCC-3.3 V figure with this measured 1:1 supply-tracking as the explicit qualifier. Graded against DR-0006, every row in this record PASSes; graded against DR-0002's original unqualified text, the supply-corner rows do not. Both readings are stated here, per DR-0006's own correction of `design/cml-driver-sizing.md`'s earlier framing. |
| `Vgs`/`Vgd`/`Vds` margin against the 3.3 V core devices' rated limit (deferred to driver design work by DR-0002) | **PASS** | same record | Worst measured stress 2.761 V (`vds_sw_max`, `ss_-40c_2.97v`) against the adopted 3.63 V rated ceiling — positive margin at every corner. |
| Remaining (serializer+driver+board) jitter allocation, ≤ 0.15 UI p-p (spec/tmds-tx.md §2) | **PASS** | same record | Driver's own deterministic-jitter contribution measured ≤ 3.56×10⁻⁵ UI at 2 pF pad load (full PVT, both rates) — several thousand times inside the 0.15 UI budget. This measures the driver stage only. The DR-0003 final multiplexer's own contribution (mux-plus-driver, not driver-alone) is now also measured — see the "DR-0002 — driver rows re-measured with the real DR-0003 mux" subsection below (issue #159, full 5-corner grid landed by issue #163): ≤ 5.79×10⁻⁵ UI across the complete `tt`/`ff`/`ss`/`fs`/`sf` process-corner grid, still several thousand times inside budget (see §3 below). |
| Tail-current tolerance (this cell's own derived requirement, §2 of `design/cml-driver-sizing.md`, not a `spec/tmds-tx.md` row) | **PASS** (informative, not spec-bound) | same record | 9.822–10.327 mA across the full PVT matrix, inside the design's own derived 8–12 mA tolerance. |

#### DR-0002, post-layout (extracted) corroboration

[`sim/cml-driver-eye/records/20260815-072956-34e5253.md`](../sim/cml-driver-eye/records/20260815-072956-34e5253.md)
re-runs **the same testbench deck, manifest, measurements and checks** as the
schematic record above — same 90-point PVT × rate grid — against the
layout-extracted netlist of the DRC/LVS-signed-off cell
(`layout/gds/cml_driver_core.gds` → `layout/gds/cml_driver_core.spice` →
`layout/sim/cml_driver_core_dut.spice`, issue #22 / issue #34; that fragment
was later removed, issue #967, and the record's netlist snapshot holds the
measured netlist). Every row in
the schematic table above holds against the extracted netlist too:

| Sub-claim | Schematic record | Extracted record | Verdict |
|---|---|---|---|
| Single-ended swing, 400–600 mV | 481.2–518.9 mV | 481.2–519.0 mV | **PASS**, unchanged |
| Common mode at nominal AVCC | 3.041–3.054 V | 3.041–3.054 V | **PASS**, unchanged |
| Common mode at ±10 % supply | 2.711 V / 3.384 V | 2.711 V / 3.384 V | same DR-0006 qualified reading as above |
| Worst device stress vs. the 3.63 V ceiling | 2.761 V (`vds_sw_max`, `ss_-40c_2.97v`) | 2.757 V (`vds_sw_max`, `ss_-40c_2.97v`) | **PASS**, unchanged |
| Driver's own deterministic jitter, ≤ 0.15 UI p-p | ≤ 3.56×10⁻⁵ UI at 2 pF | ≤ 5.79×10⁻⁵ UI at 2 pF | **PASS**, unchanged |
| Tail current, 8–12 mA derived tolerance | 9.822–10.327 mA | 9.822–10.327 mA | **PASS**, unchanged |

**The measured deltas, and why they are what they are.** The corner-by-corner
comparison is computed, not transcribed —
`python3 sim/compare_records.py cml-driver-eye 20260810-041436-a2c358b 20260815-072956-34e5253`
reproduces the full 46-measurement table; **no corner changed verdict**. The
deltas fall into three groups:

1. **DC operating point: unchanged to within 0.01 %.** Swing ≤ +0.010 %,
   common mode ≤ 0.001 %, tail current ≤ 0.001 %, single-ended output
   resistance ≤ 0.11 %, worst-case device stress ≤ 0.73 % (`vgs_sw_max`) —
   all far below any corner-to-corner variation. This is the expected
   result and it is the useful one: the drawn cell's total device widths,
   channel lengths and the 1:20 mirror ratio come out of the layout equal
   to the sized schematic's, so the bias point the swing/common-mode claim
   rests on is a property of the drawn geometry, not of the schematic's
   idealisation of it.
2. **Edge rate at the unloaded pad point: +2 to +4.4 %, from junction
   capacitance.** `trise_c0`/`tfall_c0` (0 pF pad) move by up to +4.39 %
   (41.2 → 43.0 ps at `ff_-40c_3.30v_270mbps`), with `vpp_c0` following at
   up to +1.35 %. The same measurement at the 1 pF and 2 pF pad points moves
   by ≤ 0.58 %. That ratio is the signature of a small fixed capacitance
   added at the output node: fitting rise time against the swept pad
   capacitance gives an unloaded output-node capacitance of **≈ 404 fF
   (schematic) vs. ≈ 418 fF (extracted) — about +14 fF, ~3.5 %**. The cause
   is the difference between xschem's folded-device `AS`/`AD`/`PS`/`PD`
   estimate for `nf=64`/`m=20` devices and the extractor's per-finger
   measurement of the *drawn* diffusion shapes (338 separate finger
   devices, shared diffusions split between neighbours). It is a real
   post-layout effect, it is small, and it is bounded: at the ≥ 1 pF pad
   loading DR-0005's budget actually contemplates it is under 0.6 %.
3. **Deterministic jitter: at the measurement's own resolution floor.**
   The `dj_ui_*` relative deltas look enormous (up to +3700 %) purely
   because the baseline is near zero. In absolute terms the worst delta is
   **+4.23×10⁻⁵ UI** and the worst extracted value is 5.79×10⁻⁵ UI, against
   a 0.15 UI allocation — three to four orders of magnitude inside it. For
   scale, one `.tran` print step (10 ps) is 7.4×10⁻⁶ UI at 742.5 Mbps and
   2.7×10⁻⁶ UI at 270 Mbps, i.e. the deltas are a handful of print steps on
   a crossing-time difference. The same reasoning covers `ioff_dc`'s
   +5057 % worst relative delta: that is a sub-nanoamp leakage figure
   (2.1×10⁻¹⁰ A at the corner in question) and the worst *absolute* change
   anywhere on the grid is −1.5×10⁻⁷ A.

**What this post-layout run does and does not model** (stated here as well as
in the record's own **Claim** field, per the coverage-honesty requirement in
§3 below — a post-layout label is worth nothing if the reader has to guess
what was extracted):

- **Modelled**: the drawn device geometry of the real cell — 338 extracted
  per-finger `nfet` devices, each carrying its own drawn `W`/`L` and its own
  drawn source/drain junction area and perimeter (`AS`/`AD`/`PS`/`PD`), with
  shared diffusions split between neighbouring fingers — plus the drawn
  intra-cell connectivity, DRC-clean and LVS-matched against the sized
  schematic (issue #22's reports under `layout/drc_reports/`,
  `layout/lvs_reports/`).
- **Not modelled — interconnect parasitic R/C.** The source extraction is
  *schematic-equivalent* (devices + connectivity); `klt extract --parasitics`
  was **not** used. Intra-cell metal resistance, coupling capacitance and
  wiring capacitance to ground are absent. **This is therefore device-level
  post-layout evidence, not parasitic-RC post-layout evidence** — see §3
  item 2 for what remains open because of it.
- **Not modelled — diffusion sheet resistance.** The extraction carries no
  `NRD`/`NRS`, so `nfet_03v3`'s zero defaults apply; the schematic DUT states
  them (1.406 mΩ/sq-count on the switches, 9 mΩ on the mirror).
- **Not modelled — substrate resistance.** gf180mcu has no distinct
  substrate-tap layer, so `klt` ties every device body to a single
  deck-synthesized global net `vsubs` regardless of the drawn tap geometry
  (`klt lvs` reports this as its own `device.body_unverified` warning). The
  DUT wrapper ties `vsubs` to `VSS` — the sized schematic's own intended tie
  for this NMOS-only cell in the common p-substrate — so the *topology* is
  right but the resistance between taps is not represented.
- **Not modelled — anything outside the core cell.** No pad, no ESD clamp,
  no package and no board. Pad capacitance is still swept in-deck at
  0/1/2 pF and the 50 Ω/leg termination is still the testbench's ideal load,
  exactly as in the schematic record.
- **PDK-variant caveat.** The layout and its extraction were produced against
  `gf180mcuC`; this simulation uses the `gf180mcuD` models `sim/pdk.json`
  pins (same open_pdks revision). That discrepancy is the same one §3 item 1
  describes and is owned by issue #9 — it is not resolved by this record.

The record sets **Supersedes**: `20260810-041436-a2c358b`, which
`sim/README.md` designates for "a post-layout extracted re-run that reports a
schematic-vs-extracted delta against the schematic-level record". That is a
pointer for the delta, **not** a statement that the schematic record was
wrong: nothing in the schematic record is corrected here, and both remain
citable (the schematic record is the one that states `NRD`/`NRS`; this one is
the one taken against the drawn geometry).

#### DR-0002, block-level (assembly, extracted-with-parasitics) corroboration

[`sim/cml-driver-eye/records/20260905-193624-231b75c.md`](../sim/cml-driver-eye/records/20260905-193624-231b75c.md)
(issue #154 / Epic #542 Phase 3A, landed 2026-09-05) runs **the same
testbench deck, manifest, measurements and checks** as the two records
above, against a third, strictly larger-coverage DUT: the **assembled**
driver+pad-ring/ESD block
([`layout/gds/gf180_tmds_pad_ring_assembly.gds`](../layout/gds/gf180_tmds_pad_ring_assembly.gds),
issue #86/#149), extracted **with interconnect parasitic R/C**
(`klt extract --deck gf180mcu --parasitics`), bound to a simulatable form
by `layout/scripts/gen_pad_ring_assembly_dut.py` →
`layout/sim/gf180_tmds_pad_ring_assembly_dut.spice`. This is the first
electrical/PVT record of the assembled block — until this record, only its
structural DRC/LVS signoff existed (§3 item 2's stated gap). The full
5-corner `mos` corner-set is now landed for this DUT/testbench pair, across
four additional appended records (issue #161) that each run the identical
deck, manifest, measurements and checks against one more process corner:

- `tt` — [`sim/cml-driver-eye/records/20260905-193624-231b75c.md`](../sim/cml-driver-eye/records/20260905-193624-231b75c.md) (issue #154, PASS)
- `ff` — [`sim/cml-driver-eye/records/20260905-213837-a2b1051.md`](../sim/cml-driver-eye/records/20260905-213837-a2b1051.md) (issue #161, PASS)
- `ss` — [`sim/cml-driver-eye/records/20260905-222410-a2b1051.md`](../sim/cml-driver-eye/records/20260905-222410-a2b1051.md) (issue #161, PASS)
- `fs` — [`sim/cml-driver-eye/records/20260905-225202-a2b1051.md`](../sim/cml-driver-eye/records/20260905-225202-a2b1051.md) (issue #161, PASS)
- `sf` — [`sim/cml-driver-eye/records/20260905-232931-a2b1051.md`](../sim/cml-driver-eye/records/20260905-232931-a2b1051.md) (issue #161, PASS)

All five corners report **Overall: PASS** in their own **Result** field — 90
of 90 mandated `mos` corner-set × rate points now have electrical/PVT
evidence for the assembled block. Each record's own **Corner matrix run**
field still discloses that it individually covers one process corner (per
`sim/README.md`'s subset-reason convention) — the full-matrix claim below is
the union of all five, not any single record's own scope.

| Sub-claim | Verdict | Notes |
|---|---|---|
| Single-ended swing 400–600 mV | **PASS** | 480.5–517.8 mV across all five corners' grids below (0/1/2 pF pad cap, both rates) — worst-case low at `ss_125c_2.97v_742p5mbps`, worst-case high at `ff_-40c_3.63v_742p5mbps` |
| Common mode 2.8–3.3 V at nominal AVCC | **PASS** | 3.0403–3.0543 V across all five corners |
| Common mode across the ±10 % supply-corner sweep | **PASS, against DR-0006's qualified reading** | 2.7108–2.7245 V / 3.3704–3.3840 V at AVCC = 2.97 V/3.63 V across all five corners — same DR-0006 supply-tracking qualification as the core-cell records above |
| Worst device stress vs. the 3.63 V rated ceiling | **PASS** | Worst measured 2.75438 V (`vds_sw_max`, `ss_-40c_2.97v_742p5mbps`) — 0.876 V of margin to the 3.63 V ceiling, consistent with the core-extracted record's own 2.757 V worst case |
| Driver's own deterministic jitter, ≤ 0.15 UI p-p | **PASS** | ≤ 1.0395×10⁻⁴ UI worst case (2 pF pad, `ff` corner) — three orders of magnitude inside budget |
| Tail-current tolerance (8–12 mA, informative) | **PASS** | 9.823–10.329 mA across all five corners |

**Full matrix landed, subset caveat dropped.** The `tt`-only record's
original disclosure (minted under load average 50+ from unrelated
concurrent jobs, per `sim/README.md`'s subset-reason convention) is
unchanged and still stands as evidence for the `tt` corner on its own — the
four follow-up records (issue #161) close the remaining `ff`/`ss`/`fs`/`sf`
gap it named, each landed one corner at a time (`-j` reduced and per-point
timeout raised after an initial `-j8`/300 s attempt mostly timed out under
host contention) for the same reason the original record gave for not
attempting the full matrix in one invocation.

**What this newly models, relative to the core-only post-layout record
above** (stated per the coverage-honesty requirement, same as that
record's own disclosure):

- **The real diode-clamp ESD structure** (`diode_nd2ps_06v0`, 40 fingers —
  20 per pad), previously simulated only in isolation
  (`sim/esd-diode-clamp-cv`), now in circuit with the driver.
- **Real interconnect parasitic R/C** (`klt extract --parasitics`) — the
  gap the core-only record's own disclosure names by name ("no interconnect
  parasitic R/C"): 338 extracted per-finger `nfet_03v3` devices plus ~1400
  parasitic resistors and 10 coupling/ground capacitors, DR-0005's own
  budget-measurement extraction (`design/esd-capacitance-budget.md` §10.5).
- **The real drawn 25×25 µm bond pad**, not an idealized in-deck
  capacitance sweep standing in for it — the testbench's own 0/1/2 pF
  `c0`/`c1`/`c2` copies now stack on top of this DUT's real on-die parasitic
  (≈0.094 pF `OUTP` / 0.075 pF `OUTN`, §1's DR-0005 table above), rather
  than approximating the whole pad as they did against the bare-core DUT.

**What this does not add** (same two limits the core-only record's own
disclosure already names, unaffected by this record): no package, no board,
no bond wire; no HBM/CDM ESD pulse event (the clamp diodes are in the
small-signal/operating-point circuit only, issue #145's separate,
structurally-unaddressable pre-silicon gap).

This record's own netlist was **taken against a dirty working tree** (its
own **Netlist provenance** field states this) — the same caveat several
earlier records in this table carry (e.g. `sim/esd-clamp-cv`'s own record);
not citable as a clean-tree result on its own, but nothing about the DUT
translation itself is tree-state-dependent (`sim/tests/test_pad_ring_assembly_dut.py`'s
25 tests assert the translation mechanically, independent of any particular
commit).

#### DR-0002, Monte Carlo device-mismatch corroboration

[`sim/cml-driver-mismatch/records/20260815-044555-9e8a33a.md`](../sim/cml-driver-mismatch/records/20260815-044555-9e8a33a.md)
(issue #23, landed 2026-08-15) adds **statistical** evidence on top of the
deterministic corner sweep above: gf180mcu's own Pelgrom-law local
(intra-die) mismatch injection (`nfet_03v3_dss` with `sw_stat_mismatch=1`) on
all four transistors of the CML driver, **N = 30 independent samples per
process corner × 5 process corners = 150 statistical points**, plus one
`mismatch=0` reference per corner and one deterministic negative control
(156 ngspice invocations, all completed).

| Sub-claim | Verdict | Evidence record | Notes |
|---|---|---|---|
| Single-ended swing 400–600 mV under local device mismatch | **PASS** | [`sim/cml-driver-mismatch/records/20260815-044555-9e8a33a.md`](../sim/cml-driver-mismatch/records/20260815-044555-9e8a33a.md) | Worst observed sample across all 150 points: **456.8 mV** (`ss`) to **485.3 mV** (`ff`) — inside the window at every sample, with 56.8 mV of margin to the 400 mV floor. Per-corner 1σ ≤ 1.32 mV. |
| Common mode 2.8–3.3 V under local device mismatch | **PASS** | same record | Worst observed sample: **3.0573 V** (`ff`) to **3.0716 V** (`ss`) — inside the window at every sample. Per-corner 1σ ≤ 0.66 mV. |

**Fleet re-run (issue #347).** A second record,
[`sim/cml-driver-mismatch/records/20261118-172641-0900d2d.md`](../sim/cml-driver-mismatch/records/20261118-172641-0900d2d.md),
re-runs the same experiment (same base seed, N = 30 per process corner, same
negative control) as `klt sim` `monte_carlo` requests on the batch fleet instead
of a hand-rolled local ngspice pool. It is a **cross-check of the 2026-08-15
record, not a replacement**: the per-sample seeds are the same integers, but the
request's deck composition and the fleet's ngspice build differ, so compare the
distributions, not individual samples. Its grades (see the record's table) back
the same two sub-claims above; the numbers quoted in the table above remain
those of the 2026-08-15 record.

**How it is graded, and why that matters.** The PASS/FAIL roll-up uses the
**observed min/max across the N samples**, not a σ-projection from the
per-corner mean — so a heavy-tailed sample cannot be hidden behind a Gaussian
assumption. Per-corner σ is reported alongside, but is not what the verdict
rests on.

**Reproducibility.** Every sample's seed is derived deterministically —
base seed `20260814`, sample `i` at process-corner index `k` uses
`.option seed = 20260814 + k*1000 + i` — so any individual sample is
independently re-runnable, not just the aggregate.

**Negative control** (`tt_mcneg_27c_3.30v`, excluded from the statistics and
from the roll-up): the same unmodified vendor mismatch mechanism is driven
with `par_tail_val=0.0001` on the tail-mirror device, which scales only the
Pelgrom-law area term the mismatch σ is drawn against — not the transistor's
real electrical `w`/`l`/`nf`/`m`. Measured **swing 117.3 mV — FAILS** the
400–600 mV window (vcm 3.2414 V still passes). The pass/fail check therefore
demonstrably fires; the PASS above is not vacuous.

**What this record does not cover**, stated rather than left to be inferred:

- **Temperature and supply are held at nominal** (27 °C, 3.30 V); the swept
  axis is process corner × sample count. This is a deliberate subset of the
  DR-0013 PVT matrix, justified in the record's own **Corner matrix run**
  field: `sim/cml-driver-eye` already carries this driver's swing/common-mode
  claim deterministically across the full −40/27/125 °C × ±10 % supply ×
  process grid (90 points, both rates), and re-running that T×V grid × N=30
  is a 9× cost multiplier that adds no new axis. Read the two records
  together — statistical evidence **combined with**, not replacing, the
  corner sweep, which is exactly what the T1 ladder's Monte Carlo item asks
  for.
- **Schematic-level, not extracted.** No layout-extracted Monte Carlo run
  exists. The mismatch DUT's `nfet_03v3_dss` wrapper also adds small, real
  routing-resistance parasitics the un-wrapped `nfet_03v3` omits, so the
  `mismatch=0` reference rows are *comparable* to the `cml-driver-eye`
  deterministic rows but not numerically identical to them.
- **N = 30 per corner** is enough to bound the observed spread at the σ
  magnitudes measured here (σ ≈ 1 mV against a 200 mV-wide window), not to
  substantiate a parts-per-million tail claim. No yield number is claimed
  anywhere in this repository.
- **Swing and common mode only** — no statistical claim is made about jitter,
  device stress, or tail current, and none is made about any other spec row.

### DR-0003 — final multiplexer real-cell verification (issue #159, process axis extended issue #163, re-verified against issue #169's RL fix by issue #173)

Every `sim/cml-driver-eye*` record above models the DR-0003 custom final 2:1
multiplexer's output as an **ideal** differential source (stated explicitly
in each testbench's own header). `design/tmds_final_mux.sch` (issue #159)
draws that cell for the first time, sized per
`design/tmds-final-mux-sizing.md`, and
[`sim/tmds-final-mux-eye/records/20260905-220011-6434eba.md`](../sim/tmds-final-mux-eye/records/20260905-220011-6434eba.md)
(`tt` process corner) is the first measurement of what it actually delivers,
driving a real `cml_driver` instance's gate load rather than the lumped
capacitor or ideal source every prior record assumed. Issue #163 closed
the disclosed "1 of 5 process corners" gap that record left open, landing
the remaining four corners across four more records against the
**pre-#169** geometry —
[`ss`](../sim/tmds-final-mux-eye/records/20260906-011450-6a24db4.md),
[`ff`](../sim/tmds-final-mux-eye/records/20260906-051639-cef4040.md),
[`fs`](../sim/tmds-final-mux-eye/records/20260906-051904-cef4040.md), and
[`sf`](../sim/tmds-final-mux-eye/records/20260906-052053-cef4040.md) — each
sweeping the same full temperature × supply × rate matrix, completing the
mandated 90-point grid. `ss` was the corner this cell's own design
derivation had already flagged as the most plausible worst case for full
current-steering commutation (`design/tmds-final-mux-sizing.md` §4.2); that
flag was directionally correct but incomplete — **both `ss` and `sf`
disclosed genuine, narrow `vswing_m`/`vswing_s` FAILs**, while `tt`, `ff`,
and `fs` were clean PASSes at all 18 points each. **Issue #169 fixed the
`ss` FAIL** (`design/tmds_final_mux.sch`'s `RLP`/`RLN` widened
5.66 µm → 5.90 µm, re-verified 18/18 PASS at the `ss` corner). **Issue
#173 has since re-run all four remaining corners (`tt`/`ff`/`fs`/`sf`)
against that same widened `RL`** —
[`tt`](../sim/tmds-final-mux-eye/records/20260906-084639-fdb10c5.md),
[`ff`](../sim/tmds-final-mux-eye/records/20260906-084713-fdb10c5.md),
[`fs`](../sim/tmds-final-mux-eye/records/20260906-084753-fdb10c5.md), and
[`sf`](../sim/tmds-final-mux-eye/records/20260906-084830-fdb10c5.md) — and
**the `sf` FAIL (issue #171) is now resolved**: 18/18 PASS at every
corner, closing the mandated 90-point grid for the current, post-#169
geometry. See below.

| Sub-claim | Verdict | Evidence record | Notes |
|---|---|---|---|
| `design/cml-driver-sizing.md` §4.1's input-swing assumption (levied on this cell): single-ended `vih = 0.85×VDD`, `vil = 0.55×VDD`, common mode `0.70×VDD` | **PASS, within a few % across the full 5-corner grid** | [`ss` fix](../sim/tmds-final-mux-eye/records/20260906-070531-94be115.md), [`tt`](../sim/tmds-final-mux-eye/records/20260906-084639-fdb10c5.md), [`ff`](../sim/tmds-final-mux-eye/records/20260906-084713-fdb10c5.md), [`fs`](../sim/tmds-final-mux-eye/records/20260906-084753-fdb10c5.md), [`sf`](../sim/tmds-final-mux-eye/records/20260906-084830-fdb10c5.md) | `vih_m_frac` 0.8408–0.8678, `vil_m_frac` 0.5054–0.6015, `vcm_m_frac` 0.6731–0.7345 (targets 0.85 / 0.55 / 0.70) — full `tt`/`ff`/`ss`/`fs`/`sf` grid against the current (post-#169) geometry, both rates, clock-alternating stimulus. No check in `tb.json` grades this row numerically (it is an assumption cited for context, not a pass/fail column); the two floor/ceiling rows below are the columns `tb.json` actually checks. |
| §4.2's derived ≥ 0.8 V differential full-commutation floor, clock-alternating stimulus (`vswing_m`) | **PASS at all five process corners — `ss` fixed by issue #169, `sf` fixed by the same change (confirmed by issue #173)** | same five records | Pre-fix, the `ss` corner disclosed `vswing_m` = 0.799954 V / 0.798554 V (under the 0.8 V floor by 46 µV / 1.446 mV), and `sf` disclosed a worse shortfall — 0.796899 V / **0.790067 V** (9.9 mV under, the largest violation). Widening `RLP`/`RLN` (`r_length` 5.66 µm → 5.90 µm, +4.24 %, `design/tmds_final_mux.sch`) raises `vswing_m` by ≈ the same +4.24 % at every corner, since `swing = I_tail * RL` and `I_tail` does not depend on `RL`. Re-verified against the **full 5-corner matrix (90/90 points)** on the current geometry: **PASS everywhere**. `ss`: 0.830797–1.16330 V (previous low 0.798554 V, now +30.8 mV clear). `sf`: **0.821563–1.16822 V** (previous low 0.790067 V, now +31.5 mV clear — the corner issue #171 tracked is resolved). `tt`: 0.87574–1.21733 V. `ff`: 0.896693–1.26639 V. `fs`: 0.923118–1.26313 V. Combined 90-point grid: **0.821563 V (`sf_125c_2.97v_270mbps`) – 1.26639 V (`ff_-40c_3.63v_742p5mbps`)**, every point above the 0.8 V floor. |
| Same floor, word-alternating stimulus (`vswing_s`) | **PASS at all five process corners — `sf`'s single-point FAIL (issue #171) also resolved** | same five records | Pre-fix, `sf`'s worst point failed both stimuli together (`vswing_s` 0.793148 V, 6.85 mV under) — the only point in the whole pre-#169 grid where both copies failed simultaneously. Post-fix, that same point (`sf_125c_2.97v_270mbps`) measures **0.824519 V** (+24.5 mV clear). Combined 90-point grid: 0.824519 V (`sf`) – 1.28528 V (`fs_-40c_3.63v_742p5mbps`), every point above the 0.8 V floor. At `ss`'s two originally-failing points, `vswing_s` PASSes with more margin post-fix (0.834727–0.834766 V). |
| Device stress (`vgs_mu_max`, `vds_mu_max`, `vds_mt_max`) against the 3.63 V rated ceiling | **PASS** | same five records | Worst measured across the full post-#169 90-point grid: `vgs_mu_max` 1.76774 V (`sf_125c_3.63v_742p5mbps`, ≈51 % margin), `vds_mu_max` 1.39829 V (`ss_-40c_3.63v_270mbps`, ≈61 % margin), `vds_mt_max` 0.935734 V (`fs_-40c_3.63v_270mbps`, ≈74 % margin) — comparable to the pre-fix worst (1.758 V `vgs_mu_max`), confirming the small `RL` change does not meaningfully move device stress. |
| **Coverage**: 90 of 90 PVT points (full `tt`/`ff`/`ss`/`fs`/`sf` process-corner grid, full −40/27/125 °C × ±10 % supply × both-rate matrix each) | **Complete against the current (post-#169) geometry** | all five records' own **Corner matrix run** / **Justification** fields | Issue #163 completed the mandated 90-point grid for the pre-#169 geometry, disclosing genuine, narrow `vswing_m`/`vswing_s` shortfalls at `ss` and `sf`'s low-supply extremes (issues #169, #171) rather than hiding them by loosening `tb.json`'s checks. Issue #169 fixed and re-verified `ss`; issue #173 re-ran `tt`/`ff`/`fs`/`sf` against the same widened `RLP`/`RLN` and found the grid **90/90 PASS** — `sf`'s FAIL (issue #171) is resolved by the same fix, not a separate one. All records taken against a dirty working tree (same disclosed limitation `sim/esd-clamp-cv`'s and `sim/smoke-cml-pair`'s own records carry) — not citable as a clean-tree result on their own. |

**What this does not cover**: schematic-level only (no post-layout run);
`design/tmds-final-mux-sizing.md` §7's own non-goals (no isolated
clock-pair commutation sweep, no dedicated bandwidth analysis — both
folded into this end-to-end measurement instead); the reduction stage
(`rtl/tmds_serializer.v`/DR-0014) upstream of this cell's `D0`/`D1` inputs
is still modelled as an ideal source (`design/tmds-final-mux-sizing.md` §5),
not the real reduction-stage output. See §3 below for the full accounting
of what remains, including the `vswing_m` finding.

#### DR-0003, post-layout (extracted) at the resistor corners and at the `ss`/`sf` MOS corners (issue #846)

Two records pair the extracted final mux with its schematic baseline at the
two isolated resistor corners DR-0013 adds for a resistor-dependent claim
(`res_ff`, `res_ss`; `spec/decisions/0013-operating-conditions.md`), on the
full −40/27/125 °C × 2.97/3.30/3.63 V × 742.5/270 Mbps matrix — 36 points
each, 36 of 36 completed:

- schematic baseline
  [`20261222-165126-0fdb8f9`](../sim/tmds-final-mux-eye/records/20261222-165126-0fdb8f9.md)
  — DUT `sim/dut/tmds_output_stage.spice`
- extracted leg
  [`20261222-165235-0fdb8f9`](../sim/tmds-final-mux-eye/records/20261222-165235-0fdb8f9.md)
  — DUT `layout/sim/tmds_output_stage_dut.spice` (sha256 `117179d8…`),
  **Supersedes** the baseline above

**The pair is matched.** Both legs ran on the batch fleet from one clean
tree (`0fdb8f95`, both records report `(clean)`) with `--stage-models`, so
the fleet ran this client's own model closure on both sides, and with
`--solver-method trap`, so both records state `method=trap` under
**Transient settings**. The dry run paired the two legs request for request:
within the bench every schematic/extracted request is byte-identical and
every generated circuit body differs only in its provenance comment and DUT
include. The stimulus, the 24 measurement definitions and the operating
point are therefore the same on both sides; the DUT is the only variable.

**What the extracted DUT is, and is not.** `layout/sim/tmds_output_stage_dut.spice`
is the device-only extraction of `tmds_final_mux` from the #851 re-signed-off
layout, with its 658 per-finger `nfet_03v3` devices carrying their drawn
`L`/`W`/`AS`/`AD`/`PS`/`PD` and its four `ppolyf_u` bodies bound to the
PDK's geometry-parameterized model (#842), driving a **schematic** `cml_driver`
copied byte-for-byte from `sim/dut/tmds_output_stage.spice` — the load is the
real driver's gate capacitance, not a lumped element, and it is identical on
both sides. Not modelled: no interconnect RC (`klt extract --parasitics` was
not used), no diffusion sheet counts (`NRD`/`NRS`, so `nfet_03v3`'s zero
defaults apply where the schematic DUT carries non-zero values), and no drawn
substrate-tap geometry (the deck's synthesized body net is tied to `VSS` in
the wrapper).

**Result at the resistor corners: no corner changed verdict.** Both records are 36/36 **PASS**;
`python3 sim/compare_records.py tmds-final-mux-eye 20261222-165126-0fdb8f9
20261222-165235-0fdb8f9` finds 36/36 finite pairs for every measurement and
reports no verdict change. The worst `vswing` per pattern and rate, against
the 0.8 V floor:

| Pattern | Rate | Schematic worst | Extracted worst | Clearance over 0.8 V (extracted) |
|---|---|---|---|---|
| `vswing_m` (clock-alternating) | 742.5 Mbps | 0.831479 V (`res_ff_125c_2.97v`) | 0.831524 V (`res_ff_125c_2.97v`) | +31.5 mV |
| `vswing_m` | 270 Mbps | 0.826155 V (`res_ff_125c_2.97v`) | 0.826294 V (`res_ff_125c_2.97v`) | +26.3 mV |
| `vswing_s` (word-alternating) | 742.5 Mbps | 0.850097 V (`res_ff_125c_2.97v`) | 0.855996 V (`res_ff_125c_2.97v`) | +56.0 mV |
| `vswing_s` | 270 Mbps | 0.827526 V (`res_ff_125c_2.97v`) | 0.828221 V (`res_ff_125c_2.97v`) | +28.2 mV |

**The resistor corner, not the extraction, sets the margin.** `res_ff`
(low sheet rho) is the lowest-swing resistor corner at every temperature,
supply and rate on both DUTs, and `res_ss` the highest: at 125 °C, 2.97 V,
742.5 Mbps the schematic reads `vswing_m` 0.831479 V against 0.908816 V at
`res_ss` (8.5 % below), narrowing to 2.7 % below at −40 °C, 3.63 V, 270
Mbps. That is the residual `design/tmds-final-mux-sizing.md` §3 states
rather than claims away: the current-setting reference and the
level-setting resistors share `rsh_ppolyf_u`, but the diode-connected
reference's own `Vgs` does not scale with it, so `I_tail × RL` falls with
`rsh` instead of staying constant — most visibly at low supply, where the
`Vgs` term is the largest fraction of `VDD − Vgs`. The four-device tracking
the sizing argument relies on is therefore exercised here, not assumed, and
it holds: the binding point clears the floor on both DUTs.

**The measured deltas, and why they are what they are** (candidate minus
baseline, worst over the 36 shared corners):

| Measurement | Worst Δ | at corner | Reading |
|---|---|---|---|
| `vswing_m` | −2.7 mV (−0.22 %) | `res_ss_-40c_3.63v_742p5mbps` | at 1.226 V, far from the floor |
| `vswing_s` | +7.66 mV (+0.85 %) | `res_ff_-40c_2.97v_742p5mbps` | rises at all 36 points |
| `vswing_n` | −3.26 mV (−0.27 %) | `res_ss_125c_3.63v_742p5mbps` | |
| `vswing_dc` | +0.09 mV (+0.008 %) | `res_ff_125c_3.63v_742p5mbps` | DC operating point unchanged |
| `icell_dc` | +0.6 µA (+0.006 %) | `res_ff_125c_2.97v_742p5mbps` | |
| `vih_m` / `vil_m` | −1.5 mV / −2.5 mV | `res_ss_125c_2.97v` / `res_ff_-40c_3.30v` | common mode (`vcm_m_frac`) within 0.1 % |
| `trise_m` / `tfall_m` | +8.69 ps (+11.0 %) / +8.66 ps (+11.0 %) | `res_ss_125c_2.97v_270mbps` | slower edges |
| `trise_n` | +7.42 ps (+12.0 %) | `res_ss_125c_2.97v_270mbps` | unloaded copy, same direction |
| `vglitch_m` | −28.0 mV (−6.4 %) | `res_ff_-40c_2.97v_270mbps` | smaller |
| `dj_ui_m` | +1.5×10⁻⁵ UI | `res_ff_125c_2.97v_742p5mbps` | not a graded row on this bench |

1. **DC operating point: unchanged to within 0.01 %.** The extracted
   cell's drawn device widths, channel lengths and resistor geometries come
   out of the layout equal to the sized schematic's, so the bias point the
   swing claim rests on is a property of the drawn geometry. The poly
   resistors read the same PDK model on the same geometry on both sides,
   which is why the resistor-corner behaviour above is the same on both.
2. **Transient swing stays within ±0.9 % of the schematic.** `vswing_s`
   rises at all 36 points, by up to 7.66 mV (+0.85 %). `vswing_m` rises
   at 26 points, including the binding corner (`res_ff`, 125 °C, 2.97 V)
   at both rates, by 45 µV at 742.5 Mbps and 139 µV at 270 Mbps. Of the
   ten decreases, eight occur at `res_ss`, including the largest drop of
   2.7 mV (0.22 %). The two at `res_ff` both occur at 125 °C and
   742.5 Mbps, with drops of 159 µV at 3.30 V and 590 µV at 3.63 V.
   The lowest extracted `vswing_m` among those ten points is 0.907132 V.
   Across all 36 points and both patterns, the minimum is 0.826294 V,
   26.3 mV above the 0.8 V floor.
3. **Edge rate: 11–12 % slower, from the per-finger junction geometry.**
   `trise_m`/`tfall_m` rise from 53.3–81.3 ps (schematic) to 56.8–87.9 ps
   (extracted) across the leg, with the unloaded copy's `trise_n` moving the
   same way. This is the same mechanism the `cml_driver_core` post-layout
   record found in §1's DR-0002 subsection above: the schematic's folded
   `nf=64` estimate of `AS`/`AD`/`PS`/`PD` differs from the extractor's
   per-finger measurement of the drawn diffusion shapes (shared diffusions
   split between neighbours), so the drawn cell carries more junction
   capacitance at the mux output than the schematic models. No check on
   this bench grades the edge rate; `vglitch_m` falls by 6 % over the same
   corners, consistent with the slower edges feeding through less of the
   clock-pair transition.

**The `ss` MOS corner at 125 °C (second increment of #846).** Two more
records pair the two DUTs at DR-0013's binding MOS corner, at the
temperature that holds its lowest drive swing, on the full
2.97/3.30/3.63 V × 742.5/270 Mbps grid — 6 points each, 6 of 6 completed:

- schematic baseline
  [`20261222-220315-f5b0f4f`](../sim/tmds-final-mux-eye/records/20261222-220315-f5b0f4f.md)
  — 6 of 6 points, **PASS**
- extracted leg
  [`20261222-221730-598432f`](../sim/tmds-final-mux-eye/records/20261222-221730-598432f.md)
  — 6 of 6 points, **PASS**, **Supersedes** the baseline

Both legs ran on the batch fleet with `--stage-models` and
`--solver-method trap` (ngspice-47, `method=trap` under **Transient
settings**, model inputs staged from the client), the extracted one against
the DUT digest `117179d8…`. The baseline's tree is `f5b0f4fc` and the
extracted leg's is `598432fa`, each reported `(clean)`; the second differs
from the first only in the record, snapshot and manifest files of the three
legs committed in between — no DUT, testbench, model or harness file.

**Result at `ss`, 125 °C: no corner changed verdict.** `python3
sim/compare_records.py tmds-final-mux-eye 20261222-220315-f5b0f4f
20261222-221730-598432f` finds 6/6 finite pairs for all 24 measurements and
reports no per-corner verdict change. The worst `vswing` per pattern and
rate, against the 0.8 V floor:

| Pattern | Rate | Schematic worst | Extracted worst | Clearance over 0.8 V (extracted) |
|---|---|---|---|---|
| `vswing_m` (clock-alternating) | 742.5 Mbps | 0.835873 V (`ss_125c_2.97v`) | 0.834436 V (`ss_125c_2.97v`) | +34.4 mV |
| `vswing_m` | 270 Mbps | 0.830797 V (`ss_125c_2.97v`) | 0.831008 V (`ss_125c_2.97v`) | +31.0 mV |
| `vswing_s` (word-alternating) | 742.5 Mbps | 0.874356 V (`ss_125c_2.97v`) | 0.881430 V (`ss_125c_2.97v`) | +81.4 mV |
| `vswing_s` | 270 Mbps | 0.834727 V (`ss_125c_2.97v`) | 0.836135 V (`ss_125c_2.97v`) | +36.1 mV |

Two readings tie this pair to evidence already on file. The baseline's
lowest `vswing_m`, 0.830797 V, is the figure the September `ss` record
reports for the same point. And the extracted readings at
`ss_125c_2.97v_270mbps` (`vswing_m` 0.831008 V, `vswing_s` 0.836135 V)
reproduce #842's single-point diagnostic on the PDK-bound DUT (0.831007 V
and 0.836135 V, `layout/README.md`).

The three findings of the resistor-corner pair repeat here with the same
signs. The DC operating point is unchanged (`vswing_dc` within 0.03 mV,
`icell_dc` within 0.19 µA). The transient swing stays within −0.17 % and
+0.81 % of the schematic: `vswing_m` moves by −1.86 mV to +0.31 mV and
`vswing_s` rises at all six points, by up to 7.07 mV; at the binding point
(2.97 V) `vswing_m` loses 1.44 mV at 742.5 Mbps and gains 0.21 mV at
270 Mbps, where the lowest reading of the extracted leg, 0.831008 V, sits
31.0 mV over the floor. The mux edges are slower at every point, by up to
11.3 % (`trise_m` 79.2–98.7 ps on the schematic, 87.2–109.8 ps extracted;
worst at `ss_125c_2.97v_270mbps`) — the drawn junction capacitance again,
and the change the driver bench below follows to its output, where it costs
row 5 its margin at this corner.

**The `ss` and `sf` MOS corners on the full matrix (third increment of
#846).** A 36-point extracted leg now supersedes the wider schematic
baseline, pairing the two DUTs at both slow MOS corners on the full
−40/27/125 °C × 2.97/3.30/3.63 V × 742.5/270 Mbps matrix — 36 points each,
36 of 36 completed:

- schematic baseline
  [`20261222-200658-2ea5cfb`](../sim/tmds-final-mux-eye/records/20261222-200658-2ea5cfb.md)
  — 36 of 36 points, **PASS**
- extracted leg
  [`20261222-230533-777e003`](../sim/tmds-final-mux-eye/records/20261222-230533-777e003.md)
  — 36 of 36 points, **PASS**, **Supersedes** the baseline

Both legs ran on the batch fleet with `--stage-models` and
`--solver-method trap` (ngspice-47, `method=trap` under **Transient
settings**, model inputs staged from the client), the extracted one against
the DUT digest `117179d8…`. The pair spans two clean trees: the baseline's
is `2ea5cfb1` and the extracted leg's is `777e003f`, both reported
`(clean)`. Under `sim/` and `layout/`, between them and outside records,
netlist snapshots and artifact manifests, only `sim/README.md`,
`sim/harness/batch.py` and `sim/tests/test_batch_backend.py` changed — PR
#947's submit-and-resume loop, not how a request is built — and every file
either leg executes (the testbench, `tb.json`, `sim/dut`, `layout/sim` and
the generators) is byte-identical in the two trees. The six `ss`, 125 °C
points the leg repeats reproduce the 6-point pair above exactly: all 24
measurements identical at all six points. The dry run again paired the two
legs request for request: 36 of 36 requests byte-identical, every
generated circuit body differing only in its provenance comment and DUT
include.

**Result at `ss`/`sf`: no graded verdict changed.** `python3
sim/compare_records.py tmds-final-mux-eye 20261222-200658-2ea5cfb
20261222-230533-777e003` finds 36/36 finite pairs for all 24 measurements
and reports no per-corner verdict change. The worst `vswing` per pattern
and rate, against the 0.8 V floor:

| Pattern | Rate | Schematic worst | Extracted worst | Clearance over 0.8 V (extracted) |
|---|---|---|---|---|
| `vswing_m` (clock-alternating) | 742.5 Mbps | 0.827729 V (`sf_125c_2.97v`) | 0.826790 V (`sf_125c_2.97v`) | +26.8 mV |
| `vswing_m` | 270 Mbps | 0.821563 V (`sf_125c_2.97v`) | 0.821723 V (`sf_125c_2.97v`) | +21.7 mV |
| `vswing_s` (word-alternating) | 742.5 Mbps | 0.857450 V (`sf_125c_2.97v`) | 0.865008 V (`sf_125c_2.97v`) | +65.0 mV |
| `vswing_s` | 270 Mbps | 0.824519 V (`sf_125c_2.97v`) | 0.825662 V (`sf_125c_2.97v`) | +25.7 mV |

**`sf` stays the lowest-swing MOS corner on the extracted DUT.** The
smallest post-layout swing margin on the MOS axis is now a reading: `vswing_m`
0.821723 V at `sf_125c_2.97v_270mbps`, 21.7 mV over the floor. That is
9.3 mV below the `ss` reading above (0.831008 V) and 4.6 mV below the
resistor corners' lowest (0.826294 V at `res_ff_125c_2.97v_270mbps`).
At that point the extracted mux reads 0.160 mV above the schematic; at
742.5 Mbps the same corner and supply reads 0.826790 V, 0.939 mV below.

**The measured deltas** (extracted minus baseline, worst over the 36
shared corners):

| Measurement | Worst Δ | at corner | Reading |
|---|---|---|---|
| `vswing_m` | −1.86 mV (−0.16 %) | `ss_125c_3.63v_742p5mbps` | falls at 10 of 36 points, none lower than 0.826790 V |
| `vswing_s` | +9.31 mV (+1.06 %) | `ss_27c_2.97v_742p5mbps` | rises at all 36 points |
| `vswing_n` | +3.08 mV (+0.26 %) | `sf_-40c_3.63v_742p5mbps` | |
| `vswing_dc` | +0.04 mV (+0.004 %) | `sf_125c_3.63v_270mbps` | DC operating point unchanged |
| `icell_dc` | +0.31 µA (+0.004 %) | `sf_125c_2.97v_270mbps` | |
| `vih_m` / `vil_m` | −1.6 mV / −2.5 mV | `ss_125c_3.30v_742p5mbps` / `sf_-40c_3.30v_742p5mbps` | common mode (`vcm_m_frac`) within 0.08 % |
| `trise_m` / `tfall_m` | +11.16 ps (+11.3 %) / +11.17 ps (+11.3 %) | `ss_125c_2.97v_270mbps` | slower edges |
| `trise_n` | +9.92 ps (+12.7 %) | `ss_125c_2.97v_270mbps` | unloaded copy, same direction |
| `vglitch_m` | −27.3 mV (−6.0 %) | `sf_-40c_3.30v_270mbps` | smaller |
| `dj_ui_m` | +1.94×10⁻⁵ UI | `ss_27c_2.97v_742p5mbps` | not a graded row on this bench |

The three findings of the two earlier pairs repeat at both corners with the
same signs. The DC operating point is unchanged (`vswing_dc` within
0.04 mV, `icell_dc` within 0.31 µA). The transient swing stays within
−0.16 % and +1.06 % of the schematic: `vswing_m` rises at 26 points and
falls at ten, never by more than 1.86 mV, and `vswing_s` rises at all 36
points, by up to 9.31 mV. The mux edges are slower at every point, by
7.4–11.3 % on `trise_m`/`tfall_m` (61.1–98.7 ps on the schematic,
65.7–109.8 ps extracted) and 8.8–12.7 % on the unloaded copy — the drawn
junction capacitance again — and the driver bench below follows that to its
output at both corners.

**What was run and is not recorded.** Before the 6-point pair, an 18-point
extracted `ss` leg (all three temperatures) was run on each bench against
the 36-point baselines. Those records are not in the repository and nothing
from them is cited in this report. A record that supersedes another must
carry at least as many raw per-corner logs as its predecessor
(`sim/check_records.py`), which an 18-point leg superseding a 36-point
baseline does not; and a 36-point extracted leg did not fit the session,
because the batch backend writes a record only after a leg's last point and
a fleet launch took about 4.5 minutes with two in flight per leg. The
6-point pairs were sized to that rule. That was a scheduling outcome, not a
circuit result; the 36-point legs above have since recorded those points.

**The `tt` MOS corner (fourth increment of #846).** The typical corner is
paired in two legs split at temperature, and the split is a fleet
outcome, not a circuit result. For most of 2026-12-27 the batch fleet
admitted about one launch per leg every 15 to 25 minutes, draining for
minutes at a time, and the batch backend writes a record only after a
leg's last point; the 36-point `ff fs` and 18-point `tt` legs launched
first could not finish inside the session and were stopped without a
record, and nothing from them is cited here. Every leg below ran on the
batch fleet from one clean tree (`cd0abaf3`, all six records report
`(clean)`) with `--stage-models` and `--solver-method trap` (ngspice-47,
`method=trap` under **Transient settings**, model inputs staged from the
client), the extracted one against the DUT digest `117179d8…` the earlier
pairs cite, and the dry run paired each pair's legs request for request.

**At 125 °C** — the full 2.97/3.30/3.63 V × 742.5/270 Mbps grid, 6 points
each, 6 of 6 completed:

- schematic baseline
  [`20261227-180119-cd0abaf`](../sim/tmds-final-mux-eye/records/20261227-180119-cd0abaf.md)
  — 6 of 6 points, **PASS**
- extracted leg
  [`20261227-183214-cd0abaf`](../sim/tmds-final-mux-eye/records/20261227-183214-cd0abaf.md)
  — 6 of 6 points, **PASS**, **Supersedes** the baseline

Against the September `tt` record (`20260906-084639-fdb10c5`), both graded
swings and every timing measurement of the baseline are identical at all six
points. `vih_m`, `vih_m_frac`, `vds_mu_max` and `icell_dc` differ only in the
last printed digit, at one or two points each. `dj_ui_m` differs at all six:
it reads 26–43 % lower at the three 270 Mbps points, where the September
values are multiples of 2.7e-6 UI and these are not, and 0.7–2.5 % lower at
the three 742.5 Mbps points. The two records differ in ngspice version
(46 against 47) and solver-method setting (unstated against `trap`); which
of these moves `dj_ui_m` was not isolated. Its readings are more than three
orders of magnitude under the 0.15 UI budget.

`python3 sim/compare_records.py tmds-final-mux-eye
20261227-180119-cd0abaf 20261227-183214-cd0abaf` finds 6/6 finite pairs
for all 24 measurements and **no per-corner verdict change**. The worst
`vswing` per pattern and rate, against the 0.8 V floor:

| Pattern | Rate | Schematic worst | Extracted worst | Clearance over 0.8 V (extracted) |
|---|---|---|---|---|
| `vswing_m` (clock-alternating) | 742.5 Mbps | 0.881948 V (`tt_125c_2.97v`) | 0.880841 V (`tt_125c_2.97v`) | +80.8 mV |
| `vswing_m` | 270 Mbps | 0.875740 V (`tt_125c_2.97v`) | 0.875910 V (`tt_125c_2.97v`) | +75.9 mV |
| `vswing_s` (word-alternating) | 742.5 Mbps | 0.900810 V (`tt_125c_2.97v`) | 0.905111 V (`tt_125c_2.97v`) | +105.1 mV |
| `vswing_s` | 270 Mbps | 0.876977 V (`tt_125c_2.97v`) | 0.877486 V (`tt_125c_2.97v`) | +77.5 mV |

The three findings of the earlier pairs repeat with the same signs. The DC
operating point is unchanged (`vswing_dc` within 0.05 mV, `icell_dc` within
0.3 µA). The transient swing stays within −0.15 % and +0.52 % of the
schematic: `vswing_m` rises at the three 270 Mbps points and falls at the
three 742.5 Mbps ones, by −1.70 mV to +0.21 mV, and `vswing_s` rises at all
six points, by up to 6.18 mV. The mux edges are slower at every point, by
8.3–9.8 % (`trise_m` 65.6–78.0 ps on the schematic, 71.0–85.4 ps extracted;
worst at `tt_125c_2.97v_270mbps`) — the drawn junction capacitance again,
a smaller share of the edge than the 11–13 % at the slow corners. `tt` is
the highest-swing MOS corner measured on the extracted DUT: its lowest
`vswing_m`, 0.875910 V at `tt_125c_2.97v_270mbps`, sits 54.2 mV above the
`sf` reading and 44.9 mV above the `ss` reading at the same point.

**At −40 and 27 °C** — the same grid, 12 points each, 12 of 12 completed,
launched into the second fleet drain:

- schematic baseline
  [`20261227-185004-cd0abaf`](../sim/tmds-final-mux-eye/records/20261227-185004-cd0abaf.md)
  — 12 of 12 points, **PASS**. Against the September `tt` record, both
  graded swings and every timing measurement are identical at all twelve
  points; `vswing_n`, `vswing_dc`, `vcm_m_frac`, `vgs_mu_max` and
  `vds_mu_max` differ only in the last printed digit, at one or two points
  each; `dj_ui_m` differs at all twelve, by −36 % to +16 %
- extracted leg
  [`20261227-191827-cd0abaf`](../sim/tmds-final-mux-eye/records/20261227-191827-cd0abaf.md)
  — 12 of 12 points, **PASS**, **Supersedes** the baseline

`python3 sim/compare_records.py tmds-final-mux-eye 20261227-185004-cd0abaf
20261227-191827-cd0abaf` finds 12/12 finite pairs for all 24 measurements
and **no per-corner verdict change**, so with the 125 °C pair above the
`tt` corner is now paired on the full DR-0013 matrix and no graded verdict
changes at any of its 18 points. The worst `vswing` per pattern and rate
over the twelve points, against the 0.8 V floor:

| Pattern | Rate | Schematic worst | Extracted worst | Clearance over 0.8 V (extracted) |
|---|---|---|---|---|
| `vswing_m` (clock-alternating) | 742.5 Mbps | 0.898492 V (`tt_27c_2.97v`) | 0.899321 V (`tt_27c_2.97v`) | +99.3 mV |
| `vswing_m` | 270 Mbps | 0.884876 V (`tt_27c_2.97v`) | 0.885094 V (`tt_27c_2.97v`) | +85.1 mV |
| `vswing_s` (word-alternating) | 742.5 Mbps | 0.920568 V (`tt_27c_2.97v`) | 0.927476 V (`tt_27c_2.97v`) | +127.5 mV |
| `vswing_s` | 270 Mbps | 0.886351 V (`tt_27c_2.97v`) | 0.887334 V (`tt_27c_2.97v`) | +87.3 mV |

The same three findings repeat. The DC operating point is unchanged
(`vswing_dc` within 0.03 mV, `icell_dc` within 0.3 µA). `vswing_m` moves by
−1.35 mV to +1.48 mV, rising at ten points, and `vswing_s` rises at all
twelve, by up to 8.19 mV; the two falling `vswing_m` points both read
1.20 V or more, far from the floor. The mux edges are slower at every point, by
6.9–9.2 % on `trise_m`/`tfall_m` (55.4–69.7 ps on the schematic, 59.3–75.9
ps extracted) and 9.6–12.1 % on the unloaded copy — the drawn junction
capacitance again. Across all 18 `tt` points on the extracted DUT the
lowest `vswing_m` is 0.875910 V (125 °C, 2.97 V, 270 Mbps), so the floor
is cleared by at least 75.9 mV everywhere at this corner.

**What this increment left open**: the `ff`/`fs` pairs on either DUT under
matched settings, recorded in the fifth increment below. `bjt_ff`/`bjt_ss`
were not run: neither DUT instantiates a BJT, and those corners select the
typical MOS and resistor sections, so they reproduce the `tt` pairs above.

**The `ff` and `fs` MOS corners (fifth increment of #846; the DR-0013 matrix
closes).** The two fast MOS corners are paired in two legs split at
temperature, the split the `tt` pairs used. All four legs ran on the batch
fleet from one clean tree (`adb0605e`, all four records report `(clean)`)
with `--stage-models` and `--solver-method trap` (ngspice-47, `method=trap`
under **Transient settings**, model inputs staged from the client), the
extracted ones against the DUT digest `117179d8…` every earlier pair cites.
Both DUT generators pass `--check`, and the dry run paired each pair's legs
request for request: the 12 and 24 `klt sim` request documents are
byte-identical between the two legs of a pair, and every generated circuit
body differs only in its provenance comment and DUT include. The fleet sat
at its shared vCPU budget for part of the session (the refusals name
320–512 vCPU running and 128–352 vCPU in flight against a 640 vCPU bound):
41 of the 144 points waited for admission inside `klt sim`'s own 600 s
capacity wait (66 `batch_no_capacity` refusals in all, at most six on one
point, the longest wait 520 s), and every one launched on its first
submit — no point was resubmitted, refused to the harness or lost. With
the eight legs in flight together the 12-point legs took 12 to 25 minutes
and the 24-point legs 28 to 41.

**At 125 °C** — the full 2.97/3.30/3.63 V × 742.5/270 Mbps grid at both
corners, 12 points each, 12 of 12 completed:

- schematic baseline
  [`20261227-204143-adb0605`](../sim/tmds-final-mux-eye/records/20261227-204143-adb0605.md)
  — 12 of 12 points, **PASS**
- extracted leg
  [`20261227-204408-adb0605`](../sim/tmds-final-mux-eye/records/20261227-204408-adb0605.md)
  — 12 of 12 points, **PASS**, **Supersedes** the baseline

`python3 sim/compare_records.py tmds-final-mux-eye
20261227-204143-adb0605 20261227-204408-adb0605` finds 12/12 finite pairs
for all 24 measurements and **no per-corner verdict change**. The worst
`vswing` per corner, pattern and rate, against the 0.8 V floor:

| Corner | Pattern | Rate | Schematic worst | Extracted worst | Clearance over 0.8 V (extracted) |
|---|---|---|---|---|---|
| `ff` | `vswing_m` (clock-alternating) | 742.5 Mbps | 0.900990 V (`ff_125c_2.97v`) | 0.900379 V (`ff_125c_2.97v`) | +100.4 mV |
| `ff` | `vswing_m` | 270 Mbps | 0.896693 V (`ff_125c_2.97v`) | 0.896833 V (`ff_125c_2.97v`) | +96.8 mV |
| `ff` | `vswing_s` (word-alternating) | 742.5 Mbps | 0.909104 V (`ff_125c_2.97v`) | 0.912480 V (`ff_125c_2.97v`) | +112.5 mV |
| `ff` | `vswing_s` | 270 Mbps | 0.897742 V (`ff_125c_2.97v`) | 0.898139 V (`ff_125c_2.97v`) | +98.1 mV |
| `fs` | `vswing_m` | 742.5 Mbps | 0.927084 V (`fs_125c_2.97v`) | 0.925628 V (`fs_125c_2.97v`) | +125.6 mV |
| `fs` | `vswing_m` | 270 Mbps | 0.923118 V (`fs_125c_2.97v`) | 0.923281 V (`fs_125c_2.97v`) | +123.3 mV |
| `fs` | `vswing_s` | 742.5 Mbps | 0.941605 V (`fs_125c_2.97v`) | 0.945563 V (`fs_125c_2.97v`) | +145.6 mV |
| `fs` | `vswing_s` | 270 Mbps | 0.924429 V (`fs_125c_2.97v`) | 0.924961 V (`fs_125c_2.97v`) | +125.0 mV |

The DC operating point is unchanged (`vswing_dc` within 0.14 mV, `icell_dc`
within 0.5 µA). `vswing_m` moves by −1.13 mV to +0.16 mV at `ff` and −1.75 mV
to +0.16 mV at `fs`, falling at the three 742.5 Mbps points of each corner
and rising at the three 270 Mbps ones; `vswing_s` rises at all twelve, by up
to 7.27 mV (`ff`) and 8.95 mV (`fs`), both at 125 °C, 3.63 V, 742.5 Mbps. The
mux edges are slower at every point: `trise_m`/`tfall_m` grow by 5.9–7.0 %
at `ff` (59.3–67.1 ps on the schematic, 62.7–71.8 ps extracted) and by
8.0–9.3 % at `fs` (60.7–69.1 ps, 65.6–75.4 ps), the unloaded copy by
6.1–6.6 % and 8.5–9.2 %. The drawn junction capacitance is the same absolute
addition it was at every corner; on the faster edge of the fast corners it
is a smaller share.

**At −40 and 27 °C** — the same grid, 12 points per corner, 24 per leg, 24
of 24 completed:

- schematic baseline
  [`20261227-204522-adb0605`](../sim/tmds-final-mux-eye/records/20261227-204522-adb0605.md)
  — 24 of 24 points, **PASS**. Against the September `ff` record
  (`20260906-084713-fdb10c5`) both graded swings and every timing
  measurement are identical at all eighteen `ff` points (the six above and
  these twelve); at `fs` (`20260906-084753-fdb10c5`) `vswing_m` and every
  timing measurement are identical at all eighteen and `vswing_s` reads 1 µV
  lower at three of them (`fs_125c_2.97v` at both rates and
  `fs_27c_2.97v_742p5mbps`). `dj_ui_m` differs at all eighteen points of
  both corners: lower at all eighteen `ff` points (−61 % to −0.5 %) and
  lower at fourteen `fs` points, higher at four (−39 % to +20 %). The two
  records differ in ngspice version (46 against 47) and solver-method
  setting (unstated against `trap`); which of these moves `dj_ui_m` was not
  isolated. Its readings are more than three orders of magnitude under the
  0.15 UI budget
- extracted leg
  [`20261227-204527-adb0605`](../sim/tmds-final-mux-eye/records/20261227-204527-adb0605.md)
  — 24 of 24 points, **PASS**, **Supersedes** the baseline

`python3 sim/compare_records.py tmds-final-mux-eye
20261227-204522-adb0605 20261227-204527-adb0605` finds 24/24 finite pairs
for all 24 measurements and **no per-corner verdict change**. The worst
`vswing` per corner, pattern and rate over the twelve points of each, against
the 0.8 V floor (every one of them at 27 °C):

| Corner | Pattern | Rate | Schematic worst | Extracted worst | Clearance over 0.8 V (extracted) |
|---|---|---|---|---|---|
| `ff` | `vswing_m` | 742.5 Mbps | 0.943860 V (`ff_27c_2.97v`) | 0.944702 V (`ff_27c_2.97v`) | +144.7 mV |
| `ff` | `vswing_m` | 270 Mbps | 0.932300 V (`ff_27c_2.97v`) | 0.932472 V (`ff_27c_2.97v`) | +132.5 mV |
| `ff` | `vswing_s` | 742.5 Mbps | 0.951698 V (`ff_27c_2.97v`) | 0.956565 V (`ff_27c_2.97v`) | +156.6 mV |
| `ff` | `vswing_s` | 270 Mbps | 0.933037 V (`ff_27c_2.97v`) | 0.933417 V (`ff_27c_2.97v`) | +133.4 mV |
| `fs` | `vswing_m` | 742.5 Mbps | 0.947139 V (`fs_27c_2.97v`) | 0.947035 V (`fs_27c_2.97v`) | +147.0 mV |
| `fs` | `vswing_m` | 270 Mbps | 0.933885 V (`fs_27c_2.97v`) | 0.934126 V (`fs_27c_2.97v`) | +134.1 mV |
| `fs` | `vswing_s` | 742.5 Mbps | 0.959886 V (`fs_27c_2.97v`) | 0.965538 V (`fs_27c_2.97v`) | +165.5 mV |
| `fs` | `vswing_s` | 270 Mbps | 0.934845 V (`fs_27c_2.97v`) | 0.935356 V (`fs_27c_2.97v`) | +135.4 mV |

The same three findings repeat. The DC operating point is unchanged
(`vswing_dc` within 0.06 mV, `icell_dc` within 0.4 µA). `vswing_m` moves by
−1.16 mV to +1.59 mV at `ff` and −2.45 mV to +1.02 mV at `fs`, and
`vswing_s` rises at all twenty-four, by up to 7.23 mV (`ff`) and 8.53 mV
(`fs`). The mux edges are slower at every point, by 5.9–7.0 % on
`trise_m`/`tfall_m` at `ff` (46.0–58.4 ps on the schematic, 48.9–62.2 ps
extracted) and 6.9–8.5 % at `fs` (50.1–62.3 ps, 53.6–67.4 ps), and by
7.2–9.6 % and 9.5–11.8 % on the unloaded copy.

The extracted leg was run a second time as the #910 proof leg for the swept
submission path:
[`20261227-222348-5b5d448`](../sim/tmds-final-mux-eye/records/20261227-222348-5b5d448.md)
— the same 24-point grid, DUT, staged models, solver method and measurement
definitions as `20261227-204527-adb0605`, submitted as one `klt sim` request
(`run_corners.py --backend batch --swept`; klt split it into three fleet jobs
of eight units) instead of one request per point; 24 of 24 points, **PASS**.
`python3 sim/compare_records.py tmds-final-mux-eye
20261227-204527-adb0605 20261227-222348-5b5d448` finds Δ = 0 on all 24
measurements at all 24 corners and **no per-corner verdict change**: the two
submission paths read the same circuit. It makes no new claim and supersedes
nothing.

**Over all 36 `ff`/`fs` points on the extracted DUT** the lowest
`vswing_m` is 0.896833 V (`ff_125c_2.97v_270mbps`) and the lowest
`vswing_s` 0.898139 V (`ff_125c_2.97v_270mbps`), so the floor is cleared by
at least 96.8 mV everywhere at the two corners, and no graded verdict
changes at any of them. `vswing_m` falls at fourteen of the 36 points, all
of them at 742.5 Mbps and none of them below 0.900 V. With these pairs the
five MOS corners and the two isolated resistor corners are all paired on the
full DR-0013 matrix, and `sf` (0.821723 V) remains the lowest-swing MOS
corner on the extracted DUT, then `ss` (0.831008 V), `tt` (0.875910 V),
`ff` (0.896833 V) and `fs` (0.923281 V), all at 125 °C, 2.97 V, 270 Mbps.

**What this subsection does not cover**: `bjt_ff`/`bjt_fs` were not run:
neither DUT instantiates a BJT, and those corners select the typical MOS and
resistor sections, so they reproduce the `tt` pairs above. The extraction
itself remains device-only — drawn junction geometry and the four poly
bodies, with interconnect RC omitted — as every pair above states.

### DR-0002 — driver rows re-measured with the real DR-0003 mux (issue #159, process axis extended issue #163, re-verified against issue #169's RL fix by issue #173)

[`sim/cml-driver-eye-realmux/records/20260905-223322-6434eba.md`](../sim/cml-driver-eye-realmux/records/20260905-223322-6434eba.md)
(`tt`) is the second half of the same measurement: `sim/cml-driver-eye`'s own
graded DR-0002/§2 rows, re-run with the ideal differential source those
records substitute for the DR-0003 final multiplexer replaced by the real
`tmds_final_mux` cell driving the same `cml_driver` instance. Jitter here is
still referenced to the ideal half-rate clock, so `dj_ui_c0`/`c1`/`c2` is
the **mux-plus-driver** contribution, strictly harder than (and not
comparable one-for-one with) `sim/cml-driver-eye`'s driver-only jitter row.
Issue #163 completed the full 5-corner process axis against the **pre-#169**
geometry:
[`ss`](../sim/cml-driver-eye-realmux/records/20260906-020818-6a24db4.md),
[`ff`](../sim/cml-driver-eye-realmux/records/20260906-051647-cef4040.md),
[`fs`](../sim/cml-driver-eye-realmux/records/20260906-051904-cef4040.md), and
[`sf`](../sim/cml-driver-eye-realmux/records/20260906-052053-cef4040.md) —
**18/18 PASS at every one of the four**, including at every supply/rate/
temperature point where the companion `tmds-final-mux-eye` bench's own
`vswing_m`/`vswing_s` checks FAIL at the `ss` and `sf` corners (see the
DR-0003 subsection above and §3 item 6 below): the multiplexer's marginal
output shortfall at those four points does not propagate into an
observable DR-0002 spec-row violation at the driver's own output, at any
process corner measured. This bench was already **90/90 PASS across the
full mandated grid** on the pre-#169 geometry. Issue #169's `RLP`/`RLN`
widening (5.66 µm → 5.90 µm) that fixed the companion `tmds-final-mux-eye`
bench's `ss`-corner FAIL also changes this bench's upstream mux input;
re-verified against the full `ss`-corner matrix,
[`sim/cml-driver-eye-realmux/records/20260906-072026-94be115.md`](../sim/cml-driver-eye-realmux/records/20260906-072026-94be115.md)
confirmed **18/18 PASS unchanged** (`swing_c0`/`c1`/`c2` 0.4695–0.5070 V,
still inside the DR-0002 window) — no regression from the mux-side sizing
change. **Issue #173 has since re-run `tt`/`ff`/`fs`/`sf` against the same
geometry too** —
[`tt`](../sim/cml-driver-eye-realmux/records/20260906-084909-fdb10c5.md),
[`ff`](../sim/cml-driver-eye-realmux/records/20260906-085007-fdb10c5.md),
[`fs`](../sim/cml-driver-eye-realmux/records/20260906-085134-fdb10c5.md), and
[`sf`](../sim/cml-driver-eye-realmux/records/20260906-085308-fdb10c5.md) —
confirming **90/90 PASS unchanged across the full grid**: as with `ss`, the
mux-side `RL` widening (and the `sf`-corner FAIL it closes on the companion
bench) does not move this bench's own DR-0002 rows outside their windows at
any of the four remaining corners.

| Sub-claim | Verdict | Evidence record | Notes |
|---|---|---|---|
| DR-0002 single-ended swing 400–600 mV, 0/1/2 pF pad, real mux input | **PASS** | [`ss` fix](../sim/cml-driver-eye-realmux/records/20260906-072026-94be115.md), [`tt`](../sim/cml-driver-eye-realmux/records/20260906-084909-fdb10c5.md), [`ff`](../sim/cml-driver-eye-realmux/records/20260906-085007-fdb10c5.md), [`fs`](../sim/cml-driver-eye-realmux/records/20260906-085134-fdb10c5.md), [`sf`](../sim/cml-driver-eye-realmux/records/20260906-085308-fdb10c5.md) | `swing_c0`/`c1`/`c2` 0.469493–0.518481 V across the full 5-corner grid against the current (post-#169) geometry — comfortably inside the 0.4–0.6 V window at every pad-cap point; the low-supply corners (`ss`, `sf`) narrow the low-end margin relative to `tt`/`ff`/`fs` but do not approach it. Essentially unchanged from the pre-#169 grid, as expected — this bench's swing is set by the driver's own tail current/load resistor, not the mux's. |
| DR-0002 common mode 2.8–3.3 V, 0/1/2 pF pad, real mux input | **PASS** | same five records | `vcm_c0`/`c1`/`c2` 3.0408–3.05354 V across the full grid. |
| DR-0002 swing/common mode under a deliberate 1 pF leg-to-leg pad-capacitance mismatch, real mux input | **PASS** | same five records | `swing_cmis` 0.469462–0.516316 V across the full grid. |
| spec/tmds-tx.md §2 remaining-jitter row, ≤ 0.15 UI p-p — **mux-plus-driver**, 0/1/2 pF pad | **PASS** | same five records | `dj_ui_c0`/`c1`/`c2` max 5.346×10⁻⁵ UI (`ss_-40c_2.97v_742p5mbps`, 2 pF) — ≈ 2805× inside budget; `ss` remains the worst corner across the full grid (`tt`/`ff`/`fs`/`sf` do not exceed it). |
| Same jitter row under the leg-mismatch copy | **PASS** | same five records | `dj_ui_cmis` max 1.00×10⁻³ UI (`ss_125c_2.97v_742p5mbps`) — the largest jitter figure across the full grid (as expected, the deliberately harder configuration), still ≈ 150× inside budget. |
| Tail-current tolerance (design's own derived 8–12 mA window) | **PASS** | same five records | `itail_dc` 9.853–10.305 mA across the full grid — no measurable steering shortfall even at the process corners where the upstream mux itself previously showed (and, post-fix, no longer shows) a narrow shortfall. |
| Device stress (`vgs_sw_max`, `vgd_sw_max`, `vds_sw_max`, `vgs_tail_max`, `vds_tail_max`) against the 3.63 V rated ceiling | **PASS** | same five records | Worst measured 2.66183 V (`vds_sw_max`, `ss_-40c_3.63v_742p5mbps` region), positive margin (0.968 V) across the full post-#169 grid — comparable to the pre-#169 worst (2.653 V), confirming no material stress regression from the mux-side `RL` change. |
| **Coverage**: 90 of 90 PVT points (full `tt`/`ff`/`ss`/`fs`/`sf` process-corner grid) | **Complete against the current (post-#169) geometry** | all five records' own **Corner matrix run** / **Justification** fields | Every point PASSes, both before and after issue #169's mux-side `RL` widening; this bench's own checks were unaffected by the two narrow `vswing_m`/`vswing_s` shortfalls the companion `tmds-final-mux-eye` bench disclosed at `ss`/`sf` pre-fix (issues #169, #171), and remain unaffected now that both are fixed. All records taken against the same dirty working tree. |

Together with the `tmds-final-mux-eye` record above, this closes the gap
`measurements/characterization.md`'s own DR-0002 jitter row previously
named ("the serializer/mux stage upstream of this driver has not itself
been captured yet") — now across the full `tt`/`ff`/`ss`/`fs`/`sf`
process-corner grid and the full temperature/supply/rate matrix (issue
#163, closed).

#### Driver rows with the extracted DR-0003 mux, at the resistor corners and at the `ss`/`sf` MOS corners (issue #846)

The same pairing as the DR-0003 subsection above, on this bench — 105
measurements, #827's level-relative row 5 on both sides, on the full
−40/27/125 °C × 2.97/3.30/3.63 V × 742.5/270 Mbps matrix at `res_ff`/`res_ss`:

- schematic baseline
  [`20261222-165126-0fdb8f9`](../sim/cml-driver-eye-realmux/records/20261222-165126-0fdb8f9.md)
  — 36 of 36 points, **PASS**
- extracted leg
  [`20261222-165235-0fdb8f9`](../sim/cml-driver-eye-realmux/records/20261222-165235-0fdb8f9.md)
  — **Supersedes** the baseline; 35 of 36 points measured and **PASS**, one
  point **ERROR**, so the record reads **Overall: ERROR**
- supplement
  [`20261222-184152-6c83668`](../sim/cml-driver-eye-realmux/records/20261222-184152-6c83668.md)
  — re-measures that one point

**The missing point, named.** `res_ff_125c_3.63v_742p5mbps` was lost on the
extracted leg to a Spot reclamation: the fleet reports `batch_job_interrupted`
— the instance stayed `interrupted` for 1823 s, past the 1800 s grace, with
no re-launch — so every measurement at that point is `n/a` in
`20261222-165235-0fdb8f9`. That is a fleet event, not a circuit result, and
it says nothing about a limit. The supplement re-runs the same request (same
DUT, staged models, `method=trap`, stimulus and measurement definitions;
clean tree at `6c83668c`, which differs from `0fdb8f95` only in the three
records committed above it) and answers all 105 measurements with **every
graded row inside its limit** (`swing_c0/c1/c2` 0.5090–0.5102 V, `vcm` 3.045 V,
`trise_ui_c2` 0.1745 UI, `itail_dc` 10.16 mA). Its record reads
**Overall: FAIL** for one reason only: the per-record `ui_ref`/`ui_tr`
rate-axis checks (`min_spread_pct=50`) cannot be met by a single-rate leg,
whose spread is 0 %. Between them the two extracted records measure all 36
points with no graded row failing.

**Result at the resistor corners: no graded verdict changed.** `python3 sim/compare_records.py
cml-driver-eye-realmux 20261222-165126-0fdb8f9 20261222-165235-0fdb8f9` finds
35/36 finite pairs for every measurement; its one per-corner verdict change is
the interrupted point (`PASS` → `ERROR`, no data), and the supplement closes
it. The driver-output rows, worst over the leg on each side:

| Row (driver output) | Limit | Schematic | Extracted | Worst Δ | at corner |
|---|---|---|---|---|---|
| `swing_c0` / `c1` / `c2` (0 / 1 / 2 pF) | 0.4–0.6 V | 0.4867–0.5129 V | 0.4866–0.5135 V | +1.19 mV (+0.23 %) at 0 pF | `res_ss_125c_3.63v_742p5mbps` |
| `vcm_c0` / `c1` / `c2` | 2.8–3.3 V | 3.04362–3.05030 V | 3.04329–3.05026 V | −0.59 mV (−0.019 %) | same |
| `dj_ui_c0` / `c1` / `c2` (mux-plus-driver) | ≤ 0.15 UI | ≤ 5.41×10⁻⁵ UI | ≤ 4.99×10⁻⁵ UI | +2.15181×10⁻⁵ UI at 1 pF | `res_ss_125c_2.97v_742p5mbps` |
| `dj_ui_cmis` (1 pF leg mismatch) | ≤ 0.15 UI | ≤ 8.32×10⁻⁴ UI | ≤ 8.71×10⁻⁴ UI | +9.5×10⁻⁵ UI | `res_ss_-40c_3.63v_742p5mbps` |
| `trise_ui_c0` (row 5, 0 pF) | ≤ 0.2 UI | ≤ 0.0681 UI | ≤ 0.0752 UI | +0.0071 UI (+10.4 %) | `res_ss_125c_2.97v_742p5mbps` |
| `trise_ui_c1` (row 5, 1 pF) | ≤ 0.2 UI | ≤ 0.1144 UI | ≤ 0.1198 UI | +0.0054 UI (+4.7 %) | same |
| `trise_ui_c2` / `tfall_ui_c2` (row 5, 2 pF) | ≤ 0.2 UI | ≤ 0.1849 UI | ≤ 0.1884 UI | +0.0037 UI (+2.0 %) | same |
| `itail_dc` | 8–12 mA | 9.977–10.188 mA | 9.977–10.188 mA | −10 nA (−0.0001 %) | `res_ss_27c_2.97v_270mbps` |
| `vds_sw_max` | ≤ 3.63 V | ≤ 2.557 V | ≤ 2.561 V | −9.3 mV (−0.41 %) | `res_ff_-40c_3.30v_270mbps` |
| `vgd_sw_max` / `vgs_sw_max` | ≤ 3.63 V | 2.00687 / 1.56139 V | 2.00805 / 1.55910 V | +2.2 / −3.0 mV | `res_ff_-40c_3.30v` / `res_ss_-40c_2.97v` |

**What reaches the driver output, and what does not.**

1. **Swing, common mode and tail current: unchanged.** The three pad loads
   move by at most +1.19 mV (0 pF) and less at 1 and 2 pF, the common mode by
   −0.59 mV, and the tail current by 10 nA. This bench's swing is set by the
   driver's own tail current and load resistor, not by the mux, and the
   extracted mux drives the switch pair from the same levels: at the
   interrupted-then-supplemented point the mux-side rows on this bench
   (`spa_mux`/`spb_mux`) are identical to the schematic's and `dj_ui_mux`
   moves by 3.6×10⁻⁶ UI.
2. **The mux's slower edges reach the output, diluted by the pad load.** The
   11–12 % slower mux edge measured on `tmds-final-mux-eye` above arrives at
   the driver output as a rise-time increase over the schematic of 10.4 %
   at 0 pF, 4.7 % at 1 pF and 2.0 % at 2 pF. The drawn junction capacitance
   is a fixed share of an unloaded node and a shrinking share as the pad
   capacitance grows. The
   change is largest at `res_ss_125c_2.97v`, 742.5 Mbps, where row 5 at the
   full 2 pF budget reads 0.1847 UI (schematic) and 0.1884 UI (extracted)
   against the Proposed 0.2 UI bound — 0.0116 UI of margin on the extracted
   leg. Row 5's bound is `ratified: false`
   (`signoff/analog-spec.json`), and the 2 pF / 742.5 Mbps margin is already
   an open operator decision (#816); this leg does not change that row's
   status, it measures it against the extracted mux.
3. **Jitter: absolute changes three orders below the budget.** The 0/1/2 pF
   jitter rows move by at most 2.15181×10⁻⁵ UI and the leg-mismatch copy by
   9.5×10⁻⁵ UI, against 0.15 UI; their relative changes (tens to hundreds
   of percent off a near-zero base) carry no information. The worst
   extracted reading is 4.99×10⁻⁵ UI on a 0/1/2 pF row and 8.71×10⁻⁴ UI on
   the mismatch copy.

**The `ss` MOS corner at 125 °C (second increment of #846).** Two more
records pair the two DUTs at DR-0013's binding MOS corner, at the
temperature where row 5 has its least schematic margin, on the full
2.97/3.30/3.63 V × 742.5/270 Mbps grid and with the same 105 measurements —
6 points each, 6 of 6 measured:

- schematic baseline
  [`20261222-220307-f5b0f4f`](../sim/cml-driver-eye-realmux/records/20261222-220307-f5b0f4f.md)
  — 6 of 6 points, **PASS**
- extracted leg
  [`20261222-220344-f5b0f4f`](../sim/cml-driver-eye-realmux/records/20261222-220344-f5b0f4f.md)
  — **Supersedes** the baseline; 5 points **PASS** and one **FAIL**, so the
  record reads **Overall: FAIL**

Both legs ran on the batch fleet from the clean tree at `f5b0f4fc` (both
records report `(clean)`) with `--stage-models` and `--solver-method trap`:
ngspice-47, `method=trap` under **Transient settings**, model inputs staged
from the client, and on the extracted side the DUT digest `117179d8…` the
resistor-corner records cite. The baseline reproduces the figure already on
file for this corner: `trise_ui_c2` reads 0.197366 UI at
`ss_125c_2.97v_742p5mbps`, where `signoff/README.md` quotes 0.1974 UI.

**One graded verdict changed: row 5 at the 2 pF pad load, `ss`, 125 °C,
2.97 V, 742.5 Mbps.** `python3 sim/compare_records.py cml-driver-eye-realmux
20261222-220307-f5b0f4f 20261222-220344-f5b0f4f` finds 6/6 finite pairs for
all 105 measurements and reports one per-corner verdict change:

| Corner | Row | Limit | Schematic | Extracted | Δ |
|---|---|---|---|---|---|
| `ss_125c_2.97v_742p5mbps` | `trise_ui_c2` (row 5, 2 pF, rising) | ≤ 0.2 UI | 0.197366 UI, **PASS** | 0.20341 UI, **FAIL** (0.00341 UI over) | +0.006044 UI (+3.06 %) |
| `ss_125c_2.97v_742p5mbps` | `tfall_ui_c2` (row 5, 2 pF, falling) | ≤ 0.2 UI | 0.197365 UI, **PASS** | 0.20341 UI, **FAIL** (0.00341 UI over) | +0.006045 UI (+3.06 %) |

No other graded row fails at any of the six points on either DUT, and no
other verdict differs between them. The same row at the same supply reads
0.0743 UI at 270 Mbps, and the next-highest extracted reading is
0.191357 UI (`ss_125c_3.30v_742p5mbps`, schematic 0.187222 UI), so the
failure is confined to the one point where the schematic already had the
least margin (0.0026 UI). In absolute terms the level-relative 10–90 % rise
there is 273.95 ps on the extracted leg against 265.81 ps on the schematic,
8.14 ps longer, in a 1346.80 ps UI. Row 5's bound is Proposed
(`ratified: false` in `signoff/analog-spec.json`), and the 2 pF / 742.5 Mbps
margin at the two slow corners is the open operator decision #816. This
record changes neither the bound, the measurement definition nor `tb.json`;
it adds a measurement to that decision: with the drawn mux in front of the
schematic driver, the schematic's margin at `ss`, 125 °C, 2.97 V is gone.
The row's two measurement-integrity guards hold at the failing point
(`lvspan_c2` 0.628 mV against 1 mV, `xbrk_c2` 17.92 ps inside its 21 ps
bound), so the reading is a settled-level, single-crossing edge time, not a
measurement artefact.

The driver-output rows over the six points, worst on each side:

| Row (driver output) | Limit | Schematic | Extracted | Worst Δ | at corner |
|---|---|---|---|---|---|
| `swing_c0` / `c1` / `c2` (0 / 1 / 2 pF) | 0.4–0.6 V | 0.4695–0.5049 V | 0.4692–0.5054 V | +0.52 mV (+0.10 %) at 0 pF | `ss_125c_3.63v_742p5mbps` |
| `swing_cmis` (1 pF leg mismatch) | 0.4–0.6 V | 0.4695–0.5033 V | 0.4691–0.5035 V | −0.33 mV (−0.07 %) | `ss_125c_2.97v_742p5mbps` |
| `vcm_c0` / `c1` / `c2` | 2.8–3.3 V | 3.04746–3.05354 V | 3.04719–3.05353 V | −0.27 mV (−0.009 %) | `ss_125c_3.63v_742p5mbps` |
| `dj_ui_c0` / `c1` / `c2` (mux-plus-driver) | ≤ 0.15 UI | ≤ 4.70×10⁻⁵ UI | ≤ 5.83×10⁻⁵ UI | +1.32×10⁻⁵ UI at 2 pF | `ss_125c_2.97v_742p5mbps` |
| `dj_ui_cmis` | ≤ 0.15 UI | ≤ 1.00×10⁻³ UI | ≤ 9.83×10⁻⁴ UI | +3.3×10⁻⁵ UI | `ss_125c_3.30v_742p5mbps` |
| `trise_ui_c0` / `tfall_ui_c0` (row 5, 0 pF) | ≤ 0.2 UI | ≤ 0.0876 UI | ≤ 0.0971 UI | +0.0095 UI (+10.9 %) | `ss_125c_2.97v_742p5mbps` |
| `trise_ui_c1` / `tfall_ui_c1` (row 5, 1 pF) | ≤ 0.2 UI | ≤ 0.1310 UI | ≤ 0.1384 UI | +0.0074 UI (+5.6 %) | same |
| `trise_ui_c2` / `tfall_ui_c2` (row 5, 2 pF) | ≤ 0.2 UI | ≤ 0.1974 UI | ≤ 0.2034 UI, **FAIL** | +0.0060 UI (+3.1 %) | same |
| `lvspan_c0` / `c1` / `c2` (row-5 level guard) | ≤ 1 mV | ≤ 0.477 mV | ≤ 0.628 mV | +0.151 mV at 2 pF | same |
| `xbrk_ref` / `c0` / `c1` / `c2` (row-5 crossing guard) | 0–21 ps | ≤ 20.0 ps | ≤ 20.0 ps | +8.96 ps at 2 pF | same |
| `itail_dc` | 8–12 mA | 9.853–10.046 mA | 9.853–10.046 mA | −10 nA (−0.0001 %) | same |
| `vds_sw_max` | ≤ 3.63 V | ≤ 2.662 V | ≤ 2.664 V | +6.9 mV (+0.31 %) | `ss_125c_3.63v_742p5mbps` |
| `vgd_sw_max` / `vgs_sw_max` | ≤ 3.63 V | ≤ 1.88010 / 1.71941 V | ≤ 1.88052 / 1.71672 V | +0.49 / −2.69 mV | `ss_125c_3.30v_742p5mbps` / `ss_125c_3.63v_270mbps` |
| `vgs_tail_max` / `vds_tail_max` | ≤ 3.63 V | ≤ 1.27065 / 1.45150 V | ≤ 1.27034 / 1.44941 V | −0.32 / −3.54 mV | `ss_125c_2.97v_742p5mbps` |

1. **Swing, common mode and tail current: unchanged, as at the resistor
   corners.** The three pad loads move by at most 0.52 mV, the common mode
   by 0.27 mV and the tail current by 10 nA. The lowest swing of the pair is
   0.4691 V (extracted, `swing_cmis` at `ss_125c_2.97v_742p5mbps`), 69 mV
   above the 0.4 V bound. The mux-side rows this bench carries agree with
   that: `spa_mux`/`spb_mux` move by 10 fs and `vmux_dc` by 30 µV.
2. **The edge-rate change is larger at `ss` than at the resistor corners.**
   At `ss_125c_2.97v_742p5mbps` the driver-output rise time grows by 10.9 %
   at 0 pF, 5.6 % at 1 pF and 3.1 % at 2 pF (+0.0095, +0.0074 and
   +0.0060 UI), against at most 10.4 % at 0 pF and 2.0 % at 2 pF
   (+0.0071 and +0.0037 UI) at the resistor corners above. The dilution
   with pad load is the same mechanism — a fixed added junction capacitance
   at the mux output is a shrinking share of the loaded edge — but at the
   slow MOS corner more of it survives to the 2 pF row, which is what takes
   the row past its bound.
3. **Jitter: three orders below the budget.** The 0/1/2 pF rows read at
   most 5.83×10⁻⁵ UI and the leg-mismatch copy 9.83×10⁻⁴ UI on the
   extracted leg, against 0.15 UI.

**The `ss` and `sf` MOS corners on the full matrix (third increment of
#846).** The same 36-point pairing as the DR-0003 subsection above, on
this bench, with the same 105 measurements and #827's row 5 on both
sides — 36 points each, 36 of 36 measured:

- schematic baseline
  [`20261222-200705-2ea5cfb`](../sim/cml-driver-eye-realmux/records/20261222-200705-2ea5cfb.md)
  — 36 of 36 points, **PASS**
- extracted leg
  [`20261222-230535-777e003`](../sim/cml-driver-eye-realmux/records/20261222-230535-777e003.md)
  — **Supersedes** the baseline; 35 points **PASS** and one **FAIL**, so the
  record reads **Overall: FAIL**

Both legs ran on the batch fleet with `--stage-models` and
`--solver-method trap` (ngspice-47, `method=trap` under **Transient
settings**, model inputs staged from the client), the extracted one against
the DUT digest `117179d8…`. The trees are the same two clean trees as the
DR-0003 pair above (`2ea5cfb1` and `777e003f`, both `(clean)`), and the six
`ss`, 125 °C points the leg repeats reproduce the 6-point pair above
exactly: all 105 measurements identical at all six points, the failing
verdict included.

**One graded verdict differs between the two DUTs — the same one as above.**
`python3 sim/compare_records.py cml-driver-eye-realmux 20261222-200705-2ea5cfb
20261222-230535-777e003` finds 36/36 finite pairs for all 105 measurements
and reports one per-corner verdict change:

| Corner | Row | Limit | Schematic | Extracted | Δ |
|---|---|---|---|---|---|
| `ss_125c_2.97v_742p5mbps` | `trise_ui_c2` (row 5, 2 pF, rising) | ≤ 0.2 UI | 0.197366 UI, **PASS** | 0.20341 UI, **FAIL** (0.00341 UI over) | +0.006044 UI (+3.06 %) |
| `ss_125c_2.97v_742p5mbps` | `tfall_ui_c2` (row 5, 2 pF, falling) | ≤ 0.2 UI | 0.197365 UI, **PASS** | 0.20341 UI, **FAIL** (0.00341 UI over) | +0.006045 UI (+3.06 %) |

**`sf` passes row 5, with less than half its schematic margin left.** At
`sf_125c_2.97v_742p5mbps` the same row reads 0.191343 UI on the schematic
and 0.195819 UI on the extracted leg — +0.004476 UI (+2.34 %) against the
Proposed 0.2 UI bound: 8.7 mUI of margin before, 4.2 mUI after. In
absolute terms the level-relative 10–90 % rise there is 263.73 ps against
257.70 ps, 6.03 ps longer, in a 1346.80 ps UI. The drawn mux costs the
`sf` point 10.0 % of its rise time at 0 pF, 4.9 % at 1 pF and 2.3 % at
2 pF, against 10.9 %, 5.6 % and 3.1 % at `ss`, and that 2 pF reading is
the closest any `sf` point comes to a limit on either DUT. No other graded
row fails at any of the 36 points on either DUT, and no other verdict
differs between them. The row's two measurement-integrity guards hold at
the failing point as above (`lvspan_c2` 0.628 mV against 1 mV, `xbrk_c2`
17.92 ps inside its 21 ps bound) and at the `sf` point (`lvspan_c2`
0.492 mV, `xbrk_c2` 4.48 ps). Nothing was changed to clear the failure: no
limit, no measurement definition, no `tb.json`. As above, the record adds a
measurement to the operator decision #816 holds.

The driver-output rows over the 36 points, worst on each side:

| Row (driver output) | Limit | Schematic | Extracted | Worst Δ | at corner |
|---|---|---|---|---|---|
| `swing_c0` / `c1` / `c2` (0 / 1 / 2 pF) | 0.4–0.6 V | 0.4695–0.5085 V | 0.4692–0.5087 V | +0.52 mV (+0.10 %) at 0 pF | `ss_125c_3.63v_742p5mbps` |
| `swing_cmis` (1 pF leg mismatch) | 0.4–0.6 V | 0.4695–0.5071 V | 0.4691–0.5073 V | −0.33 mV (−0.07 %) | `ss_125c_2.97v_742p5mbps` |
| `vcm_c0` / `c1` / `c2` | 2.8–3.3 V | 3.04586–3.05354 V | 3.04575–3.05353 V | −0.27 mV (−0.009 %) | `ss_125c_3.63v_742p5mbps` |
| `dj_ui_c0` / `c1` / `c2` (mux-plus-driver) | ≤ 0.15 UI | ≤ 5.01×10⁻⁵ UI | ≤ 5.83×10⁻⁵ UI | +3.35×10⁻⁵ UI at 2 pF | `ss_27c_2.97v_742p5mbps` |
| `dj_ui_cmis` | ≤ 0.15 UI | ≤ 1.00×10⁻³ UI | ≤ 9.83×10⁻⁴ UI | +8.9×10⁻⁵ UI | `sf_27c_3.63v_742p5mbps` |
| `trise_ui_c0` / `tfall_ui_c0` (row 5, 0 pF) | ≤ 0.2 UI | ≤ 0.0876 UI | ≤ 0.0971 UI | +0.0095 UI (+10.9 %) | `ss_125c_2.97v_742p5mbps` |
| `trise_ui_c1` / `tfall_ui_c1` (row 5, 1 pF) | ≤ 0.2 UI | ≤ 0.1310 UI | ≤ 0.1384 UI | +0.0074 UI (+5.6 %) | same |
| `trise_ui_c2` / `tfall_ui_c2` (row 5, 2 pF) | ≤ 0.2 UI | ≤ 0.1974 UI | ≤ 0.2034 UI, **FAIL** | +0.0060 UI (+3.1 %) | same |
| `lvspan_c0` / `c1` / `c2` (row-5 level guard) | ≤ 1 mV | ≤ 0.477 mV | ≤ 0.628 mV | +0.151 mV at 2 pF | same |
| `xbrk_ref` / `c0` / `c1` / `c2` (row-5 crossing guard) | 0–21 ps | ≤ 20.0 ps | ≤ 20.0 ps | −12.6 ps at 2 pF (17.06 → 4.48 ps); +8.96 ps at the `ss` point | `sf_125c_2.97v_742p5mbps` |
| `itail_dc` | 8–12 mA | 9.853–10.111 mA | 9.853–10.111 mA | −10 nA (−0.0001 %) | `sf_125c_2.97v_270mbps` |
| `vds_sw_max` | ≤ 3.63 V | ≤ 2.662 V | ≤ 2.664 V | −7.4 mV (−0.34 %) | `sf_-40c_3.63v_270mbps` |
| `vgd_sw_max` / `vgs_sw_max` | ≤ 3.63 V | ≤ 1.91938 / 1.71941 V | ≤ 1.92119 / 1.71672 V | +2.0 / −3.1 mV | `sf_-40c_3.30v_742p5mbps` / `ss_-40c_3.30v_270mbps` |
| `vgs_tail_max` / `vds_tail_max` | ≤ 3.63 V | ≤ 1.27213 / 1.57318 V | ≤ 1.27191 / 1.57087 V | −0.32 / −3.54 mV | `ss_125c_2.97v_742p5mbps` |

1. **Swing, common mode and tail current: unchanged, as at the resistor
   corners and at `ss`, 125 °C.** The three pad loads move by at most
   0.52 mV, the common mode by 0.27 mV and the tail current by 10 nA. The
   lowest swing of the pair is 0.469136 V (extracted, `swing_cmis` at
   `ss_125c_2.97v_742p5mbps`), 69 mV above the 0.4 V bound. The mux-side
   rows this bench carries agree: `spa_mux`/`spb_mux` move by 20 fs and
   `vmux_dc` by 40 µV.
2. **The edge-rate change is the same size at `sf` as at `ss`.** The
   7–11 % slower mux edge measured on `tmds-final-mux-eye` at both corners
   arrives at the driver output diluted by the pad load, most at 0 pF and
   least at 2 pF. At `ss` that is enough to take row 5 at 2 pF past its
   bound; at `sf` it halves the margin without crossing it.
3. **Jitter: three orders below the budget.** The 0/1/2 pF rows read at
   most 5.83×10⁻⁵ UI and the leg-mismatch copy 9.83×10⁻⁴ UI on the
   extracted leg, against 0.15 UI.

**The `tt` MOS corner (fourth increment of #846).** The same two-leg
pairing as the DR-0003 subsection above, with the same 105 measurements and
#827's row 5 on both sides, from the same clean tree `cd0abaf3` and under
the same settings (`--stage-models`, `--solver-method trap`, ngspice-47,
`method=trap`, DUT digest `117179d8…` on the extracted side). The split at
125 °C is the fleet outcome described there.

**At 125 °C** — the full 2.97/3.30/3.63 V × 742.5/270 Mbps grid, 6 points
each, 6 of 6 measured:

- schematic baseline
  [`20261227-180119-cd0abaf`](../sim/cml-driver-eye-realmux/records/20261227-180119-cd0abaf.md)
  — 6 of 6 points, **PASS**
- extracted leg
  [`20261227-183214-cd0abaf`](../sim/cml-driver-eye-realmux/records/20261227-183214-cd0abaf.md)
  — **Supersedes** the baseline; 6 of 6 points **PASS**, so the record
  reads **Overall: PASS**

The baseline's `swing_c0`/`c1`/`c2` readings reproduce the September `tt`
record (`20260906-084909-fdb10c5`) at all six points; that record predates
#827 and carries no row-5 reading. `python3 sim/compare_records.py
cml-driver-eye-realmux 20261227-180119-cd0abaf 20261227-183214-cd0abaf`
finds 6/6 finite pairs for all 105 measurements and **no per-corner verdict
change**. Row 5 keeps the most margin of the three MOS corners measured on
the extracted DUT: at `tt_125c_2.97v_742p5mbps` the 2 pF row reads 0.184116
UI on the schematic and 0.187455 UI on the extracted leg — +0.003339 UI
(+1.81 %), 12.5 mUI under the Proposed 0.2 UI bound, against 3.4 mUI over
it at `ss` and 4.2 mUI under it at `sf`. In absolute terms the
level-relative 10–90 % rise there is 252.47 ps on the extracted leg against
247.97 ps on the schematic, 4.50 ps longer, in a 1346.80 ps UI. The row's
two measurement-integrity guards hold at that point (`lvspan_c2` 0.295 mV
against 1 mV, `xbrk_c2` 11.71 ps inside its 21 ps bound).

The driver-output rows over the six points, worst on each side:

| Row (driver output) | Limit | Schematic | Extracted | Worst Δ | at corner |
|---|---|---|---|---|---|
| `swing_c0` / `c1` / `c2` (0 / 1 / 2 pF) | 0.4–0.6 V | 0.4932–0.5106 V | 0.4932–0.5113 V | +0.64 mV (+0.13 %) at 0 pF | `tt_125c_3.63v_742p5mbps` |
| `swing_cmis` (1 pF leg mismatch) | 0.4–0.6 V | 0.4932–0.5091 V | 0.4932–0.5093 V | +0.18 mV (+0.04 %) | same |
| `vcm_c0` / `c1` / `c2` | 2.8–3.3 V | 3.04469–3.05029 V | 3.04437–3.05026 V | −0.32 mV (−0.011 %) | same |
| `dj_ui_c0` / `c1` / `c2` (mux-plus-driver) | ≤ 0.15 UI | ≤ 2.81×10⁻⁵ UI | ≤ 4.85×10⁻⁵ UI | +2.54×10⁻⁵ UI at 1 pF | `tt_125c_2.97v_742p5mbps` |
| `dj_ui_cmis` | ≤ 0.15 UI | ≤ 7.35×10⁻⁴ UI | ≤ 7.78×10⁻⁴ UI | +7.5×10⁻⁵ UI | `tt_125c_3.63v_742p5mbps` |
| `trise_ui_c0` / `tfall_ui_c0` (row 5, 0 pF) | ≤ 0.2 UI | ≤ 0.0663 UI | ≤ 0.0726 UI | +0.0063 UI (+9.5 %) | `tt_125c_2.97v_742p5mbps` |
| `trise_ui_c1` / `tfall_ui_c1` (row 5, 1 pF) | ≤ 0.2 UI | ≤ 0.1133 UI | ≤ 0.1181 UI | +0.0047 UI (+4.2 %) | same |
| `trise_ui_c2` / `tfall_ui_c2` (row 5, 2 pF) | ≤ 0.2 UI | ≤ 0.1841 UI | ≤ 0.1875 UI | +0.0033 UI (+1.8 %) | same |
| `lvspan_c0` / `c1` / `c2` (row-5 level guard) | ≤ 1 mV | ≤ 0.314 mV | ≤ 0.347 mV | +0.055 mV at 2 pF | same |
| `xbrk_ref` / `c0` / `c1` / `c2` (row-5 crossing guard) | 0–21 ps | ≤ 20.0 ps | ≤ 20.0 ps | −5.4 ps at 2 pF (17.06 → 11.71 ps) | same |
| `itail_dc` | 8–12 mA | 9.980–10.160 mA | 9.980–10.160 mA | 0 | — |
| `vds_sw_max` | ≤ 3.63 V | ≤ 2.547 V | ≤ 2.550 V | −5.3 mV (−0.25 %) | `tt_125c_3.63v_270mbps` |
| `vgd_sw_max` / `vgs_sw_max` | ≤ 3.63 V | ≤ 1.96107 / 1.55991 V | ≤ 1.96165 / 1.55755 V | +0.6 / −2.6 mV | `tt_125c_2.97v_742p5mbps` / `tt_125c_3.30v_270mbps` |
| `vgs_tail_max` / `vds_tail_max` | ≤ 3.63 V | ≤ 1.12534 / 1.56615 V | ≤ 1.12524 / 1.56430 V | −0.14 / −2.7 mV | `tt_125c_3.63v_270mbps` / `tt_125c_3.63v_742p5mbps` |

1. **Swing, common mode and tail current: unchanged, as at every earlier
   pair.** The three pad loads move by at most 0.64 mV, the common mode by
   0.32 mV and the tail current not at all. The lowest swing of the pair is
   0.493198 V (extracted, `swing_cmis` at `tt_125c_2.97v_742p5mbps`), 93 mV
   above the 0.4 V bound. The mux-side rows this bench carries agree:
   `spa_mux`/`spb_mux` move by 20 fs and `vmux_dc` by 50 µV.
2. **The edge-rate change is smaller at `tt` than at the slow corners.** At
   `tt_125c_2.97v_742p5mbps` the driver-output rise time grows by 9.5 % at
   0 pF, 4.2 % at 1 pF and 1.8 % at 2 pF, against 10.9 %, 5.6 % and 3.1 %
   at `ss`. The dilution with pad load is the same mechanism; the drawn
   junction capacitance is a smaller share of a faster edge, and less of
   it survives to the 2 pF row.
3. **Jitter: three orders below the budget.** The 0/1/2 pF rows read at
   most 4.85×10⁻⁵ UI and the leg-mismatch copy 7.78×10⁻⁴ UI on the
   extracted leg, against 0.15 UI.

**At −40 and 27 °C** — the same grid, 12 points each, 12 of 12 measured,
launched into the second fleet drain:

- schematic baseline
  [`20261227-185004-cd0abaf`](../sim/cml-driver-eye-realmux/records/20261227-185004-cd0abaf.md)
  — 12 of 12 points, **PASS**; its `swing_c0`/`c1`/`c2` and `vcm_c0`/`c2`
  match the September `tt` record at all twelve points except for one unit
  in the last printed digit at two readings: `swing_c2` (1 µV, at
  `tt_-40c_2.97v_742p5mbps`) and `vcm_c0` (10 µV, at
  `tt_27c_2.97v_742p5mbps`)
- extracted leg
  [`20261227-191927-cd0abaf`](../sim/cml-driver-eye-realmux/records/20261227-191927-cd0abaf.md)
  — **Supersedes** the baseline; 12 of 12 points **PASS**, so the record
  reads **Overall: PASS**

`python3 sim/compare_records.py cml-driver-eye-realmux
20261227-185004-cd0abaf 20261227-191927-cd0abaf` finds 12/12 finite pairs
for all 105 measurements and **no per-corner verdict change**, so with the
125 °C pair above the `tt` corner is now paired on the full DR-0013 matrix
on this bench too, and no graded verdict changes at any of its 18 points.
The closest any `tt` point comes to a limit on the extracted DUT is row 5
at 2 pF, 0.177388 UI at `tt_27c_2.97v_742p5mbps` against 0.175638 UI on
the schematic — +0.001750 UI (+1.00 %), 22.6 mUI under the Proposed 0.2 UI
bound (236.55 ps against 238.91 ps in a 1346.80 ps UI; `lvspan_c2` 0.100 mV,
`xbrk_c2` 15.91 ps, both guards holding). The driver-output rows over the
twelve points, worst on each side:

| Row (driver output) | Limit | Schematic | Extracted | Worst Δ | at corner |
|---|---|---|---|---|---|
| `swing_c0` / `c1` / `c2` (0 / 1 / 2 pF) | 0.4–0.6 V | 0.5003–0.5124 V | 0.5004–0.5127 V | +0.40 mV (+0.08 %) at 0 pF | `tt_27c_3.63v_742p5mbps` |
| `swing_cmis` (1 pF leg mismatch) | 0.4–0.6 V | 0.5003–0.5109 V | 0.5004–0.5111 V | +0.21 mV (+0.04 %) | `tt_-40c_3.63v_742p5mbps` |
| `vcm_c0` / `c1` / `c2` | 2.8–3.3 V | 3.04385–3.04980 V | 3.04369–3.04975 V | −0.21 mV (−0.007 %) | `tt_27c_3.63v_742p5mbps` |
| `dj_ui_c0` / `c1` / `c2` (mux-plus-driver) | ≤ 0.15 UI | ≤ 4.01×10⁻⁵ UI | ≤ 4.18×10⁻⁵ UI | +2.12×10⁻⁵ UI at 2 pF | `tt_27c_3.30v_742p5mbps` |
| `dj_ui_cmis` | ≤ 0.15 UI | ≤ 5.82×10⁻⁴ UI | ≤ 6.57×10⁻⁴ UI | +9.2×10⁻⁵ UI | same |
| `trise_ui_c0` / `tfall_ui_c0` (row 5, 0 pF) | ≤ 0.2 UI | ≤ 0.0483 UI | ≤ 0.0520 UI | +0.0038 UI (+7.8 %) | `tt_27c_2.97v_742p5mbps` |
| `trise_ui_c1` / `tfall_ui_c1` (row 5, 1 pF) | ≤ 0.2 UI | ≤ 0.1002 UI | ≤ 0.1027 UI | +0.0024 UI (+2.4 %) | same |
| `trise_ui_c2` / `tfall_ui_c2` (row 5, 2 pF) | ≤ 0.2 UI | ≤ 0.1756 UI | ≤ 0.1774 UI | +0.0018 UI (+1.0 %) | same |
| `lvspan_c0` / `c1` / `c2` (row-5 level guard) | ≤ 1 mV | ≤ 0.454 mV | ≤ 0.501 mV | +0.047 mV at 1 pF | `tt_-40c_3.63v_742p5mbps` |
| `xbrk_ref` / `c0` / `c1` / `c2` (row-5 crossing guard) | 0–21 ps | ≤ 20.0 ps | ≤ 20.0 ps | −4.4 ps at 2 pF | `tt_-40c_2.97v_742p5mbps` |
| `itail_dc` | 8–12 mA | 9.992–10.188 mA | 9.992–10.188 mA | 0 | — |
| `vds_sw_max` | ≤ 3.63 V | ≤ 2.518 V | ≤ 2.522 V | −7.2 mV (−0.31 %) | `tt_-40c_3.30v_742p5mbps` |
| `vgd_sw_max` / `vgs_sw_max` | ≤ 3.63 V | ≤ 1.99210 / 1.51887 V | ≤ 1.99398 / 1.51598 V | +1.9 / −2.9 mV | `tt_-40c_2.97v_742p5mbps` / `tt_27c_2.97v_270mbps` |
| `vgs_tail_max` / `vds_tail_max` | ≤ 3.63 V | ≤ 1.13799 / 1.64838 V | ≤ 1.13784 / 1.64598 V | −0.17 / −3.0 mV | `tt_27c_3.63v_270mbps` / `tt_-40c_3.63v_742p5mbps` |

Swing, common mode and tail current are unchanged as at every earlier pair
(at most 0.40 mV, 0.21 mV and 0), and the jitter rows stay three orders
below the budget (4.18×10⁻⁵ UI on the 0/1/2 pF rows, 6.57×10⁻⁴ UI on the
leg-mismatch copy). The drawn mux costs these twelve points 7.8 % of the
0 pF rise time at most, 2.4 % at 1 pF and 1.0 % at 2 pF — less than at 125 °C
(9.5 %, 4.2 %, 1.8 %) and at `ss` (10.9 %, 5.6 %, 3.1 %), the same
mechanism on a faster edge.

**What this increment left open**: the `ff`/`fs` pairs on either DUT under
matched settings, recorded in the fifth increment below, and
`bjt_ff`/`bjt_ss`, for the reason given under DR-0003 above.

**The `ff` and `fs` MOS corners (fifth increment of #846; the matrix
closes).** The same two-leg pairing as the DR-0003 subsection above, with the
same 105 measurements and #827's row 5 on both sides, from the same clean
tree `adb0605e` and under the same settings (`--stage-models`,
`--solver-method trap`, ngspice-47, `method=trap`, DUT digest `117179d8…`
on the extracted side).

**At 125 °C** — the full 2.97/3.30/3.63 V × 742.5/270 Mbps grid at both
corners, 12 points each, 12 of 12 measured:

- schematic baseline
  [`20261227-204143-adb0605`](../sim/cml-driver-eye-realmux/records/20261227-204143-adb0605.md)
  — 12 of 12 points, **PASS**
- extracted leg
  [`20261227-204408-adb0605`](../sim/cml-driver-eye-realmux/records/20261227-204408-adb0605.md)
  — **Supersedes** the baseline; 12 of 12 points **PASS**, so the record
  reads **Overall: PASS**

The baseline's graded `swing_c0`/`c1`/`c2`, `swing_cmis`, `vcm_c0`/`c1`/`c2`
and `itail_dc` readings reproduce the September `ff` and `fs` records
(`20260906-085007-fdb10c5`, `20260906-085134-fdb10c5`) at every point of
the two legs within two units in the last printed digit (`swing` within
2 µV at the 24 readings that differ, `vcm` within 10 µV at seven,
`itail_dc` identical at all 36); those records predate #827 and carry no
row-5 reading. `python3
sim/compare_records.py cml-driver-eye-realmux 20261227-204143-adb0605
20261227-204408-adb0605` finds 12/12 finite pairs for all 105 measurements
and **no per-corner verdict change**. Row 5 at the 2 pF pad load, the row
closest to its bound, reads 0.178159 UI on the extracted leg at
`ff_125c_2.97v_742p5mbps` against 0.176516 UI on the schematic — +0.001643
UI (+0.93 %), 21.8 mUI under the Proposed 0.2 UI bound — and 0.180474 UI
against 0.178216 UI at `fs_125c_2.97v_742p5mbps`, +0.002258 UI (+1.27 %),
19.5 mUI under it. In absolute terms the level-relative 10–90 % rise there
is 239.94 ps against 237.73 ps at `ff` and 243.06 ps against 240.02 ps at
`fs`, in a 1346.80 ps UI, and the row's two measurement-integrity guards
hold at both points (`lvspan_c2` 0.135 and 0.153 mV against 1 mV,
`xbrk_c2` 17.42 and 14.07 ps inside the 21 ps bound). Both corners sit
further under the bound than `tt` (0.187455 UI), `sf` (0.195819 UI) and
`ss` (0.20341 UI, over it) at the same operating point. The driver-output
rows over each corner's six points, worst on each side:

| Row (driver output), `ff` | Limit | Schematic | Extracted | Worst Δ | at corner |
|---|---|---|---|---|---|
| `swing_c0` / `c1` / `c2` (0 / 1 / 2 pF) | 0.4–0.6 V | 0.503981–0.515804 V | 0.504036–0.515998 V | +0.19 mV (+0.038 %) at 0 pF | `ff_125c_3.63v_742p5mbps` |
| `swing_cmis` (1 pF leg mismatch) | 0.4–0.6 V | 0.503976–0.514479 V | 0.504030–0.514601 V | +0.12 mV (+0.024 %) | same |
| `vcm_c0` / `c1` / `c2` | 2.8–3.3 V | 3.04210–3.04707 V | 3.04201–3.04704 V | −0.09 mV (−0.003 %) | same |
| `dj_ui_c0` / `c1` / `c2` (mux-plus-driver) | ≤ 0.15 UI | ≤ 2.46×10⁻⁵ UI | ≤ 2.40×10⁻⁵ UI | +1.45×10⁻⁵ UI at 1 pF | `ff_125c_3.30v_742p5mbps` |
| `dj_ui_cmis` | ≤ 0.15 UI | ≤ 3.67×10⁻⁴ UI | ≤ 4.42×10⁻⁴ UI | +1.07×10⁻⁴ UI | `ff_125c_3.63v_742p5mbps` |
| `trise_ui_c0` / `tfall_ui_c0` (row 5, 0 pF) | ≤ 0.2 UI | ≤ 0.0535 UI | ≤ 0.0572 UI | +0.0037 UI (+6.9 %) | `ff_125c_2.97v_742p5mbps` |
| `trise_ui_c1` / `tfall_ui_c1` (row 5, 1 pF) | ≤ 0.2 UI | ≤ 0.1022 UI | ≤ 0.1049 UI | +0.0027 UI (+2.7 %) | same |
| `trise_ui_c2` / `tfall_ui_c2` (row 5, 2 pF) | ≤ 0.2 UI | ≤ 0.1765 UI | ≤ 0.1782 UI | +0.0016 UI (+0.9 %) | same |
| `lvspan_c0` / `c1` / `c2` (row-5 level guard) | ≤ 1 mV | ≤ 0.274 mV | ≤ 0.301 mV | +0.027 mV at 1 pF | `ff_125c_3.63v_742p5mbps` |
| `xbrk_ref` / `c0` / `c1` / `c2` (row-5 crossing guard) | 0–21 ps | ≤ 20.0 ps | ≤ 20.0 ps | −2.6 ps at 2 pF (20.00 → 17.42) | `ff_125c_2.97v_742p5mbps` |
| `itail_dc` | 8–12 mA | 10.107–10.273 mA | 10.107–10.273 mA | 0 | — |
| `vds_sw_max` | ≤ 3.63 V | ≤ 2.430 V | ≤ 2.433 V | −8.4 mV (−0.40 %) | `ff_125c_3.63v_270mbps` |
| `vgd_sw_max` / `vgs_sw_max` | ≤ 3.63 V | ≤ 2.01692 / 1.40696 V | ≤ 2.01749 / 1.40473 V | +0.6 / −2.3 mV | `ff_125c_2.97v_742p5mbps` / `ff_125c_3.63v_742p5mbps` |
| `vgs_tail_max` / `vds_tail_max` | ≤ 3.63 V | ≤ 0.983952 / 1.67293 V | ≤ 0.983941 / 1.67200 V | −0.06 / −1.6 mV | `ff_125c_3.30v_270mbps` / `ff_125c_3.30v_742p5mbps` |

| Row (driver output), `fs` | Limit | Schematic | Extracted | Worst Δ | at corner |
|---|---|---|---|---|---|
| `swing_c0` / `c1` / `c2` (0 / 1 / 2 pF) | 0.4–0.6 V | 0.502360–0.514710 V | 0.502434–0.515522 V | +0.81 mV (+0.16 %) at 0 pF | `fs_125c_3.63v_742p5mbps` |
| `swing_cmis` (1 pF leg mismatch) | 0.4–0.6 V | 0.502354–0.513117 V | 0.502425–0.513301 V | +0.18 mV (+0.036 %) | same |
| `vcm_c0` / `c1` / `c2` | 2.8–3.3 V | 3.04265–3.04802 V | 3.04225–3.04798 V | −0.40 mV (−0.013 %) | same |
| `dj_ui_c0` / `c1` / `c2` (mux-plus-driver) | ≤ 0.15 UI | ≤ 3.27×10⁻⁵ UI | ≤ 3.60×10⁻⁵ UI | +2.25×10⁻⁵ UI at 2 pF | `fs_125c_3.30v_742p5mbps` |
| `dj_ui_cmis` | ≤ 0.15 UI | ≤ 5.85×10⁻⁴ UI | ≤ 6.25×10⁻⁴ UI | +1.13×10⁻⁴ UI | `fs_125c_3.63v_742p5mbps` |
| `trise_ui_c0` / `tfall_ui_c0` (row 5, 0 pF) | ≤ 0.2 UI | ≤ 0.0573 UI | ≤ 0.0623 UI | +0.0050 UI (+8.8 %) | `fs_125c_2.97v_742p5mbps` |
| `trise_ui_c1` / `tfall_ui_c1` (row 5, 1 pF) | ≤ 0.2 UI | ≤ 0.1052 UI | ≤ 0.1089 UI | +0.0037 UI (+3.6 %) | same |
| `trise_ui_c2` / `tfall_ui_c2` (row 5, 2 pF) | ≤ 0.2 UI | ≤ 0.1782 UI | ≤ 0.1805 UI | +0.0023 UI (+1.3 %) | same |
| `lvspan_c0` / `c1` / `c2` (row-5 level guard) | ≤ 1 mV | ≤ 0.329 mV | ≤ 0.366 mV | +0.037 mV at 1 pF | `fs_125c_3.63v_742p5mbps` |
| `xbrk_ref` / `c0` / `c1` / `c2` (row-5 crossing guard) | 0–21 ps | ≤ 20.0 ps | ≤ 20.0 ps | −4.5 ps at 2 pF (18.78 → 14.28) | `fs_125c_3.63v_742p5mbps` |
| `itail_dc` | 8–12 mA | 10.067–10.240 mA | 10.067–10.240 mA | 0 | — |
| `vds_sw_max` | ≤ 3.63 V | ≤ 2.471 V | ≤ 2.474 V | −4.8 mV (−0.23 %) | `fs_125c_3.63v_270mbps` |
| `vgd_sw_max` / `vgs_sw_max` | ≤ 3.63 V | ≤ 2.03666 / 1.45244 V | ≤ 2.03680 / 1.45030 V | −0.5 / −2.4 mV | `fs_125c_3.63v_270mbps` / `fs_125c_2.97v_270mbps` |
| `vgs_tail_max` / `vds_tail_max` | ≤ 3.63 V | ≤ 1.02597 / 1.63842 V | ≤ 1.02590 / 1.63680 V | −0.11 / −2.4 mV | `fs_125c_3.30v_270mbps` / `fs_125c_3.30v_742p5mbps` |

**At −40 and 27 °C** — the same grid, 12 points per corner, 24 per leg, 24
of 24 measured:

- schematic baseline
  [`20261227-204522-adb0605`](../sim/cml-driver-eye-realmux/records/20261227-204522-adb0605.md)
  — 24 of 24 points, **PASS**
- extracted leg
  [`20261227-204527-adb0605`](../sim/cml-driver-eye-realmux/records/20261227-204527-adb0605.md)
  — **Supersedes** the baseline; 24 of 24 points **PASS**, so the record
  reads **Overall: PASS**

`python3 sim/compare_records.py cml-driver-eye-realmux
20261227-204522-adb0605 20261227-204527-adb0605` finds 24/24 finite pairs
for all 105 measurements and **no per-corner verdict change**, so with the
125 °C pairs above the `ff` and `fs` corners are now paired on the full
DR-0013 matrix on this bench too, and no graded verdict changes at any of
their 72 points. Row 5 at 2 pF reads 0.171517 UI at `ff_27c_2.97v_742p5mbps`
against 0.170914 UI on the schematic (+0.000603 UI, +0.35 %, 28.5 mUI
under the bound; 231.00 ps against 230.19 ps; `lvspan_c2` 0.063 mV,
`xbrk_c2` 18.32 ps) and 0.173559 UI at `fs_27c_2.97v_742p5mbps` against
0.172346 UI (+0.001213 UI, +0.70 %, 26.4 mUI under; 233.75 ps against
232.12 ps; `lvspan_c2` 0.066 mV, `xbrk_c2` 14.02 ps). The driver-output
rows over each corner's twelve points, worst on each side:

| Row (driver output), `ff` | Limit | Schematic | Extracted | Worst Δ | at corner |
|---|---|---|---|---|---|
| `swing_c0` / `c1` / `c2` (0 / 1 / 2 pF) | 0.4–0.6 V | 0.506290–0.518481 V | 0.506385–0.518839 V | +0.36 mV (+0.069 %) at 0 pF | `ff_-40c_3.63v_742p5mbps` |
| `swing_cmis` (1 pF leg mismatch) | 0.4–0.6 V | 0.506290–0.516317 V | 0.506384–0.516487 V | +0.17 mV (+0.033 %) | same |
| `vcm_c0` / `c1` / `c2` | 2.8–3.3 V | 3.04080–3.04685 V | 3.04062–3.04680 V | −0.18 mV (−0.006 %) | same |
| `dj_ui_c0` / `c1` / `c2` (mux-plus-driver) | ≤ 0.15 UI | ≤ 2.72×10⁻⁵ UI | ≤ 2.95×10⁻⁵ UI | +1.25×10⁻⁵ UI at 2 pF | `ff_27c_3.63v_742p5mbps` |
| `dj_ui_cmis` | ≤ 0.15 UI | ≤ 2.33×10⁻⁴ UI | ≤ 2.66×10⁻⁴ UI | +8.7×10⁻⁵ UI (−1.07×10⁻⁴ UI at `ff_-40c_3.63v_742p5mbps`, the larger change in the other direction) | `ff_27c_2.97v_742p5mbps` |
| `trise_ui_c0` / `tfall_ui_c0` (row 5, 0 pF) | ≤ 0.2 UI | ≤ 0.0389 UI | ≤ 0.0412 UI | +0.0023 UI (+5.8 %) | `ff_27c_2.97v_742p5mbps` |
| `trise_ui_c1` / `tfall_ui_c1` (row 5, 1 pF) | ≤ 0.2 UI | ≤ 0.0932 UI | ≤ 0.0948 UI | +0.0016 UI (+1.7 %) | same |
| `trise_ui_c2` / `tfall_ui_c2` (row 5, 2 pF) | ≤ 0.2 UI | ≤ 0.1709 UI | ≤ 0.1715 UI | +0.0008 UI (+0.47 %) | `ff_27c_3.30v_742p5mbps` |
| `lvspan_c0` / `c1` / `c2` (row-5 level guard) | ≤ 1 mV | ≤ 0.405 mV | ≤ 0.449 mV | +0.044 mV at 1 pF | `ff_-40c_3.63v_742p5mbps` |
| `xbrk_ref` / `c0` / `c1` / `c2` (row-5 crossing guard) | 0–21 ps | ≤ 20.0 ps | ≤ 20.0 ps | +2.2 ps at 2 pF (17.8 → 20.0) | `ff_-40c_3.63v_270mbps` |
| `itail_dc` | 8–12 mA | 10.113–10.305 mA | 10.113–10.305 mA | 0 | — |
| `vds_sw_max` | ≤ 3.63 V | ≤ 2.404 V | ≤ 2.403 V | −10.0 mV (−0.42 %) | `ff_-40c_2.97v_270mbps` |
| `vgd_sw_max` / `vgs_sw_max` | ≤ 3.63 V | ≤ 2.07561 / 1.36813 V | ≤ 2.07756 / 1.36603 V | +2.0 / −2.3 mV | `ff_-40c_2.97v_742p5mbps` / `ff_27c_2.97v_742p5mbps` |
| `vgs_tail_max` / `vds_tail_max` | ≤ 3.63 V | ≤ 1.00794 / 1.74701 V | ≤ 1.00783 / 1.74536 V | −0.12 / −2.3 mV | `ff_-40c_3.30v_270mbps` / `ff_-40c_3.30v_742p5mbps` |

| Row (driver output), `fs` | Limit | Schematic | Extracted | Worst Δ | at corner |
|---|---|---|---|---|---|
| `swing_c0` / `c1` / `c2` (0 / 1 / 2 pF) | 0.4–0.6 V | 0.504580–0.516979 V | 0.504699–0.517594 V | +0.66 mV (+0.13 %) at 0 pF | `fs_27c_3.63v_742p5mbps` |
| `swing_cmis` (1 pF leg mismatch) | 0.4–0.6 V | 0.504579–0.514861 V | 0.504698–0.515079 V | +0.23 mV (+0.044 %) | `fs_27c_3.63v_742p5mbps` |
| `vcm_c0` / `c1` / `c2` | 2.8–3.3 V | 3.04155–3.04771 V | 3.04124–3.04765 V | −0.33 mV (−0.011 %) | same |
| `dj_ui_c0` / `c1` / `c2` (mux-plus-driver) | ≤ 0.15 UI | ≤ 2.79×10⁻⁵ UI | ≤ 4.12×10⁻⁵ UI | +1.93×10⁻⁵ UI at 2 pF | `fs_-40c_2.97v_742p5mbps` |
| `dj_ui_cmis` | ≤ 0.15 UI | ≤ 4.27×10⁻⁴ UI | ≤ 5.01×10⁻⁴ UI | +1.10×10⁻⁴ UI | `fs_27c_3.63v_742p5mbps` |
| `trise_ui_c0` / `tfall_ui_c0` (row 5, 0 pF) | ≤ 0.2 UI | ≤ 0.0425 UI | ≤ 0.0455 UI | +0.0031 UI (+7.3 %) | `fs_27c_2.97v_742p5mbps` |
| `trise_ui_c1` / `tfall_ui_c1` (row 5, 1 pF) | ≤ 0.2 UI | ≤ 0.0957 UI | ≤ 0.0977 UI | +0.0020 UI (+2.1 %) | same |
| `trise_ui_c2` / `tfall_ui_c2` (row 5, 2 pF) | ≤ 0.2 UI | ≤ 0.1723 UI | ≤ 0.1736 UI | +0.0012 UI (+0.70 %) | same |
| `lvspan_c0` / `c1` / `c2` (row-5 level guard) | ≤ 1 mV | ≤ 0.451 mV | ≤ 0.502 mV | +0.051 mV at 1 pF | `fs_27c_3.63v_742p5mbps` |
| `xbrk_ref` / `c0` / `c1` / `c2` (row-5 crossing guard) | 0–21 ps | ≤ 20.0 ps | ≤ 20.0 ps | −3.5 ps at 2 pF (20.00 → 16.46) | `fs_-40c_2.97v_742p5mbps` |
| `itail_dc` | 8–12 mA | 10.075–10.270 mA | 10.075–10.270 mA | 0 | — |
| `vds_sw_max` | ≤ 3.63 V | ≤ 2.439 V | ≤ 2.443 V | −6.9 mV (−0.31 %) | `fs_-40c_3.30v_270mbps` |
| `vgd_sw_max` / `vgs_sw_max` | ≤ 3.63 V | ≤ 2.06391 / 1.41358 V | ≤ 2.06528 / 1.41126 V | +1.4 / −2.7 mV | `fs_-40c_2.97v_742p5mbps` / `fs_27c_2.97v_742p5mbps` |
| `vgs_tail_max` / `vds_tail_max` | ≤ 3.63 V | ≤ 1.04576 / 1.71745 V | ≤ 1.04562 / 1.71527 V | −0.17 / −2.9 mV | `fs_-40c_3.30v_270mbps` / `fs_-40c_3.30v_742p5mbps` |

Over all 36 `ff`/`fs` points the three findings of the earlier pairs repeat
with the same signs. **Swing, common mode and tail current are unchanged:**
the three pad loads move by at most 0.36 mV at `ff` and 0.81 mV at `fs`, the
common mode by 0.18 mV and 0.40 mV, and the tail current not at all. The
lowest swing of the two corners is 0.502425 V (extracted, `swing_cmis` at
`fs_125c_2.97v_742p5mbps`; `ff` reads 0.504030 V at the same point), 100 mV
above the 0.4 V bound. **The edge-rate change is smallest at the fast
corners:** at 125 °C, 2.97 V, 742.5 Mbps the driver-output rise time grows
by 6.9 % at 0 pF, 2.7 % at 1 pF and 0.9 % at 2 pF at `ff`, and by 8.8 %,
3.6 % and 1.3 % at `fs`, against 9.5 %, 4.2 % and 1.8 % at `tt` and 10.9 %,
5.6 % and 3.1 % at `ss`. The dilution with pad load is the same mechanism,
and the drawn junction capacitance is a smaller share of a faster edge.
**Jitter stays three orders below the budget:** the 0/1/2 pF rows read at
most 4.12×10⁻⁵ UI and the leg-mismatch copy 6.25×10⁻⁴ UI on the extracted
leg, against 0.15 UI. The mux-side rows this bench carries agree:
`spa_mux`/`spb_mux` move by 20 fs and `vmux_dc` by 0.14 mV.

**What this subsection does not cover**: `bjt_ff`/`bjt_fs`, for the reason
given under DR-0003 above. With these pairs every DR-0013 MOS corner and
both isolated resistor corners are paired on this bench on the full matrix;
the one graded verdict change of the campaign remains the `ss` one above
(row 5 at 2 pF, 0.20341 UI, over the Proposed 0.2 UI bound that #816 holds
for an operator decision).

### DR-0022 boundary — final mux driven by standard cells: complement skew (issue #998)

Characterisation only; no spec row and no pass limit. Two benches drive the
schematic multiplexer and driver from `gf180mcu_fd_sc_mcu9t5v0` cells: a
`dffnrnq_1` flip-flop for `D0`, a `dffrnq_1` for `D1` (DR-0022's phase) and
`inv_8` inverters, with transistor netlists from gf180mcuD open_pdks
`f6eeac7d`. The `inv_8` pair that makes each complement, the clock's
included, is a bench stand-in, not a proposed design. Both benches run at
270 Mbps with 50 Ω per leg.

#### Full-PVT grid (`sim/final-mux-stdcell/`)

Record:
[`20270101-204046-d441201`](../sim/final-mux-stdcell/records/20270101-204046-d441201.md).
It covers the five MOS corners plus `res_ff` and `res_ss` at −40/27/125 °C and
2.97/3.30/3.63 V. All 63 points completed, on the batch fleet with this
checkout's model files staged. The suffix of each pad figure in the record
gives its pad capacitance: `_c0` 0 pF, `_c1` 1 pF, `_c2` 2 pF, and `_se` 1 pF
with both data bits on one edge. Each range below is over the 63 points.

| Pad copy | Zero crossings (ideal 12) | Displacement | Shortest pulse | `OUTP` swing |
| --- | --- | --- | --- | --- |
| 0 pF | 12 at all 63 points | 0.001–0.040 UI | 0.962–0.999 UI | 0.488–0.581 V |
| 1 pF | 12 at all 63 points | 0.003–0.043 UI | 0.959–0.997 UI | 0.488–0.563 V |
| 2 pF | 12 at all 63 points | 0.004–0.044 UI | 0.958–0.996 UI | 0.488–0.550 V |
| 1 pF, both data bits on one edge (negative control) | **22 at all 63 points** | 0.128–0.422 UI | 0.109–0.364 UI | 0.488–0.564 V |

The negative control shows 22 crossings against the ideal 12 at every point,
so no corner hides the same-edge defect from the bench.

**Worst corner: ss, 125 °C, 2.97 V**, the point the skew sweep below was
taken at. At the 1 pF pad it has the smallest shortest pulse (0.959 UI) and
the largest displacement (0.043 UI), and it is also worst on both figures at
2 pF. It has the largest complement skew at the multiplexer inputs (1 pF
copy, P-to-N, rise/fall): 590/541 ps on the clock pair, 346/245 ps on `D0`
and 348/256 ps on `D1`. The clock-pair skew is smallest at ff, −40 °C,
3.63 V (152/167 ps). The swing is smallest at ss, 125 °C, 2.97 V on every
row.

One figure ranks another corner first. At 0 pF the shortest pulse is
smallest at fs, 125 °C, 2.97 V: 0.9618 UI, against 0.9626 UI at ss, 125 °C,
2.97 V. That corner is second at 1 pF (0.9603 UI against 0.9589 UI) and at
2 pF (0.9601 UI against 0.9579 UI), with 433/320 ps of clock-pair skew. The
skew sweep uses a 1 pF pad, so its corner is the worst one for the load it
was taken at, and it was not repeated. No sweep has been run at fs, 125 °C,
2.97 V.

The standard cells drive the multiplexer inputs rail to rail. The recorded
high levels are peaks inside the measurement window, and they sit above the
supply: by 0.23 to 0.71 V on the data inputs (highest 4.34 V, `D1P` at fs,
125 °C, 3.63 V) and by 0.03 to 0.10 V on the clock inputs. The lowest low
level is −0.12 V (`CLKP` at ss, −40 °C, 2.97 V).

The grid's `ss_125c_2.97v_270mbps` row matches the earlier one-point record
[`20261225-210017-102dd54`](../sim/final-mux-stdcell/records/20261225-210017-102dd54.md),
taken locally, on all 174 measurements as printed.

#### Complement-skew sweep (`sim/final-mux-stdcell-skew/`)

One point: **ss, 125 °C, 2.97 V, 270 Mbps, 1 pF pad**. It was chosen a
priori as DR-0013's slow point, and the grid above now ranks it worst at the
1 pF pad. The sweep is a different deck from the grid's and reports its own
zero-added-skew figures.

Record:
[`20261225-170055-406bed7`](../sim/final-mux-stdcell-skew/records/20261225-170055-406bed7.md).
It supersedes
[`20261225-163119-4331703`](../sim/final-mux-stdcell-skew/records/20261225-163119-4331703.md),
whose `skr_ckp1400` value is invalid (a delayed edge fell across the start of
the skew window). Both carry an addendum correcting their corner
justification. The addenda say no grid had ranked the corners, which was
true when they were written.

"Degrades" means, against the zero-added-skew copy: a pad crossing count other
than 12, edge displacement more than 0.05 UI higher, or pad differential
peak-to-peak off by more than 5 %.

| Pair | Added skew | Result at the pad |
| --- | --- | --- |
| clock, P leg late | up to +400 ps | no degradation (displacement 0.062 UI against 0.037 UI at zero) |
| clock, P leg late | +600 ps | **degrades**: 14 crossings, 0.103 UI, shortest pulse 0.010 UI |
| clock, N leg late | up to -1400 ps | no degradation |
| `D0` | up to ±1800 ps | no degradation |

Added skew sits on top of the stand-in's own: at zero added skew the P leg
trails the N leg by 618/611 ps (clock, rise/fall) and 406/325 ps (`D0`), so
the clock pair held at about 1.00 ns total and failed at about 1.19 ns total.

**Not covered**: a designed complement generator (the inverter pair is a
stand-in), skew tolerance at any corner other than ss, 125 °C, 2.97 V, the
742.5 Mbps rate, and an extracted multiplexer at this boundary.

### DR-0013 row 6 — passing-eye criterion (combined swing+jitter eye mask)

[`sim/cml-driver-eye-mask/records/20260825-040412-4b0c9f6.md`](../sim/cml-driver-eye-mask/records/20260825-040412-4b0c9f6.md)
(issue #144) closes the gap §3 item 5 previously named: DR-0013 row 6
(`spec/decisions/0013-operating-conditions.md`) grades a single combined
criterion — eye height >= 200 mV **and** eye width >= 0.75 UI, measured
simultaneously at the eye's widest opening, no fixed sampling instant
assumed — and until this record, no testbench in this repository evaluated
it directly. This bench drives a genuine PRBS7 (ITU-T O.150, period 127)
pattern, long enough to develop real inter-symbol interference, unlike
`sim/cml-driver-eye`'s fixed single-transition measurements (rows 1 and 4
above).

| Sub-claim | Verdict | Evidence record | Notes |
|---|---|---|---|
| DR-0013 row 6: eye height >= 200 mV AND eye width >= 0.75 UI, simultaneously, at the eye's widest opening | **PASS** | same record | Full PVT (5 process corners x 3 temperatures x 3 supply points) x both rates x 0/1/2 pF pad cap (90 points). Worst-case per-window (0.75 UI) minimum vertical opening ("eyemask_margin"): **0.871–1.033 V** at 2 pF pad (the tightest load), **0.958–1.033 V** at 1 pF, **0.962–1.033 V** at 0 pF — every measured point clears the 0.2 V floor by >= 4x. Worst single corner: `ss_125c_2.97v_742p5mbps` at 2 pF pad, 0.871 V (still 4.4x the floor). |

**Measure note (issue #841).** The `eyemask_margin` in this record and in
the post-layout subsection below was taken with the earlier expression: the
smallest per-bin height over each 0.75 UI window, which lets every bin of
the window place the box at a different height. The corrected measure — the
opening shared by every bin of the window — is recorded under "measure
corrected" below. On the schematic grid it reproduces every value of this
record to the reported precision and changes no verdict; the post-layout
record has not been re-measured with it (#230).

**Methodology, briefly** (full derivation in
`sim/cml-driver-eye-mask/gen_testbench.py`'s module docstring). Each of the
127 measured PRBS7 bits is preceded by a 20-bit rolling-history prefix (the
sequence's own tail) so no measured bit starts from an arbitrary settle-in
state. Each unit interval is tiled into 8 equal phase bins; per bin, the
worst-case vertical opening is (minimum sampled level over every measured
"1" bit at that phase) minus (maximum sampled level over every measured "0"
bit at that phase) — the standard worst-case-ISI eye-height construction. A
6-of-8-bin (0.75 UI) sliding window is then scanned across every start
offset, and the largest per-window minimum height is the eyemask margin:
the tallest box that fits the width floor somewhere in the open eye, which
is exactly DR-0013 row 6's test — no fixed sampling instant is assumed.

**What this does not cover**, stated rather than left to be inferred:

- **`mos` corner set only** (tt/ff/ss/fs/sf), matching `sim/cml-driver-eye`'s
  own precedent — row 6's claim does not depend on resistor/BJT device-
  family parameters, so the resistor/BJT skew corners are not required for
  this claim.
- **No statistical (Monte Carlo) eye-mask claim.** The driver's Monte Carlo
  evidence above (swing/common mode under local device mismatch) does not
  extend to a combined eye-mask construction; none is made here.
- **8 phase bins (12.5 % UI resolution)**, chosen for runtime rather than
  rigor — a finer grid did not double runtime when doubled, it took a
  single PVT point from ~4 s to over 180 s. Given every measured margin
  above clears the 0.2 V floor by >= 4x, a finer grid is very unlikely to
  change the verdict; see the generator's own docstring for the full
  reasoning.

#### DR-0013 row 6, post-layout (extracted) corroboration

[`sim/cml-driver-eye-mask/records/20260905-222646-a2b1051.md`](../sim/cml-driver-eye-mask/records/20260905-222646-a2b1051.md)
(issue #160) closes the gap the paragraph above left open: it re-runs **the
same testbench deck, manifest, measurements and checks** as the schematic
record above — same 90-point PVT × rate × pad-cap grid — against
`layout/sim/gf180_tmds_pad_ring_assembly_dut.spice`, the same extracted
driver+pad-ring+ESD assembly DUT issue #154's `cml-driver-eye` post-layout
record uses. This extraction is a **full parasitic-RC extraction**
(`klt extract --parasitics`), not merely a device-level LVS-clean netlist,
and includes the real `diode_nd2ps_06v0` ESD clamp array and the real drawn
bond pad in circuit with the driver. It is also this experiment's **first
citable clean-tree record** — the schematic record above was taken against a
dirty working tree and states so in its own **Netlist provenance** field.

| Sub-claim | Schematic record | Extracted (assembly) record | Verdict |
|---|---|---|---|
| Eyemask margin, 0 pF pad | 0.962–1.033 V | 0.962–1.033 V | **PASS**, unchanged (< 0.03 % worst delta) |
| Eyemask margin, 1 pF pad | 0.958–1.033 V | 0.955–1.033 V | **PASS**, unchanged (0.34 % worst delta) |
| Eyemask margin, 2 pF pad | 0.871–1.033 V | 0.859–1.033 V | **PASS**, unchanged (1.47 % worst delta) |

**The measured deltas, and why they are what they are.** The corner-by-corner
comparison is computed, not transcribed —
`python3 sim/compare_records.py cml-driver-eye-mask 20260825-040412-4b0c9f6 20260905-222646-a2b1051`
reproduces the full 30-measurement table; **no corner changed verdict**. The
worst-case eyemask margin across the whole grid moves from 0.871 V
(schematic, `ss_125c_2.97v_742p5mbps` at 2 pF pad) to 0.859 V (extracted,
same corner and pad point) — still **4.29× the 0.2 V floor**. The pattern
matches `sim/cml-driver-eye`'s own device-level-vs-extracted delta (above):
the heaviest-loaded, most process/temperature-stressed corner (`ss`, 125 °C,
low supply) at the largest pad capacitance shows the largest movement,
because that is exactly the corner/load combination where the extracted
interconnect parasitics (not present in the schematic's ideal wires) add the
most delay/loading relative to the signal's own settling budget. The
unloaded (0 pF) points barely move (< 0.03 %) because there is little
interconnect capacitance for the extraction to add on top of an already-tiny
load.

**What this adds beyond the schematic-level result above, and what it still
does not cover:**

- **Post-layout, full parasitic-RC, real ESD clamp and pad — now covered.**
  The schematic-level gap flagged above is closed.
- **Not modelled** (per the record's own **Claim** field, and
  `layout/sim/gf180_tmds_pad_ring_assembly_dut.spice`'s own header):
  package, board, or bond-wire parasitics (only the drawn on-die pad), and
  any HBM/CDM ESD pulse event (the clamp diodes sit in the small-signal/
  operating-point circuit only — issue #145, separate).
- **Same `mos` corner set, no Monte Carlo eye-mask claim, same 8-phase-bin
  resolution** as the schematic-level record — none of those scope limits
  are narrowed or widened by this re-run.
- **Earlier expression.** The margins in this subsection are per-bin heights
  minimised over the window, not the opening shared across it (issue #841;
  see "measure corrected" below). The extracted assembly has not been
  re-measured with the corrected measure; #230's comparison re-runs it.

#### DR-0013 row 6, measure corrected: the opening shared across the window

Issue #841 corrected the expression behind the two subsections above and
re-measured the schematic driver with it. The earlier expression formed
each bin's height on its own — lowest "1" level less highest "0" level in
that bin — and then took the smallest height over each six-bin window.
Nothing held the box to one vertical position across its width: a window
whose bins alternate between two placements reports the taller per-bin
height although no box of that height spans it. Alternating the pair
(lowest "1", highest "0") (+0.25 V, −0.05 V) with (+0.05 V, −0.25 V) across
the eight bins reads 0.30 V under that expression, where the opening common
to every six-bin window is 0.10 V — under the 0.2 V floor.

**What changed.** `sim/cml-driver-eye-mask/gen_testbench.py` keeps the two
rails as measurements of their own, `one_min_<load>_<bin>` and
`zero_max_<load>_<bin>`; over each six-bin window the margin is the lowest
`one_min` less the highest `zero_max`, and the best window is reported.
`height_<load>_<bin>` (now `one_min` − `zero_max`) and the informative
`eyeh_max_<load>` are unchanged. The phase grid (8 bins), the window (6
bins = 0.75 UI), the three pad loads, the three window positions and the
row 6 limits are not touched. `sim/tests/test_eye_mask.py` runs the
generated expressions on synthetic ngspice vectors: the alternating case
reads 0.30 V peak and 0.10 V shared and fails, a constant 0.20 V opening
passes, and a window that wins only at the last six bins is found. The
`klt pex` requests for the #230 assembly comparison
(`cml-driver-eye-mask_{270mbps,742.5mbps}.json`, not committed since #979) are
generated from the same bench by `python3 sim/pex/gen_requests.py`, so that
comparison grades the corrected measure when it runs; it has not been run.

| Sub-claim | Verdict | Evidence | Notes |
|---|---|---|---|
| DR-0013 row 6 under the corrected measure — a 200 mV x 0.75 UI box at one vertical position — schematic driver, complete `mos` grid | **PASS** | `sim/cml-driver-eye-mask/envelopes/20261221-165706-62f5951.json` (742.5 Mbps), `sim/cml-driver-eye-mask/envelopes/20261221-165707-62f5951.json` (270 Mbps) | Full PVT (5 process corners x 3 temperatures x 3 supplies) x both rates x 0/1/2 pF pad cap (90 points), as one 45-point `klt sim` request per rate on the Spot batch fleet (fleet jobs `klt-sim-fb573f68b92a` and `klt-sim-c3124d59c762`; ngspice-47; `gf180mcuD` @ open_pdks `f6eeac7d…` on the worker): 45/45 and 45/45 pass, no errored or inconclusive point. `python3 sim/run_envelope.py verify cml-driver-eye-mask 20261221-165706-62f5951 20261221-165707-62f5951` passes: the 90-point union covers the grid exactly once, and `ui_ref` spreads 93.33 % across the two rates against the 50 % minimum. Worst `eyemask_margin_c2` (2 pF) **0.871 V** at `ss_125c_2.97v_742p5mbps`, 4.36x the floor; over the 90 points the margin spans 0.962–1.033 V at 0 pF, 0.958–1.033 V at 1 pF and 0.871–1.033 V at 2 pF. Both reports are cited for row 6 in `signoff/manifest.json`. |

**The correction changes no measured value on this grid.** Both
expressions were evaluated on the rails of each cited report: at all 270
points (90 corners x 3 loads) they agree to the reports' precision. The
differential eye is symmetric about 0 V — the lowest "1" level and the
highest "0" level of the best window fall in the same bin and are equal and
opposite to within 0.05 mV — so the box does not move between bins.
The false pass the correction closes is one the constructed input exposed,
not one this driver's grid contains. The superseded
`20261124-052138-d358846` and `20261124-052139-d358846` slices, cited for
row 6 until this change, stay committed and uncited.

**What this does not cover**:

- **The post-layout record above is still an earlier-expression
  measurement.** The extracted assembly has not been re-measured with the
  corrected measure; #230's comparison re-runs it on both legs with the
  regenerated requests. The symmetry that makes the two expressions agree
  on the schematic grid is an observation there, not a property the
  extracted leg can borrow.
- **`mos` corner set, no Monte Carlo eye-mask claim, 8 phase bins** — the
  schematic record's scope limits above, unchanged.

### DR-0005 — pad cell and ESD strategy (clamp capacitance)

| Sub-claim | Verdict | Evidence record | Notes |
|---|---|---|---|
| ESD clamp capacitance vs. size, at 0 V and at the DR-0002/DR-0006 operating bias, full PVT | **Measured, reported — no simple PASS/FAIL against the ≤ 2 pF budget** | [`sim/esd-clamp-cv/records/20260814-193222-dd48630.md`](../sim/esd-clamp-cv/records/20260814-193222-dd48630.md) | Full PVT (45 points, process × temp × supply). The record itself is a corner-matrix capacitance-vs-width sweep, not a spec pass/fail claim — its own **Claim** field cites DR-0005 without asserting a verdict. The verdict synthesis lives in `design/esd-capacitance-budget.md` (see next row), which combines this record with the pad's own parasitic capacitance. Taken against a dirty working tree (see the record's own **Netlist provenance** field); not citable as a clean-tree result on its own, but `sim/README.md`'s cold-start reproducibility audit (issue #25) re-ran this experiment from a clean checkout and got a bit-for-bit match — the underlying data is not in question. |
| ESD clamp capacitance vs. size, at 0 V and at the operating bias — the same testbench re-run from a **clean commit** on the Spot batch fleet (first manifest-forward record for `esd-clamp-cv`, #254) | **Measured, reported — result table byte-identical to the 2026-08-14 record; PASS on the manifest's sanity ceiling only** | [`sim/esd-clamp-cv/records/20261207-002241-353acb8.md`](../sim/esd-clamp-cv/records/20261207-002241-353acb8.md) | Full PVT (45 points, process × temp × supply), the row above's testbench unchanged (netlist and `tb.json` sha256 equal). Run as one `repo-script` job on the Spot batch fleet (job `rs-20261207T001946Z-353acb88-s00`, `c7i.4xlarge`, image pin digest `838a0d68…`; public-safe job envelope `sim/esd-clamp-cv/records/20261207-002241-353acb8.job.json`) at commit `353acb88`, a **clean** tree — where the row above was taken against a dirty one. `sim/compare_records.py` reports zero delta on all 12 capacitances at all 45 corners against `20260814-193222-dd48630` and no per-corner verdict change (the fleet image's open_pdks `f6eeac7d` against the baseline's `c6d73a35`; ngspice-47 for both), so the row above's cold-start reproduction (issue #25) now also holds from a clean commit on the fleet. Its 45 raw logs live in the artifact store, named by `manifests/artifacts/esd-clamp-cv-20261207-002241-353acb8.manifest.json`, and `klt artifact verify` re-checked size and sha256 against the live store from a fleet worker (exit 0, 0 of 45 failed). **Overall: PASS** on the testbench's own sanity ceiling only (`cap_w444_opv` ≤ 50 pF; observed max 5.471005e-13 F at `ss_125c_2.97v`) — the same scope limit as the row above: a corner-matrix capacitance-vs-width sweep, not a DR-0005 pass/fail; the verdict synthesis stays in `design/esd-capacitance-budget.md`. |
| DR-0005's ≤ 2 pF/pad budget (clamp + pad parasitic combined), against the real drawn pad cell | **PASS for the VSS-side clamp leg alone at a realistic 25×25 µm pad — 0.225–0.652 pF across the full HBM-sizing window (67–89 % headroom)** | [`design/esd-capacitance-budget.md` §9](../design/esd-capacitance-budget.md) (§9.3 pad/interconnect, §9.4 clamp PVT sweep, §9.5 verdict), backed by [`sim/esd-diode-clamp-cv/records/20260819-053140-72b44e8.md`](../sim/esd-diode-clamp-cv/records/20260819-053140-72b44e8.md) and `layout/drc_reports/gf180_tmds_pad_v2.parasitics.json` | **§9 supersedes §5; this row previously reported §5's "7.95 pF worst case, 4.0× over budget" FAIL and no longer does.** §5's verdict fell on two independent grounds, both established by issue #87 / PR #124 (2026-08-19): (a) §4b's analytic "realistic bond pad" figure carried a **1000× units-label bug** — the `aF` arithmetic was right but the result was divided by 1,000 (`aF`→`fF`) and then labelled `pF`, so the real bare-25×25 µm-Metal5-plate figure is **6.66 fF, not 6.66 pF** (§9.1, confirmed twice: re-derived arithmetic at 6.6629 fF and an independent `klt extract --parasitics` measurement at 6.66235 fF, 0.02 % agreement); and (b) rather than rest on that correction, §9 draws the pad for real — `gf180_tmds_pad_v2` (`layout/gds/gf180_tmds_pad_v2.gds`), a 25×25 µm Metal5 bond pad with DR-0011's ratified `diode_nd2ps_06v0` clamp and a real substrate tap, DRC-clean (0 violations) **at its original signoff (`klt` 0.2.0, deck `6a323622…`)** and LVS-matched with its `_shorted` negative control correctly mismatching. **DRC caveat (2026-11-24)**: re-run against the deck current at that date, the committed `layout/drc_reports/gf180_tmds_pad_v2.drc.json` read `status: violations`, 17 violations — identical on the pre-regeneration geometry, i.e. deck-coverage drift, not a geometry change; tracked in #422 (see `design/esd-capacitance-budget.md` §9.2). **Resolved (issue #422, 2026-11-24)**: the #422 geometry redraw restored DRC `clean` — the committed report now reads `status: clean`, 0 violations (§9.2's re-signoff); the 17 findings were on the earlier geometry, the zero findings are on the redrawn pad. The capacitance numbers and both LVS verdicts are unaffected. Measured: **12.185 fF** pad-plate + via-stack + Metal1 bus parasitic (§9.3, `klt extract --parasitics` against the drawn cell, byte-identical across `gf180mcuC`/`gf180mcuD`) plus a full-PVT diode-clamp CV sweep (§9.4, 45/45 points, binding corner `ss_125c_2.97v`, operating-bias-graded) over §2b's HBM-sizing window: **0.225 pF at 222 µm, 0.438 pF at 444 µm, 0.652 pF at 667 µm** (the last linearly extrapolated, §9.4). DR-0005 is met, not relaxed — the operator's 2026-08-14 guardrail on issue #12 is satisfied by correcting the measurement, not the budget. **Two caveats, stated rather than hidden**: the *capacitance* is measured but the *clamp width* it is graded at still comes from literature-sourced HBM current density, not PDK data (§2a — see the next row); and `gf180_tmds_pad_v2` is a standalone proof-of-concept cell, so this particular row's numbers are a cell-level result. The block-level half of that second caveat is now measured — see the next row. **Single-leg reading (issue #850)**: the clamp term here is the VSS-side `diode_nd2ps_06v0` leg alone, on the stripe geometry. With both legs as drawn finger arrays the window's conservative end does not fit — see the two-leg window row below. |
| DR-0005's ≤ 2 pF/pad budget **at block level**, at DR-0011's ratified 350 µm pad pitch | **PASS for the VSS-side clamp leg alone — 0.247–0.836 pF across the full HBM-sizing window (58–88 % headroom), drawn and DRC-clean at pitch** | [`design/esd-capacitance-budget.md` §10](../design/esd-capacitance-budget.md) (§10.2 fit, §10.3 budget), backed by `layout/drc_reports/pad_pitch_fit_*.{fit,drc,parasitics,components}.json` and, for the clamp term, the same [`sim/esd-diode-clamp-cv/records/20260819-053140-72b44e8.md`](../sim/esd-diode-clamp-cv/records/20260819-053140-72b44e8.md) §9.4 uses | Issue #143 answered the question §3 item 4 previously named as open: **`gf180_tmds_pad_v2`'s production 25×25 µm pad geometry does fit DR-0011's ratified 350 µm pitch / 75 µm ring depth**, tiled two-up alongside the DVDD/DVSS Metal3/4/5 straps, a real substrate tap and an HBM-sized clamp array — drawn, not estimated: `klt drc` `status: clean`, 0 violations, at every clamp size from the as-drawn 20-finger array up to 334 fingers (668 µm of clamp width, the top of §2b's HBM window). Ring continuity is checked mechanically, not by eye: `klt components` over the M3/M4/M5 stack reports each supply strap as **one** connected component spanning the full two-slot span, with the pad plates as separate components — the larger pads neither bridge nor interrupt either strap. Two changes are required and are recorded as such (§10.2): the clamp array must **fold into rows** above ~125 fingers (a single 334-finger row is 881.8 µm, 2.5× the ratified pitch), and the pad structure must sit ~5 µm higher in the ring depth so the 25 µm-tall Metal5 plate clears the DVDD strap band. Measured pad-node interconnect capacitance at block level: 12.185 fF (20 fingers — reproducing §9.3's cell-level figure exactly), 34.251 fF (222 µm), 65.752 fF (444 µm), 95.071 fF (668 µm), 195.627 fF (668 µm with an 8.3× wider Metal1 gather bus, which also closes §9.3's own open "an HBM-sized clamp needs a wider bus" caveat with a number: +100.6 fF for an 8.1× resistance reduction). Summed with §9.4's PVT-swept clamp term at its binding `ss_125c_2.97v` corner: **0.247 / 0.492 / 0.735 / 0.836 pF**, all inside 2 pF. **DR-0011 is met, not amended** — no decision record is opened or relaxed. **Three caveats, stated rather than hidden**: (a) the exact agreement with the cell-level figure is agreement within the same extraction model, not an independent lateral-coupling cross-check — the critical-net re-run (`--critical-net OUTP --critical-net OUTN`) returns `cc_count: 0` and identical figures, but that lateral zero is unmeasured: the `gf180mcu` deck curates no same-layer sidewall coupling coefficient, so `klt` 0.3.0 reports zero lateral coupling for every requested net regardless of geometry, and the earlier explanation of it from the 2.0 µm pad-to-strap gap is retired (`design/esd-capacitance-budget.md` §6's coverage limits record the missing coefficients; §10.3 reading 1 gives the corrected text); (b) the clamp *width* is still literature-sized, same as every row above; (c) **resolved (issue #149)** — these were dedicated fit-study tiles, not the block assembly itself; the production geometry is now landed in the block assembly (see the next row). See §3 item 4. **Single-leg reading (issue #850)**: the clamp term here is the VSS-side leg alone, extrapolated at 668 µm, and the tiles draw no VDD-side clamp, so their metal omits that leg too. §10.5b re-uses these interconnect figures as the metal lower bound of the two-leg window row below, where the conservative end does not fit. |
| DR-0005's ≤ 2 pF/pad budget, **landed block assembly** (issue #149) | **PASS — 0.094 pF (`OUTP`) / 0.075 pF (`OUTN`), 95–96 % headroom, at the as-drawn 20-finger clamp size** | [`design/esd-capacitance-budget.md` §10.5](../design/esd-capacitance-budget.md) (§10.5 landed/integrated measurement), backed by `layout/drc_reports/gf180_tmds_pad_ring_assembly.parasitics.json`, `layout/lvs_reports/gf180_tmds_pad_ring_assembly*.lvs.{json,txt}`, and the same [`sim/esd-diode-clamp-cv/records/20260819-053140-72b44e8.md`](../sim/esd-diode-clamp-cv/records/20260819-053140-72b44e8.md) §9.4 clamp term | Issue #149 folded the production 25×25 µm pad / 20-finger `diode_nd2ps_06v0` clamp geometry into `layout/scripts/gen_pad_ring_assembly.py` (`layout/gds/gf180_tmds_pad_ring_assembly.gds`) itself, replacing the row above's dedicated fit-study tiles with the actual block assembly `klt drc`/`klt lvs`/`klt extract --parasitics` are run against: `klt drc` `status: clean` (0 violations, both the assembly and its `_shorted` negative control), `klt lvs` `status: match` (2 warning-only findings) for the assembly and `status: mismatch` (5 error-severity findings) for the negative control — the pair invariant `layout/scripts/check_lvs_signoff.py` enforces. Because the assembly draws the CML driver and its output routing (unlike the fit-study tiles above), `OUTP`/`OUTN` no longer measure identically: `klt extract --parasitics --pdk gf180mcuD` gives 48.733 fF (`OUTP`) / 30.453 fF (`OUTN`) pad-node interconnect capacitance, including the driver's own internal M1/M2 output routing on that net. Summed with §9.4's 20-finger clamp term (45.03 fF, `ss_125c_2.97v`, operating bias): **93.76 fF / 75.48 fF — 0.094 pF / 0.075 pF, 95–96 % headroom against the 2 pF budget.** This is a confirmation at the as-drawn 20-finger clamp size, consistent with the row above's own finding across the full HBM-sizing window; an HBM-sized clamp folded into the assembly (via `N_FINGERS`) would need its own `klt extract --parasitics` re-run to confirm the interconnect term at that size. |
| DR-0005's ≤ 2 pF/pad budget, **VDD-side clamp leg** (issue #210): the `diode_pd2nw_06v0` junction measured rather than bounded | **Measured at the binding corner. Record coverage 25/45, overall status `ERROR`** | [`design/esd-capacitance-budget.md` §10.5a](../design/esd-capacitance-budget.md), backed by [`sim/esd-diode-clamp-cv/records/20261221-071332-d655221.md`](../sim/esd-diode-clamp-cv/records/20261221-071332-d655221.md) | Issue #222 gave the two `diode_pd2nw_06v0` branches this testbench already carried (#299/#300) their first record: the 45-point `mos` grid, one `klt sim` job per PVT point on the Spot batch fleet (`--backend batch --stage-models`, `--wait-for-capacity 600`, manifest-forward), ngspice-47 with staged models. **25 of 45 points returned**. Fleet provisioning and AWS credential or access failures left 20 `ERROR` rows before the capacity wait began. A complete 45/45 re-run can supersede this record once a single-point probe confirms the fleet repairs tracked in [#800](https://github.com/2AMLogic/gf180-tmds-tx/issues/800). What the returned points fix is the budget-binding figure, and the binding corner `ss_125c_2.97v` was measured: `cap_pd2nw_base_padopv` — pad at `vdd_val`, junction at 0 V, this leg's maximum, which is also its operating-bias point because its anode is the pad and its cathode is VDD — is **64.759 fF** (range over returned points 45.691 fF at `ff_-40c` to 64.759 fF; supply-independent, confirmed bit-identical across supplies). `cap_pd2nw_base_pad0v` — pad at 0 V, junction reverse-biased, the minimum — spans 32.625–42.503 fF and falls with reverse bias in all nine process × temperature groups measured at more than one supply, so it is never the binding point. Operating-bias total at the binding corner, all three terms measured: 54.548 + 45.030 + 64.759 = **164.337 fF (`OUTP`)** / 36.268 + 45.030 + 64.759 = **146.057 fF (`OUTN`)** — 0.164 / 0.146 pF, **92–93 % headroom** against 2 pF. The same record's six nd2ps measurements reproduce `20260819-053140-72b44e8` with **zero delta** at every shared corner (`python3 sim/compare_records.py esd-diode-clamp-cv 20260819-053140-72b44e8 20261221-071332-d655221`), so the fleet run and the added branches perturb nothing already measured. §10.5a's earlier estimates (about 144.6 fF for `OUTP` and 126.3 fF for `OUTN`) assumed equal pd2nw and nd2ps junction capacitances. The measured totals exceed those estimates by 13.6 % for `OUTP` and 15.6 % for `OUTN`. **Post-clamp eye probes** (#222). Four trapezoidal fleet probes across two rates and two supplies (2.97 and 3.30 V) aborted near the first switching edge, reporting `timestep too small … v.xzb.vvdd_rail#branch`. Three used the committed DUT. The fourth removed `.GLOBAL vsubs` at `tt_27c_3.30v_742p5mbps`. The local nominal probe reached its 300 s timeout. With the ideal rail still present, Gear completed all 52 measurements at the nominal point (job `klt-sim-07b8b3fa5115`). Rail-related ringing remains a hypothesis. A matched nominal trapezoidal fleet run with `.GLOBAL vsubs` present is needed to compare the abort times. The declaration's effect on convergence and eye metrics remains open. The convergence remedy and matched post-clamp eye comparison are tracked in [#796](https://github.com/2AMLogic/gf180-tmds-tx/issues/796). |
| DR-0005's ≤ 2 pF/pad budget, **both clamp legs** across the HBM-sizing window (issue #850) | **Measured across the full PVT matrix. Fits to 444 µm of clamp per leg at either pad voltage; the 668 µm end does not fit — 1.971 pF on a metal lower bound with the pad at `vdd_val`, 2.223 pF with the pad at the receiver rail's 3.3 V. Exceedance filed as design finding #859** | [`design/esd-capacitance-budget.md` §10.5b](../design/esd-capacitance-budget.md), backed by [`sim/esd-diode-clamp-cv/records/20261221-183056-1363542.md`](../sim/esd-diode-clamp-cv/records/20261221-183056-1363542.md) and [`sim/esd-diode-clamp-cv/records/20261221-194457-1363542.md`](../sim/esd-diode-clamp-cv/records/20261221-194457-1363542.md), [`sim/esd-diode-clamp-cv/records/20261221-195609-d1d3a61.md`](../sim/esd-diode-clamp-cv/records/20261221-195609-d1d3a61.md) | Issue #850 re-measured the window for the pad as it is built since issue #210: both legs, as folded arrays of the as-drawn 2.0/1.0 µm finger (A = 2 µm², P = 6 µm), at 111 / 222 / 334 fingers per leg — 222 / 444 / 668 µm of clamp width, `pad_pitch_fit_study.py`'s own sizing points. The testbench gained fifteen branches (`cap_f{111,222,334}_{0v,opv}` and `cap_pd2nw_f{111,222,334}_{pad0v,padopv,padnom}`) and one bias point: `padnom` holds the pad at the receiver rail's nominal 3.3 V (`avcc_nom`) while the cathode sits at `vdd_val`, which is what the eye benches put on the pad. The grid record is the 45-point `mos` (one `klt sim` job per point on the Spot batch fleet, `--backend batch --stage-models`, `--wait-for-capacity 600`, manifest-forward, ngspice-47 with staged models) and supersedes the 25/45 record above. **36 of its 45 points returned**; the fleet refused 9 with `batch_no_capacity` (the 600 s capacity wait exhausted, the #800 failure class), which the record carries as `ERROR` rows. `sim/esd-diode-clamp-cv/records/20261221-194457-1363542.md` (the `ss` points at 27 and 125 °C) and `sim/esd-diode-clamp-cv/records/20261221-195609-d1d3a61.md` (the `fs` points at −40 and 27 °C) re-run those process × temperature groups from the same testbench, so all 45 points carry a measurement. All eight of the superseded record's probes read identically at every shared corner, and the six nd2ps probes equal `20260819-053140-72b44e8` wherever the grid record returned (`python3 sim/compare_records.py esd-diode-clamp-cv 20260819-053140-72b44e8 20261221-183056-1363542`, zero delta). At the binding corner `ss_125c_2.97v`, where every window probe is at its maximum over the 45 measured points, the two legs sum to **0.609 / 1.219 / 1.833 pF** with the pad at `vdd_val` (at 668 µm: `cap_f334_opv` 752.008 fF + `cap_pd2nw_f334_padopv` 1081.484 fF) and **0.693 / 1.387 / 2.086 pF** with the pad at 3.3 V (`cap_pd2nw_f334_padnom` 1345.568 fF is 1.244× the pad-at-`vdd_val` reading: at the 2.97 V corner that bias forward-biases the VDD-side junction by 0.33 V, so §10.5a's "own worst case" is not the worst case). **Three findings.** (a) The folded geometry reads **17.3 % above the stripe convention** §9.4 used (249.919 against 213.137 fF at 222 µm), and the 668 µm point is now simulated — 752.008 fF against §9.4's 640.0 fF extrapolation. (b) With §10.3's VSS-only tile metal plus the assembly's routing increment as a lower bound, the pad totals **0.686 / 1.327 / 1.971 pF** (`OUTP`) with the pad at `vdd_val` — 66–67 %, 34–35 % and 1.5 % headroom — and **0.770 / 1.495 / 2.223 pF** with the pad at 3.3 V: the last **exceeds the 2 pF budget by 11 %**, and its two junctions alone (2.086 pF) are already over. (c) The metal is a lower bound, not a measurement of a two-leg pad: the VDD-side array's own metal at window size is drawn nowhere. **Not established**: whether two window-sized arrays fit the 350 µm slot at all, the window-sized two-leg metal, and the DC current the forward bias drives through the leg (#848). No limit, clamp or decision record changes, and the drawn 20-finger pad's 0.164 pF total (row above) stands. The exceedance is filed for the operator as design finding #859 — narrowing the window, sizing the legs differently or changing the clamp topology is a DR-0011 question — and DR-0015's statement that the HBM sizing is "already measured against the >=2 pF capacitance budget across the full window" rests on the single-leg figures and now needs a correction record. |
| VDD-side pad clamp **return** (issue #210's `diode_pd2nw_06v0` leg: anode on the pad, cathode on this block's own VDD ring) while a **powered sink** holds the pads up through 50 Ω/leg and this block's own rail is off, at 0 V, open, part-raised or driving; and **standby with the two rails skewed** (issues #848, #894, #893) | **Measured over the full 45-point grid on the current extraction. Inside the power-sequencing contract (DR-0027, Proposed) standby rests within 0.52 mV of the sink rail on 20.6 µA into the ring; a powered sink with the block's rail at 0 V puts 72.1–102.3 mA per lane into it. Reported and ungraded — no DR-0013 row covers any of these states** | [`sim/pad-clamp-sink-powered/records/20261224-022738-3a5c979.md`](../sim/pad-clamp-sink-powered/records/20261224-022738-3a5c979.md), superseding [`sim/pad-clamp-sink-powered/records/20261222-134452-bd7da55.md`](../sim/pad-clamp-sink-powered/records/20261222-134452-bd7da55.md), which superseded [`sim/pad-clamp-sink-powered/records/20261221-171645-098b891.md`](../sim/pad-clamp-sink-powered/records/20261221-171645-098b891.md) | Where the VDD-side clamp returns had been judged on DRC, LVS, supply ERC and capacitance only. `sim/pad-clamp-sink-powered` instantiates the extracted `gf180_tmds_pad_ring_assembly` directly, so the bench drives the assembly's own VDD ring — the `cml_driver` wrapper the post-layout eye benches go through holds it at the core rail, which is why they cannot see this — with each pad pulled up through 50 Ω to the sink's rail, a different supply in a different device. **The contract (DR-0027, Proposed).** Whether the block must tolerate a powered sink with its own rail down was the operator ruling issue #893 carried. It was ruled for a sequencing contract on 2026-12-23, and this record is that contract's evidence. Supported standby is this block's rail present with the bias off. A powered sink is not on the pads while the rail is below 2.97 V unless the integration isolates the outputs; on start-up the block rail comes first, the sink second and `IBIAS` last, and shut-down is the reverse. `AVCC` may sit at most 0.495 V above the block's rail, the most two in-spec rails differ by (DVI 1.0 Table 4-2's 3.3 V ± 5 % against DR-0013's −10 %). DVI 1.0 section 2.4's supply-removed reading is therefore not supported. **What #893 added.** The record re-runs the thirteen copies of the record it supersedes, unchanged, beside eleven more: four standby copies with the sink fixed at 3.135, 3.30, 3.465 and 3.63 V against the block rail on the supply axis, and seven with the block rail at eighths of its supply and the sink at the full supply — 24 copies of the assembly per deck. The whole grid ran as one `repo-script` job on the Spot batch fleet (`sim/run_spot_campaign.py`, job `rs-20261224T020900Z-3a5c9790-s00`), ngspice-47 and `gf180mcuD` @ open_pdks `f6eeac7d…` from the job image, **45 of 45 points returned**, from a clean tree at `3a5c9790`. `python3 sim/compare_records.py pad-clamp-sink-powered 20261222-134452-bd7da55 20261224-022738-3a5c979` compares all 30 shared readings over 45 of 45 corners: 13 columns are bit-identical (the 0 V-rail drops and current, the open-rail readings and most ring currents) and no verdict changed; the open ring's floating voltage, a node with no DC path, moved by at most 88 µV and still reads within 0.37 mV of the sink rail; every other reading moved by at most 0.096 %. So the driving-state readings stand as the superseded row gave them: with the rails equal the clamp adds nothing visible (within 18 pA of zero ring current with either pad high; the high pad 15 nV to 5.33 mV below the sink, which is off-device and junction leakage through 50 Ω at 125 °C, not the clamp), and under a 3.63 V sink against a 2.97 V block rail the high pad sits 24.93 mV (`OUTN`) / 24.92 mV (`OUTP`) below the sink and puts 0.481 mA into the ring (10.0 µA under 3.465 V). **Standby, bias off, sink above the block rail** — each pad below `AVCC`, then the lane current into the ring; worst of the grid, all at 125 °C: rails tracking, 0.41 µV and ±33 fA; +0.165 V, 0.45 µV and 1.6 nA; +0.33 V, 5.2 µV and 0.19 µA; **+0.495 V, the permitted bound, 0.51 mV and 20.6 µA**, 0.3 % of the 7.2 mA the lane's 40 anode contacts allow at 125 °C; +0.66 V, outside the bound, 24.4 mV and 0.98 mA. At 27 °C the +0.495 V current is 12–16 nA. With the sink below the block rail the clamp is reverse-biased: 0.41 µV, and 34 pA out of the ring. DVI 1.0 Table 4-3's `AVCC ± 10 mV` standby figure is met at every point up to +0.495 V and not at +0.66 V; that figure is not a ratified row here (DR-0023 row 13 proposes it). **Start-up and shut-down in which the sink leads**, read as nine quasi-static operating points at eighths of the block rail with the sink up and the bias off: the lane puts 72.1–102.3 mA into the ring at 0 V, 19.1–38.0 mA at half, 6.46–22.3 mA at five eighths (40 of 45 points above the contact allowance), 0.62 µA–7.34 mA at three quarters and at most 6.5 µA at seven eighths, and each pad rises from 1.80–2.56 V below the sink rail to within 0.16 mV of it. **Consequence of breaking the contract.** With the block's rail at 0 V and a powered sink, each pad sits 1.80–2.56 V below the sink rail and the lane puts **72.1–102.3 mA into the rail**, 10.0–14.2 times the 7.2 mA contact allowance (90.56 mA, 12.6 times, at `ff_125c_3.30v`, the point issue #893 reported; each pad's current is its drop over 50 Ω). With the rail open, no DC current can flow and the ring floats to within 0.37 mV of the sink rail, so whatever else is on that rail is powered from the receiver through the signal pads; nothing else is in this extraction. **What this record is not:** no limit is graded — its two checks are sanity bands on the 0 V and quarter-supply rail currents (1–200 mA) that catch a dead probe — and no ratified row exists for a standby or unpowered state (#843 proposes one). Not measured: a sink whose own rail is at 0 V with its terminations on the pads, skews between +0.495 V and +0.66 V, a ramp, more than one lane, and the cathode-side contact, ring metal and junction limits; DR-0027 lists them. No package, bond wire or HBM/CDM event is modelled (the DR-0015 row below), and nothing here is an AC result. |
| HBM ≥ 2 kV / CDM ≥ 500 V ESD qualification | **Not evidenced — design-margin estimate only, explicitly not a qualification. Accepted as a permanent pre-silicon limitation (DR-0015); does not block T1/bronze** | `design/esd-capacitance-budget.md` §2; [`spec/decisions/0015-esd-hbm-cdm-qualification-tracking.md`](../spec/decisions/0015-esd-hbm-cdm-qualification-tracking.md) | No PDK source (SPICE models or DRC deck) characterizes ESD failure current density, breakdown voltage, or snapback/trigger behavior for any device family in gf180mcu (§2a of that document). The HBM sizing figures (222/444/667 µm clamp widths) are order-of-magnitude estimates from general ESD-design literature, explicitly marked as not PDK-sourced. CDM is reported as "the source is silent" — no CDM-driven width number exists. This repo has no tester and no fabricated parts (`measurements/` stays empty by design, per CLAUDE.md); real ESD qualification cannot happen until silicon exists. DR-0015 (issue #145) resolves the tracker disposition this row previously left open: the design-margin estimate above is accepted evidence, the row does **not** block this block's T1/bronze tier, and the requirement itself (HBM >= 2 kV / CDM >= 500 V) stays ratified and unrelaxed. Re-opens only on real silicon/ESD-tester data or a PDK-sourced ESD electrical dataset. |

### Harness/machinery self-verification (not a spec-row claim)

| Sub-claim | Verdict | Evidence record | Notes |
|---|---|---|---|
| Analog sim harness transient/rate-axis machinery, at both #1 operating points | **PASS** | [`sim/smoke-cml-pair/records/20260808-032312-430859a.md`](../sim/smoke-cml-pair/records/20260808-032312-430859a.md) | Full PVT × both rates (90 points), on a bare 3.3 V NMOS differential pair with the DR-0002 load topology — explicitly **not** a CML driver design deliverable (`sim/README.md`'s own framing). This record's own **Claim** field states "None — harness self-verification"; it is listed here for completeness (it is the first evidence this repo produced) but substantiates no spec row on its own. Taken against a dirty working tree, so it is not citable as a clean-tree result even for its own harness-proof purpose. |

## 2. Digital partition

This section indexes the `tmds_encoder` synthesis/P&R/STA/verification
pipeline under `flow/tmds_encoder/` and `verification/tmds_encoder/` against
DR-0003 (`spec/tmds-tx.md`'s digital encoder/serializer row) and against the
`klayout-tools/docs/design-evidence-tiers.md` T1 checklist items each result
addresses. Every result below is now a local PASS, except that row 6 is
qualified: it maps to klt T1 item 7 (digital), which `signoff/signoff.json`
grades `unmet` / `no_evidence` (see row 6). Item 5 (LVS) was a
**disclosed FAIL** until issue #142 and its row records what changed and
why, rather than quietly flipping. Per CLAUDE.md's "Verification is the
product" and this document's own coverage-honesty convention, each row also
states the *scope* of what it verifies, not just its verdict.

| # | Item | Verdict | Evidence record | Notes |
|---|---|---|---|---|
| 1 | RTL-level functional verification (three-leg plan: exhaustive golden-model equivalence, invariants, negative control) | **PASS** | [`verification/tmds_encoder/`](../verification/tmds_encoder/), convention documented in [`verification/README.md`](../verification/README.md) | Cold-start re-run (`pip install -r requirements.txt && python3 runner.py`) reproduces cleanly: real DUT passes, negative-control DUT correctly fails, per issue #65's 2026-08-15 T1 re-read (item 9, "fresh cold-start re-run ... reproduces cleanly"). This bench uses its own convention (`verification/README.md`), distinct from `sim/`'s analog evidence-record format, so it is cited by directory + convention doc rather than a single dated record file. |
| 2 | Synthesis (gate-level netlist) | **PASS** | [`flow/tmds_encoder/records/20260816-033153-e2d0580.md`](../flow/tmds_encoder/records/20260816-033153-e2d0580.md) | 266 cell instances (17 sequential, 249 combinational), 0 unmapped cells, `gf180mcu_fd_sc_mcu9t5v0` library at `tt_025C_3v30` (DR-0003's synthesized-domain corner). Area-oriented mapping only — no `.sdc`/clock-period constraint applied at this stage, every cell drive strength 1; this matters for reading the STA result below. |
| 3 | Place & route (block-level digital layout exists) | **PASS** | [`flow/tmds_encoder/records/20260816-063442-def7827.md`](../flow/tmds_encoder/records/20260816-063442-def7827.md) | `layout/gds/tmds_encoder.gds`, 266 instances placed and routed (11184 µm total wire length, 1684 vias), 35% target / 36.1% effective utilization. No CTS, no SDC — scope disclosed in the record itself. |
| 4 | DRC | **PASS** | same record (`layout/drc_reports/tmds_encoder.drc.json`) | `status: clean`, 0 violations. Historical note: an earlier read of this row reported a disclosed FAIL (188 violations, all rule `mim.space.1`, a Metal4-to-Metal4 spacing check the curated gf180mcu deck could not distinguish from a real MiM capacitor's bottom plate on a design with zero capacitor devices — filed generically upstream as [klayout-tools#1033](https://github.com/2AMLogic/klayout-tools/issues/1033)); that finding no longer reproduces as of the DRC report regenerated by PR #133 (issue #127), and upstream #1033 was closed 2026-08-16, three days before that regeneration. |
| 5 | LVS | **PASS** | same record (`layout/lvs_reports/tmds_encoder.lvs.json`), negative controls `layout/lvs_reports/tmds_encoder_negctl.lvs.json` and `layout/lvs_reports/tmds_encoder_shorted.lvs.json` | `status: match`, **0 mismatches**; nets `{layout: 384, reference: 384}`, pins `{layout: 25, reference: 25}`. **This row was a disclosed FAIL (18 topology mismatches) until issue #142.** The cause was never a layout defect: the reference netlist was derived from the *pre*-P&R synthesized netlist, which by construction contains none of the 17 cell types place-and-route inserts (`FILL_1/2/4/8/16/32/64`, `FILLTIE`, `ENDCAP`, CTS's `CLKBUF_12/16` and `CLKINV_2`, hold-repair's `DLYC_1`/`INV_3`/`INV_4`, and setup-repair's resized `OAI21_2`/`OAI31_2`), so each appeared as a layout-only type, plus one top-level rollup. The reference is now derived from the post-P&R netlist (`flow/gen_pnr_netlist.py` -> `tmds_encoder.pnr.v` -> `gen_tmds_encoder_ref.py --from-pnr`), read out of the same committed routed DEF the GDS was streamed from. No layout, netlist or P&R setting changed — only what the layout is graded against. **Scope of the claim, stated rather than inflated**: this verifies the DEF -> GDS -> extraction path preserved connectivity (a step with two real, found-and-fixed DBU defects in its history), *not* that P&R preserved the synthesized netlist's intent — that is item 6's SDF-back-annotated re-simulation and `flow/sta_tmds_encoder.py`'s `assert_def_matches_netlist`. **Two negative controls, kept side by side (issue #146)**: `tmds_encoder_negctl` compares the same unchanged layout netlist against a reference carrying one deliberate fault (`ctrl[0]` merged into `data[3]`) and correctly reports `status: mismatch`, 3 error-severity findings — but breaks the *reference*, not the layout, so it never runs `klt extract --abstract-cells`. `tmds_encoder_shorted` is the layout-side twin every other cell in this repo ships: a real Metal4 bridge shorting the same `ctrl[0]`/`data[3]` pair, drawn into the GDS by `layout/scripts/gen_tmds_encoder_shorted.py` (geometry derived from the routed DEF's own `PINS` block, not hardcoded) and extracted for real — `status: mismatch`, 2 error-severity findings (`net.merged`, `topology`). Restoring this twin was blocked on [klayout-tools#1366](https://github.com/2AMLogic/klayout-tools/issues/1366) (a `klt` 0.3.0 regression that mis-bound abstracted-cell pins on this design badly enough that a layout-side control built on top of it could not be trusted), now fixed upstream (PR #1374); the fixed build was re-verified to reproduce the previously-committed 0.2.0-era extraction byte-for-byte before either the intact `match` above or the new `_shorted` `mismatch` was trusted — see `layout/README.md`'s `tmds_encoder` section. |
| 6 | Post-layout verification (SDF-back-annotated gate-level re-simulation) | **PASS, scope-limited** | [`flow/tmds_encoder/records/20260816-080228-185a5d3.md`](../flow/tmds_encoder/records/20260816-080228-185a5d3.md) (SDF extraction), [`flow/tmds_encoder/records/20260816-080524-185a5d3.md`](../flow/tmds_encoder/records/20260816-080524-185a5d3.md) (re-simulation) | The unmodified `verification/tmds_encoder/test_tmds_encoder.py` bench, run against the SDF-annotated post-route netlist: 3/3 tests PASS. SDF extracted at a single corner (`tt_025C_3v30`, OpenRCX), no PVT sweep, no CTS/SDC. No formal setup/hold timing-closure verdict is made at this stage — that is local rows 7/8 below. **Qualification against the graded record**: this local row 6 corresponds to klt T1 item 7 (post-layout verification), digital, which `signoff/signoff.json` grades `unmet` / `no_evidence`. The local numbering predates the klt T1 scheme (local rows 7/8, setup/hold STA, correspond to klt item 5, corner verification, digital `met`). The local PASS above is the repo's own `flow/gate_level_sim_tmds_encoder.py` `$sdf_annotate` run, which is not a `klt` envelope; the `klt functional-verification` path with `options.sdf` aborts `vvp` (`NULL handle passed to vpi_scan`, [klayout-tools#3740](https://github.com/2AMLogic/klayout-tools/issues/3740), closed upstream; not re-tested on the pinned `klayout-tools==0.8.0`), and the missing item 7 evidence is tracked in [#228](https://github.com/2AMLogic/gf180-tmds-tx/issues/228). The local result is qualified here, not downgraded. |
| 7 | Static timing analysis — setup, 720p60 target (74.25 MHz) | **PASS** | [`flow/tmds_encoder/records/20260817-110611-37e197a.md`](../flow/tmds_encoder/records/20260817-110611-37e197a.md) | Setup **met at all 5** 3.3 V liberty corners (`tt_025C_3v30`, `ss_125C_3v00`, `ss_n40C_3v00`, `ff_125C_3v60`, `ff_n40C_3v60`). Measured Fmax: **75.83 MHz worst-corner** (`ss_125C_3v00`), 148.96 MHz typical. Setup at the 480p fallback (27.000 MHz) also PASSes at all 5 corners. **Supersedes** the earlier pre-timing-driven-synthesis/pre-CTS record ([`20260816-172539-930e864.md`](../flow/tmds_encoder/records/20260816-172539-930e864.md)), which reported setup FAIL at 4/5 corners and 22.70 MHz worst-corner Fmax against an unconstrained, CTS-free netlist — that gap is now closed by issue #100's timing-driven-synthesis/CTS/timing-repair machinery combined with issue #115's DR-0009 four-stage pipeline restructuring (S1 popcount/threshold, S2 parallel-prefix transition-minimized word, S3 accumulator-independent DC-balance candidates, S4 decision + accumulator recurrence). The worst-corner margin is narrow (+0.2799 ns, 2.1 % of the 13.4680 ns period, at `ss_125C_3v00`) — closed, not closed with headroom. |
| 8 | Static timing analysis — hold, all corners, both targets | **PASS** | same record | Hold met at every one of the 5 corners, at both the 720p60 and 480p targets (hold is clock-period-independent, so both targets give the same answer). Worst hold margin +0.2703 ns (`ff_n40C_3v60`). |

**What this means.** The digital partition's RTL-level functional
verification, synthesis, layout existence, DRC, post-layout gate-level
re-simulation, and setup/hold timing closure at the 720p60 target are local
PASSes (items 1–4, 6–8 above; row 6 is scope-limited and graded
`no_evidence` against klt T1 item 7, see its qualification). **LVS (item 5) is now a PASS too**: its 18
mismatches were an artifact of grading a routed layout against a pre-P&R
reference netlist that could not contain P&R-inserted cells
(fill/tap/endcap/CTS buffers/hold-repair/resized gates), and issue #142
closed it by deriving the reference from the post-P&R netlist read out of
the committed routed DEF instead. Read that row for what the resulting
`status: match` does and does not establish — it verifies the DEF -> GDS ->
extraction path, not P&R's fidelity to synthesis, which item 6 covers. It
ships with a negative control that correctly fails. DRC's
earlier disclosed FAIL (188 `mim.space.1` violations, a deck-level
klayout-tools false-positive — [#1033](https://github.com/2AMLogic/klayout-tools/issues/1033))
no longer reproduces against the current evidence record; that upstream
issue was closed 2026-08-16. Timing closure
was achieved by issue #100's timing-driven-synthesis/CTS/timing-repair
machinery plus issue #115's DR-0009 four-stage pipeline; this rollup's job
is to report the current, disclosed state, not to re-derive it. Per
CLAUDE.md's "720p60 is the target" scope discipline, this closes what was
previously the single most load-bearing fact in this section — 720p60
setup timing is now met at every corner — though the worst-corner margin
(2.1 % of the period) is narrow, not comfortable.

## 3. What is not yet covered (named explicitly)

Per the coverage-honesty requirement this document exists to meet, the
following gaps are stated by name rather than left as silent omissions:

1. **PVT matrix — now ratified.** `sim/README.md`'s own working PVT matrix
   (−40/27/125 °C, ±10 % supply tolerance, the 5 classic MOS process
   corners plus `res_ff`/`res_ss`/`bjt_ff`/`bjt_ss` for resistor/BJT-
   dependent claims, both bit-rate targets) is **ratified**:
   [`spec/decisions/0013-operating-conditions.md`](../spec/decisions/0013-operating-conditions.md)
   (**Accepted**, 2026-08-18) ratifies the existing working-default matrix
   verbatim and unchanged — a tightening/formalizing move, not a new
   requirement, so no existing evidence in §1 above is invalidated or needs
   re-running. Issue #9 (closed, merged via PR #122) is the issue that
   originally opened this question; DR-0013 is its resolution, landed under
   a renumbered decision-record slot (see that record's own "Numbering
   note"). Every PASS verdict in §1 above is now graded against a
   spec-derived requirement, not a working default. The PDK-variant
   discrepancy this item previously flagged (`sim/` pinned `gf180mcuD`,
   `layout/` produced against `gf180mcuC`) is likewise resolved: DR-0010
   (Accepted) ratifies `gf180mcuD`, and every `layout/` artifact has since
   been regenerated and re-signed off against it (#127, closed) — per
   DR-0010's own survey, no numeric result recorded in this repository
   changes value as a result. DR-0013 also ratifies an 11-row
   verifiable-spec-row table (its own §3); at ratification time two of
   those rows were genuine open gaps: row 6 (combined swing+jitter
   eye-mask criterion) had no testbench yet, and row 11 (ESD HBM/CDM
   qualification) is not yet independently simulated — and per §1's
   DR-0005 table, structurally cannot be, pre-silicon. Row 10
   (pad-capacitance budget, ≤ 2 pF) was listed here as a third gap,
   **FAILing at ~4× over budget** against a realistic 25×25 µm bond pad;
   **that is no longer the state** — the figure behind it was a
   units-label bug, and a real drawn pad now measures 0.225–0.652 pF
   against the 2 pF budget (§1's DR-0005 table above,
   `design/esd-capacitance-budget.md` §9). Row 10 is closed at cell
   level, and since issue #143 also at block level, at DR-0011's ratified
   350 µm pad pitch (0.247–0.836 pF, `design/esd-capacitance-budget.md`
   §10, §1's block-level DR-0005 row above); what remains for it is
   adopting that geometry in the block assembly itself, item 4 below.
   Both window figures count the VSS-side clamp leg alone; measured with
   both legs as drawn finger arrays (issue #850, §1's two-leg window row,
   `design/esd-capacitance-budget.md` §10.5b) the window fits to 444 µm of
   clamp per leg and its 668 µm end does not.
   **Row 6 is likewise no longer a gap**: `sim/cml-driver-eye-mask/records/
   20260825-040412-4b0c9f6.md` (issue #144) grades it directly and
   **PASSes** across the full PVT matrix, both rates, 0/1/2 pF pad cap —
   see §1's new DR-0013 row 6 subsection above and item 5 below. **A
   post-layout (full parasitic-RC extracted) re-run against the
   driver+pad-ring+ESD assembly now exists too**:
   `sim/cml-driver-eye-mask/records/20260905-222646-a2b1051.md` (issue
   #160) — same PASS verdict, worst-case margin still >= 4x the 0.2 V
   floor (see §1's new "post-layout (extracted) corroboration"
   subsection). **Row 11 remains the one open gap** of the original two,
   tracked as issue #145.
   They were previously listed here as tracked by Epic #17's own T1
   checklist item 5; #17 closed COMPLETED on 2026-08-21, so that pointer no
   longer resolves to anything open and has been replaced by the two live
   issues — row 6's (#144) now resolved by this update, row 11's (#145)
   still open.
2. **Post-layout re-simulation — device-level done, parasitic RC not.**
   The DR-0002 rows in §1 now carry a **Netlist provenance: extracted**
   record as well as the schematic one
   ([`20260815-072956-34e5253`](../sim/cml-driver-eye/records/20260815-072956-34e5253.md),
   issue #34, on the layout landed by issue #22), so "no post-layout
   evidence at all" is no longer the gap. **The remaining gap is narrower
   and must not be read as closed**: that extraction is
   *schematic-equivalent* — devices, their drawn geometry, and connectivity
   — with **no interconnect parasitic R/C**, because
   `klt extract --parasitics` was not used. Nothing recorded in this repo
   yet bounds intra-cell metal resistance or wiring/coupling capacitance,
   and the +14 fF of extra output-node junction capacitance the device-level
   run does show (§1) is a lower bound on the post-layout capacitance story,
   not the whole of it. Two further scope limits are equally unclosed by
   that record: it covers **the core driver cell only** — no pad, no ESD
   clamp, no package, no board. The layout-vs-simulation PDK-variant
   question (item 1 above) is now resolved (DR-0010, `layout/` regenerated
   against `gf180mcuD`). The driver-plus-pad/ESD assembled cell itself now
   exists:
   [`layout/gds/gf180_tmds_pad_ring_assembly.gds`](../layout/gds/gf180_tmds_pad_ring_assembly.gds)
   (#86, landed 2026-08-19) integrates the driver core cell with two
   diode-clamped bond pads and DR-0011's pad-ring/ESD structure, and is
   itself DRC-clean (0 violations) and LVS-matched (`status: match`, 2
   warning-only findings) — so "no pad/ESD post-layout evidence because the
   cell doesn't exist yet" is no longer the gap. **Electrical/PVT
   simulation of the assembled cell has now landed for the full mandated
   `mos` corner-set (issues #154 and #161)** —
   [`sim/cml-driver-eye/records/20260905-193624-231b75c.md`](../sim/cml-driver-eye/records/20260905-193624-231b75c.md) (`tt`),
   [`sim/cml-driver-eye/records/20260905-213837-a2b1051.md`](../sim/cml-driver-eye/records/20260905-213837-a2b1051.md) (`ff`),
   [`sim/cml-driver-eye/records/20260905-222410-a2b1051.md`](../sim/cml-driver-eye/records/20260905-222410-a2b1051.md) (`ss`),
   [`sim/cml-driver-eye/records/20260905-225202-a2b1051.md`](../sim/cml-driver-eye/records/20260905-225202-a2b1051.md) (`fs`), and
   [`sim/cml-driver-eye/records/20260905-232931-a2b1051.md`](../sim/cml-driver-eye/records/20260905-232931-a2b1051.md) (`sf`)
   (§1's new "block-level (assembly, extracted-with-parasitics)
   corroboration" subsection above), extracted **with** interconnect
   parasitic R/C (`klt extract --parasitics`), closing both this item's
   "no electrical/PVT simulation" gap and the parasitic-RC gap, for the
   assembled block, across all 5 `mos` corners × both rates — 90 of 90
   points, all PASS. **What remains outstanding**: a parasitic-RC re-run of
   the *bare* driver core cell in isolation (as opposed to the assembly)
   remains separately unaddressed, though the assembly record set now
   covers a strict superset of that cell's own circuitry.
3. **Monte Carlo evidence — landed for the driver's swing/common mode;
   nothing else carries a distribution claim.** This item previously stated
   that *"no record in `sim/` today carries a **Statistical convention**
   field with a seed, sample count, and a deterministic negative control"*
   and that issue #23 *"has not landed as of this document"*. **Both were
   false**, and had been since 2026-08-15:
   [`sim/cml-driver-mismatch/records/20260815-044555-9e8a33a.md`](../sim/cml-driver-mismatch/records/20260815-044555-9e8a33a.md)
   (issue #23, closed COMPLETED 2026-08-15) carries exactly that field —
   base seed `20260814` with a per-sample derivation, N = 30 samples × 5
   process corners, and a deterministic negative control that correctly
   FAILs — and it is now indexed in §1 above under DR-0002, where it
   belongs. The T1 ladder's Monte Carlo item asks for mismatch evidence
   *combined with* (not replacing) the process-corner sweep for the driver's
   swing/common mode; that is what the two records together are, and that
   item is **met**. Lint step 7 (`sim/check_record_citations.py`) now fails
   the build if any tracked `sim/*/records/*.md` is missing from this
   document, so this particular class of omission cannot recur silently.

   **What is still not covered statistically** — the genuine remainder of
   this item, as distinct from the stale claim above: every *other* verdict
   in §1 and §2 is a corner-matrix claim (`Statistical convention: N/A`),
   not a distribution claim. There is no Monte Carlo evidence for jitter,
   device stress, tail current, the ESD clamp's capacitance, or anything in
   the digital partition; the mismatch run is schematic-level, with no
   extracted-netlist Monte Carlo counterpart; and it holds temperature and
   supply at nominal (see §1's own statement of that record's limits). No
   yield or parts-per-million claim is made anywhere in this repository, and
   none of the above is required by the T1 ladder — they are named here so
   the coverage boundary is explicit rather than inferred from the single
   PASS in §1.
4. **Pad-ring integration of the budget-passing pad geometry — measured,
   and now landed in the block assembly (issue #149).** This item
   previously read "not done", and named two distinct gaps: (a) no
   capacitance-budget number had ever been measured against a block-level
   pad ring carrying production-sized pads, and (b) whether
   `gf180_tmds_pad_v2`'s 25×25 µm pad can be tiled at DR-0011's ratified
   350 µm pitch with ring continuity intact was **unchecked**. Issue #143
   closed both, by drawing rather than estimating — see §1's block-level
   DR-0005 (fit-study) row and
   [`design/esd-capacitance-budget.md` §10](../design/esd-capacitance-budget.md):
   the production geometry fits at pitch (DRC-clean at every clamp size in
   §2b's HBM window, ring continuity confirmed mechanically by
   `klt components`), it needs a row fold above ~125 clamp fingers and a
   ~5 µm higher pad placement, and it measures 0.247–0.836 pF against the
   2 pF budget.

   **What remained open, and how it closed.** Issue #143's measurement was
   taken against dedicated fit-study tiles (`layout/gds/pad_pitch_fit_*.gds`,
   `layout/scripts/pad_pitch_fit_study.py`), not against the block assembly
   this design would tape out.
   [`layout/gds/gf180_tmds_pad_ring_assembly.gds`](../layout/gds/gf180_tmds_pad_ring_assembly.gds)
   (#86) carried `gen_pad_diode_draft.py`'s 2×2 µm pad opening, which
   `layout/README.md` used to call "DRC-legal but not a production
   wire-bond target". Adopting the production geometry there was **#149**,
   blocked for a time on the tool rather than the design: under `klt`
   `0.3.0+g634e074ff484` (KLayout 0.30.10) that cell's committed `klt lvs`
   `status: match` stopped reproducing at all — 40 of 40 fresh runs
   returned `mismatch` carrying `device.combine_incomplete`, against the
   *unchanged, committed* GDS, with `klt lvs --rerun --check` confirming
   every input hash still `[OK]`. Landing a redraw under that condition
   would have meant committing an LVS pair whose intact half and whose
   `_shorted` negative control both said `mismatch` — a defeated control,
   exactly what `layout/scripts/check_lvs_signoff.py`
   (§ "Every LVS signoff is a pair") exists to catch. Filed generically
   under CLAUDE.md's friction protocol as
   [klayout-tools#1370](https://github.com/2AMLogic/klayout-tools/issues/1370),
   **resolved** by the merged
   [klayout-tools#1380](https://github.com/2AMLogic/klayout-tools/pull/1380).
   With the fix in hand, `gen_pad_ring_assembly.py` was redrawn on the
   production 25×25 µm pad / 20-finger clamp geometry: `klt drc`
   `status: clean` (0 violations, both the assembly and its `_shorted`
   twin), `klt lvs` `status: match` (assembly) / `status: mismatch`, 5
   error-severity findings (`_shorted` twin, correctly failing), 15/15
   repeated `klt lvs` runs against the intact assembly agreeing `match` (no
   flakiness observed under the fixed build). See §1's new "landed block
   assembly" DR-0005 row and
   [`design/esd-capacitance-budget.md` §10.5](../design/esd-capacitance-budget.md)
   for the integrated (driver-included) capacitance measurement: **0.094 pF
   (`OUTP`) / 0.075 pF (`OUTN`)**, 95–96% headroom against the 2 pF budget at
   the as-drawn 20-finger clamp size. Full evidence in `layout/README.md`'s
   `gf180_tmds_pad_ring_assembly` section, including the historical record
   of the now-resolved regression.
5. **Eye-mask criterion (DR-0013 row 6) — now evidenced.** Item 1 above
   previously named this as one of DR-0013's two live gaps; it no longer
   is. `sim/cml-driver-eye-mask/records/20260825-040412-4b0c9f6.md`
   (issue #144) drives a genuine PRBS7 pattern, builds the eye by tiling
   each UI into phase bins and scanning every 0.75 UI window position for
   the worst-case vertical opening, and grades it directly against row 6's
   own wording (height >= 200 mV AND width >= 0.75 UI, simultaneously, no
   fixed sampling instant assumed): **PASS**, full PVT matrix, both rates,
   0/1/2 pF pad cap, worst-case margin 0.871 V (>= 4x the 0.2 V floor).
   See §1's new "DR-0013 row 6" subsection above for the full table and
   this record's own stated coverage limits. **A post-layout (full
   parasitic-RC extracted) re-run against the driver+pad-ring+ESD assembly
   now exists too** (issue #160):
   `sim/cml-driver-eye-mask/records/20260905-222646-a2b1051.md` — same
   PASS verdict, same 90-point PVT × rate × pad-cap grid, worst-case margin
   0.859 V (still >= 4.29x the 0.2 V floor); see §1's new "post-layout
   (extracted) corroboration" subsection for the full delta. **Since
   issue #841 the margin is the opening shared by every bin of the
   window, not the smallest per-bin height.** The schematic grid was
   re-measured with the corrected expression as two `klt sim` envelopes,
   one per rate, and reads the same 0.871 V worst case (§1's "measure
   corrected" subsection); the post-layout 0.859 V is still the earlier
   expression's reading. **What this
   does not cover**: no Monte Carlo/mismatch eye-mask claim (the driver's
   Monte Carlo evidence, item 3 above, covers swing/common mode only, not a
   combined eye construction), and the post-layout record does not model
   package/board/bond-wire parasitics or an HBM/CDM ESD pulse event (same
   scope limit as `sim/cml-driver-eye`'s own assembly record above). Row 11
   (ESD HBM/CDM qualification) remains DR-0013's one other open gap,
   unaffected by this record, tracked as issue #145.
6. **DR-0003 final multiplexer — real-cell evidence now landed at all five
   process corners; both the `ss` (issue #169) and `sf` (issue #171)
   `vswing_m`/`vswing_s` FAILs are fixed and re-verified (issue #173).**
   Until issue #159, every `sim/cml-driver-eye*` record modelled
   the DR-0003 custom final 2:1 multiplexer's output as an ideal source
   (stated in each testbench's own header) — "the serializer/mux stage
   upstream of this driver has not itself been captured yet" was §1's own
   DR-0002 jitter-row caveat. That gap is now measured: at the nominal `tt`
   process corner,
   [`sim/tmds-final-mux-eye/records/20260905-220011-6434eba.md`](../sim/tmds-final-mux-eye/records/20260905-220011-6434eba.md)
   (this cell's own output against `design/cml-driver-sizing.md` §4.1/§4.2's
   targets) and
   [`sim/cml-driver-eye-realmux/records/20260905-223322-6434eba.md`](../sim/cml-driver-eye-realmux/records/20260905-223322-6434eba.md)
   (the driver's own DR-0002 rows, re-measured with the real mux) both
   **PASS**. Issue #163 then closed the disclosed process-corner gap,
   landing the remaining four corners across four more record pairs:
   [`ss`](../sim/tmds-final-mux-eye/records/20260906-011450-6a24db4.md) /
   [`ss` driver-side](../sim/cml-driver-eye-realmux/records/20260906-020818-6a24db4.md),
   [`ff`](../sim/tmds-final-mux-eye/records/20260906-051639-cef4040.md) /
   [`ff` driver-side](../sim/cml-driver-eye-realmux/records/20260906-051647-cef4040.md),
   [`fs`](../sim/tmds-final-mux-eye/records/20260906-051904-cef4040.md) /
   [`fs` driver-side](../sim/cml-driver-eye-realmux/records/20260906-051904-cef4040.md),
   and
   [`sf`](../sim/tmds-final-mux-eye/records/20260906-052053-cef4040.md) /
   [`sf` driver-side](../sim/cml-driver-eye-realmux/records/20260906-052053-cef4040.md)
   — each sweeping the full temperature (−40/27/125 °C) × supply (±10 %) ×
   bit-rate matrix, **completing the mandated 90-point grid for both
   benches**.

   `ss` — the corner `design/tmds-final-mux-sizing.md` §4.2 and issue
   #163's own analysis had already flagged as the most plausible worst case
   for full current-steering commutation — **originally disclosed a
   genuine `vswing_m` FAIL at 2 of its 18 points**
   (`ss_-40c_2.97v_270mbps`: 0.799954 V, 46 µV under the 0.8 V floor;
   `ss_125c_2.97v_270mbps`: 0.798554 V, 1.446 mV under); `vswing_s` PASSed
   at both. `ff` and `fs` were clean 18/18 PASSes. `sf` **disclosed a worse
   shortfall**: `vswing_m` FAILs at 2 points (`sf_125c_2.97v_742p5mbps`:
   0.796899 V, 3.1 mV under; `sf_125c_2.97v_270mbps`: 0.790067 V, 9.9 mV
   under — the largest margin violation of the four), and at the worst
   point `vswing_s` also FAILs (0.793148 V, 6.85 mV under) — the first
   point where *both* stimulus copies fail together. Neither check was
   loosened to force a pass, per this repo's "agents do not relax the
   ratified spec to make results pass" rule; each was filed as its own
   decision-record-worthy finding — **issue #169** (`ss`) and **issue
   #171** (`sf`), the latter noting the two findings likely share a root
   cause (`design/tmds-final-mux-sizing.md` §3's self-biased reference not
   fully cancelling residual process-corner mobility/Vt shift) but manifest
   at opposite temperature extremes (`ss` cold, `sf` hot).

   **Issue #169 has since fixed the `ss` finding.** Root cause: exactly the
   residual §3 names — the resistor-ratio self-bias cancels the *resistor*
   sheet-rho process axis but not `nfet_03v3`'s own `ss`-corner
   mobility/Vt shift, and the shortfall showed up at the lowest-swing
   (2.97 V) supply extreme where there is the least headroom to begin
   with. Fix: `design/tmds_final_mux.sch`'s load resistors `RLP`/`RLN`
   widened `5.66 µm → 5.90 µm` (`r_length`, +4.24 %) — since `swing =
   I_tail * RL` and `I_tail` is set entirely by the `RC`/`RREF` self-bias
   loop (independent of `RL`), this raises `vswing_m` by very nearly the
   same +4.24 % at every corner. Re-verified against the **full `ss`-corner
   matrix**:
   [`sim/tmds-final-mux-eye/records/20260906-070531-94be115.md`](../sim/tmds-final-mux-eye/records/20260906-070531-94be115.md)
   is **18/18 PASS**, `vswing_m` now 0.830797–1.16330 V (previous low
   0.798554 V) — both previously-failing points now clear the floor by
   +30.8 mV / +32.0 mV. The companion driver-side bench was re-checked too:
   [`sim/cml-driver-eye-realmux/records/20260906-072026-94be115.md`](../sim/cml-driver-eye-realmux/records/20260906-072026-94be115.md)
   confirms **18/18 PASS unchanged** after the mux-side change. See
   `design/tmds-final-mux-sizing.md`'s new "Issue #169" subsection for the
   full root-cause/fix/verification writeup.

   **Issue #173 has since re-run `tt`/`ff`/`fs`/`sf` against that same
   fix and confirms `sf` is resolved too.** The `+4.24 %` scaling argument
   that fixed `ss` was a first-principles prediction, not a measurement,
   until this re-run: all four remaining corners —
   [`tt`](../sim/tmds-final-mux-eye/records/20260906-084639-fdb10c5.md) /
   [`tt` driver-side](../sim/cml-driver-eye-realmux/records/20260906-084909-fdb10c5.md),
   [`ff`](../sim/tmds-final-mux-eye/records/20260906-084713-fdb10c5.md) /
   [`ff` driver-side](../sim/cml-driver-eye-realmux/records/20260906-085007-fdb10c5.md),
   [`fs`](../sim/tmds-final-mux-eye/records/20260906-084753-fdb10c5.md) /
   [`fs` driver-side](../sim/cml-driver-eye-realmux/records/20260906-085134-fdb10c5.md),
   and
   [`sf`](../sim/tmds-final-mux-eye/records/20260906-084830-fdb10c5.md) /
   [`sf` driver-side](../sim/cml-driver-eye-realmux/records/20260906-085308-fdb10c5.md)
   — are now **18/18 PASS each** on the current (post-#169) geometry. At
   `sf`'s previously worst point (`sf_125c_2.97v_270mbps`), `vswing_m`
   measures **0.821563 V** (was 0.790067 V, a 9.9 mV FAIL — now +21.6 mV
   clear) and `vswing_s` measures **0.824519 V** (was 0.793148 V, a
   6.85 mV FAIL — now +24.5 mV clear); the prediction held, within
   measurement noise, at the corner it mattered most for. **Issue #171 is
   therefore resolved by the same fix as issue #169**, not by a separate
   change — both `tmds-final-mux-eye` and `cml-driver-eye-realmux` are now
   **90/90 PASS across the complete grid** against the netlist currently
   committed. The companion driver-side records at all four corners remain
   **18/18 PASS each** too — the marginal mux-output shortfall that used to
   exist at `ss`/`sf` never propagated into an observable DR-0002 spec-row
   violation at the driver's own output, at any process corner measured,
   before or after the fix. See §1's two updated subsections above for the
   full numbers.

   **Layout now exists and is DRC/LVS-signed-off (issue #177).**
   `layout/scripts/gen_tmds_final_mux.py` draws this cell against the sized
   schematic above (`mos_array`/`res_array` composition, mirroring
   `cml_driver_core`'s issue #22 generator pattern); `klt drc --deck
   gf180mcu` reports `status: clean` and `klt lvs` reports `status: match`
   against a hand-written reference netlist (`status: mismatch` for the
   required `_shorted` negative control) — see `layout/README.md`'s
   `## tmds_final_mux` section for the full signoff record.

   **What is not yet covered**: no Monte Carlo/mismatch claim on this cell
   (out of scope for a corner-matrix bench); **the post-layout
   re-simulation is now recorded at every DR-0013 process corner** —
   issue #846 paired `sim/tmds-final-mux-eye` and
   `sim/cml-driver-eye-realmux` against `layout/sim/tmds_output_stage_dut.spice`
   at `res_ff`/`res_ss`, `ss`, `sf`, `tt`, `ff` and `fs`, each on the full
   temperature/supply/rate matrix, the `tt` and `ff`/`fs` pairs in two
   temperature legs (§1's two issue-#846 subsections above; the campaign
   is complete). On the mux bench the swing clears the
   0.8 V floor on both DUTs at every point of those pairs, the lowest
   extracted reading being 0.821723 V at `sf`, 125 °C, 2.97 V, 270 Mbps
   (`sf`, not `ss`, is the lowest-swing MOS corner; the order at that point
   is `sf` 0.821723 V, `ss` 0.831008 V, `tt` 0.875910 V, `ff` 0.896833 V,
   `fs` 0.923281 V), and **one graded verdict changes at the
   driver output**: row 5 at the 2 pF pad load reads 0.20341 UI on the
   extracted leg against 0.197366 UI on the schematic at `ss`, 125 °C,
   2.97 V, 742.5 Mbps, over the Proposed 0.2 UI bound that #816 holds for
   an operator decision; at `sf` the same row reads 0.195819 UI, at `tt`
   0.187455 UI, at `fs` 0.180474 UI and at `ff` 0.178159 UI, all four
   passing, and no graded verdict changes at any `tt`, `ff` or `fs` point.
   Still open on this cell: no isolated
   clock-pair commutation sweep in isolation from the end-to-end
   measurement; and the 10:1→2:1 reduction stage upstream of this cell's
   `D0`/`D1` inputs is still modelled as an ideal source (the reduction
   stage's own real analog output — synthesized at 480p per DR-0014, custom
   at 720p60 — has not itself been captured). Both the `ss` (#169) and `sf`
   (#171) design-margin findings are now closed by the same `RLP`/`RLN`
   widening, independent of issue #163 (closed for the corner-completion
   slice of this work) and issue #173 (closed for the re-verification
   slice).

No other spec row beyond those listed in §1 has any recorded `sim/`
evidence at all. The encoder/serializer digital domain (DR-0003) is verified
by a separate `flow/tmds_encoder/records/` and `verification/tmds_encoder/`
evidence trail (cocotb, Yosys, OpenROAD — not the `sim/` analog harness §1
indexes); that trail is already folded into this rollup, as §2 above, rather
than left out of it. The PLL interface (§2 of `spec/tmds-tx.md`, DR-0004) is
a requirement levied on a sibling canary block and has no evidence to cite
here by design (DR-0001/CLAUDE.md scope discipline).

## 4. Links

- Ratified spec: [`spec/tmds-tx.md`](../spec/tmds-tx.md)
- Evidence-record convention: [`sim/README.md`](../sim/README.md)
- Driver sizing derivation (cites `sim/cml-driver-eye`):
  [`design/cml-driver-sizing.md`](../design/cml-driver-sizing.md)
- ESD/capacitance measurement study (cites `sim/esd-clamp-cv`):
  [`design/esd-capacitance-budget.md`](../design/esd-capacitance-budget.md)
- Post-layout DUT derivation and its stated limits (assembled block):
  [`layout/README.md`](../layout/README.md) § "Post-layout electrical/PVT
  simulation of this assembly", generated by
  `layout/scripts/gen_pad_ring_assembly_dut.py`
- Record-to-record delta tool used in §1: `sim/compare_records.py`
- Digital evidence-record convention: [`flow/README.md`](../flow/README.md)
- Digital verification convention (three-leg plan): [`verification/README.md`](../verification/README.md)
- Digital timing-closure follow-up (§2 items 7/8's disclosed setup FAIL): #100
- Coverage self-check for this document (lint step 7): `sim/check_record_citations.py`
- Gap to T1 sim-validated (bronze): originally Epic #17 (**closed COMPLETED
  2026-08-21**), continued by #142; the individually-dispatchable remainder
  was #145 (whether ESD HBM/CDM qualification is schedulable work or a
  permanent pre-silicon limitation, §1's DR-0005 table) — **resolved by
  DR-0015**: accepted as a permanent pre-silicon limitation, and this row
  does **not** block the T1/bronze tier. #149 (adopt the
  production pad geometry in the block assembly, §3 item 4 — the
  investigation that scoped it, #143, is closed) is also closed — the
  `klt lvs` regression that blocked it (klayout-tools#1370) was fixed
  upstream (klayout-tools#1380) and the production geometry landed. #146
  (restore a layout-side `_shorted` LVS negative control for
  `tmds_encoder`, §2 item 5) is closed — klayout-tools#1366 was fixed
  upstream and the layout-side twin restored.
