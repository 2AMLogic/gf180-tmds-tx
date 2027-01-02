# sim/ — evidence record format

This directory holds simulation testbenches and their results. Results are
**append-only evidence**: once a record is written, it is never edited or
deleted. A re-run — even one that corrects a mistake — mints a new record
with a new ID; a correction references the record it supersedes rather than
overwriting it in place.

This convention exists because CLAUDE.md commits this repo to two rules that
need a concrete schema to be enforceable:

- **Verification is the product.** No claim without a testbench. Every
  recorded result carries the full PVT corner matrix (−40/27/125 °C, ±10%
  supply, process corners) unless the record explicitly states why a subset
  was used.
- **`sim/` is append-only evidence.** Re-runs get new records; records are
  never edited or deleted.

**This file is the authoritative convention.** The corner runner that produces
records in this format — how to run it, how to write a testbench, PDK
resolution, corner definitions — is documented in
[`sim/harness/README.md`](harness/README.md). If the harness and this document
ever disagree, this document wins and the harness is the thing that gets fixed.

This harness is ported from [`2AMLogic/gf180-bandgap`](https://github.com/2AMLogic/gf180-bandgap)'s
`sim/harness/` (issue #8), which is itself the origin of the convention below.
Everything in "Directory / naming convention" and "Summary record format"
through **Supersedes** is unchanged from that source. This repo's own
adaptation — because this block's claims are high-speed *transient* (eye/
jitter) claims against two distinct ratified operating points, not the DC/
op-point claims gf180-bandgap and `2AMLogic/gf180-gate-driver` make — is the
**bit-rate axis** and the **Operating point** / **Transient settings** record
fields, both called out explicitly below.

## PDK variant

`sim/pdk.json` pins `gf180mcuD`, per **DR-0010**
(`spec/decisions/0010-pdk-variant.md`, issue #9) as corrected by the
operator's amendment ruling (2026-08-19T04:35:28Z): every observed tape-out
path for these canaries runs through wafer.space's GF180MCU shuttle, whose
advertised stack is `gf180mcuD`. `layout/` artifacts committed under
`layout/` (from issue #2 onward) were originally drawn against `gf180mcuC`
and have since been regenerated and re-signed off against `gf180mcuD`
(issue #127, closed, DR-0010's amendment). `spec/tmds-tx.md`'s
DR-0002 citation of `gf180mcuD` is qualified by DR-0010's Status-line note
(DR-0005's own `gf180mcuD` citation is superseded in full, via DR-0011).

**This pin changes no numeric result already recorded by this harness.**
DR-0010's own survey diffed both variants directly: `libs.tech/ngspice/`
(the SPICE device models every `sim/` record actually reads) is
byte-for-byte identical between `gf180mcuC` and `gf180mcuD`, and the Metal5
parasitic-capacitance coefficients `design/esd-capacitance-budget.md`'s
figures were computed from are likewise identical. The two variants differ
*only* in Metal5 (top-metal) width/spacing/area DRC thresholds and sheet
resistance — a layout-side concern, not a SPICE-model-side one. So every
`sim/*/records/*.md` record's citation, whichever variant it names, remains
valid evidence for the number it reports — per this directory's own
append-only convention, a correction references what it supersedes rather
than rewriting history in place. New records should cite `gf180mcuD`,
matching this file's pin, going forward.

## The PVT matrix (ratified — DR-0013)

**DR-0013** (`spec/decisions/0013-operating-conditions.md`, issue #9)
ratifies exactly the matrix this harness already used as a working default:
**−40/27/125 °C, ±10% supply, the five classic MOS corners** (`tt`/`ff`/
`ss`/`fs`/`sf`) as the minimum for every recorded result, **plus
resistor/BJT skews** (`res_ff`/`res_ss`/`bjt_ff`/`bjt_ss`,
`sim/harness/corners.py`'s `full` corner set) required specifically for any
claim depending on resistor or BJT device parameters — the same defaults
`matrix_conformance()` enforces below. This is now a **spec-derived
requirement**, not merely a working default: do not narrow this matrix to
make runs cheaper; every record in this repo mints evidence against the
full matrix above unless it states a subset justification (see
"Append-only rule" below), and a narrower default would silently weaken
every future record's PVT coverage. DR-0013 also fixes the nominal
supply/tolerance for both this block's own 3.3 V domain and the
receiver-side termination rail (`AVCC`) — see that record for the full
table, and its enumerated pass/fail spec rows.

## The bit-rate axis

`spec/tmds-tx.md` §1 defines two distinct operating points: **742.5 Mbps/
lane** (720p60, the target) and **270 Mbps/lane** (480p, the fallback). A
transient result taken at one is not evidence for the other — this is why
the bit rate is a first-class grid axis (`sim/harness/corners.py`'s
`PvtPoint.rate_mbps`, cross-producted with process × temperature × supply
exactly like any other axis), not a testbench-level constant. A DC/op-point
testbench (no transient claim, no rate axis) behaves identically to the
un-adapted gf180-bandgap harness — this axis is opt-in per testbench, not a
retrofit onto every experiment.

## Directory / naming convention

Each testbench topic gets its own experiment directory:

```
sim/
  <experiment-slug>/                 # e.g. smoke-cml-pair, output-voltage-tc
    testbench/                       # testbench netlist(s) / xschem export used
    netlist-snapshots/
      <record-id>.spice              # frozen DUT netlist used for this record
    corners/
      <record-id>/
        <corner-id>.log              # raw ngspice output per PVT (x rate) point
                                      # e.g. ss_-40c_2.97v.log (DC/op-point)
                                      # or tt_27c_3.30v_742p5mbps.log (transient)
    records/
      <record-id>.md                 # append-only summary record
      <record-id>.job.json           # (Spot campaigns only) public-safe job envelope
    envelopes/                       # (some benches) klt sim evidence for the T1
      <record-id>.body.spice         # signoff, not a record: request + body +
      <record-id>.request.json       # the klt sim report itself (append-only;
      <record-id>.json               # written by `klt sim --report-out`). See
                                      # sim/run_envelope.py and signoff/README.md
```

> **`envelopes/` is `klt`-native evidence, not a record.** The Markdown
> record is this repo's own format; `klt signoff` reads only `klt` JSON
> envelopes. `python3 sim/run_envelope.py write <experiment>` derives one
> whole-grid `klt sim` request from the experiment's unchanged `tb.json`
> (limits from `checks`, `spec_row` tags from `signoff/analog-spec.json`),
> and `verify <experiment> <ID>` holds the collected report to the same
> contract a record must meet (`klt sim`'s verdict, the full grid exactly
> once, and the harness's grid-level checks). The report's include closure
> (`environment.netlist_closure`) must record the current digests of the DUT
> and fragment (#2100). Before the grid can pass, the saved request must
> send each process corner once with its own model sections (#2107) and
> match the bench's current formulas, limits and row tags in order (#2065).
> The report must then summarise each graded check once, under that check's
> limits and row tag, and tag or bound no other summary (#2194).
> Its `corners.params` columns must have equal lengths and form distinct
> rows (#2187). A rate can repeat across supplies or duties.
> For a rate-sliced bench, pass all record IDs together, or omit them to
> check the manifest citations.
> A report that fails `verify`
> stays committed as evidence and is not cited. The mismatch campaign's
> `klt yield` evidence lives the same way under
> `sim/cml-driver-mismatch/yield/<record-id>/` (`run_yield.py`).

> **`sim/serializer-output-phase/` is a diagnostic, not an experiment.** It
> has no `tb.json` and no `records/`: `diagnose.py` runs one corner locally
> for the number `spec/decisions/0022-serializer-output-phase.md` quotes (the
> serializer's output phase, read at the final mux's pad), and nothing under
> it is evidence of record. See its README.

> **`sim/clamp-diode-charge-step/` is a diagnostic, not an experiment.** It
> has no `tb.json` and no `records/` either: `diagnose.py` sweeps one
> pad-clamp diode at DC and reports whether the engine's stored charge is
> continuous in bias. On ngspice-47 it is not, which is why `cml-driver-eye`
> aborts on the assembly DUT with its VDD-side clamps (issue #900). See its
> README for the cause, the grid points it reaches and the remedy.

> **What a per-corner log contains (issue #305).** From this point on the
> harness emits `.options noinit`, so ngspice no longer prints its
> operating-point node table ("Initial Transient Solution" -- one line per
> node, which on a post-layout-extracted DUT is one line per *parasitic*
> node) into the log. Everything a record quotes is unaffected: the title,
> the `.temp` and solver lines, `No. of Data Rows`, every ngspice warning and
> every `m_*` measurement line are identical with and without the directive,
> and this is the only block it removes (verified on ngspice-47 by running one
> corner of `smoke-cml-pair` both ways -- the `m_*` block is byte-identical
> and matches the committed `20260808-032312-430859a` log). A log is therefore
> no longer byte-verbatim ngspice *default* output; it is verbatim output of a
> deck that asks ngspice to print less. A debug testbench that genuinely needs
> the node table opts out with `"options": ["noinit=0"]` (see
> `sim/harness/README.md`).
>
> **What else a per-corner log drops (issue #317).** A further step from
> verbatim output, this one below the deck: the harness's log write path also
> filters out ngspice's ` Reference value :  <float>` lines -- the transient
> solver's progress trace, one per accepted internal step. No netlist
> directive suppresses these lines (verified on ngspice-47; `noinit` touches
> only the node table), so the write site through which raw ngspice text
> reaches a log -- `harness/runner.py`'s local backend, the one simulation
> `run_grid` and `run_point` share -- drops
> them at write time through `runner.filter_progress_trace`. They carry no
> measurement and nothing in the tree reads them; every other line (`m_*`,
> warnings, `No. of Data Rows`) is preserved byte for byte -- on issue
> #305's representative log, this takes the post-`noinit` residual from
> 2,016 lines to 64. The point's measurements and its first ngspice error are
> read from that same log text (issue #1723), so a log holds every line its
> result was parsed from. A debug testbench that wants the trace back opts out
> with `"options": ["reftrace=1"]` (see `sim/harness/README.md`). The batch
> backend is unaffected either way: its log is a klt CLI wrapper around
> klt's own JSON report, and raw ngspice text never reaches that write.
>
> **Forward-only.** Nothing already committed under `corners/<record-id>/` is
> touched, re-generated or trimmed -- recorded evidence stays append-only, so
> logs from earlier records still carry the table.

> **Stored evidence (manifest-forward).** Records minted before this rule keep
> their raw logs committed under `corners/<record-id>/`. New runs do not: the
> harness stages the logs in the git-ignored `sim/.work/.stage/`, stores them
> with `klt artifact put`, and commits only
> `manifests/artifacts/<experiment-slug>-<record-id>.manifest.json` plus the
> record, which cites the manifest in **Links** and lists name, size and sha256
> per object (see `manifests/artifacts/README.md`). A manifest-backed record has
> no `corners/<record-id>/` directory.
>
> **Spot campaigns.** A record produced by `sim/run_spot_campaign.py`
> (see "Spot campaigns" below) is a manifest-backed record that also commits a
> public-safe job envelope, `records/<record-id>.job.json`, beside the record,
> and carries a `## Campaign` section naming the job it ran as. The envelope is
> append-only evidence like everything else under `records/`.

- **`<experiment-slug>`** — short, descriptive, kebab-case name for what is
  being verified (`smoke-cml-pair`, `output-voltage-tc`, ...). One directory
  per distinct claim being tested, not per run.
- **`<record-id>`** — unique and traceable:
  `<YYYYMMDD>-<HHMMSS>-<short-git-sha>` (e.g. `20260808-032312-430859a`).
  Re-runs simply mint a new `<record-id>`; nothing under `records/` is ever
  edited in place. The same `<record-id>` ties together the netlist snapshot,
  the raw per-corner logs, and the summary record for one run.
- **`<corner-id>`** — `<process>_<temp>c_<supply>[_<rate>]`, e.g.
  `ss_-40c_2.97v.log`, `tt_27c_3.30v.log` (DC/op-point, unchanged from
  gf180-bandgap), or `tt_27c_3.30v_742p5mbps.log`,
  `tt_27c_3.30v_270mbps.log` (transient, this repo's rate-axis extension).
  The grammar, formally:

  ```
  <corner-id> ::= <process> "_" <temp> "c" "_" <supply> ("_" <rate>)?
  <process>   ::= token ("_" token)*        # tt, ss, bjt_ff, res_typical
  <temp>      ::= "-"? digits ("." digits)? # -40c, 27c, 125c
  <supply>    ::= "nosupply" | node? volts "v"   # 2.97v, nwell2p97v
  <rate>      ::= digits ("p" digits)? "mbps"    # 742p5mbps, 270mbps
  ```

  The fields are separated by the **last two or three** underscores (three
  when a `<rate>` field is present), so the process field may itself
  contain one:

  - **`<process>`** — one or more lowercase alphanumeric tokens joined by
    underscores. For a circuit-level run this is the harness corner name
    (`tt`, `ss`, `ff`, `fs`, `sf`, and the passive-skew corners `res_ff`,
    `bjt_ss`, ...). For a device-level testbench that exercises one device
    family it is the gf180mcu model-section name that testbench selects
    (`typical`, `bjt_typical`, `res_ff`, ...). The vocabulary is deliberately
    **open**: gf180mcu ships a `.lib` section per device family (see
    `sim/harness/corners.py`), so the set grows with the families a testbench
    touches, and pinning it to `tt|ss|ff` would misname most device runs.
  - **`<temp>`** — the junction temperature in °C, signed, suffixed `c`:
    `-40c`, `27c`, `125c`. A record may add intermediate points (`-10c`,
    `60c`, `90c`) but never fewer than the PVT-matrix axis without a stated
    reason.
  - **`<supply>`** — one of:
    - `<volts>v` — the swept supply, e.g. `2.97v`, `3.30v`, `3.63v`;
    - `<node><volts>v` — when the swept rail is not the main supply and needs
      naming, e.g. `nwell2p97v`. `p` stands in for the decimal point so the
      field stays a single token with no underscore of its own;
    - `nosupply` — the testbench has no supply rail to sweep (a device
      testbench referred to its own source node and driven by an ideal
      source). This is one of the subset justifications the record's **Corner
      matrix run** field is required to spell out.
  - **`<rate>`** *(this repo's extension — omitted entirely for a DC/
    op-point testbench, in which case `<corner-id>` is byte-identical to the
    un-adapted gf180-bandgap grammar)* — the bit rate in Mbps/lane for this
    point, formatted `<digits>[p<digits>]mbps` (`p` stands in for the decimal
    point, same convention as `<supply>`): `742p5mbps` for 742.5 Mbps/lane
    (720p60 target), `270mbps` for 270 Mbps/lane (480p fallback). Present
    only on a testbench that declares a `rates_mbps` axis in its manifest
    (`sim/harness/testbench.py`) — i.e. only on a transient/eye-measurement
    testbench, never on a DC/op-point one.
- **`testbench/`** is not versioned per record — it holds the current
  testbench netlist(s)/xschem export(s) used to generate records. If the
  testbench itself changes in a way that could affect comparability across
  records, note that in the new record's summary (e.g. under Claim or a
  free-text note).

## Summary record format

Each run produces one `records/<record-id>.md` file with the following
fields. The first nine are unchanged from gf180-bandgap and are **always**
required. If any per-corner log name carries a `<rate>` token, the record
also requires **Operating point** and **Transient settings**. A transient
run without a rate axis can still record its solver method in **Transient
settings**. A DC/op-point record needs neither field.

- **Record ID** — the `<record-id>` for this run (matches the filename and
  the corresponding `netlist-snapshots/` / `corners/` subdirectory).
- **Claim** — which spec parameter/line this record substantiates (reference
  the ratified spec, e.g. `spec/tmds-tx.md#dr-0002`).
- **Netlist provenance** — `schematic` (`design/...`) or `extracted`
  (post-layout, `layout/...`). Required so post-layout re-runs are
  distinguishable from the original schematic-level record.
- **Corner matrix run** — explicit list of (process corner, temperature,
  supply[, rate]) points actually executed. Must be the full PVT (× rate,
  when applicable) matrix from the "PVT matrix" section above unless the
  record states why a subset was used.
- **Operating point** *(rate-bearing records only)* — which of
  `spec/tmds-tx.md` §1's two operating points this record substantiates:
  `742.5 Mbps/lane (target (720p60))`, `270 Mbps/lane (fallback (480p))`, or
  both (a run that sweeps the rate axis over both, like
  `sim/smoke-cml-pair`). Every rate actually present in this record's
  per-corner logs must be named here, and every rate named here must
  actually have been run — `sim/check_records.py` cross-checks this
  mechanically (see "Enforcement" below), which is the concrete mechanism
  that makes a record covering only the 480p fallback unable to pass lint
  while claiming the 720p60 target row.
- **Transient settings** — for a rate-bearing record, the transient
  solver settings actually used for this run: `.tran` print/plot step,
  `.tran` stop time, the internal max-timestep ceiling (`tmax`), and the
  `reltol`/`abstol`/`vntol` tolerances (ngspice `.options`). An
  under-resolved `.tran` silently flatters an eye/rise-fall measurement, so
  these are evidence, not incidental detail — "the eye is open" or "the edge
  is fast" is a claim about the circuit only if the timestep controller was
  actually tight enough to resolve it, and this field is where that claim's
  own precondition is recorded. `sim/check_records.py` fails a rate-bearing
  record with this field missing or empty. A transient run with an explicit
  method includes `method=trap` or `method=gear` in the field, even without
  a bit-rate axis. The suffix `(manifest options)` identifies a method read
  from manifest options, which an included netlist can override. An absent
  token means the method was unrecorded. For an older record, consult the
  deck, its includes and the simulator settings before assuming the default
  trapezoidal rule.
- **Statistical convention** (when applicable, e.g. Monte Carlo mismatch
  analysis) — N samples and sigma level reported. Used for distribution
  claims that are not a per-corner pass/fail (e.g. reporting a spread against
  the untrimmed spec).
- **Result** — per-corner pass/fail, plus an overall pass/fail against the
  ratified spec value.
- **Links** — paths to the testbench file(s), the frozen netlist snapshot,
  and the raw per-corner logs used to produce this record.
- **Timestamp / author** — when the record was created and who (human or
  agent) created it.
- **Supersedes** (optional) — the prior `<record-id>` this record supersedes,
  for corrections or for a post-layout extracted re-run that reports a
  schematic-vs-extracted delta against the schematic-level record.

## The stimulus convention for a transient testbench

A transient testbench's manifest names its stimulus pattern via
`transient.pattern` (informative — recorded in **Transient settings**, not
separately enforced). Two conventional values:

- **`worst-case-101010`** — an alternating (maximum-transition-density)
  differential square wave at the bit rate. For a DC-balanced 8b/10b-style
  code such as TMDS, the maximum-toggle-rate pattern is the standard
  worst-case stimulus for ISI/bandwidth-limited eye closure, so this is a
  legitimate, cheap stand-in for a full TMDS-encoded worst-case sequence.
  `sim/smoke-cml-pair` (see below) exercises this pattern.
- **`prbs7`** — a genuine pseudo-random bit sequence (period 127), for a
  statistically meaningful multi-edge eye/jitter measurement. No testbench
  in this repo implements it yet; that is deferred to issue #11's real CML
  driver testbench, where a real driver + load first makes a multi-edge
  jitter histogram a meaningful measurement rather than a demonstration of
  harness plumbing.

A testbench is free to name a different pattern string; these two are simply
the ones this convention gives a name to so future testbenches do not each
invent their own vocabulary.

## Local backend (`--backend local`, the default)

The default backend runs each PVT point with `ngspice -b` from the grid's
git-ignored scratch directory (`sim/.work/<experiment-slug>/<record-id>/`).
That directory is also where the local backend pins engine startup: before
any point launches, the runner writes the PDK's `.spiceinit` there, from the
one shared `harness.pdk.GF180_NGSPICE_INIT` tuple the batch and PEX requests
already ship as `options.ngspice_init`. `set wnflag=1` selects gf180mcu MOS
model bins by width per finger; `set num_threads=1` runs the solver
single-threaded. ngspice applies a working-directory `.spiceinit` before it
opens the deck — the same `set` inside the deck's `.control` block is too
late for model binding — so a local run needs no `~/.spiceinit` on the host
(measured on ngspice-47, issue #415).

Code that calls `runner.run_point` directly gets the same startup: a work
directory with no `.spiceinit` is given the PDK's before ngspice launches
there (issue #2181). ngspice reads the first startup file it finds — the
working directory's, and `~/.spiceinit` only where there is none — so a
point in a fresh directory runs on those two settings alone, on any host:
personal defaults in a home `.spiceinit` do not reach it (measured on
ngspice-47). To run a point on other settings, put a `.spiceinit` in its
work directory first. `run_point` leaves one that is already there as it
is; `run_grid` and the diagnostics replace theirs on every run.

A run looks `ngspice` up on `PATH` once, from the directory it was invoked
in, and launches that executable by absolute path for every point. The
version a record or Spot receipt cites is the banner the same executable
printed. Launching the bare name from the scratch directory would repeat the
lookup there, where a relative `PATH` entry no longer names the same
install (issue #2064). Code that calls `runner.run_grid` or `run_point`
directly launches the bare name unless it passes `ngspice=`, the
`executable` that `runner.find_ngspice()` returned.

## Batch backend (`--backend batch`)

Dispatch workers must not hand-launch `ngspice -b` grids, so the harness can
also run a PVT grid through `klt sim --backend batch` (the Spot batch
fleet). Implemented in `sim/harness/batch.py`; the default remains
`--backend local` and is unchanged.

```
python3 sim/run_corners.py esd-clamp-cv --backend batch --dry-run   # print the request, submit nothing
python3 sim/run_corners.py esd-clamp-cv --backend batch             # submit it: one klt sim request, split by klt
python3 sim/run_corners.py esd-clamp-cv --backend batch --stage-models  # ... with this client's model closure
```

For a single-point fleet probe, select one process corner, temperature and
supply. `--no-write` keeps the probe out of the evidence records.

```sh
python3 sim/run_corners.py esd-clamp-cv --backend batch --stage-models \
    --corners tt --temps 27 --supply 3.30 --supply-tol 0 --no-write
```

- **One `klt sim` request per analysis the grid runs** (issue #910). The grid
  goes to the fleet as one swept request: one `klt sim` request whose
  `corners` block sweeps process × temperature × (supply, rate) over one
  circuit body, the shape the signoff envelopes and the PEX generator
  already use. A bench with per-rate windows (`analyses_by_rate`) takes one
  request per distinct window; rates that declare the same line share one.
  Each request is built by `batch.build_swept_request` from the
  `build_mc_request` layout the Monte Carlo and PEX requests share, carrying
  the PDK, `options.ngspice_init`, the per-unit timeout and the
  `--stage-models` option, with the grid's (supply, rate) pairs as one
  `corners.params` axis and `temperature_param` binding the body's `temp_c`.
  `batch.compose_swept_body` uses the same circuit directives as the local
  `compose_deck`. It writes the nominal `.param` defaults, the PDK design
  include, the options, the DUT include and provenance (when present), and
  the testbench include. Each corner overrides the defaults with `alterparam`.
  The request carries the PDK model library, process sections, temperatures,
  analysis and measurements.
  `--dut` and `--solver-method` ride in the body, and a bench with no `dut`
  composes as before. `--dry-run` prints the request(s), exactly as the
  submission writes them, and submits nothing (it needs no ngspice). Every
  CLI subset override reaches it unchanged: the grid has to be a full
  process × temperature × (supply, rate) product, which every `--corners`,
  `--temps`, `--supply`, `--supply-tol` and `--rates` subset is, and the
  preview and the submission refuse one that is not.

  A 90-point leg is a handful of fleet jobs instead of 90 launches:
  `batch.job_ceiling_check: split` has klt itself split a wide grid into
  balanced jobs that fit the fleet's whole-job ceiling (90 points at the
  300 s timeout: 9 jobs of 10), `-j` (default 2) bounds how many are in
  flight, and klt's own capacity retry passes and `--resume` cover a refused
  or lost shard. Progress rows print once the leg's last request returns,
  not as points do.

  This replaced the earlier one-request-per-point form, which launched one
  16-vCPU Spot instance per point, once an extracted-DUT leg had recorded
  through the swept path with zero delta against the per-point leg beside
  it: `tmds-final-mux-eye` records `20261227-222348-5b5d448` and
  `20261227-204527-adb0605` (`measurements/characterization.md` §1).
- Every submit passes `--wait-for-capacity 600` (and sets
  `batch.capacity_wait_s`).
- Each request supplies `options.ngspice_init`, as the PEX
  requests do. `set wnflag=1` selects gf180mcu MOS model bins by width per
  finger. For the `w=222u nf=111` clamp, ngspice looks up the bin at 2 µm.
  `set num_threads=1` runs the solver single-threaded. These settings apply
  with either staged or image models.
- **A capacity refusal is resubmitted, then stops the leg.** A submit that
  `klt sim` ends with `error.code` `batch_no_capacity` or
  `batch_concurrency_cap` launched nothing, so the request is submitted
  again: up to 3 resubmits (`batch.CAPACITY_RESUBMITS`), each a fresh
  `klt sim` run with its own 600 s capacity wait and its own job ids. A
  resubmit that runs records normally. Each corner's log keeps every
  submit's transcript, with a `=== resubmit N of 3 after capacity refusal
  [code] ===` line before each resubmit, so the refused launches are stored
  with the record. Worst case, a request the fleet keeps refusing adds 30
  minutes (3 × 600 s) to the 600 s its first submit waited. A request still
  refused after that stops the leg: `run_corners.py` exits 2 with a message
  naming the refusal code and how many points were and were not measured.
  Each earlier report contributes only the distinct `ok` points its own
  request asked for. The harness writes no record, netlist snapshot or
  artifact manifest. The transcripts stay in the scratch directory the
  message names. Run the leg again when the fleet has capacity. A stopped
  leg does not resume.
- **A lost or reclaimed shard gets one resume attempt** (issue #942). After
  klt's own capacity retry passes, a report whose corners never ran
  (`lost_shard`, `batch_job_interrupted`, ...) gets one `klt sim --resume` on
  the same request and output directory, when klt kept state to resume from
  (`environment.remote.resumable`): klt collects the shards that finished
  and submits only the rest. Without that state the harness skips the
  resume. The harness resumes once because a later fleet relaunch of
  the old job could incur a second charge. Corners still unrun after that
  resume stop the leg with `batch.LegIncomplete`: `run_corners.py` exits 2,
  writes no record, and names the scratch directories holding klt's shard
  map and the transcripts. If a corner's coordinates cannot identify a
  point, the summary uses klt's corner ID and the transcript goes in
  `<request>.unmapped-<n>.log`, where `n` counts entries in the final
  report starting at 1. Any reply corner whose own log name would exceed
  255 bytes is logged there too. Submit the leg again when the fleet has
  capacity. The receipt lookup is the `--resume` contract klt documents in
  `docs/cli/sim.md` as of `0.10.11.dev396+gade847473ac6`, the client that
  produced the #942 evidence. The harness does not check the client's
  version, so confirm that contract on an older klt before relying on this
  rule.
- **No local fallback.** Any other submit failure or an unparseable report
  ends the leg with klt's diagnosis (`batch.BatchError`, exit 2, nothing
  recorded). An errored corner, or one that answers fewer measurements than
  the bench declares, is an `error`/`failed` point, so the record's status
  is `error` and never `pass`.
- **Input files.** Before the first request, the harness resolves the paths
  of the testbench fragment and any DUT and hashes each file once. Every
  request and reply check uses those paths for the whole leg, even if a
  symlink changes while a job runs. If the fragment text differs from what
  the loader validated, the harness exits 2 before submitting anything,
  including with `--no-write`. The harness checks
  each completed report's `environment.netlist_closure` against those
  digests before reading the points. Each checkout file needs exactly one
  entry with its repo path and scope `repo`. Files outside the checkout
  match by digest with scope `external`. So does a Git-ignored file, such as
  a frozen DUT copy under `sim/.work/`, unless an entry names its path.
  In that case the repo rule applies. Each input must occupy its own
  position in the list, even when its path and digest match. The order is
  the body, the PDK design include if klt shipped it, any DUT, then the
  fragment. Later dependencies are allowed. For example, a wrapper that
  includes the selected DUT can change the load, so a reply for that
  wrapper counts only when the wrapper itself was selected. Every entry
  must be a JSON object. A missing or mismatched input, malformed list or
  `netlist_closure_error` stops the leg with exit 2 before progress or
  recording, including with `--no-write`. Older batch reports with neither
  field remain readable, but cannot establish which bytes ran. Envelope
  verification always requires the list.
- **Receipt identity.** A corner is recorded under the point its receipt
  names: every corner of a swept report echoes its `process`,
  `temperature_c` and `params` (`vdd_val`, `rate_val`), so all four of a
  point's conditions are confirmed -- the per-point form, whose supply and
  rate travelled in the circuit body where `klt sim` could not echo them,
  could confirm only process and temperature. The harness rejects an
  unknown process or a missing, non-numeric or non-finite coordinate.
  An absent or null rate identifies a point without a rate axis.
  A record request sweeps only `vdd_val`, `rate_val` and `temp_c`, so a
  corner whose `params` names anything else ran under a deck default the
  request never changed. `batch.checked_corners` refuses the whole report
  with that corner and name, before any point is built from it.
  `batch.assemble` requires each report to cover its own request's points
  exactly once. A corner returned for a different analysis window cannot
  fill a gap. Once all reports pass this check, the harness restores the
  original grid order before printing progress or recording results.
- **Record differences.** A batch record carries `environment.backend:
  batch`, a `batch job` line per corner, and the ngspice version the runner
  reported (not this host's). A corner's `batch job` is the shard job that
  ran it, read from the corner's artifacts path in the report: klt keeps each
  job's units under `<outdir>/<job id>/<unit>/`, and only that job directory
  is read, so where the scratch tree sits never changes the job a corner
  cites. A corner nothing attributes lists
  every job the receipt names. One log per corner holds the submit
  transcripts, that corner's report entry and the fleet's job ids; the whole
  report stays in `report.json` under the scratch output directory.
  Each submit's `$ ` line in a transcript is the launched argument list
  quoted for a POSIX shell (`shlex.join`), so a line copied into Bash or
  Dash -- the `--resume` line included -- names the same request and output
  directory, whatever the scratch path holds: unquoted, a work directory
  named `eye[1]` is a pattern that selects the leg in `eye1` beside it, and
  a space splits the path (issue #2101). A path with nothing for a shell
  to read prints as before, and logs already stored are not rewritten.
  Otherwise the record format is unchanged, so `check_records.py` and
  `check_record_citations.py` apply as before.
- **`--stage-models`** sets `options.stage_model_inputs: true` on every
  request, so the submitter's `models.lib` and its full
  `.include`/`.lib` closure ship with the job and the fleet executes this
  client's own models. By default the worker uses the fleet image's PDK. A
  batch record notes what the *worker* reported (`environment.models_staged`,
  rendered as a "Model inputs" line): staged / image models / unknown for a
  receipt that predates the metadata. This is worker evidence, kept separate
  from the local PDK provenance the record also carries.
- Limits: one analysis per testbench (the `klt sim` request contract); a
  result reproduces the local one only if ngspice resolves the same models.
  The 2026-11-20 `tt_27c_3.30v` probe (job `klt-sim-0521bf3eb1ac`) shows
  why model staging and engine startup both matter. The worker reported
  `models_staged: true`, matching staged file digests and a matching ngspice
  version banner. With `ngspice_init: None`, it still aborted on the
  `w=222u nf=111` device with `could not find a valid modelname`. The
  2026-11-24 follow-up probe with `ngspice_init` per-finger binning
  (`wnflag=1`, job `klt-sim-a13fa2be342c`, `--stage-models --no-write`,
  submitted through the `batch-runner-submit` profile) closed the fleet
  comparison tracked by #299: the worker ran ngspice-47 with
  `models_staged: true` and a `match` PDK stamp comparison (open_pdks
  `f6eeac7d`), and all 12 `tt_27c_3.30v` capacitances of
  `sim/esd-clamp-cv/records/20260814-193222-dd48630.md` reproduced exactly,
  including `cap_w444_opv` = `5.140844e-13 F`.

## Spot campaigns (`sim/run_spot_campaign.py`)

`--backend local` needs a host where a hand-launched grid is allowed, and
`--backend batch` needs the broker before it simulates. A **Spot campaign**
is the split that needs neither on one machine: the whole default matrix of
one bench runs as a single `repo-script` job on the Spot batch fleet — where
the operator's 2026-12-06 ruling on #254 allows a local grid — through the
same `runner.run_grid` the local backend uses, and the submitting worker does
the half that needs the broker. Implementation: `sim/harness/spot_campaign.py`.

```
# on the submitting worker (fleet repo: infra/aws/repo-script-batch.md);
# the same --group on both calls, so the dry run's staged job.json is the
# launched job's
infra/aws/repo-script-submit.py --source-dir <checkout> --commit <sha> \
    --script sim/run_spot_campaign.py --shard "run esd-clamp-cv" \
    --output sim/.work/spot-campaign/esd-clamp-cv \
    --issue <n> --image-profile sim --wait-for-capacity 600 --group <group> \
    --dry-run --out <checkout>/sim/.work/spot-campaign/dryrun
infra/aws/repo-script-submit.py ... --group <group> \
    --out <checkout>/sim/.work/spot-campaign/<group>
python3 sim/run_spot_campaign.py record esd-clamp-cv \
    --collected <checkout>/sim/.work/spot-campaign/<group>/s00 \
    --stage <checkout>/sim/.work/spot-campaign/dryrun/stage/<group>-s00 \
    [--ledger-record <completion record> \
     | --start-record <launch record> --price-per-hour <usd>]
```

- **`run` is the job's entry point and refuses to run anywhere else.** It
  starts the grid only when the repo-script runner's `RS_SYNTHETIC_HEAD=1`
  is in the environment, so a shell on a dispatch worker cannot launch it by
  hand. It runs the testbench's own manifest axes with no overrides (a
  subset is refused: a campaign records full-matrix evidence only), resolves
  the PDK this repo pins (`sim/pdk.json`) whatever variant the image
  exports, and writes under the declared output the per-corner logs plus one
  `results.json` (every `PointResult`, the engine, PDK, image and runner
  identity). A missing or invalid image manifest leaves `image` set to `{}`.
  The harness exits with `0` for a pass, `1` for a failed check, `2` for an
  incomplete point or `3` for an environment error.
- **`record` runs on the submitting worker**, on the collected shard. It
  rebuilds the grid from the same testbench and refuses — writing nothing —
  unless the checkout is at the submitted commit (`RS_SOURCE_COMMIT`, never
  the job tree's synthetic HEAD), the testbench hashes and the grid equal the
  run's, the collected shard is the staged job (source tarball sha256), and
  every point has all required measurements. The recorder parses each log
  and checks its measurements against the point in `results.json` before upload.
  It rejects repeated keys within any JSON object, even when the values
  agree or a key uses a JSON escape.
  The staged experiment, output, timeout and `-j` must match the values in
  `results.json`. The worker count (`jobs`) must be an integer equal to the
  nonzero `-j` value, even above eight. With `-j 0` or no `-j`, it must be
  an integer from one to eight. Older runs omit `requested_jobs`, so the
  recorder can check `-j` only against `jobs` and marks the arguments as
  unverified.
  The terminal receipts must confirm the declared output and agree with the
  measurement verdict. That holds for every entry the submitter's
  `group.json` lists for the job, in whatever order it lists them. A
  completed grid with a failed measurement check and exit 1 records a FAIL.
  The results and logs are read from one directory, `--out`. It must be a
  declared output, spelled exactly as declared, and the directory the staged
  command wrote (compared as paths, so a leading `./` or a trailing slash in
  the staged `--out` is the same directory): a job's other declared outputs
  cannot supply the run's readings.
  The recorder stages the collected logs under `sim/.work/.stage/`, stores them with
  `klt artifact put` (`evidence_store.store_run`), and commits only the
  manifest, the record, the netlist snapshot and the job envelope. After a
  broker failure, a rejected manifest or interrupted publication, retry the
  same `record` command
  with the collected shard. It verifies staged logs against the collected bytes,
  reuses byte-identical evidence files and publishes the Markdown record last.
- **The record** is the ordinary summary record — it cites the manifest in
  **Links** and carries the "Stored evidence" table — plus a `## Campaign`
  section naming the job, the image, the instance type, the script and the
  source commit. Its environment is the job's own, as `run` collected it in
  `results.json`. Its **Netlist provenance** is clean: the job ran a tarball
  of one commit, so the record is citable as a clean-tree result.
- **The job envelope** (`records/<record-id>.job.json`) is built from
  allowlisted fields of the runner's `run.json`, the job's `status.json`, the
  submitter's `group.json` and the staged `job.json`/`spec.json`: job and
  group ids, image profile, AMI and pin digest, instance type, capacity,
  script and arguments, commit, source tarball sha256, exit code, wall
  times, retries, and the spend: the wall clock and estimated cost from the
  batch fleet's reconcile completion record when it is passed as
  `--ledger-record` (authoritative; it is emitted up to one reconcile
  interval after the job), or until then an estimate by the same formula from
  the launch record and the instance type's price (`--start-record`,
  `--price-per-hour`), labelled as an estimate. Each supplied spend record must
  name the job and match the event for its input (`start` for launch, `end`
  for completion). When a completion record omits cost or wall time, the summary
  reports that value as unknown. It names no bucket, ARN, URL
  or account id; `record` refuses to write an envelope that does.
- Raw logs and `results.json` never leave the git-ignored `sim/.work/`
  except through the artifact store. A re-run is a new job and mints a new
  record-id and manifest; nothing under `records/`,
  `netlist-snapshots/` or `manifests/artifacts/` is ever rewritten.

## Append-only rule

`records/*.md` files are never edited or deleted after creation. A re-run or
a correction always creates a new record with a new `<record-id>`. If it
corrects or replaces a prior result, it references that prior record via
**Supersedes** rather than overwriting it. This applies even to typo fixes —
the append-only guarantee is what makes `sim/` usable as an evidence trail;
"fixing" an existing record in place would defeat that.

## Enforcement

This convention is checked, not merely documented. `sim/check_records.py`
(implementation: `sim/harness/evidence_lint.py`) runs as step 5 of
`.github/scripts/lint.sh`, so `npm run lint` and the CI `lint` job both
execute it on every PR. It reads tracked files only, needs nothing but
`python3` and `git`, and stops with an error if git cannot list a checkout's
files. For an export with neither a `.git` entry at or above the root nor an
explicit `GIT_DIR`, it lists files on disk instead.
It fails on:

- a missing or empty one of the nine always-required fields above;
- a filename that is not a well-formed `<record-id>`, or a **Record ID**
  field that disagrees with its filename;
- a record with no `netlist-snapshots/<record-id>.spice` or no
  `corners/<record-id>/` logs — and, symmetrically, a snapshot or corner
  directory with no summary record to cite it;
- a `<corner-id>.log` name that does not parse under the grammar above (for a
  manifest-backed record, the log names are the manifest's entry names
  `sim/<slug>/corners/<record-id>/<corner-id>.log`; committed files under
  `corners/<record-id>/` alongside a cited manifest are an error);
- a cited manifest missing from the listing or reached through a symlink.
  In a checkout, the index must hold a nonempty regular file. An untracked
  file, a `git add -N` placeholder or a symlink supplies no logs. The checker
  reports the path without opening the manifest;
- a cited manifest in which one JSON object writes a key twice. Which member
  counts is the reader's choice, so an entry with two `name` members would
  name one log differently to each reader. The checker picks neither: the
  manifest is unreadable and supplies no logs;
- a record with a `<rate>` token in any log name and a missing or empty
  **Operating point** or **Transient settings** field.
- a mismatch between the rates in **Operating point** and those in the log
  names. Logs without rate tokens cannot support a numeric Mbps/lane claim.
- a **Supersedes** value that names a `<record-id>` with no record in the
  same experiment directory (write `(none)` when a record supersedes
  nothing);
- **append-only violations**: any file under `records/`,
  `netlist-snapshots/`, `corners/` or `manifests/artifacts/*.manifest.json` modified, renamed, or deleted relative
  to the merge base with `origin/main`. Only additions are allowed.

A current head (a record that no other record supersedes) must carry at
least as many distinct log paths as its **Supersedes** predecessor. The
checker flags repeated paths within a cited manifest and counts each path
once on either side of the comparison, even if the stored objects differ.

The append-only half needs real git history; where the base ref does not
resolve (a shallow clone, say) it prints `SKIP` rather than passing silently,
and `--require-append-only` turns that skip into a failure — which is how CI
runs it.

If the checker and this document ever disagree, this document wins and the
checker is the thing that gets fixed. The evidence is never the thing that
gets fixed.

### A record that exists but is never cited

Minting a well-formed record is only half the job: an evidence trail nobody
can find from the rollup does not substantiate anything. So a **second**
check, `sim/check_record_citations.py` (step 7 of `.github/scripts/lint.sh`),
enforces the other direction — **every tracked `sim/<slug>/records/*.md`
must be cited by `measurements/characterization.md`**, and every record path
that document cites must resolve to one of those tracked records with its
file on disk. A cited record that was never staged fails the check: the link
would not survive a checkout (issue #1983). A citation is the record's whole
path: `<record>.md.bak` or `<record>.md/notes` is another file and does not
cite `<record>.md` (issue #2124).

This exists because the failure is real, not hypothetical (issue #142).
`sim/cml-driver-mismatch/records/20260815-044555-9e8a33a.md` — the Monte
Carlo mismatch record, landed 2026-08-15 by issue #23 — was never added to
the rollup, and the rollup's own "what is not yet covered" section went on
stating that no record in `sim/` carried a **Statistical convention** field
and that issue #23 had not landed. That was false for ten days, and
survived five separate subsequent revisions of the file. The
report did not merely omit the evidence; it denied the evidence existed.

Like the format checker, it reads tracked files only and needs nothing but
`python3` and `git`. It is a *presence* check by design: it cannot tell a
record cited against the spec row it substantiates from one name-dropped in
a footnote, and does not try. Noticing that the rollup forgot a record
entirely is the half worth automating.

## Worked example: sim/smoke-cml-pair

`sim/smoke-cml-pair` is this repo's first evidence and the harness's own
acceptance test (issue #8): a bare 3.3 V NMOS differential pair with the
DR-0002 load topology (10 mA tail current, 50 Ω/leg to the 3.3 V rail) — no
other design content, and explicitly **not** a CML driver design deliverable
(that is issue #11's job). It exists to prove the transient/rate-axis
machinery end to end: `python3 sim/run_corners.py smoke-cml-pair` runs the
full mandated PVT matrix at both `rates_mbps` (742.5 and 270 Mbps/lane) —
90 points total — mints one record, and records swing/common-mode/10-90%
rise-fall measurements plus the transient solver settings actually used.
See `sim/smoke-cml-pair/records/` for the current record and
`sim/smoke-cml-pair/testbench/tb.json` for the manifest that produces it.

## Post-layout re-runs: same testbench, `--dut` swapped

A post-layout record is only comparable to its schematic-level predecessor
if *nothing else changed*. So a post-layout re-run does not get its own
experiment directory, its own testbench, or its own measurement set — it
re-runs the existing experiment with the DUT netlist swapped:

```bash
python3 sim/run_corners.py cml-driver-eye \
    --dut layout/sim/gf180_tmds_pad_ring_assembly_dut.spice \
    --supersedes <schematic-record-id>
```

The harness classifies provenance from the DUT's own path — anything under
`layout/` records itself as `extracted`, with no flag to forget — and folds
the DUT into the record's `netlist-snapshots/` copy, so the record freezes
the exact circuit it measured. Three obligations follow, and all are on the
record's author, not the harness:

- **State the extraction's coverage explicitly.** `extracted` is not one
  thing. A device-level, LVS-clean extraction and a full parasitic-RC
  extraction are different claims, and a reader cannot tell them apart from
  the provenance label. The record's **Claim** field must say which — and
  name what is *not* modelled (parasitic R/C, `NRD`/`NRS`, substrate
  resistance, anything outside the extracted cell).
- **Report the delta, and explain it.** That is what **Supersedes** is for
  here (it points at the schematic record; it does not assert the schematic
  record was wrong). `sim/compare_records.py <experiment> <baseline-id>
  <candidate-id>` computes the worst absolute and relative per-corner delta
  for every shared measurement, plus any verdict change, so the comparison
  is machine-computed rather than transcribed by eye. It reads each record's
  measurements from the per-corner table under its **Result** field and from
  nowhere else: a table in a free-text note is not compared, even one that
  repeats the `corner-id` heading to quote a few corners. The first column
  identifies the corner. The `pass/fail` column holds the verdict wherever
  it appears, last in a harness record or beside `corner-id` in some
  hand-written tables. The remaining columns hold measurements. An empty
  measurement cell (`||`), even at the end of a row, leaves the corner
  in the comparison with that reading unavailable. The script skips rows
  that lack a measurement cell altogether. Write a pipe inside a cell as
  `\|` or `&#124;` (the harness writes `&#124;`): a bare one splits the
  cell, and a row with more cells than its header accounts for stops the
  comparison (exit 1, naming the file and the id), because the readings
  after the split are no longer under their own labels. If a header repeats
  any label, including `corner-id`, the script exits 1 and names the file
  and the label. A `corner-id` has one row in that table. A second row for the same
  id, even an identical copy, stops the comparison (exit 1, naming the file
  and the id), because either row's position would otherwise decide which readings
  and which verdict are reported. The harness writes one row per point, so
  only a hand-written record can need its ids told apart first. A point
  that errored in
  both records is not a verdict change, whatever message each run left: the
  records keep their own diagnostics. Each row also carries
  a `pairs` count — shared corners with a finite number in both records, over all
  shared corners (`25/45`) — and a measurement with no such pair stays in
  the table as `0/N` with its delta `n/a`: a worst delta speaks only for the
  corners it was computed from, so cite the count with it. The explanation of
  those deltas is human-authored prose and belongs in
  `measurements/characterization.md`.
- **Match the integration method.** The transient integration method is a
  solver setting, not part of the testbench, so `--dut` alone does not make
  two runs like-for-like. A post-layout run taken with `--solver-method`
  must be compared against a schematic run taken with the same flag: re-run
  the schematic side with it, and do not read a delta against a trapezoidal
  baseline as a DUT effect. Both records state their method in **Transient
  settings** (`method=<m>`); a pair whose records disagree, or name it on
  one side only, carries an integration-method confound and must be
  described that way. For a value marked `(manifest options)`, verify that
  both included netlists preserve it. No run here needs the flag to
  converge. The `cml-driver-eye` aborts on the clamped assembly DUT, which
  the flag was added for (issue #796), come from an engine defect that gear
  does not cure (`sim/clamp-diode-charge-step/README.md`, issue #900). Once
  the engine is fixed, the matched pair for that DUT is two default-method
  runs.

The worked example is `sim/cml-driver-eye`'s record
`20260815-072956-34e5253` (issue #34) against its schematic-level
predecessor `20260810-041436-a2c358b`, analysed in
`measurements/characterization.md` § "DR-0002, post-layout (extracted)
corroboration".

## Cold-start reproducibility audit (2026-08-14, issue #25)

Presence of a testbench is not freshness of its claim, so this audit actually
re-ran every experiment directory that existed at the time — `smoke-cml-pair`,
`cml-driver-eye`, `esd-clamp-cv` — from a clean checkout (`git status`
clean, no local edits), using only the invocation documented in
[`sim/harness/README.md`](harness/README.md)'s "Quick start"
(`python3 sim/run_corners.py <slug>`), against the PDK the machine already had
provisioned per the "Prerequisites" table there.

**Result: all three reproduce cleanly. No gap was found**, so none needed
fixing:

| Experiment | Points | Result | Spot-checked against recorded evidence |
|---|---|---|---|
| `smoke-cml-pair` | 90/90 (full PVT × rate grid) | PASS | `tt_-40c_2.97v_742p5mbps`: `swing_diff_v`/`vcm_v` bit-for-bit match the `records/20260808-032312-430859a.md` row |
| `cml-driver-eye` | 90/90 (full PVT × rate grid) | PASS | same corner: `ui_ref`/`swing_c0`/`vcm_c0` bit-for-bit match `records/20260810-041436-a2c358b.md` |
| `esd-clamp-cv` | 45/45 (full PVT grid) | PASS | `tt_-40c_2.97v`: `cap_base_0v`/`cap_base_opv` bit-for-bit match `records/20260814-193222-dd48630.md` |

Specifically checked:

- **PDK revision**: `sim/pdk.json` pins `gf180mcuD` @ open_pdks
  `c6d73a35f524070e85faff4a6a9eef49553ebc2b`. `python3 sim/run_corners.py
  --check-env` resolved that exact variant/revision on the audit machine
  (`~/.volare/gf180mcuD`), and every existing record's own **Environment**
  section cites the same open_pdks hash (on different machines/paths —
  `/Users/rwalters/.volare` for `smoke-cml-pair`/`esd-clamp-cv`,
  `/home/ubuntu/.volare` for `cml-driver-eye` — which is exactly the point of
  pinning the revision rather than a path: the hash matched everywhere it was
  checked).
- **No undocumented manual steps**: each experiment ran end-to-end from the
  single documented command with no repo edits, path fixes, or hand-run
  intermediate steps.
- **No stale paths**: every testbench fragment (`testbench/*.spice`) is
  self-contained — no hardcoded path outside the fragment itself — and the
  harness resolves the PDK, not the testbench.
- **`sim/check_records.py`** and the harness's own unit tests
  (`python3 -m pytest sim/tests`) both pass against the tree unchanged by this
  audit.

These re-runs used `--no-write` (`sim/harness/README.md`'s documented
debugging mode) rather than minting new records: the goal was confirming the
*existing* records reproduce, not adding new evidence for its own sake, and a
per-corner spot-check (above) against each experiment's current record
confirms the reproduction is exact, not merely "the deck still runs." This is
consistent with the append-only convention above — nothing under `records/`,
`netlist-snapshots/`, or `corners/` was added, edited, or deleted by this
audit.

Two of the three pre-existing records (`smoke-cml-pair`, `esd-clamp-cv`) are
self-flagged in their own **Netlist provenance** field as taken against a
dirty working tree at recording time; that caveat was already on the record
before this audit and is a property of *when the original record was minted*,
not of whether today's clean-checkout re-run reproduces it — which it does.
Nothing about it required a fix here; it is called out because a reader
diffing this note against those records should not read "reproduces cleanly"
as also meaning "was originally recorded against a clean tree."
