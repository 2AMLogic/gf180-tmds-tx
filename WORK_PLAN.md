# Work Plan

This document is regenerated automatically by the Guide triage agent from
current GitHub label state. The region between the markers below is
machine-generated and is overwritten wholesale on each update; nothing
outside the markers is touched. See `.claude/skills/loom-guide/guide.md`
for the generation logic.

<!-- guide:plan-body:start -->
_Generated: 2026-12-21T23:44:18Z (snapshot; compare against live labels)_
## Operator Attention: Merge-Risk-Hold Pileup

Judge-approved PRs under a hold (`loom:blocked` or `loom:operator`) — a human merge decision, or the prerequisite shown, is missing.

- **#368**: fix(signoff): stop README churn drifting item 10; add pin tripwire and re-attest *(held)*
- **#856**: docs(spec): propose DR-0021, a per-corner mismatch yield target *(held: champion merge-risk hold)*
- **#873**: docs(spec): index DR-0019 and re-attest the item 10 envelope *(held)*

## Very Important

`loom:very-important` (one counts per workspace); every stage takes these first.

- **#222**: Re-run post-layout eye records and measure pd2nw clamp C-V after VDD-side clamp (#210)

## Important

`loom:important`; taken before unlabelled work.

- **#230**: T1 item 7 (analog): klt pex report on the post-clamp pad-ring assembly *(held)*
- **#306**: Guide docs passes that touch README.md drift T1 item 10 and red-line CI
- **#313**: docs: complete the README repo-layout tree and re-attest item 10
- **#831**: Draft DR-0021 (Proposed): a ratifiable yield target for DR-0013 rows 1, 2 and 9, the missing decision holding T1 item 6 (analog) at partial_coverage
- **#834**: Grade the post-clamp assembly’s combined pad capacitance against the 2 pF limit *(held)*
- **#843**: Draft a Proposed decision record sourcing the rise/fall, eye and jitter spec rows from DVI 1.0 chapter 4
- **#846**: Measure how the extracted final mux changes its drive swing and the driver output across PVT *(held)*
- **#851**: Re-sign off the three analog layouts under the pinned release before post-layout evidence is taken on them *(held)*
- **#859**: two-leg pad at 668 um clamp per leg exceeds the 2 pF pad budget: 2.223 pF with the pad at the receiver rail's 3.3 V, 1.971 pF on a metal lower bound at pad = VDD (ss, 125 C, 2.97 V) *(held)*

## Ready

Human-approved issues (`loom:issue`) ready for implementation — excluding held (`loom:blocked`/`loom:operator`/`loom:frozen`), `loom:building`, and issues with an open linked PR (native admission `OPEN_PR`; listed under Issues with Open PRs).

- **#879**: Limit characterization citation inventory to flat evidence records

## Issues with Open PRs (Not Dispatchable)

`loom:issue` issues an open linked PR already holds — native admission would refuse them (`OPEN_PR`); listed with the PR and its stage, not counted above.

- **#306**: Guide docs passes that touch README.md drift T1 item 10 and red-line CI — open PR #368 (held)

## In Progress

Issues currently being built (`loom:building`).

- **#313**: docs: complete the README repo-layout tree and re-attest item 10
- **#819**: Verify the reported process and temperature before labeling a batch PVT point
- **#830**: Drop two never-read parameters from the yield request writer and the evidence record lint
- **#831**: Draft DR-0021 (Proposed): a ratifiable yield target for DR-0013 rows 1, 2 and 9, the missing decision holding T1 item 6 (analog) at partial_coverage
- **#843**: Draft a Proposed decision record sourcing the rise/fall, eye and jitter spec rows from DVI 1.0 chapter 4
- **#849**: Stagger the serializer's two output bits by half a clock period for the final mux
- **#858**: spec/tmds-tx.md's decision-record index omits DR-0019
- **#871**: Use one PEX measurement helper for node rewrites and limits

## PRs Awaiting Review

PRs waiting on Judge (`loom:review-requested`).

- **#828**: fix: verify a batch receipt's process and temperature per point
- **#854**: refactor: drop never-read parameters from the yield request writer and record lint
- **#862**: docs: complete README layout tree and re-attest item 10 envelope *(held)*
- **#875**: refactor: fold pex measurement translation into the graded helper

## Approved (Awaiting Merge)

PRs that passed review (`loom:pr`); unmarked PRs are queued for Champion auto-merge, PRs marked `*(held …)*` are not (the hold decides).

- **#368**: fix(signoff): stop README churn drifting item 10; add pin tripwire and re-attest — closes #306 *(held)*
- **#856**: docs(spec): propose DR-0021, a per-corner mismatch yield target — closes #831 *(held: champion merge-risk hold)*
- **#868**: docs(spec): add DR-0023 citing DVI 1.0 chapter 4 for rows 3, 5 and 6 — closes #843
- **#873**: docs(spec): index DR-0019 and re-attest the item 10 envelope — closes #858 *(held)*

## Proposed

Issues carrying `loom:curated`.

- **#222**: Re-run post-layout eye records and measure pd2nw clamp C-V after VDD-side clamp (#210) *(curated)*
- **#306**: Guide docs passes that touch README.md drift T1 item 10 and red-line CI *(curated)*
- **#313**: docs: complete the README repo-layout tree and re-attest item 10 *(curated)*
- **#825**: Close DR-0017's open duty-cycle jitter term: no bench measures it, and the row-4 DJ checks are blind to clock duty *(curated)* *(held)*
- **#858**: spec/tmds-tx.md's decision-record index omits DR-0019 *(curated)*

## Proposed (Architect / Hermit)

- **#834**: Grade the post-clamp assembly’s combined pad capacitance against the 2 pF limit *(architect)* *(held)*
- **#851**: Re-sign off the three analog layouts under the pinned release before post-layout evidence is taken on them *(architect)* *(held)*
- **#608**: Build klt transcripts only when writing PVT logs *(hermit)* *(held)*
- **#838**: Generate one swept PEX request per bench instead of one per supply and rate *(hermit)* *(held)*
- **#839**: Keep record status out of the esd-diode-clamp-cv testbench files *(hermit)* *(held)*
- **#860**: Retire the single-use Spot campaign runner now that the batch backend records full grids *(hermit)* *(held)*
- **#863**: Retire the standalone gate-level sim run: it never applies the SDF (reopens #509 on new evidence) *(hermit)* *(held)*
- **#865**: Retire run_mc.py: keep run_yield.py as the single CML mismatch campaign driver *(hermit)* *(held)*

## Epics

_None._

## Backlog Balance

| Bucket | Count |
|------|-------|
| Operator merge-risk holds | 3 |
| Very important | 1 |
| Important | 9 |
| Ready (`loom:issue`, net of holds/building/open-linked-PRs) | 1 |
| In Progress (`loom:building`) | 8 |
| Held, no other bucket | 3 |
| PRs awaiting review | 4 |
| Approved PRs awaiting merge | 4 |
| Curated | 5 |
| Architect / Hermit proposals | 8 |
| Active epics | 0 |
<!-- guide:plan-body:end -->
