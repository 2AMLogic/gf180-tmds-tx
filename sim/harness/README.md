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
5. Built-in search roots: `~/.ciel`, `~/.volare`, `/usr/share/pdk`,
   `/usr/local/share/pdk`, `~/share/pdk`, `/opt/pdk`.

Each PDK config must be a JSON object with unique keys. If you have several
search roots, put them in one `search_roots` list in priority order. The
local file can override keys from the committed file. Spot requires
`sim/pdk.json` and takes its variant from there, even when it uses local
search roots.

`~/.ciel` is searched before `~/.volare` because that is the order
`klt pdk find` uses, so on a host that holds both the harness and klt read
the same install. Any other install of the variant that the order above would
have reached after the chosen one is *shadowed*, and the harness says so on
stderr, with the path and open_pdks revision of each:

```
warning: found 2 installs of gf180mcuD; using /home/ubuntu/.ciel/gf180mcuD (open_pdks f6eeac7d…, via search_root:~/.ciel)
warning: shadowed same-variant install: /home/ubuntu/.volare/gf180mcuD (open_pdks c6d73a35…, via search_root:~/.volare)
```

The revisions are printed in full; they are shortened here. The warning
appears for an install named through `GF180_PDK_PATH` or `PDK_ROOT` as well,
as it does in klt. Installs are compared by resolved path, so one install
reached twice — `PDK_ROOT=/opt/pdk` on an image where `/opt/pdk` is also a
built-in root, or two symlinks into one versions directory — is not shadowed
and produces no warning. Naming the install outright (steps 1–2) is how to
choose between two; removing the one that is not wanted is how to silence the
warning.

If nothing is found the runner exits 3 with install instructions rather than
producing a misleading result. `sim/run_corners.py --print-env` emits the
resolved paths as shell exports; `source sim/env.sh` applies them so that an
interactive ngspice or xschem session uses the identical PDK.

## The PVT grid

`sim/README.md` requires PVT corners on every recorded result (the matrix
DR-0013 ratifies — see `sim/README.md`, "The PVT matrix"). The defaults are
baked into `corners.py` and are what a testbench gets unless its manifest says
otherwise:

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

The `mos` set — `tt`, `ff`, `ss`, `fs`, `sf` — is also the minimum DR-0013
ratifies for every recorded result, and the runner checks it **by name**. A
selection that holds all five is the full process axis, whatever it adds
(`full`, or `mos` plus `res_ff`/`res_ss`). A selection missing any of them is
a subset, however many corners it holds: `tt ff ss` leaves out `fs` and `sf`,
and `tt res_ff res_ss` leaves out all four skewed MOS corners, since a
passive skew does not stand in for a MOS one.

Each point becomes one `<corner-id>` — `<process>_<temp>c_<supply>v[_<rate>]`,
the naming `sim/README.md` ratifies — and one raw `<corner-id>.log`, stored
via the artifact broker for manifest-forward runs (see "Stored evidence"
below) or committed under `corners/<record-id>/` for legacy records.

Temperature and rate labels use up to six significant digits in decimal
form. For example, `1e-5` prints as `0.00001c` for temperature and
`0p00001mbps` for rate. The record uses `0.00001 Mbps/lane`. For custom
benches that previously wrote exponents, update any filename patterns and
use the same harness revision for Spot `run` and `record`, which checks
each corner id exactly.

