# sim/harness — the PVT (and bit-rate) corner runner

Reproducible ngspice simulation against the gf180mcu PDK. This document
covers **how to run** the harness and **how to write a testbench**.

The *output* of a run — directory layout, record-id format, the summary
record field set, the corner-id grammar (including the bit-rate axis), and
the append-only rule — is defined by [`sim/README.md`](../README.md), not
here. That convention is authoritative; this harness exists to produce
records that conform to it.

```
sim/
  run_corners.py            CLI entry point (stdlib python3, no venv)
  check_records.py          evidence-record format checker (sim/README.md)
  env.sh                    `source sim/env.sh` to export the same PDK to your shell
  pdk.json                  committed PDK defaults (variant, extra search roots)
  harness/                  the runner itself (this directory)

  <experiment-slug>/        one per claim under test -- see sim/README.md
    testbench/               tb.json + netlist fragment      <- you write these
    netlist-snapshots/       frozen netlist per record        <- the harness writes these
    corners/<record-id>/     raw <corner-id>.log per PVT (x rate) point (legacy records only;
                             new runs store them via the artifact broker, see below)
    records/<record-id>.md   append-only summary record
  .work/                    generated ngspice decks (git-ignored, disposable)
```

This harness is ported from [`2AMLogic/gf180-bandgap`](https://github.com/2AMLogic/gf180-bandgap)
(`sim/harness/`). Its adaptation for this repo is the **bit-rate axis** (this
block's claims are transient/eye claims against two ratified operating
points, not a DC claim) — see "The bit-rate axis" and "Threshold-crossing
measurements" below. Everything else is unchanged.

## Quick start

```bash
python3 sim/run_corners.py --check-env     # is ngspice + the PDK present?
python3 sim/run_corners.py --list          # experiments, corners, corner sets
python3 sim/run_corners.py smoke-cml-pair  # run the full PVT x rate grid, mint a record
python3 sim/check_records.py               # check every record against sim/README.md
```

## Prerequisites

| Tool | Why | Install |
|---|---|---|
| `ngspice` | simulation | `brew install ngspice` / `apt-get install ngspice` |
| gf180mcu PDK (`gf180mcuD`, DR-0010) | device models | `pip install volare && volare enable --pdk gf180mcu <hash>` |
| `xschem` | schematic capture (optional for simulation) | `brew install xschem` / distro package |
| python3 ≥ 3.9 | the harness | stdlib only, no packages |

The harness never hardcodes a PDK path. It resolves one, in order:

1. `GF180_PDK_PATH` — the *variant* directory, e.g. `~/.volare/gf180mcuD`
   (the one containing `libs.tech/`).
2. `PDK_ROOT` (+ `PDK`, default `gf180mcuD`) — the open_pdks / OpenLane convention.
3. `sim/pdk.local.json` — machine-local, git-ignored.
4. `sim/pdk.json` — committed default: `gf180mcuD` (see `sim/README.md`'s
   "PDK variant" section, and DR-0010, for why this variant).
5. Built-in search roots: `~/.volare`, `~/.ciel`, `/usr/share/pdk`,
   `/usr/local/share/pdk`, `~/share/pdk`, `/opt/pdk`.

If nothing is found the runner exits 3 with install instructions rather than
producing a misleading result. `sim/run_corners.py --print-env` emits the
resolved paths as shell exports; `source sim/env.sh` applies them so that an
interactive ngspice or xschem session uses the identical PDK.

## The PVT grid

`sim/README.md` requires PVT corners on every recorded result (the working
default matrix, pending issue #9's ratification — see `sim/README.md`). The
defaults are baked into `corners.py` and are what a testbench gets unless its
manifest says otherwise:

- **Temperature**: −40, 27, 125 °C
- **Voltage**: nominal ±10 % (3.3 V flavor → 2.97 / 3.3 / 3.63 V)
- **Process**: see below

gf180mcu has no single global corner switch — each device family carries its
own `.lib` section in `sm141064.ngspice`, so a named corner here is a bundle of
six sections (MOS, resistor, BJT, diode, MOS cap, MIM cap):

| Corner | Meaning |
|---|---|
| `tt` | everything typical |
| `ff` / `ss` | every device family fast / slow |
| `fs` / `sf` | fast-N/slow-P and slow-N/fast-P, passives typical |
| `res_ff` / `res_ss` | resistor sheet rho skewed, rest typical |
| `bjt_ff` / `bjt_ss` | BJT skewed, rest typical |

Corner sets: `tt` (1), `mos` (5, the default), `full` (9). `mos` × 3
temperatures × 3 supplies = 45 operating points for a DC/op-point testbench;
a transient testbench with two `rates_mbps` doubles that to 90.

Each point becomes one `<corner-id>` — `<process>_<temp>c_<supply>v[_<rate>]`,
the naming `sim/README.md` ratifies — and one raw `<corner-id>.log`, stored
via the artifact broker for manifest-forward runs (see "Stored evidence"
below) or committed under `corners/<record-id>/` for legacy records.

Override any axis from the command line:

```bash
python3 sim/run_corners.py smoke-cml-pair --corner-set full -j 8
python3 sim/run_corners.py smoke-cml-pair --corners tt --temps -40 125
python3 sim/run_corners.py smoke-cml-pair --rates 742.5   # target rate only (needs --subset-reason or --no-write)
```

**Subsets need a reason.** `sim/README.md` requires every record's *Corner
matrix run* field to be the full mandated matrix "unless the record states why
a subset was used". The runner enforces that: if the grid you asked for is
missing a mandated temperature, a mandated supply, has fewer than three
process corners, or (for a testbench with a declared rate axis) is missing a
mandated rate, it refuses to write a record unless you supply
`--subset-reason '<why>'` (which is copied verbatim into the record), or pass
`--no-write` because you are only debugging.

```bash
# debugging: runs, records nothing
python3 sim/run_corners.py smoke-cml-pair --corners tt --temps 27 --rates 742.5 --no-write

# a deliberate, justified subset: runs and records, with the reason on the record
python3 sim/run_corners.py smoke-cml-pair --corners tt --temps 27 \
    --subset-reason "debugging the 742.5 Mbps edge only; not a full-matrix claim"
```

## Monte Carlo requests (`batch.build_mc_request`)

The PVT grid above is deterministic. A statistical (Monte Carlo) bench -- today
only `sim/cml-driver-mismatch/run_mc.py` -- does not run its own ngspice pool:
it builds `klt sim` requests with `monte_carlo` through
`batch.build_mc_request` and submits them through `batch.submit_request`, the
same boundary (and the same `--wait-for-capacity 600`, no local fallback) as
the PVT benches. Pin the per-sample seeds with `seed_mode: sequential`
(sample `j` runs `.options seed=` `seed + j`) so a `base + draw_index`
campaign is reproducible; a single-unit run (one corner, `n=1`) may use
`backend="local"`. Statistics from the fleet are not bit-identical to an
older locally-run record, so a migrated run mints a new record that states
its seeding.

## `klt sim` envelopes and `klt yield` reports (`klt_envelope.py`)

A Markdown record is this repo's evidence format; the T1 signoff grader
(`signoff/README.md`) reads only `klt`-native JSON envelopes. Two drivers
produce those from the same bench definitions, without editing a bench or
minting a record:

- `python3 sim/run_envelope.py write <experiment>` builds one whole-grid
  `klt sim` request per bench with `harness.klt_envelope` (one per rate for
  a bench declaring `analyses_by_rate`): the body is composed once
  with nominal `.param` defaults and the request — `batch.build_mc_request`'s
  deterministic branch over the resolved grid, the builder the per-point and
  PEX requests share, extended with the envelope's swept axis and collection
  fields — sweeps process × temperature × a zipped (supply, rate)
  `corners.params` axis over it, so
  `alterparam` + `reset` re-times the PWL stimuli per corner (the
  `min_spread_pct` check in `tb.json` proves it did — `verify` re-applies
  it, since `klt sim` cannot grade a grid-level check). `measure` entries
  take the form `klt sim` can evaluate (`translate_measurements`: raw
  `.meas` cards, `PARAM` cards over raw-card results, then
  dependency-ordered `expr`s — the translator `sim/pex/gen_requests.py`
  shares), every `checks` bound becomes `limits`, and each graded check is
  tagged with its DR-0013 row. Run the request on the batch fleet with
  `--report-out` into `sim/<experiment>/envelopes/<ID>.json`, then
  `verify <experiment> <ID>`. For the eye mask, pass both record IDs together
  to check UI spread across rates, or omit the IDs to check the cited pair.
- `python3 sim/cml-driver-mismatch/run_yield.py write` re-expresses
  `run_mc.py`'s deck as a sized Monte Carlo campaign (a nominal and a
  negative-control request per process corner, plus the mismatch-off
  reference); `derive <ID>` runs `klt yield-samples` and `klt yield` per
  corner and refuses a report that would not grade.

The per-point `--backend batch` path (`batch._measurements`, issue #406)
goes through the same translator and tagger: each point's request carries
the three forms for the kind its own analysis selected and the `limits` of
every `checks` entry, with no `spec_row` tags. A corner that violates a
limit therefore completes with `klt sim` exit 3 beside a `fail` report;
`batch.run_point` keeps that point as a graded result (the harness's
`evaluate_results` turns it into a `fail` record) and treats any other
nonzero exit as an error. Grid-level spread checks stay with the harness.

## Staging the client's model inputs (`--stage-models`)

By default a batch request names only the PDK variant and the model library
path, and the worker resolves them against the fleet image's PDK tree. When
that is not the tree the client validated against, `klt sim` offers
`options.stage_model_inputs` (klt `docs/cli/sim.md`, "Staging the request's
model inputs"): the submitter's `models.lib` and its full `.include`/`.lib`
closure ship with the job, so the fleet executes the client's own models.

`run_corners.py --backend batch --stage-models` sets it on every per-point
request; `sim/cml-driver-mismatch/run_mc.py --stage-models` sets it on the
fleet Monte Carlo and reference requests (a local single-unit request never
stages — it already runs this host's own models). Default off: without the
flag the built requests and the `--dry-run` output are unchanged, and both
`build_request` and `build_mc_request` omit the option entirely.

The batch record then carries the *worker's* staging report, not just the
request's intent: `environment.models_staged` (and a per-point
`models_staged`) is `True`/`False` per what the receipt's
`environment.remote.worker_environment.pdk.models_staged` states, rendered as a "Model inputs"
line (staged / image models / unknown when the receipt omits the field or
the worker environment is unavailable; "mixed" if the reports disagree, in
which case the record lists each point's state beside its corner and job id). This is deliberately separate
from the record's local PDK provenance: one describes what the client used
to build the request, the other what the worker actually executed.

## The bit-rate axis

`spec/tmds-tx.md` §1 defines two operating points this repo's transient
claims are made against: **742.5 Mbps/lane** (720p60, target) and **270
Mbps/lane** (480p, fallback). A testbench opts into this axis by declaring
`rates_mbps` in its manifest (see "Writing a testbench" below); every point
in its PVT grid is then cross-produced with every declared rate
(`sim/harness/corners.py`'s `build_grid`), and `<corner-id>` carries a
trailing `<rate>` field (`742p5mbps`, `270mbps`). A testbench with no
`rates_mbps` behaves identically to the un-adapted gf180-bandgap harness —
this axis never applies unless a testbench asks for it.

A `rates_mbps` axis requires a paired `transient` block declaring the
solver settings actually used (`tstep_s`, `tstop_s`, and optionally
`tmax_s`/`reltol`/`abstol`/`vntol`/`pattern`) — see "Writing a testbench".
These land in the record's **Transient settings** field and, together with
**Operating point**, are enforced by `sim/check_records.py` on every
rate-bearing record (`sim/README.md`'s "Enforcement" section).

## Writing a testbench

Create `sim/<experiment-slug>/testbench/` with a manifest and a netlist
fragment. The slug is the experiment directory from `sim/README.md`: one per
distinct claim under test, kebab-case.

`tb.json` (DC/op-point testbench, unchanged from gf180-bandgap):

```json
{
  "name": "my-experiment",
  "description": "one line, shows up in --list and in the record",
  "claim": "spec/tmds-tx.md#dr-0002",
  "netlist": "my_tb.spice",
  "nominal_supply_v": 3.3,
  "supply_tolerance": 0.1,
  "temperatures_c": [-40, 27, 125],
  "corners": ["mos"],
  "analyses": ["op"],
  "params": {"iload": "10u"},
  "options": ["reltol=1e-5"],
  "measure": {"vref": "v(vref)"},
  "checks": {"vref": {"min": 1.15, "max": 1.25, "max_spread_pct": 2.0}}
}
```

A **transient testbench with a bit-rate axis** additionally declares
`rates_mbps` and `transient` (see `sim/smoke-cml-pair/testbench/tb.json` for
a complete worked example):

```json
{
  "rates_mbps": [742.5, 270.0],
  "transient": {
    "tstep_s": 2e-12,
    "tstop_s": 20e-9,
    "tmax_s": 2e-12,
    "reltol": 1e-6,
    "abstol": 1e-9,
    "vntol": 1e-6,
    "pattern": "worst-case-101010"
  },
  "analyses": ["tran 2e-12 20e-9 0 2e-12"]
}
```

`rates_mbps` and `transient` must be declared together — a rate axis with no
solver-settings provenance, or solver settings with no declared operating
point, are both load errors at manifest-load time
(`sim/harness/testbench.py`'s `validate_transient`), which also
cross-checks that `transient.tstep_s`/`tstop_s` actually match the `tran`
line in `analyses` (a drifted-apart pair is exactly the kind of mistake that
silently invalidates a "the eye is open" claim).

`options` (optional) is a list of raw ngspice option strings, each emitted as
its own `.options <entry>` line ahead of the tolerances `transient` declares.
On top of whatever a manifest declares, the harness always appends
**`.options noinit`** (issue #305), which suppresses ngspice's
operating-point node table — one line per node, and on a post-layout-extracted
DUT one line per *parasitic* node, which was ~83% of every log this repo had
produced and is read by nothing. It removes that one block and nothing else:
the title, `.temp` and solver lines, `No. of Data Rows`, every warning and
every `m_*` line are unchanged.

Three escape hatches, all at the testbench's discretion; the first two keep
the node table, the third keeps the solver progress trace:

| Manifest `options` entry | Effect |
|---|---|
| `"noinit=0"` | **Keep** the node table. Consumed by the harness, never emitted — ngspice treats `noinit` as a presence-only flag, so `.options noinit=0` suppresses the table exactly as `.options noinit` does (verified on ngspice-47); the only way to keep it is for no `noinit` to reach the deck. Whitespace- and case-insensitive. |
| anything else naming `noinit` | The testbench is wording the directive itself: its entry is emitted verbatim and the harness does not add a second one. |
| `"reftrace=1"` | **Keep** ngspice's ` Reference value :` transient solver progress trace (issue #317). Consumed by the harness, never emitted — there is no ngspice directive for it, so `runner.run_point` (local backend) and `report.write_device_corner_log` drop these lines from the log at write time (`runner.filter_progress_trace`, the one shared filter) unless this entry is present. Everything else in the log survives byte for byte. Whitespace- and case-insensitive. |

Local and batch grids prepare the option lines and the trace setting once
per testbench run. Standalone decks and batch bodies use the same option
rules. A batch dry run prints request JSON and skips body preparation.

### Selecting the integration method: `--solver-method`

A run may name ngspice's transient integration method for every point of
the grid instead of leaving each deck on ngspice's built-in default, the
trapezoidal rule:

```bash
python3 sim/run_corners.py cml-driver-eye --solver-method gear
```

`trap` and `gear` are the accepted values; anything else is a usage error.
The method is rendered by the same option preparation as the rest of the
`.options` block — one `.options method=<m>` line, after the tolerances
`transient` declares — so the local deck, the batch body and the envelope
body cannot disagree on it. It rides in each point's circuit body: a `klt
sim` request never carries it, so a batch dry run says so on stderr instead
of showing it in the request JSON.

The need is issue #796: `cml-driver-eye` against the post-clamp assembly
DUT aborts under the default rule (`timestep too small` at the first
switching edge), and the one nominal point probed with gear completed. That
is a workaround for a DUT whose transient aborts, not a settled account of
why it aborts — the fleet re-run of the grid is what establishes how far the
workaround carries.

Two selections are refused at manifest load, before any point runs (exit 3):

- **The manifest already names `method`** in its `options` (any spelling).
  A bench that selects its method at the manifest layer keeps that choice:
  the flag never overrides or duplicates it, because the deck would then
  carry two `.options method=` lines and the record could not say which one
  ngspice honoured. Omit the flag, or move the selection to the flag.
- **The bench runs no `tran` analysis.** The method selects a transient
  integrator; on an `op`/`dc`/`ac` bench there is nothing for it to
  integrate, and the record field that carries it is not rendered.

The method is recorded: the record's **Transient settings** field ends with
`method=<m>` whenever the decks name one, so a reader can tell a matched
pre-/post-layout pair — the same method on both records — from a comparison
with an integration-method confound in it. Pass the same flag to both runs
(`sim/README.md`, "Post-layout re-runs").

Without the flag nothing renders differently: every deck, batch body and
envelope body is byte for byte what it was, so a cited schematic envelope
stays cited while a post-layout run opts in.

`claim` is the default for the record's **Claim** field — the ratified spec
line this experiment substantiates. `--claim` overrides it per run.

`dut` (optional) names a **device under test**: a second fragment holding
nothing but subcircuit definitions, `.include`d ahead of the testbench —
useful once a schematic-level or post-layout-extracted netlist exists to
swap in via `--dut`. No testbench in this repo uses it yet.

Every generated deck and batch body carries a `* provenance:` comment naming
the DUT's class and sha256 above the include. A local or batch grid reads and
hashes the DUT once per run and stamps that one digest on every point; a
standalone deck, body or point reads it itself. The simulators still open the
included file by path, so the harness compares that stamp with a fresh capture
of the DUT. On a mismatch, the corner CLI refuses to write a record and a Spot
campaign refuses to write `results.json` (issue #710).

`subset_reason` (optional) pre-declares why this experiment's grid is a
deliberate subset of the mandated matrix — for a testbench that sweeps an
axis internally, say. `--subset-reason` still overrides it, and either way the
text is copied verbatim onto the record, which is where `sim/README.md` wants
the justification to live.

The netlist is a **fragment**, not a complete deck. It must not contain
`.include`, `.lib`, `.temp`, `.control`, `.endc` or `.end` — the harness owns
all of those, which is what lets one netlist sweep the whole grid unedited.
The loader rejects fragments that break this rule instead of silently pinning
every corner to 27 °C. The harness hands the fragment:

| Parameter | Value |
|---|---|
| `vdd_val` | supply for this PVT point |
| `vdd_nom` | nominal supply, for ratio measurements |
| `temp_c` | temperature for this PVT point (also applied via `.temp`) |
| `rate_val` | bit rate in Mbps/lane for this point *(only when `rates_mbps` is declared)* |

### Measurements: `let` expressions and threshold-crossing (`TRIG`) measurements

Each `measure` entry becomes, by default, `let m_<name> = <expr>` followed by
`print` inside the control block, so the expression must reduce to a
**scalar**: fine for `op`; for `tran`/`ac` reduce with `vecmax()`, `mean()`,
etc.

A `measure` entry whose value starts with `TRIG ` (case-insensitive) is
instead emitted as a raw ngspice `meas tran m_<name> <value>`
threshold-crossing measurement — the mechanism a rise/fall-time or
eye-opening measurement needs and a `let` vector expression cannot express:

```json
"measure": {
  "trise_10_90": "TRIG v(vdiff) VAL=-0.4 RISE=1 TARG v(vdiff) VAL=0.4 RISE=1"
}
```

ngspice's `v(a,b)` two-terminal differential-probe syntax parses inside
`print`/`let` but was found **not** to parse inside a `meas` `TRIG`/`TARG`
expression (confirmed against the installed ngspice-46 while developing
`sim/smoke-cml-pair`); the documented workaround is a 1× VCVS onto a real
node (`sim/smoke-cml-pair/testbench/smoke_cml_pair.spice`'s `edif`) so
`meas` has an actual differential vector to trigger on.

`checks` are evaluated after the sweep:

| Key | Applies to | Meaning |
|---|---|---|
| `min` / `max` | every point | hard limit; failure names the offending corner-id |
| `max_spread_pct` | the grid | `(max−min)/\|mean\|` must stay under the limit |
| `min_spread_pct` | the grid | must *exceed* it — asserts the sweep really moved |

`min_spread_pct` is a harness-integrity check: if `.temp` or a `.lib` section
silently failed to apply, a strongly PVT-sensitive measurement would come back
flat, and this catches that instead of reporting a suspiciously perfect result.

## What a run writes

One run mints one `<record-id>` (`<YYYYMMDD>-<HHMMSS>-<short-git-sha>`) and
writes, under `sim/<experiment-slug>/`:

| Path | Contents |
|---|---|
| `records/<record-id>.md` | the append-only summary record (the fields from `sim/README.md`, plus an Environment section with PDK / ngspice / harness / git provenance and the per-corner model sections) |
| `netlist-snapshots/<record-id>.spice` | verbatim frozen copy of the testbench fragment, with its sha256 |
| `corners/<record-id>/<corner-id>.log` | raw ngspice output, one file per PVT (x rate) point (legacy records only; manifest-forward runs store them via the artifact broker, see "Stored evidence" below) |

Nothing is ever overwritten: the runner refuses to write over an existing
record or snapshot, and mints a later record-id if one is somehow already
taken. Corrections and re-runs get a new record-id and reference the prior one
with `--supersedes <record-id>`. Do not edit or delete anything under
`records/`, `netlist-snapshots/` or `corners/` — see the append-only rule in
`sim/README.md`.

A run taken against a dirty working tree says so in the record's **Netlist
provenance** field and is not citable as a clean-tree result.

Exit codes: `0` pass · `1` a check failed · `2` a simulation failed or did not
converge · `3` environment problem (no ngspice, no PDK, bad manifest,
unjustified PVT subset).

Generated decks land in `sim/.work/<experiment-slug>/<record-id>/` and are
git-ignored. That directory also holds the grid's `.spiceinit` — the PDK
startup file the runner writes there before any point launches (issue #415;
`harness.pdk.GF180_NGSPICE_INIT`, the same lines the batch/PEX requests ship
as `options.ngspice_init`). ngspice applies a working-directory `.spiceinit`
before it opens the deck, so a failing corner is reproduced by hand by
running from that directory, with the startup file in place:

    cd sim/.work/<slug>/<record-id> && ngspice -b <corner-id>.spice

## sim/smoke-cml-pair

`sim/smoke-cml-pair/` is the harness's acceptance test for the transient/
bit-rate machinery, not a circuit deliverable and not a spec claim — see
`sim/README.md`'s "Worked example" section. Its testbench is a bare 3.3 V
NMOS differential pair with the DR-0002 load topology (10 mA tail, 50 Ω/leg
to the 3.3 V rail); its manifest sweeps both spec/tmds-tx.md operating
points (742.5 and 270 Mbps/lane) across the full PVT matrix (90 points) and
records differential swing, common-mode level, and 10-90 % rise/fall time.

## Stored evidence

`run_corners.py` does not commit raw logs. It writes them to the git-ignored
`sim/.work/.stage/<experiment>/<record-id>/`, stores each with
`klt artifact put` (`sim/harness/evidence_store.py`), and commits only
`manifests/artifacts/<experiment>-<record-id>.manifest.json` plus the record,
whose **Links** cite the manifest and whose "Stored evidence" table lists name,
size and sha256 per object. It fails closed: with `KLT_ARTIFACT_BROKER` unset,
or a `klt` lacking `artifact put`, it exits 3 before simulating; a broker
failure after the grid exits 3 with the staged bytes kept and no manifest or
record written. `--no-write` debugging runs touch neither the store nor the
evidence tree. Layout and rules: `manifests/artifacts/README.md`.

## Spot campaigns (`sim/run_spot_campaign.py`)

The third way to execute a grid, for a bench whose full default matrix is
evidence: `run` is the entry point of one `repo-script` job on the Spot batch
fleet (it refuses to start unless the runner's `RS_SYNTHETIC_HEAD=1` is set),
and `record` runs on the submitting worker after the shard is collected into
`sim/.work/` — it stores the collected logs through `evidence_store.store_run`
and writes the manifest, the record, the snapshot and a public-safe job
envelope (`records/<record-id>.job.json`). The grid, the testbench and the
source commit are re-derived and checked against the run before anything is
stored; a record's provenance is the submitted commit, never the job tree's
synthetic HEAD. Commands, the submit recipe and the envelope's field list:
`sim/README.md`, "Spot campaigns". Unit tests: `sim/tests/test_spot_campaign.py`.
