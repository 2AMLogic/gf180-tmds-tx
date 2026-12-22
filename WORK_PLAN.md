# Work Plan

This document is regenerated automatically by the Guide triage agent from
current GitHub label state. The region between the markers below is
machine-generated and is overwritten wholesale on each update; nothing
outside the markers is touched. See `.claude/skills/loom-guide/guide.md`
for the generation logic.

<!-- guide:plan-body:start -->
_Generated: 2026-12-21T16:30:18Z (snapshot; compare against live labels)_
## Operator Attention: Merge-Risk-Hold Pileup

Judge-approved PRs under a hold (`loom:blocked` or `loom:operator`) — a human merge decision, or the prerequisite shown, is missing.

- **#368**: fix(signoff): stop README churn drifting item 10; add pin tripwire and re-attest *(held)*

## Very Important

`loom:very-important` (one counts per workspace); every stage takes these first.

- **#222**: Re-run post-layout eye records and measure pd2nw clamp C-V after VDD-side clamp (#210) *(held)*
- **#796**: cml-driver-eye does not converge on the post-#210 assembly DUT: trapezoidal abort at the first switching edge, method=gear needed

## Important

`loom:important`; taken before unlabelled work.

- **#230**: T1 item 7 (analog): klt pex report on the post-clamp pad-ring assembly *(held)*
- **#306**: Guide docs passes that touch README.md drift T1 item 10 and red-line CI
- **#826**: Reject zero readings from the pad-clamp capacitance probes
- **#827**: Measure row 5 transition times between 10% and 90% of each observed output swing
- **#831**: Draft DR-0021 (Proposed): a ratifiable yield target for DR-0013 rows 1, 2 and 9, the missing decision holding T1 item 6 (analog) at partial_coverage
- **#832**: Require the five named MOS corners before labeling a PVT grid complete
- **#834**: Grade the post-clamp assembly’s combined pad capacitance against the 2 pF limit *(held)*

## Ready

Human-approved issues (`loom:issue`) ready for implementation — excluding held (`loom:blocked`/`loom:operator`/`loom:frozen`), `loom:building`, and issues with an open linked PR (native admission `OPEN_PR`; listed under Issues with Open PRs).

- **#826**: Reject zero readings from the pad-clamp capacitance probes
- **#827**: Measure row 5 transition times between 10% and 90% of each observed output swing
- **#830**: Drop two never-read parameters from the yield request writer and the evidence record lint
- **#831**: Draft DR-0021 (Proposed): a ratifiable yield target for DR-0013 rows 1, 2 and 9, the missing decision holding T1 item 6 (analog) at partial_coverage
- **#832**: Require the five named MOS corners before labeling a PVT grid complete

## Issues with Open PRs (Not Dispatchable)

`loom:issue` issues an open linked PR already holds — native admission would refuse them (`OPEN_PR`); listed with the PR and its stage, not counted above.

- **#306**: Guide docs passes that touch README.md drift T1 item 10 and red-line CI — open PR #368 (held)

## In Progress

Issues currently being built (`loom:building`).

- **#796**: cml-driver-eye does not converge on the post-#210 assembly DUT: trapezoidal abort at the first switching edge, method=gear needed
- **#819**: Verify the reported process and temperature before labeling a batch PVT point
- **#822**: Show how many corner pairs contributed to each reported measurement delta
- **#825**: Close DR-0017's open duty-cycle jitter term: no bench measures it, and the row-4 DJ checks are blind to clock duty
- **#829**: Correct the PLL hookup in the Chipalooza submission brief

## PRs Awaiting Review

PRs waiting on Judge (`loom:review-requested`).

- **#828**: fix: verify a batch receipt's process and temperature per point
- **#833**: docs: correct the proposed 480p clock hookup in the Chipalooza brief
- **#835**: feat: measure clock-duty jitter at the TMDS pads
- **#837**: feat: add opt-in --solver-method to the sim harness

## Approved (Awaiting Merge)

PRs that passed review (`loom:pr`); unmarked PRs are queued for Champion auto-merge, PRs marked `*(held …)*` are not (the hold decides).

- **#368**: fix(signoff): stop README churn drifting item 10; add pin tripwire and re-attest — closes #306 *(held)*
- **#821**: docs: refresh the roadmap to 2026-12-21

## Proposed

Issues carrying `loom:curated`.

- **#222**: Re-run post-layout eye records and measure pd2nw clamp C-V after VDD-side clamp (#210) *(curated)* *(held)*
- **#306**: Guide docs passes that touch README.md drift T1 item 10 and red-line CI *(curated)*
- **#313**: docs: point the item 7 digital blocker at klayout-tools#5002 and complete the README repo-layout tree *(curated)*
- **#796**: cml-driver-eye does not converge on the post-#210 assembly DUT: trapezoidal abort at the first switching edge, method=gear needed *(curated)*

## Proposed (Architect / Hermit)

- **#834**: Grade the post-clamp assembly’s combined pad capacitance against the 2 pF limit *(architect)* *(held)*
- **#608**: Build klt transcripts only when writing PVT logs *(hermit)* *(held)*
- **#838**: Generate one swept PEX request per bench instead of one per supply and rate *(hermit)* *(held)*
- **#839**: Keep record status out of the esd-diode-clamp-cv testbench files *(hermit)*

## Epics

_None._

## Backlog Balance

| Bucket | Count |
|------|-------|
| Operator merge-risk holds | 1 |
| Very important | 2 |
| Important | 7 |
| Ready (`loom:issue`, net of holds/building/open-linked-PRs) | 5 |
| In Progress (`loom:building`) | 5 |
| Held, no other bucket | 2 |
| PRs awaiting review | 4 |
| Approved PRs awaiting merge | 2 |
| Curated | 4 |
| Architect / Hermit proposals | 4 |
| Active epics | 0 |
<!-- guide:plan-body:end -->
