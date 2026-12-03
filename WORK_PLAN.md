# Work Plan

This document is regenerated automatically by the Guide triage agent from
current GitHub label state. The region between the markers below is
machine-generated and is overwritten wholesale on each update; nothing
outside the markers is touched. See `.claude/skills/loom-guide/guide.md`
for the generation logic.

<!-- guide:plan-body:start -->
_Generated: 2026-12-03T08:26:42Z (snapshot; compare against live labels)_
## Operator Attention: Merge-Risk-Hold Pileup

Judge-approved PRs under a hold (`loom:blocked` or `loom:operator`) — a human merge decision, or the prerequisite shown, is missing.

_None._

## Very Important

`loom:very-important` (one counts per workspace); every stage takes these first.

_None._

## Important

`loom:important`; taken before unlabelled work.

- **#222**: Re-run post-layout eye records and measure pd2nw clamp C-V after VDD-side clamp (#210) *(held)*
- **#306**: Guide docs passes that touch README.md drift T1 item 10 and red-line CI
- **#406**: sim/harness batch per-point path: UI-normalised measures (trise_ui_*, tfall_ui_*, dj_ui_*) come back error in klt sim reports -- batch._measurements emits exprs that read .meas results *(held)*

## Ready

Human-approved issues (`loom:issue`) ready for implementation — excluding held (`loom:blocked`/`loom:operator`/`loom:frozen`), `loom:building`, and issues with an open linked PR (native admission `OPEN_PR`; listed under Issues with Open PRs).

_None._

## Issues with Open PRs (Not Dispatchable)

`loom:issue` issues an open linked PR already holds — native admission would refuse them (`OPEN_PR`); listed with the PR and its stage, not counted above.

_None._

## In Progress

Issues currently being built (`loom:building`).

- **#229**: T1 items 5 and 6 (analog): klt sim envelopes per spec row and a klt yield report for the mismatch campaign
- **#306**: Guide docs passes that touch README.md drift T1 item 10 and red-line CI
- **#478**: rtl/README.md still says flow/ is empty and has nothing to synthesize
- **#483**: spec/tmds-tx.md still calls the zero I/O delay STA assumptions pessimistic

## PRs Awaiting Review

PRs waiting on Judge (`loom:review-requested`).

- **#368**: fix(signoff): stop README churn drifting item 10; add pin tripwire and re-attest *(held)*
- **#482**: docs: replace rtl/README.md's stale "flow/ is empty" claim with the encoder flow inventory

## Approved (Awaiting Merge)

PRs that passed review (`loom:pr`); unmarked PRs are queued for Champion auto-merge, PRs marked `*(held …)*` are not (the hold decides).

- **#485**: docs(spec): read zero I/O delay as optimistic in DR-0009, add DR-0020 — closes #483

## Proposed

Issues carrying `loom:curated`.

- **#158**: Champion: Merge-Risk Hold Digest *(curated)* *(held)*
- **#222**: Re-run post-layout eye records and measure pd2nw clamp C-V after VDD-side clamp (#210) *(curated)* *(held)*
- **#229**: T1 items 5 and 6 (analog): klt sim envelopes per spec row and a klt yield report for the mismatch campaign *(curated)*
- **#254**: Adopt the common artifact store for sim evidence (manifests in git, bytes via klt artifact) *(curated)* *(held)*
- **#306**: Guide docs passes that touch README.md drift T1 item 10 and red-line CI *(curated)*
- **#313**: docs: point the item 7 digital blocker at klayout-tools#5002 and complete the README repo-layout tree *(curated)* *(held)*
- **#317**: Filter ngspice's 'Reference value :' progress trace out of harness logs: 96% of what survives .options noinit *(curated)* *(held)*
- **#370**: sim/harness batch: opt in to options.stage_model_inputs and re-run the one-point fleet probe with the client's own model closure *(curated)* *(held)*
- **#404**: cml-driver-eye-realmux: row-5 rise/fall checks (added by #379) fail at 38/90 corners -- the TRIG/TARG edge indices do not fit the real-mux waveform *(curated)* *(held)*
- **#478**: rtl/README.md still says flow/ is empty and has nothing to synthesize *(curated)*
- **#483**: spec/tmds-tx.md still calls the zero I/O delay STA assumptions pessimistic *(curated)*

## Proposed (Architect / Hermit)

_None._

## Epics

_None._

## Backlog Balance

| Bucket | Count |
|------|-------|
| Operator merge-risk holds | 0 |
| Very important | 0 |
| Important | 3 |
| Ready (`loom:issue`, net of holds/building/open-linked-PRs) | 0 |
| In Progress (`loom:building`) | 4 |
| Held, no other bucket | 3 |
| PRs awaiting review | 2 |
| Approved PRs awaiting merge | 1 |
| Curated | 11 |
| Architect / Hermit proposals | 0 |
| Active epics | 0 |
<!-- guide:plan-body:end -->
