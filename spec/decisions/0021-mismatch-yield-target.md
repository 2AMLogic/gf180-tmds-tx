# DR-0021: Mismatch yield target for DR-0013 rows 1, 2 and 9, per process corner

**Status: Proposed.** Gives DR-0013 §3 rows 1, 2 and 9 (output swing, common
mode, tail current) the yield target the spec does not yet state: at each
process corner separately, at nominal temperature and supply and under the
PDK's Pelgrom mismatch alone, at least a fraction `T` of draws falls inside
the row's **existing** limits, claimed by `klt yield`'s lower-bound rule at
95 % confidence. Recommends `T = 0.99`; the choice is the operator's. Moves
no limit, changes no other `Status` line and re-grades nothing. Needs the
usual ratification.

## Context

DR-0013 §3 gives rows 1, 2 and 9 limits only: swing 400–600 mV, common mode
2.8–3.3 V at nominal `AVCC`, tail current 8–12 mA. Each is a DC quantity of
a current-mode driver that device matching sets, so each is a statistical
row: whether a part meets it is a question about a population, and a corner
matrix cannot answer it. Nothing under `spec/` says what fraction of parts
must meet it (`git grep -i yield -- spec/` has no match at `c545cfd7`), so
no Monte Carlo result, at any sample count, can fail these rows.

The repository already holds the measurement. Campaign
`20261124-101656-6f1607b` (`sim/cml-driver-mismatch/run_yield.py`) ran 200
Monte Carlo draws at each of the five MOS process corners, not pooled, and
cited one `klt yield` report per corner. No draw fell outside any of the
three rows' limits, at any corner. The reports declare no `target_yield`,
because the ratified spec states none (`run_yield.py`'s module docstring
and `signoff/README.md` both say so), so each reads `reported`: "no yield
claim was checked -- the estimates below are reported, never failed".

