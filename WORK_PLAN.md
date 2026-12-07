# Work Plan

This document is regenerated automatically by the Guide triage agent from
current GitHub label state. The region between the markers below is
machine-generated and is overwritten wholesale on each update; nothing
outside the markers is touched. See `.claude/skills/loom-guide/guide.md`
for the generation logic.

<!-- guide:plan-body:start -->
_Generated: 2026-12-07T11:50:42Z (snapshot; compare against live labels)_
## Operator Attention: Merge-Risk-Hold Pileup

Judge-approved PRs under a hold (`loom:blocked` or `loom:operator`) — a human merge decision, or the prerequisite shown, is missing.

_None._

## Very Important

`loom:very-important` (one counts per workspace); every stage takes these first.

- **#408**: Collect the corrected row-9 Monte Carlo evidence for PR #407 on a batch submit worker *(held)*

## Important

`loom:important`; taken before unlabelled work.

- **#222**: Re-run post-layout eye records and measure pd2nw clamp C-V after VDD-side clamp (#210) *(held)*
- **#230**: T1 item 7 (analog): klt pex report on the post-clamp pad-ring assembly *(held)*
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
- **#254**: Adopt the common artifact store for sim evidence (manifests in git, bytes via klt artifact)
- **#306**: Guide docs passes that touch README.md drift T1 item 10 and red-line CI
- **#504**: Share batch analysis validation between dry-run and submission
- **#508**: Remove the SPICE half of layout/scripts/filter_pnr_utility_cells.py: no caller since #190, and the default --form is a silent no-op
- **#509**: flow: retire gate_level_sim_tmds_encoder.py's hand-rolled SDF run, superseded by the graded klt envelope (#502); keep the library filter
- **#513**: Derive Monte Carlo fleet job IDs from staging rows
- **#518**: Collect local PVT grid results directly from the workers

## PRs Awaiting Review

PRs waiting on Judge (`loom:review-requested`).

- **#368**: fix(signoff): stop README churn drifting item 10; add pin tripwire and re-attest *(held)*
- **#505**: fix(sim): run the batch grid preflight in the --dry-run preview
- **#507**: feat(sim): record the esd-clamp-cv grid as a Spot repo-script campaign, manifest-forward
- **#516**: refactor(sim): derive run_mc job ids from the fleet staging rows
- **#517**: docs: distinguish graded and historical TMDS encoder SDF runs

## Approved (Awaiting Merge)

PRs that passed review (`loom:pr`); unmarked PRs are queued for Champion auto-merge, PRs marked `*(held …)*` are not (the hold decides).

- **#512**: chore(loom): resync installed Loom to v0.20.103
- **#514**: refactor: drop unused SPICE form from filter_pnr_utility_cells.py — closes #508

## Proposed

Issues carrying `loom:curated`.

- **#158**: Champion: Merge-Risk Hold Digest *(curated)* *(held)*
- **#222**: Re-run post-layout eye records and measure pd2nw clamp C-V after VDD-side clamp (#210) *(curated)* *(held)*
- **#229**: T1 items 5 and 6 (analog): klt sim envelopes per spec row and a klt yield report for the mismatch campaign *(curated)*
- **#254**: Adopt the common artifact store for sim evidence (manifests in git, bytes via klt artifact) *(curated)*
- **#306**: Guide docs passes that touch README.md drift T1 item 10 and red-line CI *(curated)*
- **#313**: docs: point the item 7 digital blocker at klayout-tools#5002 and complete the README repo-layout tree *(curated)* *(held)*
- **#317**: Filter ngspice's 'Reference value :' progress trace out of harness logs: 96% of what survives .options noinit *(curated)* *(held)*
- **#370**: sim/harness batch: opt in to options.stage_model_inputs and re-run the one-point fleet probe with the client's own model closure *(curated)* *(held)*
- **#404**: cml-driver-eye-realmux: row-5 rise/fall checks (added by #379) fail at 38/90 corners -- the TRIG/TARG edge indices do not fit the real-mux waveform *(curated)* *(held)*
- **#508**: Remove the SPICE half of layout/scripts/filter_pnr_utility_cells.py: no caller since #190, and the default --form is a silent no-op *(curated)*
- **#509**: flow: retire gate_level_sim_tmds_encoder.py's hand-rolled SDF run, superseded by the graded klt envelope (#502); keep the library filter *(curated)*

## Proposed (Architect / Hermit)

_None._

## Epics

_None._

## Backlog Balance

| Bucket | Count |
|------|-------|
| Operator merge-risk holds | 0 |
| Very important | 1 |
| Important | 4 |
| Ready (`loom:issue`, net of holds/building/open-linked-PRs) | 0 |
| In Progress (`loom:building`) | 8 |
| Held, no other bucket | 0 |
| PRs awaiting review | 5 |
| Approved PRs awaiting merge | 2 |
| Curated | 11 |
| Architect / Hermit proposals | 0 |
| Active epics | 0 |
<!-- guide:plan-body:end -->
