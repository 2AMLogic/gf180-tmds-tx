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
and PR #895 entries, rechecked 2026-12-26, `main` @ `700ca93b`, the
#846 `tt` entry, recorded 2026-12-27 on `main` @ `cd0abaf3`, and the
#846 `ff`/`fs` entry that closes that campaign, recorded 2026-12-27 on
`main` @ `adb0605e`, and the #816 and #846 entries, rechecked 2026-12-27 on
`main` @ `d7d8c0e0` after #846 closed and #816 was returned to the
operator, and the PR #368 and PR #895 entries, rechecked 2026-12-28 on
`main` @ `46f415d8`, the commit that merged PR #368, and the #816 entries,
rechecked 2026-12-29 on `main` @ `e84b9043` after #816 was closed as
deferred, and the #313 and #900 entries, rechecked 2027-01-01 on `main` @
`4b8b6f12` after #313 closed and #900's hold moved to the fleet rollout
receipt. This file orders the
work. The graded verdict lives in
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
  records committed before #846 all identify that DUT. #846 is now
  **complete**: each bench is paired against the composite extracted DUT
  at both isolated resistor corners (`res_ff`/`res_ss`) and at all five
  MOS corners (`tt`/`ff`/`ss`/`fs`/`sf`), every pair on the full
  temperature/supply/rate matrix, 36 points per corner per bench per DUT.
  The measurements, the per-corner deltas and the pacing of the legs are
  in `measurements/characterization.md` §1's two issue-#846 subsections,
  not here. In outline: the mux swing clears the 0.8 V floor on both DUTs
  at every one of the 126 corner points on each bench; the drawn junction
  geometry slows the mux edge at every point and reaches the driver output
  as a longer row-5 rise time, diluted by the pad load; and exactly one
  graded verdict changes over the whole campaign, the `ss` one covered by
  #816's deferral (row 5 at 2 pF, over the Proposed 0.2 UI bound at `ss`,
  125 °C, 2.97 V, 742.5 Mbps).
