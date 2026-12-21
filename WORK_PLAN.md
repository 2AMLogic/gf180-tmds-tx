# Work Plan

This document is regenerated automatically by the Guide triage agent from
current GitHub label state. The region between the markers below is
machine-generated and is overwritten wholesale on each update; nothing
outside the markers is touched. See `.claude/skills/loom-guide/guide.md`
for the generation logic.

<!-- guide:plan-body:start -->
_Generated: 2026-12-21T07:58:33Z (snapshot; compare against live labels)_
## Operator Attention: Merge-Risk-Hold Pileup

Judge-approved PRs under a hold (`loom:blocked` or `loom:operator`) — a human merge decision, or the prerequisite shown, is missing.

- **#368**: fix(signoff): stop README churn drifting item 10; add pin tripwire and re-attest *(held)*

## Very Important

`loom:very-important` (one counts per workspace); every stage takes these first.

- **#222**: Re-run post-layout eye records and measure pd2nw clamp C-V after VDD-side clamp (#210)

## Important

`loom:important`; taken before unlabelled work.

- **#230**: T1 item 7 (analog): klt pex report on the post-clamp pad-ring assembly *(held)*
- **#306**: Guide docs passes that touch README.md drift T1 item 10 and red-line CI

## Ready

Human-approved issues (`loom:issue`) ready for implementation — excluding held (`loom:blocked`/`loom:operator`/`loom:frozen`), `loom:building`, and issues with an open linked PR (native admission `OPEN_PR`; listed under Issues with Open PRs).

_None._

## Issues with Open PRs (Not Dispatchable)

`loom:issue` issues an open linked PR already holds — native admission would refuse them (`OPEN_PR`); listed with the PR and its stage, not counted above.

- **#306**: Guide docs passes that touch README.md drift T1 item 10 and red-line CI — open PR #368 (held)

## In Progress

Issues currently being built (`loom:building`).

- **#222**: Re-run post-layout eye records and measure pd2nw clamp C-V after VDD-side clamp (#210)
- **#780**: Reuse the deterministic request builder in whole-grid signoff envelopes
- **#786**: Use one exact-once check for returned PVT grids
- **#788**: Reuse exclusive creation for signoff envelope files
- **#791**: docs: report_points docstring says a batch point marked failed can still be graded

## PRs Awaiting Review

PRs waiting on Judge (`loom:review-requested`).

_None._

## Approved (Awaiting Merge)

PRs that passed review (`loom:pr`); unmarked PRs are queued for Champion auto-merge, PRs marked `*(held …)*` are not (the hold decides).

- **#368**: fix(signoff): stop README churn drifting item 10; add pin tripwire and re-attest — closes #306 *(held)*
- **#783**: refactor: build signoff envelopes through the shared klt sim builder — closes #780
- **#790**: refactor: share one exact-once check for returned PVT grids — closes #786
- **#793**: fix: create signoff envelope files exclusively, not check-then-write — closes #788
- **#794**: docs: correct the report_points docstring on batch point grading — closes #791

## Proposed

Issues carrying `loom:curated`.

- **#222**: Re-run post-layout eye records and measure pd2nw clamp C-V after VDD-side clamp (#210) *(curated)*
- **#306**: Guide docs passes that touch README.md drift T1 item 10 and red-line CI *(curated)*
- **#313**: docs: point the item 7 digital blocker at klayout-tools#5002 and complete the README repo-layout tree *(curated)*
- **#404**: cml-driver-eye-realmux: row-5 rise/fall checks (added by #379) fail at 38/90 corners -- the TRIG/TARG edge indices do not fit the real-mux waveform *(curated)*
- **#791**: docs: report_points docstring says a batch point marked failed can still be graded *(curated)*

## Proposed (Architect / Hermit)

- **#608**: Build klt transcripts only when writing PVT logs *(hermit)* *(held)*

## Epics

_None._

## Backlog Balance

| Bucket | Count |
|------|-------|
| Operator merge-risk holds | 1 |
| Very important | 1 |
| Important | 2 |
| Ready (`loom:issue`, net of holds/building/open-linked-PRs) | 0 |
| In Progress (`loom:building`) | 5 |
| Held, no other bucket | 1 |
| PRs awaiting review | 0 |
| Approved PRs awaiting merge | 5 |
| Curated | 5 |
| Architect / Hermit proposals | 1 |
| Active epics | 0 |
<!-- guide:plan-body:end -->
