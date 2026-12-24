# Work Plan

This document is regenerated automatically by the Guide triage agent from
current GitHub label state. The region between the markers below is
machine-generated and is overwritten wholesale on each update; nothing
outside the markers is touched. See `.claude/skills/loom-guide/guide.md`
for the generation logic.

<!-- guide:plan-body:start -->
_Generated: 2026-12-24T01:48:49Z (snapshot; compare against live labels)_
## Operator Attention: Merge-Risk-Hold Pileup

Judge-approved PRs under a hold (`loom:blocked` or `loom:operator`) — a human merge decision, or the prerequisite shown, is missing.

- **#368**: fix(signoff): stop README churn drifting item 10; add pin tripwire and re-attest *(held)*
- **#856**: docs(spec): propose DR-0021, a per-corner mismatch yield target *(held: champion merge-risk hold)*
- **#868**: docs(spec): add DR-0023 citing DVI 1.0 chapter 4 for rows 3, 5 and 6 *(held: champion ratification hold)*
- **#873**: docs(spec): index DR-0019 and re-attest the item 10 envelope *(held)*
- **#938**: docs: correct SDF re-simulation claims in spec and report *(held)*
- **#951**: docs: state T1 item 7 per partition in README and re-attest item 10 *(held)*

## Very Important

`loom:very-important` (one counts per workspace); every stage takes these first.

- **#222**: Re-run post-layout eye records and measure pd2nw clamp C-V after VDD-side clamp (#210) *(held)*
- **#900**: cml-driver-eye: method=gear aborts on the post-#210 assembly DUT; the #796 gear-pass job ran neither gear nor the committed DUT *(held)*

## Important

`loom:important`; taken before unlabelled work.

- **#230**: T1 item 7 (analog): klt pex report on the post-clamp pad-ring assembly *(held)*
- **#306**: Guide docs passes that touch README.md drift T1 item 10 and red-line CI
- **#313**: docs: complete the README repo-layout tree and re-attest item 10
- **#831**: Draft DR-0021 (Proposed): a ratifiable yield target for DR-0013 rows 1, 2 and 9, the missing decision holding T1 item 6 (analog) at partial_coverage
- **#841**: Grade the row 6 eye mask using the voltage opening shared across its full width
- **#843**: Draft a Proposed decision record sourcing the rise/fall, eye and jitter spec rows from DVI 1.0 chapter 4
- **#846**: Measure how the extracted final mux changes its drive swing and the driver output across PVT *(held)*
- **#859**: Size both output-pad clamp legs at 444 um: DR-0011 successor and a measured two-leg candidate against the 2 pF budget
- **#893**: Resolve powered-sink standby when the transmitter rail is grounded

## Ready

Human-approved issues (`loom:issue`) ready for implementation — excluding held (`loom:blocked`/`loom:operator`/`loom:frozen`), `loom:building`, and issues with an open linked PR (native admission `OPEN_PR`; listed under Issues with Open PRs).

_None._

## Issues with Open PRs (Not Dispatchable)

`loom:issue` issues an open linked PR already holds — native admission would refuse them (`OPEN_PR`); listed with the PR and its stage, not counted above.

- **#306**: Guide docs passes that touch README.md drift T1 item 10 and red-line CI — open PR #368 (held)

## In Progress

Issues currently being built (`loom:building`).

- **#313**: docs: complete the README repo-layout tree and re-attest item 10
- **#831**: Draft DR-0021 (Proposed): a ratifiable yield target for DR-0013 rows 1, 2 and 9, the missing decision holding T1 item 6 (analog) at partial_coverage
- **#841**: Grade the row 6 eye mask using the voltage opening shared across its full width
- **#843**: Draft a Proposed decision record sourcing the rise/fall, eye and jitter spec rows from DVI 1.0 chapter 4
- **#858**: spec/tmds-tx.md's decision-record index omits DR-0019
- **#859**: Size both output-pad clamp legs at 444 um: DR-0011 successor and a measured two-leg candidate against the 2 pF budget
- **#930**: docs: qualify the remaining SDF-annotated citations in measurements/ and spec/
- **#943**: docs: README still grades T1 item 7 `no_evidence` on both partitions; digital is `met`

## PRs Awaiting Review

PRs waiting on Judge (`loom:review-requested`).

- **#862**: docs: complete README layout tree and re-attest item 10 envelope *(held)*
- **#895**: feat(layout): add 444 um two-leg clamp candidate and sizing DRs *(held)*

## Approved (Awaiting Merge)

PRs that passed review (`loom:pr`); unmarked PRs are queued for Champion auto-merge, PRs marked `*(held …)*` are not (the hold decides).

