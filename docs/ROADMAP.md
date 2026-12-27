# Roadmap

gf180-tmds-tx is a DVI-mode TMDS transmitter (encoder, serializer, CML line
driver and custom pad ring with ESD) on the gf180mcu open PDK. It is the first
block in its program to need custom pad-ring work, and that is its central
risk ([`README.md`](../README.md), "Why this block, on this node"). The
deliverable it is driving toward is a T1 verdict in
[`signoff/signoff.json`](../signoff/signoff.json) with every item met or
dispositioned on both partitions, then the "shuttle seat" and "measured
silicon" rungs of the README's maturity ladder. 720p60 is the target and 480p
the fallback; 480p is the only rate with a clock path today (DR-0017,
Proposed).

Status as of 2026-12-23, `main` @ `16feb52c`, except the item 6 analog, #846
and #816 entries, checked 2026-12-25, `main` @ `b8852774`, the #846 status
and PR #895 entries, rechecked 2026-12-26, `main` @ `700ca93b`, and the
#846 `tt` entry, recorded 2026-12-27 on `main` @ `cd0abaf3`. This
file orders the work. The graded verdict lives in
[`signoff/signoff.json`](../signoff/signoff.json), the reasons behind each
grade in [`signoff/README.md`](../signoff/README.md), and the per-row evidence
in [`measurements/characterization.md`](../measurements/characterization.md);
this file points at them and does not restate their numbers.

## Where it stands

Verdict of record: **18 of 22 T1 items met, 1 not applicable, 3 unmet**
(`klt signoff`, pinned to `klayout-tools==0.10.0`; see
[`signoff/README.md`](../signoff/README.md)). All three unmet items are on the
analog partition.

