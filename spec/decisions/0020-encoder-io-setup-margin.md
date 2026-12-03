# DR-0020: Correction — the encoder STA flow's zero I/O delay is the most optimistic setup assumption, not a pessimistic one

**Status: Proposed.** Corrects one sentence of DR-0009's "Measured outcome"
in `spec/tmds-tx.md` — the paragraph beginning "Worst-corner Fmax is
75.83 MHz", where the +0.2799 ns margin is quoted and the flow's
`set_input_delay 0`/`set_output_delay 0` boundary assumptions are called
"deliberately pessimistic". Relaxes no ratified number and changes no
requirement, decision, SDC constraint or archived record; it records only
what the margin does and does not measure. Needs the usual ratification.

## Context

DR-0009 closes 720p60 setup at all five 3.3 V corners, worst at
`ss_125C_3v00` with +0.2799 ns, and the spec describes that as a pass
"under this flow's deliberately pessimistic `set_input_delay 0`/
`set_output_delay 0` boundary assumptions". The reading is backwards. Zero
external input and output delay reserve the whole clock cycle for the
encoder's input-to-register and register-to-output paths — no external
logic delay and no capture setup time is charged against them — which is the
most optimistic choice the constraints legally allow. A real budget only
takes slack away from those paths.

The flow's own constraint text already says so: `flow/sta_tmds_encoder.py`'s
docstring, the SDC it generates and the evidence record's "Constraints
applied" paragraph all call it "the most optimistic legal choice". The
"deliberately pessimistic" sentence arrived with DR-0009's landing (#121),
in both the spec and `flow/README.md`; #477 corrects the flow-side copies
and this record the spec's.

## Evidence

Read 2026-12-03 from the archived log on `main` (last changed in `09827ceb`,
#121), `flow/tmds_encoder/reports/20260817-110611-37e197a.sta_ss_125C_3v00_720p60.log`
(record `flow/tmds_encoder/records/20260817-110611-37e197a.md`):

| Section | Startpoint | Endpoint | Slack |
|---|---|---|---|
| `=== SETUP_WORST ===` (max-delay path) | `_592_` (rising edge-triggered flip-flop clocked by clk) | `_599_` (rising edge-triggered flip-flop clocked by clk) | +0.2799 ns (MET) |
| `=== REG2REG_SETUP ===` | `_592_` (same path) | `_599_` (same path) | +0.2799 ns (MET) |

The max-delay path's data arrival is 13.9254 ns against a data required time
of 14.2053 ns. Both endpoints are flip-flops: the path is
register-to-register, so no `set_input_delay` or `set_output_delay` enters
its slack. It is also the whole-design worst path, which is why the two Fmax
figures coincide at 75.83 MHz (`1000 / (13.4680 − 0.2799)`). The only
boundary path in the log is the hold report's `rst` (input port) → `_587_`,
and it shows `input external delay 0.0000`.

## Decision

Correct the interpretation only, in DR-0009's "Worst-corner Fmax is
75.83 MHz" paragraph:

- Zero external input and output delay leave the full cycle for the
  encoder's I/O paths. This is the **most optimistic** legal setup
  assumption, not a pessimistic one.
- A positive input or output setup budget reduces the slack of the
  corresponding boundary paths and can change which path limits the block.
- The archived worst path is register-to-register (`_592_` → `_599_`).
  Changing only the I/O delays leaves its +0.2799 ns intact, so the
  register-to-register verdict is unconditional and the whole-design verdict
  is conditional on the zero I/O delays.
- The measurement establishes no specific integration budget.
- Everything else stands as recorded: the five-corner pass, +0.2799 ns at
  `ss_125C_3v00` (2.1% of the 13.4680 ns period), 75.83 MHz worst-corner
  Fmax against the 74.25 MHz target, and the **margin-limited** verdict.

This record reads the setup margin only; it does not re-read the hold
verdict, which DR-0009 reports separately.

## Alternatives considered

- **Leave the spec sentence and rely on the flow's corrected text.**
  Rejected: the ratified spec is what an integrator reads for the block's
  timing result, and as written it contradicts the flow that produced the
  number.
- **Assign an interface budget now, or re-run STA with one.** Rejected here:
  no block-boundary budget has been ratified, assigning one is a decision of
  its own, and #483 excludes SDC changes, re-runs and edits to archived
  evidence.
- **Leave DR-0009's text untouched and add only a pointer** (DR-0019's
  approach to DR-0011). Rejected: DR-0019 shields a ratified *decision*
  whose numbers were transposed. Here the decision — the four-stage
  pipeline — and every number are right; only a characterization of the
  flow's constraints is wrong, so rewording the sentence is the smaller
  change.

## Consequences

- `spec/tmds-tx.md`: the one paragraph of DR-0009 is reworded and this
  record is linked from "Further decision records (index)". The corner
  table, every timing value and every other decision are unchanged.
- No SDC, RTL, flow-script or archived-record change. `flow/README.md`'s copy
  of the old wording is #477's to correct, not this record's.
- Once a real I/O budget is ratified for this block, STA must be re-run with
  it before the 720p60 result is quoted for integration: each boundary
  path's slack drops by its budget, and one of them may replace
  `_592_` → `_599_` as the limiting path. That re-run is a new decision
  record, not an edit to this one.

## Status

**Proposed.**