- **#368**: fix(signoff): stop README churn drifting item 10; add pin tripwire and re-attest — closes #306 *(held)*
- **#856**: docs(spec): propose DR-0021, a per-corner mismatch yield target — closes #831 *(held: champion merge-risk hold)*
- **#868**: docs(spec): add DR-0023 citing DVI 1.0 chapter 4 for rows 3, 5 and 6 — closes #843 *(held: champion ratification hold)*
- **#873**: docs(spec): index DR-0019 and re-attest the item 10 envelope — closes #858 *(held)*
- **#938**: docs: correct SDF re-simulation claims in spec and report — closes #930 *(held)*
- **#951**: docs: state T1 item 7 per partition in README and re-attest item 10 — closes #943 *(held)*

## Proposed

Issues carrying `loom:curated`.

- **#222**: Re-run post-layout eye records and measure pd2nw clamp C-V after VDD-side clamp (#210) *(curated)* *(held)*
- **#306**: Guide docs passes that touch README.md drift T1 item 10 and red-line CI *(curated)*
- **#313**: docs: complete the README repo-layout tree and re-attest item 10 *(curated)*
- **#825**: Close DR-0017's open duty-cycle jitter term: no bench measures it, and the row-4 DJ checks are blind to clock duty *(curated)* *(held)*
- **#841**: Grade the row 6 eye mask using the voltage opening shared across its full width *(curated)*
- **#846**: Measure how the extracted final mux changes its drive swing and the driver output across PVT *(curated)* *(held)*
- **#858**: spec/tmds-tx.md's decision-record index omits DR-0019 *(curated)*
- **#859**: Size both output-pad clamp legs at 444 um: DR-0011 successor and a measured two-leg candidate against the 2 pF budget *(curated)*
- **#893**: Resolve powered-sink standby when the transmitter rail is grounded *(curated)*
- **#900**: cml-driver-eye: method=gear aborts on the post-#210 assembly DUT; the #796 gear-pass job ran neither gear nor the committed DUT *(curated)* *(held)*
- **#930**: docs: qualify the remaining SDF-annotated citations in measurements/ and spec/ *(curated)*
- **#943**: docs: README still grades T1 item 7 `no_evidence` on both partitions; digital is `met` *(curated)*

## Proposed (Architect / Hermit)

- **#608**: Build klt transcripts only when writing PVT logs *(hermit)* *(held)*
- **#860**: Retire the single-use Spot campaign runner now that the batch backend records full grids *(hermit)* *(held)*
- **#897**: Remove the custom ABC script from encoder synthesis: the retime step it drops is a no-op *(hermit)* *(held)*
- **#910**: Submit a batch record leg as one swept klt sim request instead of one fleet job per point *(hermit)* *(held)*
- **#912**: Remove the sim harness --solver-method flag: no bench, record or run uses it *(hermit)* *(held)*
- **#928**: Remove the three device-level evidence writers from sim/harness/report.py: no caller since run_mc.py was retired *(hermit)* *(held)*
- **#944**: Remove the seven call-count tests from the pex request generator's suite: they fail only when its output is unchanged *(hermit)* *(held)*
- **#945**: Remove the .txt twins of the layout DRC/LVS reports: one guard rule reads them, and two are JSON copies *(hermit)* *(held)*
- **#952**: Replace the README's two status paragraphs with pointers: they draw 92% of README edits and each edit re-attests T1 item 10 *(hermit)* *(held)*
- **#964**: Stop generating WORK_LOG.md and WORK_PLAN.md: 28% of merged PRs maintain them and nothing in the repo reads them *(hermit)* *(held)*
- **#967**: Remove the bare driver-core simulation netlist and its generator: one August record used it, and the assembly netlist holds the same transistors *(hermit)* *(held)*
- **#968**: Stop pinning the characterization report's hash in T1 item 8: every report edit forces three signoff edits and the verdict never depends on it *(hermit)* *(held)*
- **#974**: Stop pinning the netlist driver scripts' hashes in T1 item 1: all four PRs that edited one failed CI, and the recipe never changed *(hermit)* *(held)*
- **#976**: Remove the pre-route input mode from the encoder LVS reference generator: its output cannot match the layout, and only its own tests run it *(hermit)* *(held)*
- **#979**: Stop committing the generated klt pex requests: eye bench edits must regenerate them, and they cause all six merge conflicts on #841 *(hermit)* *(held)*
- **#981**: Retire the pad-pitch fit-study generator: its tiles now fail DRC under the pinned deck and only tests import it *(hermit)* *(held)*

## Epics

_None._

## Backlog Balance

| Bucket | Count |
|------|-------|
| Operator merge-risk holds | 6 |
| Very important | 2 |
| Important | 9 |
| Ready (`loom:issue`, net of holds/building/open-linked-PRs) | 0 |
| In Progress (`loom:building`) | 8 |
| Held, no other bucket | 4 |
| PRs awaiting review | 2 |
| Approved PRs awaiting merge | 6 |
| Curated | 12 |
| Architect / Hermit proposals | 16 |
| Active epics | 0 |
<!-- guide:plan-body:end -->