That is what holds T1 item 6 (analog), "statistical claims carry Monte
Carlo evidence", at `unmet` / `partial_coverage` in `signoff/signoff.json`
(18 of 22 items met). Each of the five citations grades `met`, and
`detail.uncovered_rows` is `["1", "2", "9"]`. Under the pinned grader
(`klayout-tools` 0.10.0) a `reported` yield measurement covers only a row
declared `ratified: false` (klayout-tools#5490, closed 2026-11-22), and
`signoff/analog-spec.json` marks rows 1, 2 and 9 `ratified: true`. The
missing piece is a decision, not a draw: the spec needs a yield target for
these rows before any report can cover them.

## Evidence

Read 2026-12-21 from `main` at `c545cfd7`.

`signoff/signoff.json`, item 6 (analog): `status` `unmet`, `reason`
`partial_coverage`; five citations under
`sim/cml-driver-mismatch/yield/20261124-101656-6f1607b/`, each `met`, each
tagged rows 1, 2 and 9 with `sample_size` `sufficient` and
`negative_control` `detected`; `detail.uncovered_rows` `["1", "2", "9"]`,
`detail.unratified_rows` `[]`. Items 5 and 7 (analog) are the other two
unmet items.

The five reports, one row per corner. Every measurement has `n` = 200 and
no draw outside its limits.

| Corner | `swing_dc` (row 1), mean, Cpk | `vcm_dc` (row 2), mean, Cpk | `itail_dc` (row 9), mean, Cpk | 95 % lower bound |
|---|---|---|---|---|
| `tt` | 0.470144 V, 19.9 | 3.06493 V, 133 | 9.403 mA, 19.9 | 98.17 % |
| `ff` | 0.482753 V, 21.8 | 3.05862 V, 127 | 9.655 mA, 21.8 | 98.17 % |
| `ss` | 0.459196 V, 21.5 | 3.07040 V, 167 | 9.184 mA, 21.5 | 98.17 % |
| `fs` | 0.479723 V, 19.5 | 3.06014 V, 117 | 9.594 mA, 19.5 | 98.17 % |
| `sf` | 0.461531 V, 18.8 | 3.06923 V, 141 | 9.231 mA, 18.8 | 98.17 % |

Each report carries `status: "reported"`, `required_n` 183 (sized for a
±1 % interval half-width, not for a target) and `required_n_for_target`
`null`. The lower bound is the same for all fifteen measurements because
with zero failures it depends on nothing but `n`.

The cost table under Decision 3 was re-derived (`0.025^(1/n)`, the
zero-failure Clopper-Pearson lower bound at two-sided 95 %) and
cross-checked against the pinned tool. `klt yield` from
`klayout-tools[yield]==0.10.0`, run read-only over each committed
`samples_<corner>.json` with a `--limits` file declaring a `target_yield`,
reports `required_n_for_target` 183, 368, 736 and 1365 for `T` = 0.98,
0.99, 0.995 and 0.9973. No simulation is involved. At `T` = 0.98 all five
corners grade `pass` on the committed 200 draws. At each of the other three
all five grade `fail` with `sample_size.verdict` `insufficient`: no draw
failed, the campaigns are too small to make the claim.

## Decision

### 1. The claim

For each of the five process corners `tt`, `ff`, `ss`, `fs` and `sf`,
evaluated separately and never pooled, and for each of rows 1, 2 and 9: at
27 °C with `VDD` and `AVCC` at their 3.3 V nominals, every device parameter
at its corner value except the PDK's Pelgrom mismatch on the four driver
transistors, the yield of the row — the fraction of the population whose
measurement falls inside the row's DR-0013 limits — is **at least `T`**.

### 2. How it is graded

By `klt yield`'s own rule, adopted unchanged:

- The limits are the rows' existing ones: 400–600 mV (`swing_dc`), 2.8–3.3 V
  (`vcm_dc`), 8–12 mA (`itail_dc`). None moves.
- A measurement declares `target_yield: T` and passes only if the lower
  bound of its empirical, Clopper-Pearson interval reaches `T`, inclusively.
  The confidence stays two-sided 95 %, the default the committed reports
  carry.
- The gate is the empirical bound, not the fitted-normal one. With no
  failing draw that bound is `0.025^(1/n)` whatever the Cpk, so the sample
  count, not the margin, decides whether the claim can be made.
- A report's status is `pass` only when all three of its measurements pass.

### 3. What each `T` costs

Zero-failure Clopper-Pearson at two-sided 95 %, the same arithmetic as the
98.2 % the committed reports carry. Any other `T` costs
`ceil(ln 0.025 / ln T)` draws per corner at zero failures.

| `T` | Smallest `n`, no failing draw | Round size that clears it | Against the committed campaign (`n` = 200) |
|---|---|---|---|
| 0.98 | 183 (98.00 %) | 200 (98.17 %) | passes as it stands |
| 0.99 | 368 (99.00 %) | 400 (99.08 %) | fails; needs a fresh campaign |
| 0.995 | 736 (99.50 %) | 750 (99.51 %) | fails; needs a fresh campaign |
| 0.9973 | 1365 (99.73 %) | 1400 (99.74 %) | fails; needs a fresh campaign |

At these sizes the claim tolerates no failing draw: one failure in 400
lowers the bound to 98.62 %, below 0.99. Tolerating one failure takes
`n` ≥ 555 at `T` = 0.99 and `n` ≥ 2062 at `T` = 0.9973.

None of these values comes from a standard: no document in this repository
states a yield requirement for these rows. What each one is:

- **0.98** is not a quality level. It is the lower bound the committed
  campaign was already sized for: a ±1 % interval half-width at zero
  failures is the same condition as a 98 % lower bound (`required_n` 183).
- **0.99** is the smallest round target above what the committed evidence
  already proves. `klt yield`'s own documentation uses it in its worked
  example; that makes it conventional to the tool, not sourced.
- **0.995** is a point between 0.99 and the 3σ level, with no independent
  justification.
- **0.9973** is the ±3σ mass of a normal distribution, the conventional
  three-sigma quality figure. The number is parametric; the gate in
  Decision 2 is not.

### 4. Recommendation

**`T = 0.99`.** The choice is the operator's. This record ranks the
options; it does not ratify one.

1. **0.99 — recommended.** It is the smallest round target that needs
   evidence the repository does not yet have: every corner must be re-run
   at `n` ≥ 368, twice the committed draws per corner at a round 400.
2. **0.9973 — the alternative if a conventional quality level is wanted.**
   It needs no further justification, at 6.8 times the committed draws per
   corner.
3. **0.995 — not recommended separately.** It costs a fresh campaign
   without either reason above. An operator who wants more than 0.99 is
   better served by 0.9973.
4. **0.98 — not recommended.** It is exactly what the committed 200 draws
   already clear, so choosing it now sets the target from the result. The
   item would grade `met` without a new draw, and the yield claim would
   restate the sample-size verdict the reports already carry. The pinned
   grader's documentation names this practice, "declare a `target_yield`
   the campaign was known to clear", as the workaround its rule for
   unratified rows exists to remove. If no fresh campaign can be run, 0.98
   is what the committed evidence honestly supports; that would be the
   reason to record, and it closes the item without adding evidence.

### 5. Scope limits

- **Mismatch only.** The variation is the PDK's Pelgrom injection
  (`nfet_03v3_dss`, `sw_stat_mismatch=1`) on the four transistors of the
  driver. It says nothing about the pad ring or the ESD structures.
- **Nominal temperature and supply, per corner.** The claim holds at 27 °C
  and 3.3 V at each process corner. The full PVT matrix of DR-0013 §1 stays
  item 5's deterministic evidence: this record extends no row across
  temperature or supply, and no mismatch × PVT grid is claimed.
- **Rows 1, 2 and 9 only.** Rows 4, 5, 6 and 8 keep their existing "no
  Monte Carlo claim" disclosure (`signoff/README.md`). Extending `T` to
  another row is a further decision record.
- **No change to any limit, to DR-0013's text or to any other record's
  `Status` line.**

## Alternatives considered

- **Declare `target_yield` in the `run_yield.py` request with no spec
  record.** Rejected: it makes the claim without ratifying it. CLAUDE.md
  routes spec changes through `spec/` with a decision record, and a target
  chosen in a driver is a target nobody ratified.
- **Mark rows 1, 2 and 9 `ratified: false` in `signoff/analog-spec.json` so
  a `reported` citation covers them.** Rejected: it downgrades three
  ratified rows to pass a gate, which is the relaxation CLAUDE.md forbids.
- **Wait for a grader change.** Rejected: klayout-tools#5490 was scoped so
  that a `reported` measurement covers only an unratified row, by design. A
  ratified row "still needs a measurement graded against a declared
  target". A later `klt` release does not remove the need for this
  decision.
- **Pool the five corners into one claim.** Rejected: a strong corner could
  carry a weak one, and it breaks the per-corner shape the campaign and the
  grader's citations already have.
- **Grade on a parametric criterion instead** (`yield.normal`, Cpk, or
  `klt yield`'s optional `target_sigma`). Rejected as the claim: the design
  clears every row by Cpk ≥ 18.8, but the samples never visited the tail a
  normal fit extrapolates into. The empirical bound is the claim `klt
  yield` makes; adopting another one here would need its own justification.

## Consequences

- `spec/tmds-tx.md`: this record is linked from "Further decision records
  (index)". Nothing else in the spec changes.
- This is a tightening. It gives rows 1, 2 and 9 a way to fail and takes
  none away: no limit moves, and no result is re-labelled.
- **Ratifying a `T` does not by itself close item 6.** It makes the
  follow-up possible, and that work is filed after the operator rules, not
  now: declare `target_yield` in `run_yield.py`'s requests, run each corner
  at the `n` the target needs, cite the new reports and regenerate
  `signoff/signoff.json`. A fresh campaign is a new record under a new id;
  the committed one stays, append-only.
- **At `T` = 0.99 the committed campaign cannot be the evidence.** Declaring
  the target on the existing 200-draw reports would grade item 6
  `unmet` / `undersized_sample`: a truer reason than today's
  `partial_coverage`, but not a pass. The item stays unmet until the fresh
  campaign lands.
- **At `T` = 0.98 the committed campaign is the evidence.** The follow-up
  is a re-derivation and re-citation with no new draws, and the item can
  grade `met` on the campaign that exists.
- The campaign discipline is unchanged and still graded: a recorded seed, a
  recorded sample count, a detected negative control, combined with the
  process corners.
- Until then the committed reports stay `reported` and
  `signoff/signoff.json` stays as committed. No re-grade is claimed here.

## Status

**Proposed.** The operator chooses `T` from Decision 3; the recommendation
is 0.99. On ratification this line reads `Accepted` with the chosen value,
and the follow-up work is filed.