**One log per point, checked before anything runs.** The corner id prints
each axis at a fixed precision — `3.30v` for 3.2967, 3.3 and 3.3033 V alike,
`27c` for 27.00001 °C — so a grid can hold two points that spell one
`<corner-id>.log`: a tight `--supply-tol`, axis values that differ only past
those digits, or an exact repeat. The later point's log would overwrite the
earlier one's, and a record would pass on the one transcript left behind.
Every grid runner (the local and batch CLI, `--dry-run` and `--no-write`
included, and a Spot campaign's run and record) refuses such a grid before
previewing, submitting, writing a deck or recording, naming the first
repeated log and the points that share it:

```
error: 3 grid points would write one log, tt_27c_3.30v_270mbps.log: tt 27.0c 3.2967v 270.0mbps, tt 27.0c 3.3v 270.0mbps, tt 27.0c 3.3033v 270.0mbps. A corner id prints each axis at a fixed precision, so give these points values that spell distinct corner ids.
```

The same check refuses a grid if any `<corner-id>.spice` filename exceeds
255 bytes after decimal expansion. The deck suffix is longer than `.log`.

Override any axis from the command line:

```bash
python3 sim/run_corners.py smoke-cml-pair --corner-set full -j 8
python3 sim/run_corners.py smoke-cml-pair --corners tt --temps -40 125   # a subset (needs --subset-reason or --no-write)
python3 sim/run_corners.py smoke-cml-pair --rates 742.5   # target rate only (needs --subset-reason or --no-write)
```

**Subsets need a reason.** `sim/README.md` requires a justification for any
recorded grid missing a mandated temperature, supply, MOS corner
(`tt`/`ff`/`ss`/`fs`/`sf`) or declared rate. Supply a nonblank string through
`--subset-reason '<why>'` or the manifest's `subset_reason`. The runner checks
the selected reason before simulation and copies it verbatim into the record.
Use `--no-write` for debugging. Both the refusal and the record list the gaps,
including each missing MOS corner.

```
error: this run is a subset of the PVT matrix CLAUDE.md mandates:
  - process: missing MOS corners fs, sf
```

A Spot campaign (`sim/run_spot_campaign.py run`) has no subset route: it
refuses such a grid outright.

```bash
# debugging: runs, records nothing
python3 sim/run_corners.py smoke-cml-pair --corners tt --temps 27 --rates 742.5 --no-write

# a deliberate, justified subset: runs and records, with the reason on the record
python3 sim/run_corners.py smoke-cml-pair --corners tt --temps 27 \
    --subset-reason "debugging the 742.5 Mbps edge only; not a full-matrix claim"
```

## Monte Carlo requests (`batch.build_mc_request`)

The PVT grid above is deterministic. A statistical (Monte Carlo) campaign --
today only `sim/cml-driver-mismatch/run_yield.py`, described below -- does
not run its own ngspice pool: it builds `klt sim` requests with `monte_carlo`
through `batch.build_mc_request` and commits them, and each one is run on the
batch fleet with `klt sim --backend batch --wait-for-capacity 600` (no local
fallback), its report landing beside the request. Pin the per-sample seeds
with `seed_mode: sequential` (sample `j` runs `.options seed=` `seed + j`) so
a `base + draw_index` campaign is reproducible; a single-unit run (one
corner, `n=1`) may use `backend="local"`. Statistics from the fleet are not
bit-identical to an older locally-run record, so compare distributions, not
individual samples.

The earlier driver, `sim/cml-driver-mismatch/run_mc.py`, submitted such
requests itself and minted a Markdown record per run. It was retired in
issue #865. Its two records under `sim/cml-driver-mismatch/records/` stay
as they are; `signoff/README.md` (item 6) says where the driver is in git
history and what the `klt yield` reports do not carry.

## `klt sim` envelopes and `klt yield` reports (`klt_envelope.py`)

A Markdown record is this repo's evidence format; the T1 signoff grader
(`signoff/README.md`) reads only `klt`-native JSON envelopes. Two drivers
produce those from the same bench definitions, without editing a bench or
minting a record:

- `python3 sim/run_envelope.py write <experiment>` builds one whole-grid
  `klt sim` request per bench with `harness.klt_envelope` (one per rate for
  a bench declaring `analyses_by_rate`): the body is composed once
  with nominal `.param` defaults and the request — `batch.build_mc_request`'s
  deterministic branch over the resolved grid, the builder the batch record
  leg and the PEX requests share, extended with the envelope's swept axis and
  collection fields — sweeps process × temperature × a zipped (supply, rate)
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
  `verify <experiment> <ID>`. Before a whole grid or rate slice can pass,
  `verify` checks the saved analysis against the bench's effective window.
  Both `verify` and `write` pass that analysis kind to
  `klt_envelope.envelope_measurements`. Even if the grid passes, any change
  in formula, limit, row tag or order fails verification. Submission options
  may differ.
  Once the request matches, `klt_envelope.summaries_mismatch` holds the
  report's summaries to the same list by name, `limits` and `spec_row`
  (#2194). Each graded check needs exactly one summary, in any order, and a
  summary of anything else may carry neither field. `verify` prints every
  summary of a graded name under the row the report tags it with, so a
  repeated or retagged one is shown and then refused.
  For the eye mask, pass both record IDs together to check UI spread across
  rates, or omit the IDs to check the cited pair.

  `verify` also requires proof that the run read the bench's own inputs
  (`batch.include_problems`, #2100). The body names its DUT and fragment by path,
  so its digest does not change when one of them does. The report's
  `environment.netlist_closure` records the digest of each file the run
  captured. Each file `Testbench.direct_includes` returns — the pairs the
  body is rendered from — must have exactly one closure entry naming its
  repo path, with scope `repo` and the digest of the bench's file now. A
  file outside the checkout has no path in a report and is matched by an
  `external` entry with its digest. That entry must sit at the file's own
  position. The body comes first, then its direct includes in order, then
  their dependencies. Only a batch record leg accepts that form for a
  Git-ignored file as well. Envelope verification accepts named
  entries in any order. Every entry must be a JSON object, including the
  body and nested dependencies. The verifier identifies a malformed entry
  by index and a missing or different input by name. Either fails with
  exit 1. Only the bench's own two files are read. A report whose fragment
  or DUT has since changed fails here and needs a fresh run.

  A bench can declare additional envelope axes, for example
  `"envelope_sweeps": {"duty_pct": [50, 45, 55, 44.375]}`, with each
  parameter's deck default in `params`. The envelope writer includes every
  combination at every PVT and rate. Verification requires complete PVT
  coverage for each combination. Before grading a report, `verify` checks
  that the requested grid has distinct corner IDs so one result cannot
  count for several points. The same IDs can recur across duty cycles
  because the verifier checks coverage separately for each duty cycle.

  Each corner's `params` may contain only
  `vdd_val`, `rate_val`, `temp_c` and the keys in the bench's current
  `envelope_sweeps`. Removing a sweep invalidates reports that still
  override that parameter. Ordinary corner runs use the defaults, and the
  batch record leg refuses a reply corner that names any other parameter.
  Both readers take that rule from `batch.checked_corners`; only the
  envelope verifier adds `envelope_sweeps` to the three harness names.
  Since a report identifies each process by name alone, a passing grid
  also requires each saved request to send the bench's process corners
  once each, in any order. The PEX request tests use
  `corners.request_corners` to check each corner's ordered model sections.
  `corners.saved_request_processes` applies that check to a saved request
  and rejects a non-null `_explicit_points`, because `klt sim` then uses
  the worker points' own `process_sections` in place of the declared grid.
  Both readers expect the product of process, temperature and aligned
  parameter rows. The shared reader rejects nonempty `exclude` rules,
  `_regrade` selections, Monte Carlo sampling and extra axes such as
  `corners.options`. The writer's top-level `options` are allowed.
  `corners.temperature_param` must bind the temperature to `temp_c`.
  The simulator adds this binding to every row, so redirecting it to
  `rterm` would sweep the termination resistance with temperature.

  `klt_envelope.process_problems` checks each saved request against the
  same grid as its report (#2224). Every process, temperature and aligned
  parameter row must occur once. Rows include any extra sweeps such as
  duty cycle. Column names identify the values in each row, so reordering
  columns or complete rows preserves the grid. For a per-rate bench,
  `verify` selects the rate from the checked rows before comparing them
  with that slice.

  Both `verify` and `cml-driver-duty-eye/compare_realmux.py` use
  `corners.request_temperatures` to reject invalid or repeated temperatures
  before expanding a grid. A temperature string must be a single ASCII
  decimal such as `"-12.5"`. Pinned `klt` writes the original string into
  the ngspice deck, where whitespace and digit separators can break the
  run. For an integral temperature, use a JSON number such as `27.0` or
  an integer string such as `"27"`. `klt` calls `int()` on that value when
  forming the corner ID, so `"27.0"` fails.
  The comparator expands the requested subset,
  so a nominal `tt`-only request still compares and typical sections sent
  as `ss` exit 1 before either table (#2184).
- `python3 sim/cml-driver-mismatch/run_yield.py write` writes the mismatch
  deck as a sized Monte Carlo campaign (a nominal and a
  negative-control request per process corner, plus the mismatch-off
  reference); `derive <ID>` runs `klt yield-samples` and `klt yield` per
  corner and refuses a report that would not grade.

The `--backend batch` record leg (`batch._measurements`, issue #406) goes
through the same translator and tagger: each request carries the three
forms for the kind of its analysis and the `limits` of every `checks`
entry, with no `spec_row` tags. All three builders reach them through one
function, `request_inputs.request_measurements`, which refuses an `expr`
entry `klt sim` would reject at submission: a name that is not a letter or
underscore followed by letters, digits or underscores, or an expression
holding a line feed or a carriage return. The batch leg holds every
`measure` entry to both rules before translating it, raw `TRIG` entries
included. The envelope and PEX writers check the `expr` entries only,
because the pinned `klt sim` validates a request with a continued `.meas`
card or a digit-leading `.meas` name. A corner that violates a limit therefore
completes as a `fail` corner; `batch.swept_results` keeps that point as a
graded result (the harness's `evaluate_results` turns it into a `fail`
record), and an `error` or `inconclusive` corner is an error point.
Grid-level spread checks stay with the harness.

`provenance.decode_json` rejects a repeated key in any object of a batch
reply, saved report or saved request (#2169). This includes two `status`
entries in one corner even if the values agree or one key uses a JSON
escape. The batch runner exits 2 before resuming or publishing the run
and keeps the raw reply in
`<stem>.no-report.log`. For saved files, `run_envelope.py verify` exits 2
and `compare_realmux.py` exits 1 before printing a comparison. Each error
names the source and the key.

A record leg (`run_corners.py --backend batch`, issue #910) uses
`batch.run_swept` to submit one request per analysis. For each request,
`batch.compose_swept_body` writes one circuit body with nominal parameter
defaults. The request builder adds the envelope's swept (supply, rate) axis
to the `build_mc_request` layout, and `run_swept` builds the record from
the returned corners. This replaced the earlier one-request-per-point form
once an extracted-DUT leg had recorded through it (`tmds-final-mux-eye`
record `20261227-222348-5b5d448`).

For each completed reply, `batch.swept_results` calls `batch.include_problems`
with `require_named_positions=True` before constructing points (#2163).
This checks that the body included each input directly, since a nested
file can have the expected path and digest. All rate
windows share one `Testbench.direct_includes` capture, which reuses the DUT
digest from the body's provenance comment. The body, Git ignore check and
reply checks all use the paths resolved before hashing. A later symlink
change cannot redirect a check to a nested include. See the [batch backend
contract](../README.md#batch-backend---backend-batch) for legacy replies.

## Staging the client's model inputs (`--stage-models`)

By default a batch request names only the PDK variant and the model library
path, and the worker resolves them against the fleet image's PDK tree. When
that is not the tree the client validated against, `klt sim` offers
`options.stage_model_inputs` (klt `docs/cli/sim.md`, "Staging the request's
model inputs"): the submitter's `models.lib` and its full `.include`/`.lib`
closure ship with the job, so the fleet executes the client's own models.

`run_corners.py --backend batch --stage-models` sets it on every request the
leg submits (`build_mc_request` never sets it on a local single-unit request,
which already runs this host's own models). Default off: without the
flag the built requests and the `--dry-run` output are unchanged, and both
`build_swept_request` and `build_mc_request` omit the option entirely.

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
this axis never applies unless a testbench asks for it. `--rates` therefore
overrides a declared axis and cannot add one: on a testbench with no
`rates_mbps` it is refused (exit 3) before any preview, dispatch or record,
because every rate would repeat the same analysis under another label.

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

`nominal_supply_v` defaults to 3.3 V and `supply_tolerance` to 0.1 (±10%).
Both accept finite numbers and numeric strings such as `"3.2"` and
`"7.5e-2"`. For a single rail, set `supply_tolerance` to `0`. A negative
tolerance also selects the nominal rail. JSON booleans are invalid.
The calculated voltages must be finite before rounding to six decimal
places. A bad manifest gets a `!!` in `--list` and a preview exits 3.
The same number and voltage checks apply to `--supply` and `--supply-tol`.

`temperatures_c` (optional; −40, 27 and 125 °C when omitted) is a nonempty
JSON array of distinct finite numbers, run in the order written. Anything
else — an empty array, a quoted `"125"`, a boolean, a repeat, `null` — is a
load error naming the manifest and the field, the same check each
`envelope_sweeps` entry meets: `--list` marks the bench `!!` and a run or a
`--dry-run` preview exits 3 before any point runs. `--temps` overrides the
manifest for one run and is not held to the manifest rule.

Every object in `tb.json` holds each key once. A repeated key used to load
as one entry, whichever came last, with no other sign: two `min` lines in
one check — `0.2` then `0.9` — decided which floor graded every reading by
their order alone, under a check that still carried its valid name. The
loader now refuses it while decoding the file, naming the manifest and the
key, with the same `!!` and exit 3; combine the entries into one. The rule
is per object and sees through an escaped spelling: the same key in two
objects, such as `min` in two checks, is a legal manifest.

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

`rates_mbps` is a JSON array of distinct finite numbers. The harness runs
each PVT point at every rate in the order written. Repeating a rate would
count its readings twice when grading an envelope, so the loader rejects
duplicates, including `270` alongside `270.0` and values that become equal
when converted to floats. Quoted numbers, booleans and `null` are invalid.
As with `temperatures_c`, `--list` marks the bench `!!` and a run or
`--dry-run` exits 3, naming the manifest and field.

Omit `rates_mbps` or use `[]` for a bench with no rate axis. Declare
`transient` exactly when the rate list is nonempty. At load time,
`validate_transient` checks every `tran` command in `analyses` and
`analyses_by_rate` against the times the record will show. The first two
arguments must match `tstep_s` and `tstop_s`. A per-rate command uses that
rate's `tstop_s_by_rate` value when present. If you declare `tmax_s`, give
the start time as the third argument and the matching maximum step as the
fourth. The command can use SPICE suffixes such as `2p` for `2e-12` seconds.

`analyses` and `options` are optional JSON arrays of single-line strings.
Omitting them gives `["op"]` and `[]` respectively. An explicit empty array
stays empty. Give each command its own `analyses` entry. Each
`analyses_by_rate` value also takes one command line.

A bare string in place of an array or a line feed or carriage return in
any of these entries is a load error naming the manifest and field.
`--list` marks the bench `!!` and a run or a `--dry-run` preview exits 3
before any point runs.

Each numeric rate may appear only once in `analyses_by_rate` and once in
`transient.tstop_s_by_rate`. You can use `"270"` in one map and `"270.0"`
in the other. If both keys appear in the same map, keep only the entry
for the intended window.

Each optional tolerance (`reltol`, `abstol`, `vntol`) accepts a finite JSON
number or a SPICE string such as `"1u"`. The harness leaves strings for
ngspice to interpret. To leave a tolerance unset, omit the key. A boolean
or `null` fails at load time with the manifest path and the field name.

Each raw ngspice `options` entry supplies one `.options <entry>` line ahead
of the tolerances `transient` declares. Card boundaries affect precedence.
`["method=gear method=trap"]` selects Gear on one card.
`["method=gear", "method=trap"]` selects trapezoidal on the second card.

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
| `"reftrace=1"` | **Keep** ngspice's ` Reference value :` transient solver progress trace (issue #317). Consumed by the harness, never emitted — there is no ngspice directive for it, so `runner.run_point` (local backend) drops these lines from the log at write time (`runner.filter_progress_trace`) unless this entry is present. Everything else in the log survives byte for byte. Whitespace- and case-insensitive. |

Local and batch grids prepare the option lines and the trace setting once
per testbench run. Standalone decks and batch bodies use the same option
rules. A batch dry run prints request JSON and skips body preparation.

### Selecting the integration method: `--solver-method`

Use `--solver-method` to select ngspice's transient integration method for
every point of a run. For example, to select Gear for the eye bench, run

```bash
python3 sim/run_corners.py cml-driver-eye --solver-method gear
```

The flag accepts `trap` and `gear`. The local deck, batch body and envelope
body each place the selected `.options method=<m>` after the DUT and
testbench includes. That final card takes precedence even when an included
netlist sets a different method. A batch dry run reports the selection on
stderr because the request JSON references the body that carries it.

The flag was added for issue #796. At the bench's specified tolerances,
`cml-driver-eye` on the post-clamp assembly DUT aborted at the first
switching edge under the default trapezoidal rule. Of seven fleet probes
with `method=gear`, six aborted with `timestep too small` and one timed out
at 300 s (`klt-sim-aca4fc840394`). The job #796 cited as a Gear pass used
the default rule on a DUT with its VDD-side clamps removed.
[#900 job table and staged inputs](https://github.com/2AMLogic/gf180-tmds-tx/issues/900)

The timestep aborts trace to a charge discontinuity in ngspice-47's diode
model. [Diagnosis and remedy](../clamp-diode-charge-step/README.md)

The flag remains available to select the same integration method for a
matched pair of runs.

Two selections are refused at manifest load, before any point runs (exit 3):

- **The manifest already names `method`** anywhere in an `options` entry.
  Choose one source for the selection. When using manifest options, ngspice
  uses the first valid method assignment on a single card. A later card
  with a valid assignment supersedes it. Each manifest entry is a separate
  card, and the included netlists follow those cards. Text after `;` or `//`
  is a comment and selects nothing. `$` starts a comment only at the start of
  the entry or after whitespace or a comma: `reltol=1e-5$ method=gear` selects
  Gear, `reltol=1e-5 $ method=gear` does not.
- **The bench runs no `tran` analysis.** The flag selects the integrator
  used for a transient analysis.

The record's **Transient settings** field includes the selected `method=<m>`,
even on a transient with no bit-rate axis. A method taken from the manifest
is marked `(manifest options)` in the record. For a matched pre-/post-layout
comparison, pass the same flag to both runs so the setting takes precedence
over both DUTs (see “Post-layout re-runs” in `sim/README.md`).

Without the flag nothing renders differently: every deck, batch body and
envelope body is byte for byte what it was, so a cited schematic envelope
stays cited while a post-layout run opts in.

`claim` is the default for the record's **Claim** field — the ratified spec
line this experiment substantiates. `--claim` overrides it per run.

The optional `dut` names a **device under test**. The harness includes its
subcircuit definitions ahead of the testbench. A DUT may include subordinate
netlists. Use `--dut` to swap in a schematic or extracted netlist.

Every generated deck and batch body carries a `* provenance:` comment naming
the DUT's class and sha256 above the include. The DUT can change after the
testbench loads. For each nonempty local or batch grid, the harness reads the
DUT once, checks it again for forbidden directives such as `.temp`, and hashes
those same bytes, including any CRLF line endings. Every point carries that
digest. A standalone deck, body or point makes the same check on its own read.

The simulators open the included file by path, so the harness compares that
digest with a fresh capture of the DUT before publication. On a mismatch,
the corner CLI refuses to write a record and a Spot campaign refuses to write
`results.json` (issue #710).

The testbench fragment is included by path as well. The same capture is held
to the fragment text the loader validated, and both runners refuse a fragment
that changed during the run the same way, naming the file and exiting 3
(issue #1940). That comparison is of decoded text: an edit to line endings
alone, or one restored before the capture, passes it. A `--no-write` run and a
`--dry-run` preview publish nothing and skip these publication checks.
A `--no-write` run still checks the DUT at grid preparation; a batch
`--dry-run` skips that step too.
A batch leg, `--no-write` included, makes the same text comparison on the
fragment read it hashes before the first request, then checks the input
digests in each reply. An edit restored before the grid finished is therefore
refused with exit 2 whether it landed before that read or after it, unless the
reply carries no input digests.

`subset_reason` (optional) pre-declares why this experiment's grid is a
deliberate subset of the mandated matrix — for a testbench that sweeps an
axis internally, say. `--subset-reason` still overrides it, and either way the
text is copied verbatim onto the record, which is where `sim/README.md` wants
the justification to live.

The harness supplies `.include`, `.lib`, `.temp`, `.control`, `.endc` and
`.end` so one netlist can sweep the whole grid unedited. The loader rejects
these directives in the **testbench fragment**. Like ngspice, it recognizes
`.inc` and `.lib` prefixes regardless of case. The loader rejects library
cards such as `.libx "pad-load.spice" tt` in both the fragment and the DUT.
A DUT may include sub-netlists. Place stimulus cards directly in the
fragment so the snapshot captures them.

Fragments and DUTs may use LF or CRLF line endings. The loader rejects any
other carriage return because ngspice drops it, which would turn `.in<CR>c`
into an include.

The harness supplies these parameters to the fragment.

| Parameter | Value |
|---|---|
| `vdd_val` | supply for this PVT point |
| `vdd_nom` | nominal supply, for ratio measurements |
| `temp_c` | temperature for this PVT point (also applied via `.temp`) |
| `rate_val` | bit rate in Mbps/lane for this point *(only when `rates_mbps` is declared)* |

Each entry in the manifest's `params` map supplies one SPICE assignment.
Use an ASCII letter or underscore first, then letters, digits or underscores.
ngspice reads `vdd_val-extra` and `vdd_val.extra` as `vdd_val`, so the harness
rejects both. Values can be numbers or single-line expressions such as
`10u` and `{2*rate_val}`. Comparisons such as `>=` are allowed. Put each
additional assignment in its own entry.

The harness reserves `vdd_val`, `rate_val` and `temp_c` even on a grid
without a rate axis. A second declaration can change the stimulus while
leaving the corner label unchanged. The check ignores case and surrounding
spaces or tabs, so `VDD_VAL` conflicts and `vdd_val_extra` is allowed. PEX
takes temperature from the request and omits any `temp_c` entry from the body.

`vdd_nom` is reserved the same way, on every backend. The harness assigns it
once, from the manifest's `nominal_supply_v`, and ngspice would keep a later
assignment from `params` instead: with `vdd_nom` set to 2.97 there,
`vdd_val/vdd_nom` reads 1.00 at the 2.97 V rail, where the ratio to the 3.3 V
nominal is 0.90. A bench that assigns `vdd_nom`, including one written outside
this repo, should set `nominal_supply_v` to choose the nominal rail, or give an
independent reference a name of its own. A longer name (`vdd_nom_extra`) and a
value that reads it (`{vdd_nom/2}`) are allowed.

The same comparison runs between entries. ngspice reads `cmetal_outp` and
`CMETAL_OUTP` as one parameter and keeps the last assignment, so the order
of two such keys in a manifest, including one written outside this repo,
would decide the deck's value while the corner labels stayed the same. Keep
one assignment per parameter under one spelling; the harness refuses a
repeated name and reports both spellings.

### Measurements: `let` expressions and threshold-crossing (`TRIG`) measurements

ngspice ignores case in measurement names. Choose distinct names across
`transitions`, `input_pairs`, `measure` and `crossings`. For example, an
explicit `TRISE_C2` would overwrite the generated `trise_c2` in the driver
eye bench. The loader reports the conflicting names before a run. Rename
one declaration and update its references, including any `m_<name>`
expressions and `checks` entries.

Each `measure` entry becomes, by default, `let m_<name> = <expr>` followed by
`print` inside the control block, so the expression must reduce to a
**scalar**: fine for `op`; for `tran`/`ac` reduce with `vecmax()`, `mean()`,
etc. The scalar is one finite real number, and the runner reads the whole
printed value: an `ac` expression that keeps both parts (`-i(vpad)` where
`imag(i(vpad))` was meant) prints a `re,im` pair, which is reported as a
missing measurement and fails the point. It is never graded on its real
part.

A `measure` entry whose value starts with `TRIG ` (case-insensitive) is
instead emitted as a raw ngspice `meas tran m_<name> <value>`
threshold-crossing measurement — the mechanism a rise/fall-time or
eye-opening measurement needs and a `let` vector expression cannot express:

```json
"measure": {
  "trise_10_90": "TRIG v(vdiff) VAL=-0.4 RISE=1 TARG v(vdiff) VAL=0.4 RISE=1"
}
```

Each `measure` entry is one command. The deck carries the value verbatim
after the analysis, so a line break inside it would start a command of its
own there, and a second `tran` would replace the run that the record's
transient settings describe (issue #2111). The loader accepts one form of
line break, the continuation of a raw `TRIG` card: a line feed followed by
`+`, which ngspice joins into the card. Spaces or tabs may precede the `+`.

```json
"measure": {
  "tpulse": "TRIG v(out) VAL=0.5 RISE=1\n+ TARG v(out) VAL=0.5 FALL=1"
}
```

Every line after the first must start with `+`: a command on any later line
is refused, including one behind a valid continuation. An expression takes
no line break at all, because ngspice joins `"vecmax(v(x))\n+1"` as a
continuation and drops the `+`, so the sum is never taken. A carriage return
is refused anywhere, alone or in a CRLF pair: ngspice drops it and joins the
text on either side. The same rule applies to measurements generated by
`transitions`, `input_pairs` and `crossings`. A refused entry produces a
one-line error naming the manifest, `measure` and the entry. `--list` marks
the bench `!!` and a run or a `--dry-run` preview exits 3 before any point runs.
`--backend batch` stays stricter and takes no line break in any entry, a
continued card included (`request_inputs.request_measurements`).

ngspice's `v(a,b)` two-terminal differential-probe syntax parses inside
`print`/`let` but was found **not** to parse inside a `meas` `TRIG`/`TARG`
expression (confirmed against the installed ngspice-46 while developing
`sim/smoke-cml-pair`); the documented workaround is a 1× VCVS onto a real
node (`sim/smoke-cml-pair/testbench/smoke_cml_pair.spice`'s `edif`) so
`meas` has an actual differential vector to trigger on.

### Rise/fall times: the `transitions` block

A 10–90 % rise or fall time is measured between the points 10 % and 90 % of
the way between the two levels *that edge* settles to. A raw `TRIG`/`TARG`
pair cannot express that — its `VAL=` takes a literal or a `.param`, never a
measured level — and fixed thresholds are the 10 %/90 % points only for an
edge whose levels happen to sit where they assume (`VAL=-0.4`/`VAL=0.4` is
10–90 % of an edge between −0.5 V and +0.5 V; a driver's levels move with
process, supply, temperature and load). A manifest therefore declares its
graded edges, and `harness/transitions.py` expands the block into ordinary
`measure` expressions at load time, ahead of the manifest's own:

```json
"transitions": {
  "levels":    {"b10": "v(glv10)", "b11": "v(glv11)", "b12": "v(glv12)"},
  "edges":     {"fall": {"window": "v(gfall)", "from": "b10", "to": "b11"},
                "rise": {"window": "v(grise)", "from": "b11", "to": "b12"}},
  "reference": "v(inref)",
  "signals":   {"c0": "v(vd_c0)", "c1": "v(vd_c1)", "c2": "v(vd_c2)"}
},
"measure": {
  "ui_tr": "m_tref_rise-m_tref_fall",
  "trise_ui_c0": "m_trise_c0/m_ui_tr"
}
```

`levels` and each edge's `window` name **gate** vectors — 0 outside a time
window, 1 inside — driven by PWL sources in the netlist fragment, where the
rate-dependent `.param`s a window bound is written in are visible (a control
block cannot read them).

A gate, a signal and the `reference` are each a one-line vector expression,
and each enters every formula as one operand. A whole `v(...)` probe is used
exactly as written; anything else (`v(clkp)-v(clkn)`, `0.37*v(y)+0.2`) is
parenthesised first, so writing a differential as a difference reads what a
node carrying that difference reads. Unbalanced parentheses are a load error.

For each signal tag `X` the block yields, all as reported measurements of the
same run:

| Name | What it is |
|---|---|
| `lv_<level>_X` | the settled level: the signal's time-weighted mean while that level's gate is high |
| `lvspan_X` | the widest range the signal covers inside any one level window — how far it was still moving where its levels were read |
| `v10_<edge>_X`, `v90_<edge>_X` | the thresholds: `from + 0.1·(to − from)` and `from + 0.9·(to − from)` over the edge's two levels |
| `t10_<edge>_X`, `t90_<edge>_X` | when the signal crosses each threshold inside the edge's window, linearly interpolated between the two solver samples that bracket it |
| `tfall_X`, `trise_X` | the transition time, `t90 − t10` |
| `xbrk_X` | the widest gap between a crossing's two bracketing samples, plus one second if a gap is not positive |

`reference` (optional) adds `tref_<edge>` — the reference signal's zero
crossing inside each edge window — and `xbrk_ref`.

Two of these exist to be bounded in `checks`, because a level-relative
measurement has two ways to return a plausible wrong number:

- **`xbrk_X`**: a valid bracket is two adjacent samples, so the value is
  positive and at most the transient's `tmax_s`. A threshold the window never
  reaches, or one the signal re-crosses, lands far outside that range.
- **`lvspan_X`**: a level read while the signal is still moving sits short of
  the level the edge is heading for, pulls both thresholds in, and makes a
  slow edge read *faster* than it is. Bound the span at a small fraction of
  the swing.

Every expression is valid both in the harness's control block and as a
`klt sim` `expr`, so the two backends evaluate the same arithmetic.
`sim/tests/test_transitions.py` runs it on a synthetic edge (no PDK) against
crossings interpolated independently from the same samples, and checks that
an amplitude-scaled copy of a waveform reports the same times and that a
signal or reference written as arithmetic reads what its node reads.

`checks` are evaluated after the sweep:

| Key | Applies to | Meaning |
|---|---|---|
| `min` / `max` | every point | hard limit; failure names the offending corner-id |
| `max_spread_pct` | the grid | `(max−min)/\|mean\|` must stay under the limit |
| `min_spread_pct` | the grid | must *exceed* it — asserts the sweep really moved |

A check holds these keys and an optional `description`, nothing else. Limits
are read by key, so a misspelled one (`"max "`, `"min_spread_pc"`) would grade
nothing and the measurement would pass without it; the manifest is refused
when it loads instead, naming the measurement and quoting the key. A key set
to `null` is an unset limit.

Every limit a check does set is a finite JSON number, kept as written — zero
included, which is a limit like any other. A boolean, a quoted `"50.0"`, and a
number too large to be finite (`1e999`) are load errors naming the manifest,
the measurement and the limit: Python compares `false` as zero, so
`"min_spread_pct": false` would pass a sweep that never moved. Write `null`,
or leave the key out, for a limit that is not set. The loader, the grader and
the `klt sim` request limits all take a check's limits from one selection
(`harness.testbench.configured_limits`), so a value one of them compares or
emits is one the loader accepted.

A refused manifest is reported the same way everywhere a bench is loaded:
`--list` marks the bench `!!` (CI fails on that marker), a run or a
`--dry-run` preview exits 3 before any point runs, and
`sim/run_envelope.py` and `sim/pex/gen_requests.py` print the loader's line
and write nothing.

`min_spread_pct` is a harness-integrity check: if `.temp` or a `.lib` section
silently failed to apply, a strongly PVT-sensitive measurement would come back
flat, and this catches that instead of reporting a suspiciously perfect result.

### Pad crossings: the `crossings` block

`crossings` (issue #998) counts a signal's threshold crossings inside a gate
window and reports the peak-to-peak edge displacement from the bit grid and
the shortest pulse, as `sim/serializer-output-phase/diagnose.py` does, but as
ordinary `measure` expressions. A sample that reaches or passes the midpoint
from either side counts once if the gate is high at that sample. Staying at
the midpoint or leaving it adds no crossing. `harness/crossings.py` documents
each measurement.

The count `xn_X` and displacement `xdisp_X` use all arrivals in the window.
The shortest pulse `xmin_X` uses only the first `slots` arrivals in sample
order. In issue #2085, cutting the search from 26 slots to 2 left the
hand-written maxima at 26. The bench passed with a reported shortest
pulse of 2.958 UI when the shortest pulse in the window was 0.959 UI.

Set `"check_slots": true` to keep the limit in sync with the search depth.
The loader adds `xn_X: {"max": <slots>}` for each signal in order, ahead
of the manifest's other checks. An entry for the same `xn_X` keeps its
other limits and description. For example, `sim/final-mux-stdcell` sets
`"min": 13` on its same-edge negative control. The loader rejects an
explicit `max` on any derived check, even `null`. The option defaults to
`false`, so `sim/final-mux-stdcell-skew` can report counts without grading
them.

### Complementary inputs: the `input_pairs` block

The skew of a complementary pair is one formula over both legs, and written
out it names each leg eleven times. `input_pairs` (issue #2086) declares each
pair's two probes once and expands, ahead of the manifest's own `measure`
entries, to the formulas `sim/final-mux-stdcell` and
`sim/final-mux-stdcell-skew` used to spell out per pair:

```json
"input_pairs": {
  "gate": "v(gin)",
  "supply": "v(vdd)",
  "per_leg": true,
  "pairs": {
    "d0": {"p": "v(d0p_c1)", "n": "v(d0n_c1)"},
    "ck": {"p": "v(ckp_c1)", "n": "v(ckn_c1)"}
  }
}
```

`gate` is 0 outside the analysis window and 1 inside it, and the threshold is
half of `supply`'s maximum. For each pair tag `X`:

| Name | What it is |
|---|---|
| `skr_X` | mean time of the P leg's rising crossings minus mean time of the N leg's falling ones |
| `skf_X` | mean time of the P leg's falling crossings minus mean time of the N leg's rising ones |

`"per_leg": true` (optional) also reports each leg on its own, before every
skew. A leg `L` is its pair's tag followed by `p` or `n`:

| Name | What it is |
|---|---|
| `vhi_L`, `vlo_L` | the leg's highest and lowest value inside the window |
| `nr_L`, `nf_L` | its rising and falling crossings inside the window |
| `tr_L`, `tf_L` | mean 10–90 % rise and fall time against the supply |

A skew is a difference of two means, so it is the pair's skew only while both
legs make the same number of those crossings inside the window.

Each probe is one node vector, `v(<node>)`, and the block names each node
once: a pair whose leg names the gate, the supply or a leg of another pair is
a load error. A name the block expands to cannot also be a `measure` entry.
`harness/crossings.py` holds the formulas, and `sim/tests/test_crossings.py`
runs them on pulse pairs with a programmed skew (no PDK).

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
`sim/.work/.stage/<experiment>/<record-id>/`, stores them with one
`klt artifact put` call (`sim/harness/evidence_store.py`), and commits only
`manifests/artifacts/<experiment>-<record-id>.manifest.json` plus the record,
whose **Links** cite the manifest and whose "Stored evidence" table lists name,
size and sha256 per object. It fails closed: with `KLT_ARTIFACT_BROKER` unset,
or a `klt` older than 0.10.1 (no `artifact put --name-prefix`), it exits 3
before simulating; a broker failure after the grid exits 3 with the staged
bytes kept and no manifest or record written. So does a put that exits 0 but
leaves a manifest the committed-manifest lint would reject, or one whose
entries do not describe the staged logs (each name, size and sha256 is
compared with the staged log it must name): the writer and
`scripts/check_artifact_manifests.py` read it with one function
(`sim/harness/artifact_manifest.py`).

A manifest in which one object writes a key twice is refused the same way:
JSON leaves a repeated key to the reader, so a second `name` in one entry
gave one corner log two names, the last to Python and the first to SQLite,
while every check passed. The writer, `scripts/check_artifact_manifests.py`
and `sim/check_records.py` decode a manifest with `decode_json`
(`sim/harness/provenance.py`), the per-object rule `tb.json` is loaded
under; each keeps its own diagnostics.

Before upload, the harness requires exactly one `<corner-id>.log` per
requested point and no other `*.log` files. If a retry finds extra logs
from a failed run, it exits 3 and keeps the files in the stage directory
for inspection. `--no-write` debugging runs touch neither the store nor
the evidence tree. See the layout and rules in
`manifests/artifacts/README.md`.

Publishing requires hard links on the manifest filesystem. Each upload
writes a private manifest. After validation, the harness links it into
place only if the destination is free. If another run publishes the same
manifest first or the filesystem refuses the link, `run_corners.py` exits
3 and leaves the logs staged.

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