- `sim/esd-diode-clamp-cv` measures both clamp legs (#312), and the pd2nw
  leg's full-grid C-V is on file: #850 (PR #861) superseded the 25-of-45
  record `sim/esd-diode-clamp-cv/records/20261221-071332-d655221.md` with
  three that between them measure all 45 points, and
  `design/esd-capacitance-budget.md` §10.5b carries the two-leg pad across
  the HBM sizing window. With both legs the pad fits the 2 pF budget only to
  444 µm of clamp per leg and exceeds it at the 668 µm end (2.223 pF with
  the pad at the receiver rail, `ss`, 125 °C, 2.97 V); that finding is
  #859, approved and in progress. Its PR #895 draws a 444 µm-per-leg
  candidate; Judge-approved, it conflicts with `main` and waits on the
  owner's approval. #222 keeps the post-clamp eye records.
- DR-0017 (PLL sourcing, 135 MHz half-rate clock, 480p first), DR-0018 (lane
  external character interface), DR-0019 (pad pitch/depth correction),
  DR-0020 (encoder I/O setup-margin wording) and DR-0022 (serializer output
  phase: the two `ser` bits launch half a `clk_half` period apart, as the
  final mux's benches assume) are **Proposed**, not Accepted.
  `rtl/tmds_tx_lane.v` is functionally verified; its timing closure is open.

## Now

1. **Post-clamp eye records and the matched baseline (#222), blocked on
   #900.** #222 is `loom:blocked` on #900, and #900 is `loom:blocked` on
   the fleet engine correction requested in 2AMLogic/2am#10063 (open) and its
   rollout receipt 2AMLogic/2am#10068 (open, `loom:operator`), so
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
   0.0026 UI (3.5 ps) to spare. #816, which weighed that margin, is closed
   as deferred (see Blocked and waiting).
   #846's extracted leg has since read that point at 0.2034 UI, 0.0034 UI
   over the bound, with the drawn mux in front of the schematic driver;
   at the other four MOS corners the same row passes on the extracted
   leg (`measurements/characterization.md` §1).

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
  the fleet in 2AMLogic/2am#10063 (open), whose verified rollout on Spot sim and
  a worker is 2AMLogic/2am#10068 (open). The pd2nw C-V record is on file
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
- **Final-mux post-layout re-simulation (#846).** Complete as of
  2026-12-27 (`main` @ `adb0605e`) and closed the same day; its closing PR
  #1037 is merged (`main` @ `f3c27bb6`).
  `sim/tmds-final-mux-eye` and `sim/cml-driver-eye-realmux` each hold
  full-grid records paired with a matched schematic baseline at every
  DR-0013 process corner: the resistor-corner pairs (`res_ff`/`res_ss`,
  PR #926), the `ss`/`sf` pairs (PR #962, PR #963), the `tt` pairs (PR
  #1032) and the `ff`/`fs` pairs; the `tt` and `ff`/`fs` pairs each run in
  two temperature legs (6 and 12 points, 12 and 24 points, per bench).
  The extracted runs select the composite #820 (PR #824) delivered with
  `--dut layout/sim/tmds_output_stage_dut.spice`, regenerated from the
  #851 re-signed-off mux, which combines the extracted mux with the
  schematic `cml_driver` and uses the PDK poly resistor model from #842
  (PR #867); both sides of the driver comparison use #827's
  level-relative row 5 measure. The results live in
  `measurements/characterization.md` §1 (two issue-#846 subsections) and
  §3; `signoff/` is unchanged, #816 is closed as deferred, and #222 and #230
  stay with their own owners. Nothing remains to run under this issue.
  For later campaigns on the same fleet, the pacing that sized these
  legs is recorded in §1's `tt` and `ff`/`fs` passages: a 12- or 24-point
  leg with two submits in flight finishes inside 41 minutes even when
  the fleet sits at its shared vCPU budget (the `ff`/`fs` legs, eight in
  flight together, took 12 to 41 minutes; 41 of 144 launches waited up to
  520 s inside `klt sim`'s capacity wait and none was lost), whereas on
  2026-12-27 a 36-point leg did not fit an oversubscribed session. The
  batch backend writes a record only
  after a leg's last point while an extracted record must hold as many
  raw logs as the baseline it supersedes (`sim/check_records.py`). One
  refused submit does not park an issue: the harness resubmits a refused
  submit (`sim/README.md`, "A capacity refusal is resubmitted, then stops
  the leg").
- **A tagged release with layout renders and signoff files (#1793).** Bronze
  (T1) requires a tagged GitHub release per block carrying the top-level
  layout, its renders and the `signoff/` files, and Bronze is awarded to a
  specific tag (operator requirements, 2026-12-30 and 2026-12-31). The repo
  has no tagged release. The packer and its checker are shared, not written
  here (2AMLogic/klayout-tools#12407, open), so this waits on that tool; see
  Blocked and waiting. Done when a version tag resolves to a commit whose
  top-level layout passes DRC and LVS, the release carries the renders and
  signoff files, the shared release check passes against the published tag,
  and the README links it — marked pre-release with the unmet T1 items listed
  while any remain. A clean tag is not the same claim: the check is what binds
  the released layout to the DRC, LVS and signoff evidence it cites, so a
  release built from an earlier commit than the tag fails it. The package
  inventory stays in #1793.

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
  requested in 2AMLogic/2am#10063 (open) and, since 2026-12-31, on that fix's
  verified fleet rollout 2AMLogic/2am#10068 (open, `loom:operator`, an attended
  step). #230: blocked on #222. So analog
  item 7 waits on that engine fix. None of the three waits on the layout any
  more: the #851 re-sign-off landed the corrected analog streams.
- #816 (row-5 edge at the 2 pF pad load, 742.5 Mbps, two slow corners):
  deferred, and
  [closed as not planned](https://github.com/2AMLogic/gf180-tmds-tx/issues/816#issuecomment-8173330182)
  on 2026-12-29. The option is `defer` (480p first), auto-selected under
  `--yolo` at 80 % confidence; it is not an operator ruling, and reopening
  the issue undoes it. Revisit when a decision record names a 720p60 clock
  path. An earlier deferral (2026-12-23) also named #846 finishing the
  remaining corners as a revisit condition; that was met on 2026-12-27, and
  the 2026-12-29 closure followed it. Its baseline is
  in: between fixed ±0.4 V thresholds the two corners read 0.2276 and
  0.2147 UI (#404); between 10 % and 90 % of their own levels they read
  0.1974 and 0.1913 UI (#827). With the device-only extracted mux in front
  of the schematic driver (#846) the `ss` corner reads 0.2034 UI, over the
  Proposed bound by 0.0034 UI, and the `sf` corner 0.1958 UI, 0.0042 UI
  under it; the `tt`, `ff` and `fs` corners read 0.1875, 0.1782 and
  0.1805 UI at the same point, all under it.
- #608 (transcript allocation in the harness): deferred by operator ruling,
  2026-12-19.
- Item 6 analog: unmet, waiting on a ratified yield target for rows 1, 2 and
  9. [DR-0021](../spec/decisions/0021-mismatch-yield-target.md) (#831, PR
  #856) drafts one and is on `main` with **Status: Proposed**. It awaits
  ratification, which is a separate operator step.
- Item 5 analog rows 3, 7 and 11: declared gaps with no issue in this
  repository that closes them (`signoff/signoff.json`, `spec_rows`).
- Item 5 analog row 10: #859 owns the open leg, an HBM-sized pad in the
  signed-off assembly (see Next). Its PR #895 is Judge-approved at head
  `7237258c` and conflicts with `main` in `signoff/envelopes/item10.json`,
  the item 10 re-attestation that PR #368 also changed; it carries
  `loom:merge-conflict` and `loom:operator`, and waits on the owner's
  approval and merge.
- DR-0017, DR-0018, DR-0019, DR-0020, DR-0022: ratification. A Status line
  is not flipped by hand.
- #158: a maintainer digest issue, not design work.
- #1793 (the Bronze tagged release): blocked on the shared release packer and
  its checker, 2AMLogic/klayout-tools#12407 (open). Per this repo's friction
  protocol both are tool deliverables and are not reimplemented here, so the
  release workflow waits on them.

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

1. What closes T1 item 5 on the analog partition? Rows 3, 7 and 11 are
   declared gaps that no issue in this repository closes, and
   `signoff/analog-spec.json` records row 7's disposition as undecided. Is
   T1 reachable for this block before silicon, or is a declared-gap verdict
   the intended end state?
2. Will DR-0013 gain a ratified yield target so the committed `klt yield`
   reports can close item 6, and will rows 5 and 6 be ratified as written?
3. Which rate is the lane timing-closure target while DR-0017 is Proposed:
   480p at 135 MHz only, or 720p60 as well once a clock source is named?
4. Which of the open items in §8 of the Chipalooza proposal must close before
   a shuttle seat is pursued? (§8 item 2 still says the final multiplexer does
   not exist, which the README contradicts.)