| T1 item | Analog (driver + pad ring) | Digital (`tmds_encoder`) |
| --- | --- | --- |
| 1 to 4 (sources, layout, DRC, LVS) | met | met |
| 5 Corner verification | **unmet**, `partial_coverage` | met (#228) |
| 6 Monte Carlo evidence | **unmet**, `partial_coverage` | not applicable (#296) |
| 7 Post-layout verification | **unmet**, `no_evidence` (#222, #230) | met (#228) |
| 8 to 10 (characterization, testbenches, hygiene) | met | met |
| 11 Power delivery | met (#210) | met (#206) |

What changed since the 2026-11-13 pass: the batch backend's live proof passed
(#299), the analog `klt sim` envelopes and `klt yield` reports landed (#229),
digital item 7 was met with an SDF-annotated run (#228), the extracted
final-mux netlist was generated (#311), and the grading pin moved from 0.8.0
to 0.10.0.

Why the three analog items are still unmet, per `signoff/README.md`:

- **Item 5.** Every DR-0013 row that is not a declared gap has a passing
  `klt sim` envelope. The item stays unmet because rows 3, 7, 10 and 11 are
  declared gaps and rows 5 and 6 are Proposed (`ratified: false` in
  [`signoff/analog-spec.json`](../signoff/analog-spec.json)). Only row 10
  names an open issue, #859: the drawn pad is graded and passes, and the
  HBM-sized pad is the open leg (see Next). Row 5 is graded on the
  10–90 % time between each edge's own measured levels (#827), and both
  driver eye benches' envelopes are cited: the ideal-source bench's worst
  point is 0.171 UI and the real-mux bench's 0.197 UI against the 0.20 UI
  bound.
- **Item 6.** Five per-corner `klt yield` reports cover rows 1, 2 and 9 and
  each grades `met`, but DR-0013 ratifies no yield target, so under the pinned
  grader they do not cover a ratified row (klayout-tools#5490).
- **Item 7.** No `klt pex` report with a schematic-versus-extracted
  comparison exists. #371 added the `klt pex`-shaped requests in
  [`sim/pex/`](../sim/pex/README.md), generated when a run is made and not
  committed (#979), and committed an extract-only report on the
  assembly
  (`layout/pex_reports/gf180_tmds_pad_ring_assembly.pex_extract.json`:
  `status` `not_checked`, no corners, no delta rows; regenerated on the
  #851 re-signed-off assembly). What is outstanding is
  the per-corner comparison on both legs, which is #230's deliverable. The
  post-layout eye records predate the VDD-side clamp of #210 and have not
  been re-run on the current assembly (#222).
- **The analog layouts are signed off under the pin (issue #851).** The
  driver core, the final mux and the pad-ring assembly were regenerated and
  re-checked under `klayout-tools==0.10.0` on 2026-12-22, after the pinned
  deck reported 74 / 4 / 24 violations on streams whose committed reports
  said `clean`. All six streams are DRC-clean against the released deck,
  LVS matches on every intact cell, and the four analog signoff citations
  pin the new assembly
  ([`layout/README.md`](../layout/README.md), "The analog streams are
  signed off under one release"). Every post-layout record that cites a
  `layout/sim/` DUT predates it and describes a superseded layout; the old
  streams stay reproducible from the recorded generator pins. #222, #230
  and #846 take their measurements on the corrected geometry.

On the README's maturity ladder the block sits at "assembly PVT-verified" for
the pre-#210 assembly only; later rungs are open. Other state that matters:

- The custom final 2:1 multiplexer is laid out and DRC/LVS-matched, and its
  extracted netlist exists (`layout/sim/tmds_final_mux_dut.spice`, #311),
  its poly resistors bound to the PDK's geometry-parameterized model (#842).
  Both `sim/tmds-final-mux-eye` and `sim/cml-driver-eye-realmux` default to
  the schematic output stage (`sim/dut/tmds_output_stage.spice`). The 20
  records committed before #846 all identify that DUT. In a separate
  [270 Mbps diagnostic](../layout/README.md) for #842, the final-mux bench
  measured `vswing_m` at 0.831007 V and `vswing_s` at 0.836135 V on the
  extracted mux (`ss`, 125 °C, 2.97 V). #846 has since paired each bench
  against the composite extracted DUT at the two isolated resistor corners
  (`res_ff`/`res_ss`, full temperature/supply/rate matrix,
  `measurements/characterization.md` §1): no graded verdict changed, the
  worst mux swing clears the 0.8 V floor at `res_ff_125c_2.97v` on both
  DUTs, and the drawn junction geometry slows the mux edge by 11–12 %,
  with driver-output rise times up to 0.0071 UI longer at 0 pF and
  0.0037 UI longer at 2 pF (10.4 % and 2.0 % of the respective schematic
  rise times at the corner of largest change). Two MOS corners are paired
  on both benches too: `ss` and `sf`, each on the full
  temperature/supply/rate matrix, 36 points per leg. There the mux swing
  clears the floor on both DUTs at every point (lowest extracted reading
  0.821723 V at `sf`, 125 °C, 2.97 V, 270 Mbps), and one graded verdict
  changes at the driver output: row 5 at the 2 pF pad load reads 0.2034 UI
  on the extracted leg against 0.1974 UI on the schematic at `ss`, 125 °C,
  2.97 V, 742.5 Mbps, over the Proposed 0.2 UI bound (#816); at `sf` the
  same row reads 0.1958 UI and passes. A third MOS corner is paired at
  125 °C only: `tt`, on the full supply/rate grid (6 points per leg, both
  benches), with no graded verdict changing, the lowest extracted mux
  swing at 0.8759 V and row 5 at 2 pF reading 0.1875 UI at `tt`, 125 °C,
  2.97 V, 742.5 Mbps. The `tt` points at −40 and 27 °C have a matched
  schematic baseline on each bench (12 points, 12 of 12 PASS) and no
  extracted leg. The `ff`/`fs` pairs remain open under #846.
- `sim/esd-diode-clamp-cv` measures both clamp legs (#312), and the pd2nw
  leg's full-grid C-V is on file: #850 (PR #861) superseded the 25-of-45
  record `sim/esd-diode-clamp-cv/records/20261221-071332-d655221.md` with
  three that between them measure all 45 points, and
  `design/esd-capacitance-budget.md` §10.5b carries the two-leg pad across
  the HBM sizing window. With both legs the pad fits the 2 pF budget only to
  444 µm of clamp per leg and exceeds it at the 668 µm end (2.223 pF with
  the pad at the receiver rail, `ss`, 125 °C, 2.97 V); that finding is
  #859, approved and in progress. Its PR #895 draws a 444 µm-per-leg
  candidate; Judge-approved, it waits on the owner's approval. #222 keeps
  the post-clamp eye records.
- DR-0017 (PLL sourcing, 135 MHz half-rate clock, 480p first), DR-0018 (lane
  external character interface), DR-0019 (pad pitch/depth correction),
  DR-0020 (encoder I/O setup-margin wording) and DR-0022 (serializer output
  phase: the two `ser` bits launch half a `clk_half` period apart, as the
  final mux's benches assume) are **Proposed**, not Accepted.
  `rtl/tmds_tx_lane.v` is functionally verified; its timing closure is open.

## Now

1. **Post-clamp eye records and the matched baseline (#222), blocked on
   #900.** #222 is `loom:blocked` on #900, and #900 is `loom:blocked` on
   the fleet engine correction requested in 2AMLogic/2am#10063 (open), so
   #222 cannot start until the fleet engine carries it. #900's finding,
   with its diagnostic in `sim/clamp-diode-charge-step/` (PR #905), is that
   the abort on the post-#210 DUT comes from a defect in that engine's
   diode model, which no integration method or tolerance cures: PR #837's
   `--solver-method` flag, added when #796 closed, is not the remedy, and
   on a corrected engine the command takes no solver flag. What is open is
   #900's live verification on the fleet, and the integration method for
   #222's two eye grids follows its result. Once it lands, compare the pre-
   and post-clamp assemblies across the same 90-point, 5-corner `mos` eye
   matrix with one matched method. A separate nominal pair isolates the
   effect of `.GLOBAL vsubs`. The pd2nw C-V record that #222 also asked
   for is on file (see Where it stands), and #222 needs the
   `batch-runner-submit` profile. Take the matrix on the #851 re-signed-off
   assembly (`layout/sim/gf180_tmds_pad_ring_assembly_dut.spice`
   regenerated from it): its DRC-clean stream is the geometry every later
   analog record is to describe.
2. **Real-mux row-5 rise/fall measure (#404, PR #817; #827).** The earlier
   38-of-90 failure was the measure pairing crossings from different
   transitions. PR #817 corrected it on a windowed probe and re-ran the grid,
   leaving two corners over the bound between fixed ±0.4 V thresholds. #827
   measures the same edges between 10 % and 90 % of their own levels: all 90
   corners pass, the worst (`ss`, 125 °C, 2.97 V, 742.5 Mbps, 2 pF) with
   0.0026 UI (3.5 ps) to spare. #816, which weighs that margin, is deferred
   (see Blocked and waiting).
   #846's extracted leg has since read that point at 0.2034 UI, 0.0034 UI
   over the bound, with the drawn mux in front of the schematic driver.
3. **Docs churn against the item 10 attestation (#306, PR #368).** Ruled
   2026-11-18: the Builder re-attests item 10 inside the PR and the operator
   approves it. PR #368 is Judge-approved and waits on the operator; it now
   also conflicts with `main`.
4. **Point stale references at their live targets (#313).** `signoff/README.md`
   and the README repo-layout tree (which omits `signoff/`, `docs/` and
   `manifests/`).

## Next

- **Post-clamp eye records and the matched baseline (#222), blocked on
  #900.** Done when append-only records exist for the 5-corner eye matrix
  on the current assembly and for the same 90 points on the pre-clamp DUT,
  both taken with the same integration method (`sim/README.md`, "Match the
  integration method"), and `measurements/characterization.md` states the
  per-corner deltas. It must also cite both job IDs for a converged pair
  on the post-clamp DUT at the nominal point, with and without
  `.GLOBAL vsubs`, and report how that declaration affects the eye
  metrics. Which method that is waits on #900: gear is not established,
  #900's remedy is an engine correction rather than a solver setting, and
  #222's own acceptance criteria, which still name gear, follow its
  outcome. #900 is itself `loom:blocked` on that correction, requested of
  the fleet in 2AMLogic/2am#10063 (open). The pd2nw C-V record is on file
  (see Where it stands). Item 5 row 10 does not wait on #222.
- **An HBM-sized pad in the signed-off assembly (#859, item 5 row 10).**
  `sim/pad-cap-budget` grades each output pad of the signed-off assembly
  against the 2 pF budget, and the drawn pad passes at every PVT point
  ([`design/esd-capacitance-budget.md`](../design/esd-capacitance-budget.md)
  §10.5d). Row 10 stays a declared gap because the drawn clamps are not
  sized for row 11's HBM target. PR #895 draws the sized pad as a separate
  candidate, so merging it does not put that pad in the assembly. Done when
  the signed-off assembly carries the sized pad, a passing envelope on it is
  cited for row 10, the row 10 `gap` is removed from
  `signoff/manifest.json` and `signoff/analog-spec.json`, and
  `signoff/signoff.json` is regenerated.
- **Analog item 7 (#230).** Done when a `klt pex` report on the post-#210
  assembly carries a per-corner schematic-versus-extracted delta for every
  row it covers, its `body_bias` status is stated beside the claim, and
  `7.analog` is cited. The requests and the extract-only report are in
  place (#371). Blocked on #222.
- **Final-mux post-layout re-simulation (#846).** Done when
  `sim/tmds-final-mux-eye` and `sim/cml-driver-eye-realmux` each have
  full-grid records paired with a matched schematic baseline. For extracted
  runs, pass `--dut layout/sim/tmds_output_stage_dut.spice` to select the
  composite that #820 (PR #824) delivered, regenerated from the #851
  re-signed-off mux. It combines the extracted mux with the schematic
  `cml_driver` and uses the PDK poly resistor model from #842 (PR #867).
  Both sides of the driver comparison use #827's level-relative row 5
  measure. The resistor-corner pairs (`res_ff`/`res_ss`) and the `ss`/`sf`
  pairs are recorded on both benches, each on the full
  temperature/supply/rate matrix, and the `tt` pair is recorded at 125 °C
  on the full supply/rate grid (6 points per leg, both benches, no graded
  verdict change). Still open: the extracted `tt` legs at −40 and 27 °C
  (12 points per bench; their schematic baselines,
  `20261227-185004-cd0abaf` on each bench, are recorded and have no
  extracted leg to supersede them yet) and the `ff`/`fs` pairs (18 points
  per corner per bench, neither leg). The batch backend writes a record
  only after a leg's last point, and an extracted record must hold as many
  raw logs as the baseline it supersedes (`sim/check_records.py`), so each
  pair is sized to finish inside one session. The issue is approved (`loom:issue`, `loom:very-important`) and
  not blocked. A launch was admitted again on the evening of 2026-12-25,
  after the batch admission outage, but capacity may still be tight. For
  sizing the remaining legs, from the 2026-12-22 readings: a launch took
  about 4.5 minutes and the fleet admitted about six at a time, so with
  eight submits in flight a refused one took 6 to 14 minutes to launch and
  a 36-point leg did not fit a session next to three others. Six-point
  legs, six submits in flight in all, each finished in about 15 minutes.
  On an idle fleet later that day the two 36-point `ss`/`sf` extracted legs
  ran side by side, two submits in flight each, in 36 and 45 minutes with
  no refusal. On 2026-12-27 (17:34–19:30Z) the fleet was oversubscribed
  for most of the session: a launch waited 15 to 25 minutes for admission,
  then the fleet drained twice for ten to fifteen minutes and admitted in
  about a minute each time. The 36-point `ff fs` and 18-point `tt` legs
  launched into the first hour did not finish and were stopped without a
  record; the 6-point `tt`, 125 °C pairs and the 12-point `tt`, −40/27 °C
  baselines launched into the drains did. Size the remaining legs to that:
  a 12-point leg fits a drain, a 36-point leg does not. One refused submit
  does not park the issue: the harness resubmits a refused point
  (`sim/README.md`, "A capacity refusal is resubmitted, then stops the
  leg").

## Later

- **Lane timing closure.** DR-0017 makes 480p at 135 MHz the only live
  operating point and defers 720p60; until it is Accepted there is no clock
  constraint to close `tmds_tx_lane` against. The serializer → final-mux
  boundary now has its phase contract (DR-0022, Proposed): the half-period
  `sh[0]` → `ser_q0` transfer closes at 45 % duty with +0.21 ns against the
  post-route floor taken from the routed encoder (+0.70 ns from its own cells'
  library arcs), a number for that closure to carry once it starts.
- **A 720p60 clock path.** DR-0017 leaves 720p60 with no clock source. A
  successor record must name one before any 720p60 integration work.
- **Reduction stage in the custom domain.** DR-0014 moves the 10:1→2:1
  reduction out of the synthesized domain at 720p60; that finding is dormant
  while 720p60 is deferred.
- **Full pad ring (three data lanes plus clock).** Depends on DR-0019's
  corrected pad dimensions being ratified.
- **Shuttle seat.** The open items are in §8 of the
  [Chipalooza proposal](chipalooza/challenge-5-proposal.md).

## Blocked and waiting

- #222: blocked on #900, which is blocked on the fleet engine correction
  requested in 2AMLogic/2am#10063 (open). #230: blocked on #222. So analog
  item 7 waits on that engine fix. None of the three waits on the layout any
  more: the #851 re-sign-off landed the corrected analog streams.
- #816 (row-5 edge at the 2 pF pad load, 742.5 Mbps, two slow corners):
  deferred. Option `defer` was recorded on 2026-12-23, auto-selected under
  `--yolo`; it is not an operator ruling. Revisit when a decision record names
  a 720p60 clock path, or when #846 finishes the remaining corners. The issue
  is `loom:blocked`. Its baseline is in: between fixed
  ±0.4 V thresholds the two corners read 0.2276 and 0.2147 UI (#404);
  between 10 % and 90 % of their own levels they read 0.1974 and 0.1913 UI
  (#827). With the device-only extracted mux in front of the schematic
  driver (#846) the `ss` corner reads 0.2034 UI, over the Proposed bound by
  0.0034 UI, and the `sf` corner 0.1958 UI, 0.0042 UI under it.
- #608 (transcript allocation in the harness): deferred by operator ruling,
  2026-12-19.
- PR #368: waits on operator approval (#306), and conflicts with `main`.
- Item 6 analog: unmet, waiting on a ratified yield target for rows 1, 2 and
  9. [DR-0021](../spec/decisions/0021-mismatch-yield-target.md) (#831, PR
  #856) drafts one and is on `main` with **Status: Proposed**. It awaits
  ratification, which is a separate operator step.
- Item 5 analog rows 3, 7 and 11: declared gaps with no issue in this
  repository that closes them (`signoff/signoff.json`, `spec_rows`).
- Item 5 analog row 10: #859 owns the open leg, an HBM-sized pad in the
  signed-off assembly (see Next). Its PR #895 is Judge-approved at head
  `7237258c` and has no conflict with `main`; it waits on the owner's
  approval and merge.
- DR-0017, DR-0018, DR-0019, DR-0020, DR-0022: ratification. A Status line
  is not flipped by hand.
- #158: a maintainer digest issue, not design work.

For what is dispatchable right now, read the live queue, not this section.

## Not planned

- A PLL. It comes from [`gf180-pll`](https://github.com/2AMLogic/gf180-pll)
  (DR-0017, `reuse.lock.json`); this repo specifies the interface and stops.
- HDMI. This is a DVI-mode block (DR-0016); data islands sit outside it.
- 1080p60 as an architecture driver; it is a stretch until 720p closes
  ([`CLAUDE.md`](../CLAUDE.md)).
- Pre-silicon HBM/CDM ESD qualification (DR-0015), or relaxing a ratified
  spec row to make a result pass.

## Open direction questions

1. Should the 742.5 Mbps row-5 edge-rate gap (#816) be closed now, or deferred
   until a 720p60 clock path is selected? Deferred for now: option `defer`,
   recorded on 2026-12-23, was auto-selected under `--yolo` and is not an
   operator ruling. It is to be revisited when a decision record names a 720p60
   clock path, or when #846 finishes the remaining corners. Measured
   level-relative (#827) the schematic real-mux bench passes row 5 at every
   corner, but by 0.0026 UI at the worst one, before any layout parasitics.
   With the device-only extracted mux (#846; drawn junction geometry, no
   interconnect RC) that corner reads 0.2034 UI and fails the Proposed bound
   by 0.0034 UI.
2. What closes T1 item 5 on the analog partition? Rows 3, 7 and 11 are
   declared gaps that no issue in this repository closes, and
   `signoff/analog-spec.json` records row 7's disposition as undecided. Is
   T1 reachable for this block before silicon, or is a declared-gap verdict
   the intended end state?
3. Will DR-0013 gain a ratified yield target so the committed `klt yield`
   reports can close item 6, and will rows 5 and 6 be ratified as written?
4. Which rate is the lane timing-closure target while DR-0017 is Proposed:
   480p at 135 MHz only, or 720p60 as well once a clock source is named?
5. Which of the open items in §8 of the Chipalooza proposal must close before
   a shuttle seat is pursued? (§8 item 2 still says the final multiplexer does
   not exist, which the README contradicts.)
