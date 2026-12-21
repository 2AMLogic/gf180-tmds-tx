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

Status as of 2026-12-21, `main` @ `88341ebe`. This file orders the work. The
graded verdict lives in [`signoff/signoff.json`](../signoff/signoff.json), the
reasons behind each grade in [`signoff/README.md`](../signoff/README.md), and
the per-row evidence in
[`measurements/characterization.md`](../measurements/characterization.md);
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
final-mux DUT was generated (#311), and the grading pin moved from 0.8.0 to
0.10.0.

Why the three analog items are still unmet, per `signoff/README.md`:

- **Item 5.** Every DR-0013 row that is not a declared gap has a passing
  `klt sim` envelope. The item stays unmet because rows 3, 7, 10 and 11 are
  declared gaps and rows 5 and 6 are Proposed (`ratified: false` in
  [`signoff/analog-spec.json`](../signoff/analog-spec.json)). Only row 10 has
  an issue that closes it (#222). The `sim/cml-driver-eye-realmux` envelope is
  committed but not cited (#404).
- **Item 6.** Five per-corner `klt yield` reports cover rows 1, 2 and 9 and
  each grades `met`, but DR-0013 ratifies no yield target, so under the pinned
  grader they do not cover a ratified row (klayout-tools#5490).
- **Item 7.** No `klt pex` report exists. The `klt pex`-shaped requests are
  prepared in [`sim/pex/`](../sim/pex/README.md) (#371) and not yet run
  (#230). The post-layout eye records predate the VDD-side clamp of #210 and
  have not been re-run on the current assembly (#222).

On the README's maturity ladder the block sits at "assembly PVT-verified" for
the pre-#210 assembly only; later rungs are open. Other state that matters:

- The custom final 2:1 multiplexer is laid out and DRC/LVS-matched, and its
  extracted DUT now exists (`layout/sim/tmds_final_mux_dut.spice`, #311). No
  record under `sim/tmds-final-mux-eye` or `sim/cml-driver-eye-realmux` is
  taken against it yet: the mux's simulation evidence is still schematic-level.
- `sim/esd-diode-clamp-cv` measures both clamp legs (#312). The pd2nw leg has
  one record, `sim/esd-diode-clamp-cv/records/20261221-071332-d655221.md`,
  carried into `design/esd-capacitance-budget.md` §10.5a. That record is a
  partial grid (overall `ERROR`, #800), so the full-grid pd2nw C-V is still
  open under #222.
- DR-0017 (PLL sourcing, 135 MHz half-rate clock, 480p first), DR-0018 (lane
  external character interface), DR-0019 (pad pitch/depth correction) and
  DR-0020 (encoder I/O setup-margin wording) are **Proposed**, not Accepted.
  `rtl/tmds_tx_lane.v` is functionally verified; its timing closure is open.

## Now

1. **Eye bench convergence on the post-#210 assembly (#796).**
   `cml-driver-eye` aborts at the first switching edge on the current DUT. The
   selected remedy is an opt-in solver-method setting in the harness, applied
   to both the pre-clamp and post-clamp DUTs and recorded in each record. It
   is the only declared blocker left on #222.
2. **Real-mux row-5 rise/fall measure (#404, PR #817).** The earlier 38-of-90
   failure was the measure pairing crossings from different transitions. PR
   #817 corrects it on a windowed probe and re-runs the grid. What remains
   after it is a design finding, tracked separately as #816.
3. **Docs churn against the item 10 attestation (#306, PR #368).** Ruled
   2026-11-18: the Builder re-attests item 10 inside the PR and the operator
   approves it. PR #368 is approved and waits on the operator.
4. **Point stale references at their live targets (#313).** `signoff/README.md`
   and the README repo-layout tree (which omits `signoff/`, `docs/` and
   `manifests/`).

## Next

- **Post-clamp eye re-run and full-grid pd2nw C-V record (#222).** Done when
  new append-only records exist for the 5-corner eye matrix on the current
  assembly and for the pd2nw clamp on the full grid, and §10.5a carries the
  measured value. Unblocked by #796; the batch path was re-verified on
  2026-12-21 (#800). Closing it also removes the row 10 gap in item 5.
- **Analog item 7 (#230).** Done when a `klt pex` report on the post-#210
  assembly is committed, its `body_bias` status is stated beside the claim,
  and `7.analog` is cited. Requests are ready in `sim/pex/`. Blocked on #222.
- **Final-mux post-layout re-simulation.** Done when `sim/tmds-final-mux-eye`
  and `sim/cml-driver-eye-realmux` have records against
  `layout/sim/tmds_final_mux_dut.spice`. The README lists this as open. No
  issue yet; it should follow #404 so the row-5 measure is the corrected one.

## Later

- **Lane timing closure.** DR-0017 makes 480p at 135 MHz the only live
  operating point and defers 720p60; until it is Accepted there is no clock
  constraint to close `tmds_tx_lane` against.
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

- #222: blocked on #796. #230: blocked on #222.
- #816 (row-5 edge at the 2 pF pad load, 742.5 Mbps, two slow corners):
  waits on #404 for a baseline and on an operator decision, below.
- #608 (transcript allocation in the harness): deferred by operator ruling,
  2026-12-19.
- PR #368: waits on operator approval (#306).
- Item 6 analog: waits on a ratified yield target or a grader change
  (klayout-tools#5490). No issue in this repository closes it.
- Item 5 analog rows 3, 7 and 11: declared gaps with no issue in this
  repository that closes them (`signoff/signoff.json`, `spec_rows`).
- DR-0017, DR-0018, DR-0019, DR-0020: ratification. A Status line is not
  flipped by hand.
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
   until a 720p60 clock path is selected? #816 recommends deferring.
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
