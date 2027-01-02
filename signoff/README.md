# Signoff — the block's graded T1 verdict of record

This directory is this repo's **machine-graded** answer to "what is the gap
to T1", produced by `klt signoff --manifest` against the
[klayout-tools design-evidence tier ladder](https://github.com/2AMLogic/klayout-tools/blob/main/docs/design-evidence-tiers.md).
It replaces the hand-maintained checkbox list that used to live in gap-to-T1
tracker issue #17: that issue now points here, and the manifest graded in
`signoff/signoff.json` is the **verdict of record**. Per
`CLAUDE.md`'s evidence rule ("no claim without a testbench"), a prose
checklist nobody re-reads is not a verdict; this is.

## The current verdict (don't hand-transcribe — read the record)

`signoff/signoff.json` is the byte-for-byte stdout of

```bash
klt signoff --manifest signoff/manifest.json --format json
```

as emitted by the graded build pinned below. Exit code `3` is the tool's
documented "rendered but not T1" signal, not an error: `tier` is `null`
until every T1 item is met, which is the honest state for this block today.
As of this commit the grade is **18/22 T1 items met** (per-partition rows,
11 checklist items × `kind: mixed-signal`'s two partitions):

| met | why (the record's own reason, where unmet) |
| --- | --- |
| #3 DRC clean — analog + digital | `klt drc` `status: clean`, layout hash pinned, on both partitions. The analog citation was re-signed off under the pin for issue #851 (`../layout/README.md`, "The analog streams are signed off under one release"): the cited report's deck is the pinned release's own (`09232d1d…`, `released: true`), 76 rules checked, and the grader re-hashes the stream (`input_verified: true`). The digital citation reads `input_verified: null`: its klt 0.2.0 report names the layout as `gds/tmds_encoder.gds`, relative to `layout/`, which the grader cannot resolve from the repo root or the report's own directory, so it re-hashed nothing. The committed stream still matches the pin (`sha256sum layout/gds/tmds_encoder.gds`) |
| #4 LVS clean — analog + digital | `klt lvs` `status: match` (regenerated 2026-09-21 under the pinned build; identical 0-error verdicts; the analog pair re-signed off 2026-12-22 for #851 with the same verdicts), layout-hash pinned, `input_verified: true` |
| #8 characterization report — analog + digital | the hand-rolled `kind: "generic"` wrapper over `measurements/characterization.md`. The citation is **not pinned to a report revision** (issue #968): neither the envelope nor the manifest carries a hash of the report |
| #11 power delivery — analog | **`met`** (issue #210, after #207's `unmet` / `supply_not_continuous`). `11.analog` = `layout/erc_reports/gf180_tmds_pad_ring_assembly.erc.json` + the item-4 LVS report, both pinned to the assembly GDS hash. The DVDD ring strap now carries a `VDD` label at two Nwell taps and is tied to real devices (a `diode_pd2nw_06v0` VDD-side clamp per output pad); the ERC report has zero findings, `VDD` and `VSS` each one island, and both `nwell_vdd_tap` and `substrate_vss_tap` checked (none skipped); the LVS reference carries `VDD` and the report pairs it in `net_correspondence`. `VDD` stayed declared throughout — it was neither omitted nor relabelled to turn the row green; the row moved because the geometry and the reference now carry the supply. Since issue #851 the four ERC reports are produced by the pinned build itself, each clamp row carries a distributed tap row landed on its strap (so `VDD` and `VSS` stay one island), and the pad-ring specs declare `common_native_substrate` so the 0.10.0 substrate-path `erc.supply_short` is evaluated (`substrate_continuity: checked`) rather than disclosed undecidable; see `../layout/README.md`, "T1 item 11 (analog)" |
| #11 power delivery — digital | **`met`** (issue #206). `klt erc` on `layout/erc-supply-spec.json` now declares both well ties: `erc_finding_count 0`, `erc.missing_tie` for `nwell_vdd_tap` and `lvpwell_vss_tap` both checked and none skipped, pinned to the committed GDS hash. Branch that graded it: **no place-and-route citation, so the PDN branch is not selected** (`power_delivery.pdn: false`; this block's P&R is `flow/pnr_tmds_encoder.py` driving OpenROAD directly and has no `klt place-and-route` response to cite, and none is fabricated). The grader instead takes the ERC + LVS pair: the cited LVS report is the SPICE-reference `layout/lvs_reports/tmds_encoder.lvs.json` (`power_connectivity: unchecked`, but its reference carries `VDD`/`VSS`, `supply_nets` `["VDD","VSS"]`), which suffices on that branch. The gate-level `tmds_encoder_gate.lvs.json` (`match`) is not the cited report |
| #1 design sources — analog + digital | **`met`** via `klt signoff --attest 1` envelopes (`envelopes/item1-{analog,digital}.json`) pinning versioned inventories (`attest/item1-*.json`): each source is present and each derived netlist passes its freshness check. Analog: the xschem schematics/symbols and `design/netlist/*.spice`, stamped after `klt netlist --check` (xschem 3.4.4) matched. For the digital encoder, Yosys reproduced the committed synthesis netlist apart from its version header. OpenROAD reproduced the post-route netlist byte for byte from the committed routed DEF. The serializer has a committed pre-layout Yosys netlist (480p only, DR-0014); `rtl/tmds_tx_lane.v` is a listed source with no synthesized netlist. See "Item 1 freshness" below |
| #2 layout — analog + digital | **`met`** via artifact-anchored generic envelopes bound to the committed GDS (`envelopes/item2-{analog,digital}.json`); the row stays `met` only while the stream re-hashes to its pin. **No byte-for-byte regeneration claim is made** for either: re-running `gen_pad_ring_assembly.py` gives a different file hash (the GDS header carries a write timestamp) but an empty per-layer XOR, re-verified under the pin at the #851 re-sign-off, when the analog stream was regenerated with its driver core and re-pinned here; the digital merge step was not re-run (provenance is `layout/README.md`'s documented P&R determinism). The envelopes disclose this |
| #9 testbenches — analog + digital | **`met`** via `klt signoff --attest 9` (`envelopes/item9-{analog,digital}.json`): every `sim/*/testbench` fragment (resp. `verification/*` bench and negative control) is present, as is `sim/harness/crossings.py`, which holds the formulas the `input_pairs` and `crossings` manifest blocks expand to (issue #2086), the cold-start command exits 0, and the PDK (`gf180mcuD` @ open_pdks `c6d73a35…`) and tool versions are pinned. The analog cold start is `sim/run_corners.py --list` (manifests load); the PVT sweeps need the PDK and ngspice and are **not** re-run — their results are the append-only `sim/*/records/` |
| #10 repo hygiene — analog + digital | **`met`** via `klt signoff --attest 10` (`envelopes/item10.json`, cited for both partitions): README, spec, LICENSE and CI workflow present; `lint.sh` (shellcheck + append-only required) and the two unit-test suites exit 0 |
| #5 corner verification — digital | **`met`** (issue #228). `flow/tmds_encoder/klt_sta.json` is one `klt sta` response over the committed routed DEF + post-route SPEF at all five 3.3 V corners (`pdk.corners`), 720p60 clock (13.4680 ns), zero I/O delay: every corner `timing_status: "constrained"`, setup WNS from +0.281 ns (`ss_125C_3v00`) up, hold WNS from +0.403 ns (`ff_n40C_3v60`) up, `input_verified: true`. Regenerate with `flow/klt_sta_tmds_encoder.py` (its docstring states the one path normalisation applied). Three disclosed limits: (1) `klt sta` cannot express `set_propagated_clock`, `set_driving_cell` or `set_load`, so it does not reproduce `flow/sta_tmds_encoder.py`'s full SDC; the slowest-corner setup slack nonetheless lands within 2 ps of that flow's record (+0.2799 ns); (2) its `spef_annotation` reports `annotation_complete: false` (0 of 377 design nets matched by name) — read the numbers with that in mind; (3) under `klt` 0.8.0 and 0.10.0 alike the grader takes several citations for item 5 and requires both kinds, so the zero-delay functional run (`flow/tmds_encoder/klt_fv_zero_delay.json`, 3/3 pass, generated by `flow/klt_fv_tmds_encoder.py`) is now cited alongside the `sta` report (it records no input hash, so the manifest pins its file only). Tool gaps filed as klayout-tools#3741 (one citation) and #3742 (sta constraints / annotation) |
| #7 post-layout — digital | **`met`** (issue #228). `flow/tmds_encoder/klt_fv_sdf.json` is one `klt functional-verification` response (`klt` 0.10.0) of the unmodified `verification/tmds_encoder/` bench against the routed gate-level netlist `flow/tmds_encoder/netlist/tmds_encoder.pnr.v` with the committed post-route SDF back-annotated through `options.sdf` (corner `typ`): 3/3 pass, `environment.sdf.annotated: true`. Regenerate with `flow/klt_fv_tmds_encoder.py --only sdf`. It reads the routed netlist, not `tmds_encoder.synth.v`, because the SDF's INTERCONNECT entries name the instances place-and-route inserted (CTS and hold buffers, fillers, taps); on the synthesized netlist `klt` 0.10.0 refuses before compiling with a named diagnostic (132 unresolvable endpoints across 27 instances), and the builds this repo tried before it aborted `vvp` (`NULL handle passed to vpi_scan`; klayout-tools#3740, #5002). Three disclosed limits: (1) the annotation is **partial** (`environment.sdf.partial: true`) — `klt` dropped, and counted under `environment.sdf.dropped`, 357 conditional IOPATH entries whose `COND` is an operator expression Icarus rejects (the state-dependent arcs of the `aoi*`/`oai*`/`xor3_1` cells; their state-dependent delay detail is not represented in the run), all 77 TIMINGCHECK sections (Icarus does not implement SDF timing checks), and 187 INTERCONNECT entries Icarus cannot bind that model no delay at any corner (26 on bit-selected top-level ports, 161 on internal bus nets); (2) the bench clock is 50 ns, a functional-equivalence convenience and not a timing claim (`flow/gate_level_sim_tmds_encoder.py`, "Test clock period") — timing closure is item 5's STA; (3) the grader does not re-verify this envelope's inputs (`input_verified: null`): it records the filtered vendor library under `flow/build/`, a gitignored build product, and the PDK `primitives.v` only as an external content hash. This envelope is the only SDF-annotated result: the standalone `$sdf_annotate` driver `flow/gate_level_sim_tmds_encoder.py` used to carry never read the SDF and is retired (issue #863), so its committed records under `flow/tmds_encoder/records/` are not a second SDF result |
| #6 statistical claims — digital | **`not_applicable`** (issue #296), not `met`: the digital partition has no statistical spec row. `klt` 0.8.0's recorded `not_applicable` form cites `signoff/digital-spec.json` (ratified rows from `spec/tmds-tx.md` §1, DR-0003, DR-0008/DR-0009 and DR-0016) and the statement `signoff/item6-digital-na.json` (one `{id, class, reason}` entry per row), both content-hash pinned in the manifest's `6.digital` entry. The grader's statistical scan passed without any row being reworded. Corner-bounded rows point at item 5.digital; functional rows at `verification/tmds_encoder`. Counted as `t1_not_applicable_count: 1`; `t1_met_count` unchanged |
| #5 corner verification — analog | `unmet` / `partial_coverage` (issue #229), no longer `no_evidence`. Five `klt sim` envelopes are cited and every one grades `met` with `input_verified: true`; the grader derives their row coverage from the envelopes' own `spec_row` tags, so every DR-0013 row that is not a declared gap is covered: rows 1, 2, 4, 5, 8, 9 by `sim/cml-driver-eye/envelopes/20261221-172854-912c5fd.json` (90 corners) and again, with the real DR-0003 multiplexer driving the cell, by `sim/cml-driver-eye-realmux/envelopes/20261221-172854-912c5fd.json` (90 corners), row 6 by the two `sim/cml-driver-eye-mask/envelopes/20261124-0521{38,39}-d358846.json` rate slices (45 + 45), row 8 again by `sim/tmds-final-mux-eye/envelopes/20261124-052135-d358846.json`. The item stays unmet because `spec_rows."5.analog"` declares the four gaps — row 3 (total jitter needs the PLL, DR-0017), row 7 (N/A by design, DR-0013), row 10 (pad capacitance: the drawn 20-finger pad passes 2 pF in `sim/pad-cap-budget/envelopes/20261223-085436-b183dbc.json`, which is not cited; an HBM-sized pad in the assembly is open under #859), row 11 (ESD, DR-0015) — and because rows 5 and 6 are Proposed (`ratified: false`). Row 5 is graded on the 10–90 % time between each edge's own measured levels (#827); the real-mux bench passes it at all 90 corners with 0.0026 UI to spare at the worst. See "T1 items 5 and 6 (analog)" below |
| #6 statistical claims — analog | `unmet` / `partial_coverage` (#229). Five fresh per-corner `klt yield` reports in `sim/cml-driver-mismatch/yield/20261124-101656-6f1607b/` are cited for rows 1, 2 and 9 and every one grades `met` with `input_verified: true` (n = 200, `sample_size` `sufficient`, negative control `detected`; fleet jobs `klt-sim-a16ce0b73ef3`, `klt-sim-8bc488956d76`, `klt-sim-5e47b27fa7cb`, `klt-sim-79807ee6d607`, `klt-sim-5dcda28316fd`). Row 9 now measures the sum of the two 50 Ω load currents, not the shared ground return the superseded, no-longer-cited `20261124-052148-d358846` reports read. The item stays unmet under the pinned 0.10.0 grader because of its derived-coverage rule for `klt yield` envelopes (klayout-tools#5490): a `spec_row`-tagged measurement whose status is `reported` — the token for a campaign that declares no `target_yield`, as here, because DR-0013 states none — does not cover a ratified row. The superseded reports would still grade `met` only because they carry no tags, so the manifest's word is all the grader has. A ratified yield target is a spec decision, not something this evidence supplies. See "T1 items 5 and 6 (analog)" below |
| #7 post-layout — analog | `no_evidence`. A `klt pex` report is committed — `layout/pex_reports/gf180_tmds_pad_ring_assembly.pex_extract.json` — but it is extract-only (`status: "not_checked"` over zero corners) and the manifest does not cite it. What is missing is the schematic-versus-extracted comparison, open under #230: the post-layout eye records under `sim/` are Markdown evidence the grader does not read, and the `klt pex`-shaped requests `sim/pex/` prepares for the pad-ring assembly (#371) have not been run on both legs. The row names a gap; it does not say the Markdown evidence is unsound. Nothing fabricated to fill the row |

## Partition boundary (the `kind: "mixed-signal"` declaration)

Per `design-evidence-tiers.md`'s "Block kind" subsection, a mixed-signal
claim must state explicitly which silicon each partition's evidence covers:

- **analog partition** — the full-custom CML line driver and the pad ring:
  the driver core (xschem `design/cml_driver.sch` →
  `layout/gds/cml_driver_core.gds`) assembled with the production pad cells
  and `diode_nd2ps_06v0` / `diode_pd2nw_06v0` ESD clamps into
  `layout/gds/gf180_tmds_pad_ring_assembly.gds` — the artifact the
  `*.analog` citations grade. Per-cell signoffs (DRC/LVS/extract report
  pairs with negative controls) and the analog measurement records
  (`sim/cml-driver-*`, `sim/esd-*`) live under `layout/` and `sim/` as
  before.
- **digital partition (RTL flow)** — the synthesized `tmds_encoder`:
  `rtl/tmds_encoder.v` → Yosys → OpenROAD P&R →
  `layout/gds/tmds_encoder.gds`, verified by `verification/tmds_encoder/`
  and `flow/tmds_encoder/` — the artifact the `*.digital` citations grade.
  The `rtl/tmds_serializer.v` reduction stage is RTL in the same flow, with
  its own cocotb bench (`verification/tmds_serializer/`).
- **full-custom digital sub-case** — `tmds_final_mux` (DR-0003's custom
  final 2:1 DDR multiplexer) is *not* synthesized RTL: it is captured as a
  schematic and hand-composed GDS (`design/tmds_final_mux.sch` →
  `layout/gds/tmds_final_mux.gds`), exactly the "Full-custom digital
  sub-case" `design-evidence-tiers.md` defines — its artifacts satisfy the
  analog *column*'s shapes (schematic + GDS + DRC/LVS pairs with negative
  controls) while its silicon belongs to the digital side of the signal
  chain. The manifest's per-partition citations name each partition's
  top-level artifact (the assembled analog signal path, the routed
  encoder); the final mux's own committed signoff pair remains under
  `layout/` and — like every drawn cell's — is machine-checked by the lint
  job's `check_lvs_signoff.py` step on every push.

The partition boundary in the signal chain is the serializer → final-mux →
CML-driver handoff into the pad ring's OUTP/OUTN pair;
`spec/tmds-tx.md`'s decision records (DR-0009, DR-0003, DR-0002) are the
authoritative signal-path description. This manifest's job is narrower:
to state which committed evidence covers which silicon.

## Files

| file | what it is |
| --- | --- |
| `manifest.json` | The block manifest: `block` (fleet-rollup identity for 2AMLogic/2am#956, which consumes exactly this file), required `kind: "mixed-signal"`, and the per-item `evidence` citations with a pinned `content_hash` on each, except item 8's (see below) |
| `signoff.json` | The committed evidence record — `klt signoff --format json` output, byte-for-byte as the graded build emitted it |
| `characterization-envelope.json` | Item 8's `kind: "generic"` wrapper (the only T1 item with no `klt` verb), asserting `measurements/characterization.md`'s own verdict. Written by hand, with no `provenance`: the citation is not pinned to a report revision |
| `attest/item{1,9}-{analog,digital}.json`, `attest/item10.json` | The versioned attestation inventories `klt signoff --attest` reads (schema `t1-attestation-inventory`); the envelope pins each inventory's raw-byte hash |
| `envelopes/item{1,9,10}*.json` | **Tool-produced** attestation envelopes (`klt signoff --attest N --inventory … -o …`). Never hand-edit |
| `envelopes/item2-{analog,digital}.json` | Artifact-anchored generic envelopes bound to each partition's committed GDS (no producer verb for item 2; written by hand, graded by re-hashing the stream) |
| `derived_stamps.py`, `derived-stamps.json` | The toolchain-free item-1 freshness tripwire (below) |
| `analog-spec.json` | The committed DR-0013 §3 row-to-measure map (#372, extended by #383): every row id, disposition, and target text — the targets are matched against DR-0013 §3's own Target cells by `sim/tests/test_analog_spec.py`, so map and decision record cannot silently disagree. Since #229 it is also the source of the item-5 envelopes' `spec_row` tags (`sim/run_envelope.py` reads each row's `checks` per bench), and its gaps are restated in the manifest's `spec_rows."5.analog"` |
| `sim/<bench>/envelopes/<ID>.{body.spice,request.json,json}` | **Tool-produced** item-5 evidence (#229): the whole-grid `klt sim` request, its circuit body, and the report the batch fleet run wrote with `--report-out`. Append-only like `records/`; `sim/run_envelope.py verify` is the offline check. Never hand-edit |
| `sim/cml-driver-mismatch/yield/<ID>/` | **Tool-produced** item-6 evidence (#229): per process corner the nominal and negative-control `klt sim` Monte Carlo reports, the `klt yield-samples` document derived from both, and the `klt yield` report (`yield_<corner>.json` is what the manifest cites). Never hand-edit |
| `../layout/erc-supply-spec.json`, `../layout/drc_reports/`, `../layout/lvs_reports/`, `../layout/erc_reports/` | The cited envelopes. Each of these citations pins the envelope's own recorded input `content_hash`, and the grader re-hashes the artifact where the envelope names a path it can resolve (`input_verified: true` on the regenerated LVS citations) |

## The pinned grading build

`klt signoff --manifest`'s grading rules come from the running `klt`
binary, and the eleven-item checklist (item 11, "Power delivery
(structural)", was added 2026-09-17 by klayout-tools#2025) is only graded by
builds newer than the PyPI `0.5.0` release. The record's `build` block names
the exact grading code, so the pin is auditable:

- **pin**: `klayout-tools==0.10.0` (PyPI; `klt 0.10.0`, tag `v0.10.0`, commit
  `9152898a2cde`, `build.is_release: true`; `grading_ruleset_id
  sha256:7da027d144e57dd411ec5f1c9a586c175a3fdf8126aa9657d075b4a7f3d4f723`).
  A release pin is preferred over a git pin: a git build reports a dev version
  and no longer satisfies `==0.10.0` (klayout-tools#2823). CI asserts
  `klt --version` prints `klt 0.10.0`. The artifact-anchored generic envelope
  (klayout-tools#2718) and `klt signoff --attest` (klayout-tools#2844) both
  need a build at least as new as `0.8.0`, the previous pin; earlier pins (a
  dev-commit build after 0.7.0, and before it `e8ca621a`) were git builds
- **Why `0.10.0`?** It is the first release whose `klt
  functional-verification` runs this design's SDF-annotated bench instead of
  aborting (klayout-tools#5002, #7831), and `flow/tmds_encoder/klt_fv_sdf.json`
  is its output, so the pin names a build that can reproduce the envelope it
  grades. The same release binds an attestation envelope to each attested
  member's path and hash (`provenance.input.paths`) and grades an envelope
  without that binding `provenance_narrower_than_attested`, so the five
  `--attest` envelopes (items 1, 9, 10) were re-minted under `0.10.0` in the
  same change as the pin. Every check the `0.8.0` envelopes recorded still
  passes and is recorded unchanged: item 9 only gains one new
  `dependency_binding` check per testbench, and item 10's `ci.yml` hash moves
  with the pin edit itself.
- **Why not PyPI `0.5.0`?** Its bundled tier doc predates item 11, so it
  renders no item-11 row at all, and its grading engine lacks the compound
  erc/lvs/power rules item 11 needs. `--tiers-doc` plus `--describe-grader`
  (see klayout-tools `docs/cli/signoff.md`'s "Identifying the grading
  build") exist to make that divergence visible, but grading against a
  pinned build that actually knows all eleven items is the honest option.
- **Bumping the pin**: when klayout-tools ships a release that changes grading, update the pinned ref below (and in the CI job), re-run the
  regeneration command, and commit the fresh `signoff.json` in the same
  change so the record and the grader never disagree. CI (below) fails the
  build otherwise.

## Regenerating the record

```bash
python3 -m venv .venv-klt && .venv-klt/bin/pip install \
  "klayout-tools==0.10.0"
python3 -m venv .venv-cocotb && .venv-cocotb/bin/pip install \
  -r verification/requirements.txt
# cocotb gets its own interpreter, first on PATH: `klt signoff --attest`
# strips klt's own bin directory from every declared command's PATH
# (klayout-tools#4192), so the item-9 cold start's bare `python3` must
# resolve to an interpreter that already has it.
export PATH="$PWD/.venv-cocotb/bin:$PWD/.venv-klt/bin:$PATH"
python3 signoff/derived_stamps.py --refresh        # if a design source/netlist moved (runs klt netlist --check)
klt signoff --attest 1  --inventory signoff/attest/item1-analog.json  -o signoff/envelopes/item1-analog.json    # and the other four
klt signoff --manifest signoff/manifest.json --format json > signoff/signoff.json
# exit 0 (T1) or 3 (rendered, not T1) are both fine; 1 means a malformed
# manifest — fix it, do not commit the error envelope.
```

If a regenerated envelope's recorded input hash moved, sync the manifest's
`content_hash` pin for that item to the new envelope's value in the same
change (a stale pin renders `stale_evidence`, never a false pass).

The item-5 and item-6 evidence is produced with a different install from the
grading build. The grading pin (0.10.0) reads these envelopes, but the *runs*
need what the fleet runs: `klt sim` is the submitting host's own `klt` (a
0.9-line client against the batch runner's 0.9.0 for the `20261124-*` item-5
envelopes and the superseded `20261124-052148-d358846` campaign; 0.10.10
against the runner's 0.10.0 for the two `20261221-172854-912c5fd` item-5
envelopes and the cited `20261124-101656-6f1607b` reports), and `klt
yield` / `klt yield-samples` need the `yield` extra the plain grading install
does not carry, so the yield reports are derived with the pinned release plus
that extra (`pip install 'klayout-tools[yield]==0.10.0'`). Grading a
committed report needs no extra: `klt signoff` reads the JSON. The commands:

```bash
# item 5: one request per bench (one per rate for a bench with per-rate windows)
python3 sim/run_envelope.py write cml-driver-eye
klt sim sim/cml-driver-eye/envelopes/<ID>.request.json --backend batch \
    --wait-for-capacity 600 --format json \
    --report-out sim/cml-driver-eye/envelopes/<ID>.json -o sim/.work/envelopes/<ID>
python3 sim/run_envelope.py verify cml-driver-eye <ID>
# Validate all cited eye-mask slices together (or pass both record IDs explicitly).
python3 sim/run_envelope.py verify cml-driver-eye-mask
# then cite sim/<bench>/envelopes/<ID>.json in the manifest, pinning the
# envelope's own provenance.input.content_hash, with `rows`

# item 6: the mismatch campaign, then klt yield-samples + klt yield per corner
python3 sim/cml-driver-mismatch/run_yield.py write          # 11 requests
klt sim sim/cml-driver-mismatch/yield/<ID>/<request>.request.json --backend batch \
    --wait-for-capacity 600 --format json \
    --report-out sim/cml-driver-mismatch/yield/<ID>/<request>.json -o sim/.work/yield/<ID>/<request>
python3 sim/cml-driver-mismatch/run_yield.py derive <ID> --klt <klt with the yield extra>
# then cite each yield_<corner>.json, pinning the sha256 of the samples
# document its `samples` field names (what the grader hashes for this kind)
```

Run from the repo root: file-backed evidence paths resolve against the
invoking process's working directory (the same convention
klayout-tools `examples/signoff/` documents), and the reports record their
inputs repo-relative only when invoked that way.

## Gap-closer liveness (analog map, #383)

A declared gap in `analog-spec.json` must name the **open** issue that
would close it; `sim/tests/test_analog_spec.py` only checks that the
`closes_with` key is present, and whether the named closer is *still open*
is a live question with no committed command for it (the on-demand script
#383 added was retired by #1005), so the signoff reviewer confirms by
hand, when consuming the map, that every row with a non-null `closes_with`
still names an open issue (`gh issue view <N> --json state`).

## CI: the record cannot rot

The `signoff` job in `.github/workflows/ci.yml` re-attests items 1, 9 and 10
(`klt signoff --attest N --inventory … --check <envelope>`, which re-runs every
declared command and exits 3 on any drift of an inventory, an inventoried file,
a check outcome or the envelope), runs `derived_stamps.py --check`, then
re-grades the manifest with `klt signoff --manifest … --check signoff/signoff.json`
against the committed record (that mode ignores the `build` block, which names
the install rather than the commit). Anything that would silently invalidate a
published verdict instead breaks the build. The one exception is item 8: its
citation is **not pinned to a report revision** (issue #968), so editing
`measurements/characterization.md` changes nothing here and only git ties
`signoff.json` to the report text it graded. The check that every evidence
record is cited by the report (`sim/check_record_citations.py`, lint step 7)
is separate and still runs.

- **a cited artifact changes** (a regenerated GDS, an edited LVS envelope) —
  either the citation's pinned `content_hash` no longer matches the
  envelope's (the item flips `met` → unmet, `stale_evidence`), or the
  envelope no longer matches the artifact on disk (`input_verified` flips
  to `false` in the record, the #2196 disclosure the grader re-hashes for
  native kinds); both change the record bytes, so the byte-compare fails;
- **the manifest cites something new or drops a citation** — the verdict
  rows themselves change, same failure;
- **the checklist or grader changes under the pin** — `source_doc_content_hash`
  and the `build` block change, same failure.

Fixing it is always the same sequence: regenerate the affected `klt`
envelope(s) under the pinned build (see `layout/README.md` for each cell's
commands), refresh the manifest's pins, re-run the regeneration command, and
commit record + evidence together. Never hand-edit `signoff/signoff.json` —
it is grader output or it is nothing.

### Item 10: the hash-pinned hygiene files

`attest/item10.json` pins the raw-byte hash of four tracked files:
`README.md`, `spec/tmds-tx.md`, `LICENSE` and `.github/workflows/ci.yml`.
Editing any of them drifts `envelopes/item10.json` and reds the `signoff` job.

- **Volatile prose does not belong in `README.md`.** Status, commit refs and
  verdict counts do not go there; project status and next work are in
  `docs/ROADMAP.md` (not inventoried), and the verdict of record is
  `signoff.json`. Guide's docs passes must not stage
  `README.md` (`guide.docsMaintenance.pinnedPaths` in `.loom/config.json`).
- **Re-attesting is the owner's sign-off action, not an agent's.** Per
  klayout-tools `docs/cli/signoff.md` ("Item 10") an agent never regenerates the
  envelope to clear a red check, and an envelope diff in an unrelated PR is a red
  flag. The one exception (klayout-tools#5603): a PR whose *declared subject* is
  the hygiene-evidence change may carry the re-attested envelope, provided the
  body names the hygiene files changed, the owner reviews and approves it, and no
  agent merges it (`loom:operator`). A Judge approval is not the owner's.
- **Fast tripwire.** `python3 scripts/check_attest_files.py` (CI `lint` job,
  `npm run check:attest`) names the drifted file without `klt`, and refuses a
  pin or envelope reached through a symlink. It is a report
  only and is deliberately not a `lint.sh` step: `lint.sh` is itself an attested
  item-10 check, so the tripwire would make the envelope unregenerable.
- **Measured 2026-11-14** (`klayout-tools==0.8.0`): after a hygiene edit only
  `envelopes/item10.json` moves; `manifest.json` pins the inventory's hash, not
  the envelope's, and a full re-grade is byte-identical to `signoff.json`. No
  manifest re-pin or re-grade follows.

## Item 1 freshness: what CI can and cannot prove

`attest/item1-*.json` declare, per derived netlist, a freshness `check`. CI has
no xschem, no PDK and no std-cell library, so that command is
`derived_stamps.py --check --only <row>`: a stdlib hash tripwire over
`derived-stamps.json`, which pins every listed source and derived file. It fails
when a source or netlist moves without a re-stamp. The three digital rows pin the
encoder and serializer RTL, the routed DEF and the three netlists. They do not
pin the driver scripts (`flow/synth_tmds_encoder.py`,
`flow/synth_tmds_serializer.py`, `flow/gen_pnr_netlist.py`): the recipe
those emit is checked by `flow/tests/test_netlist_recipe.py`, which CI runs
with the other `flow/tests`. It compares the synthesis scripts with those saved
by each driver's latest recorded run, and the post-route script with a copy held in
the test. A deliberate recipe change regenerates the netlist and updates the
test; the row's `basis` says how that run's netlist compares with the
committed one. An edit outside the recipe (the Yosys command line, a later step that
rewrites the netlist) is not flagged. The regeneration evidence is recorded in each row's
`basis`. For the analog rows, `derived_stamps.py --refresh` runs the
`klt netlist --check` command in `check_argv`. The three digital rows have
`check_argv: null`. Before refreshing them, run
`python3 flow/synth_tmds_encoder.py --no-record` in a disposable checkout
and `python3 flow/gen_pnr_netlist.py -o <temporary-output>` with the PDK
and cell library installed. Compare each output with its committed netlist
and record the tool versions and any differences in the row's `basis`. For the
serializer row, run `python3 flow/synth_tmds_serializer.py --no-record` there
and compare the same way.
Use `--include-unverified` with `--refresh` for these manually checked rows.

## T1 items 5 and 6 (analog): `klt sim` envelopes and `klt yield` reports

Items 5 and 6 on the analog partition graded `no_evidence` until #229
produced the two envelope kinds the grader reads — from the same benches,
DUTs, measures and bounds the Markdown records were taken with. No record,
bench or bound was edited; the envelopes sit beside the records and are
cited by the manifest's `5.analog` / `6.analog` entries, each with `rows`
and under a `spec_rows.<item>.analog` declaration.

**Item 5 — one `klt sim` request per bench.** `python3
sim/run_envelope.py write <experiment>` derives a request and its circuit
body from the experiment's own `tb.json`: every `measure` entry in the form
`klt sim` can evaluate (raw `.meas` cards, then `.meas … PARAM` cards over
raw-card results, then dependency-ordered `expr`s — the translator
`sim/pex/gen_requests.py` shares), every `checks` bound as the
measurement's `limits`, and every graded check tagged with its DR-0013 row
(`spec_row`, read from `analog-spec.json`). One request sweeps the whole
mandated grid — `corners.process` × `temperature_c` × a zipped (supply,
rate) `params` axis — so one report covers 90 corners and pins one netlist
hash. `python3 sim/run_envelope.py verify <experiment> <ID>` then holds the
collected report to the bench's contract: `klt sim`'s own verdict, every
grid point exactly once, and the harness's own checks — including the
grid-level `min_spread_pct` check that proves the rate axis reached the
stimulus and that `klt sim` cannot grade per corner.

The report's include closure (`environment.netlist_closure`) must record the
bench's DUT and fragment once each, by repo path and current digest. If
either file differs, `verify` names the record and the input (#2100).
When the grid passes, `verify` also checks the saved request's `measurements`
against the bench's current formulas, limits and row tags in order. A
mismatch fails verification and identifies the record and the first
difference (#2065).
Once the request matches, the report's measurement summaries are held to it
as well. Each graded check must be summarised once, with that check's limits
and row tag, and no other summary may carry limits or a tag. The rows
`verify` prints and the row coverage `klt signoff` derives are both read
from those tags, so a rise-time summary tagged with the jitter row is
refused by record, with the first difference in name order (#2194).

`verify cml-driver-eye-mask` reads the manifest citations, requires one
report per declared rate, and checks the 90-point union. Each citation is
read as the path the manifest names — its request is the `.request.json`
beside it — so a citation that is not a `.json` report is refused by name
rather than resolved to a neighbouring file (#1904). Before a whole grid
can pass, the saved request's analysis kind and arguments must match the
current bench exactly (#2098). For a sliced bench, `verify` checks each
rate against its declared window or the `TRANSIENT_WINDOWS` exception below
(#2033). A mismatch names the record ID and both analyses. The two cited
slices have 93.33% UI spread against the 50% minimum. The grader derives a
citation's row coverage from the tags, so the manifest's `rows` cannot
claim more than the envelope shows, and `sim/tests/test_klt_envelope.py`
fails the build when a cited envelope no longer regenerates byte for byte
from its bench or stops passing.

The report identifies each process by name alone. Before a grid can pass,
`verify` checks that each saved request sends every process corner once,
with that corner's model sections in order (#2107). Typical sections saved
under `ss` fail with the record ID, corner and both section lists. A non-null
`_explicit_points` also fails because it lets worker points replace the
declared grid and choose their own model sections.

What the cited envelopes show (all on the batch fleet: ngspice-47, worker
PDK `open_pdks f6eeac7d…`, one or two jobs per envelope; runner klt 0.9.0
and client klt 0.9.3.dev4954 for the `20261124-*` envelope, runner klt
0.10.0 and client klt 0.10.10.dev239 for the two `20261221-172854-912c5fd`
ones, runner klt 0.10.0 and client klt 0.10.11.dev938 and 0.10.11.dev996
for the two eye-mask slices `20261221-165706-62f5951` (742.5 Mbps) and
`20261221-165707-62f5951` (270 Mbps) — fleet jobs `klt-sim-681c88ef9eeb`,
`klt-sim-160e8940ef9f`, `klt-sim-47d68f839bf6`, `klt-sim-4d3184e7f8de`,
`klt-sim-fb573f68b92a` and `klt-sim-c3124d59c762`):

| envelope | corners | worst row-tagged value | binding corner |
| --- | --- | --- | --- |
| `cml-driver-eye` | 90/90 pass | row 5 `tfall_ui_c2` = 0.1713 UI (limit 0.20) | `ss / 125 °C / 2.97 V / 742.5 Mbps` |
| `cml-driver-eye-realmux` | 90/90 pass | row 5 `trise_ui_c2` = 0.1974 UI (limit 0.20) | `ss / 125 °C / 2.97 V / 742.5 Mbps` |
| `cml-driver-eye-mask` (742.5 and 270 Mbps slices) | 45/45 + 45/45 pass | row 6 `eyemask_margin_c2` = 0.871 V (limit 0.20) | `ss / 125 °C / 2.97 V / 742.5 Mbps` |
| `tmds-final-mux-eye` | 90/90 pass | row 8 `vds_mt_max` = 0.936 V (limit 3.63) | `fs / −40 °C / 3.63 V / 270 Mbps` |

**Row 5 is a level-relative measurement (#827).** DR-0013 row 5 bounds the
10–90 % rise/fall time, and 10 % and 90 % are fractions of the swing an edge
makes. Both driver eye benches used to time the interval between fixed
−0.4 V and +0.4 V on the differential output — those points only for an
edge between −0.5 V and +0.5 V, while the output's levels run from ±0.470 V
to ±0.517 V across the grid — so the interval read long exactly where the
swing is smallest: the slow, hot, low-supply corners that bind. Each bench
now declares a `transitions` block (`sim/harness/transitions.py`,
`sim/harness/README.md`) — the same levels, edges and signals in the two,
each with its own reference (the ideal input, or the real mux's select
clock) — that grades the same two single-bit-history edges of the
maximum-transition-density section, the bit-11 fall and the bit-12 rise, as
follows, per pad-load copy:

1. **Levels.** The level of bits 10, 11 and 12 is the time-weighted mean of
   the differential output over 0.72–0.85 UI of that bit: after the edge
   into the bit has settled, and closed 0.15 UI before the next edge. The
   fall runs from bit 10's level to bit 11's and the rise from bit 11's to
   bit 12's, so the two directions are measured the same way and share
   bit 11's level.
2. **Thresholds.** `from + 0.1·(to − from)` and `from + 0.9·(to − from)`.
3. **Crossings.** Each threshold's crossing inside the edge's own one-UI
   window (bit 10.5–11.5 for the fall, 11.5–12.5 for the rise), linearly
   interpolated between the two solver samples that bracket it. The
   transition time is their difference; the graded value is that time over
   the UI between the reference's zero crossings that launch the two edges.
   The 0.20 UI criterion is unchanged.

Every intermediate is a reported measurement of the corner, so a result can
be reproduced from the envelope alone. At the binding corner of the real-mux
bench (`ss / 125 °C / 2.97 V / 742.5 Mbps`, 2 pF):

| | fall (bit 11) | rise (bit 12) |
| --- | --- | --- |
| levels `lv_b10_c2` / `lv_b11_c2` / `lv_b12_c2` | +0.4699644 V → −0.469961 V | −0.469961 V → +0.4699607 V |
| thresholds `v10_*_c2`, `v90_*_c2` | +0.3759718 V, −0.375969 V | −0.375969 V, +0.3759685 V |
| crossings `t10_*_c2`, `t90_*_c2` | 14.96629 ns, 15.2321 ns | 16.31309 ns, 16.57891 ns |
| time `tfall_c2` / `trise_c2` | 265.8122 ps | 265.8125 ps |
| UI `ui_tr` | 1346.801 ps | 1346.801 ps |
| graded `tfall_ui_c2` / `trise_ui_c2` | 0.1973655 | 0.1973658 |
| same edge between fixed ±0.4 V (`*_fix_c2`, ungraded) | 306.471 ps (0.2276 UI) | 306.473 ps (0.2276 UI) |

Two measurement-integrity values are bounded on every corner, because a
level-relative time has two ways to return a plausible wrong number.
`xbrk_*` is the widest gap between a crossing's two bracketing samples and
must be positive and no more than the transient's 20 ps maximum step, which
a threshold the window never reaches, or one the output re-crosses, cannot
satisfy. `lvspan_c*` is how far the output still moves inside its level
windows and must stay under 1 mV (about 0.1 % of the swing): a level read on
an unsettled output would shorten the swing the thresholds are fractions of
and make a slow edge read fast. Worst on the two grids: 0.48 mV (real mux)
and 0.31 mV (ideal source).

What the change does to the verdict, on matched whole-grid runs: the
ideal-source bench's worst point moves from 0.1867 UI (fixed) to 0.1713 UI,
and the real-mux bench's from 0.2276 UI to 0.1974 UI. The two real-mux
corners that exceeded the bound between fixed thresholds
(`ss` and `sf` at 125 °C / 2.97 V / 742.5 Mbps: 0.2276 and 0.2147 UI) read
0.1974 and 0.1913 UI; all 90 corners pass. The margin at the worst corner is
0.0026 UI — 3.5 ps — on a schematic netlist with no layout parasitics; at a
four-times-finer transient step (single-corner local run, `tmax` 5 ps) the
same corner reads 265.895 ps, 0.19743 UI, 0.08 ps longer. #816 is the sizing
decision that margin belongs to.

The `cml-driver-eye` envelope reproduces its 2026-08-10 schematic record
`20260810-041436-a2c358b` in levels to the record's printed precision
(`swing_c0` 0.506577 V at the nominal point). Edge times are no longer the
record's quantity: the record's `trise_c2` (251.588 ps at the binding
corner, 0.1868 UI) was the fixed-threshold interval on the bit-10 rise,
and the envelope's `trise_fix_c2` is the same interval on the bit-12 rise
the row now grades (251.475 ps, 0.1867 UI). The level and edge gates add
source breakpoints, which move the solver's step sequence, so measurements
this change does not touch differ from the superseded `20261124-052134-d358846`
envelope in the fourth or fifth significant figure (largest: `vpp_c0`, by
0.05 %; the deterministic-jitter figures, a difference of picosecond-scale
crossing times, sit at a 10⁻⁶-UI noise floor, five orders of magnitude under
their 0.15 UI bound). Four things a reader of these envelopes should know:

- **`options.ngspice_init: ["set wnflag=1", "set num_threads=1"]` is
  load-bearing.** The driver's `w=128u nf=64` devices resolve a model bin
  only under per-finger-width binning, and the fleet's ngspice reads no
  ambient init. Measured 2026-11-24 on the fleet: the same two-unit request
  aborts every corner with `could not find a valid modelname` without the
  init (job `klt-sim-972e8242a4a0`) and passes with it
  (`klt-sim-fbb03bc8fb56`). That abort is what parked this issue from
  2026-10-27 to 2026-11-24 (klayout-tools#5593, #7590: the fleet-side fix
  is the diagnostic; the remedy is the client's init line). The fleet's
  runner does not report the init it applied, under klt 0.9.0 (the
  `20261124-*` envelopes) and under 0.10.0 (the two
  `20261221-172854-912c5fd` ones) alike: the warning's
  `simulator_application` is `"unverified"` in every one, and the 0.10.0
  workers report only the init the request asked for
  (`request_identity: "digest_reported"`). So each envelope carries a
  `batch_ngspice_init_unverified` warning; the paired probe above is the
  evidence that it took effect.
- **The cited mask bench's 742.5 Mbps slice covers a 300 ns window.**
  #412 closed #405 by declaring a 205 ns transient window at 742.5 Mbps
  in `analyses_by_rate`, with 560 ns retained at 270 Mbps. The collected
  300 ns envelope covers the entire declared 205 ns window: the pattern
  and every measurement window end at 202 ns, and Linux ngspice-47's
  convergence failure in the original 560 ns run occurred at 404.04 ns
  (300 × tbit, node `vinn#branch`). The measured `eyemask_margin_*`
  values were identical at 300 ns, 403 ns and in the aborted 560 ns run.
  `harness.klt_envelope.TRANSIENT_WINDOWS` records this justified longer
  window, guarded by the exact 205 ns analysis line it covers. Request
  and body regeneration reject a change to that declared analysis until
  the exception is re-evaluated. Other rate slices use the analysis
  selected by the bench.
- **`cml-driver-eye-realmux` is cited since #827, and its history is on
  disk.** `20261124-052136-d358846` paired the mux's same-data steering
  glitch with a data edge and failed 38 of 90 corners; `20261221-153526-f5a64ab`
  counted its crossings on a windowed probe (#404) and failed row 5 at two
  corners between fixed ±0.4 V thresholds (worst 0.2276 UI);
  `20261221-172854-912c5fd` measures the same edges between 10 % and 90 % of
  their own levels and passes all 90 (worst 0.1974 UI). The two superseded
  envelopes stay committed, uncited. The cited run carries a solver
  diagnostic at ten corners — every `−40 °C / 3.63 V` point, all five
  process corners at both rates: the DC operating point is reported
  recovered by dynamic gmin stepping at eight, and at the two `ff` ones
  ngspice warns that dynamic gmin stepping failed before the run goes on to
  complete and pass (the previous run carried the same two diagnostics at
  twelve corners). None is the row-5 binding corner;
  `ff / −40 °C / 3.63 V / 742.5 Mbps` is the worst point of the common-mode
  and tail-current rows, where it agrees with the ideal-source bench's
  diagnostic-free value at the same corner (3.0408 V against 3.0405 V;
  10.305 mA against 10.327 mA).
- **The eye-mask margin is the opening shared across the window (#841).**
  `eyemask_margin_<load>` is the lowest `one_min_<load>_<bin>` less the
  highest `zero_max_<load>_<bin>` over each six-bin window, best window:
  the tallest box that keeps one vertical position for 0.75 UI. The
  expression it replaces minimised the per-bin heights, which let every
  bin of the window place the box at a different height; on an eye that
  alternates two placements it reads 0.30 V where 0.10 V is shared
  (`sim/tests/test_eye_mask.py`). On this driver's grid the two
  expressions agree at every point, because the differential eye is
  symmetric about 0 V, so the cited value is unchanged. The superseded
  `20261124-052138-d358846` and `20261124-052139-d358846` slices stay
  committed, uncited.

**Item 6 — the mismatch campaign as a sized, self-checked Monte Carlo.**
`python3 sim/cml-driver-mismatch/run_yield.py write` re-expresses the
deck of the Markdown mismatch records (same DUT, fragment,
`sw_stat_mismatch` switch and sample seeds; the mismatch-off reference
reproduces record
`20261118-172641-0900d2d`'s tt point exactly: swing 0.470169 V, vcm
3.064914 V) as one 200-sample `klt sim` Monte Carlo request per process
corner, plus a 200-sample **negative-control campaign** per corner — the
seeded defect those records' control point used (`par_tail_val=1e-4`, an
artificially tiny Pelgrom area term on the tail mirror through gf180mcu's
own unmodified mismatch mechanism), drawn from an independent seed offset — plus one
five-corner mismatch-off reference. `derive` then runs `klt yield-samples`
and `klt yield` per corner and refuses any report that would not grade.

The cited reports are from `20261124-101656-6f1607b`, collected on the batch
fleet on 2026-12-21: nominal `klt-sim-a16ce0b73ef3` (`tt`),
`klt-sim-8bc488956d76` (`ff`), `klt-sim-5e47b27fa7cb` (`ss`),
`klt-sim-79807ee6d607` (`fs`), `klt-sim-5dcda28316fd` (`sf`); negative
controls `klt-sim-dc69752d2a5f`, `klt-sim-f012ba1d17dc`,
`klt-sim-c1aad6e4756f`, `klt-sim-a62884e436a1`, `klt-sim-3acece2b216b`
(same corner order); mismatch-off reference `klt-sim-f4cb2ff922f4`, which
reads 9.403431 mA through the loads at tt, 27 °C, 3.3 V. Every request ran
200/200 draws with no errored or inconclusive point and zero diagnostics,
and `derive` under the `klayout-tools[yield]==0.10.0` pin reports zero
verifier problems on all five reports. Each corner supports rows 1, 2 and 9
at n = 200, 95% confidence, required n = 183; the row-9 column is the
measured `itail_dc`, the sum of the two 50 Ω load currents. The earlier
campaign `20261124-052148-d358846` is kept, append-only, and is no longer
cited: its row-9 expression read the shared ground return, which includes the
500 µA bias reference, 0.500 mA high at every corner. Its control column
below counts negative-control draws within 8–12 mA.

| Corner | Swing (row 1) | Common mode (row 2) | Load current (row 9), mean ± SD, Cpk | Control yield, swing / vcm | Load current controls in limits |
| --- | --- | --- | --- | --- | --- |
| `tt` | 0.470144 V, σ 1.18 mV, Cpk 19.9 | 3.06493 V, σ 0.59 mV, Cpk 133 | 9.403 mA ± 23.5 µA, Cpk 19.9 | 0.220 / 0.875 | 44/200 |
| `ff` | 0.482753 V, σ 1.26 mV, Cpk 21.8 | 3.05862 V, σ 0.63 mV, Cpk 127 | 9.655 mA ± 25.3 µA, Cpk 21.8 | 0.180 / 0.895 | 36/200 |
| `ss` | 0.459196 V, σ 0.92 mV, Cpk 21.5 | 3.07040 V, σ 0.46 mV, Cpk 167 | 9.184 mA ± 18.3 µA, Cpk 21.5 | 0.255 / 0.920 | 51/200 |
| `fs` | 0.479723 V, σ 1.37 mV, Cpk 19.5 | 3.06014 V, σ 0.68 mV, Cpk 117 | 9.594 mA ± 27.3 µA, Cpk 19.5 | 0.200 / 0.850 | 40/200 |
| `sf` | 0.461531 V, σ 1.09 mV, Cpk 18.8 | 3.06923 V, σ 0.55 mV, Cpk 141 | 9.231 mA ± 21.8 µA, Cpk 18.8 | 0.240 / 0.940 | 48/200 |

Each nominal draw is 200/200 inside its limits (Clopper-Pearson lower bound
98.2 %), and each control's interval lies entirely below it — the closest
call is `sf` `vcm_dc`, control [89.8 %, 96.9 %]. The campaign is per corner,
not pooled, so item 6's claim is combined with the deterministic corner
matrix of item 5 rather than instead of it; temperature and supply are held
at nominal for the reason the Markdown mismatch records state (the full
PVT × rate matrix is `cml-driver-eye`'s deterministic evidence). Disclosed limits: no
`target_yield` is declared, because the ratified spec states none — so the
reports read `reported`, and nothing in them could fail on yield. That is
also why the item stays `partial_coverage` under the pinned 0.10.0 grader:
a `spec_row`-tagged measurement graded `reported` does not cover a ratified
row (klayout-tools#5490), and these reports carry the tags their requests
give them — closing the item needs a yield target the spec ratifies, not
more draws; rows 4, 5,
6 and 8 are transient or stress rows for which this block makes no Monte
Carlo claim and which item 5 grades at the corners; and the mismatch model
is the PDK's own Pelgrom injection on the four driver devices, which says
nothing about the pad ring. `sim/tests/test_run_yield.py` fails the build
when a cited report stops grading, its pinned samples document moves, or
the campaign no longer regenerates from its driver.

**What a `klt yield` report does not carry.** `run_yield.py` is this
campaign's only driver. `run_mc.py`, which wrote records
`20260815-044555-9e8a33a` and `20261118-172641-0900d2d`, is retired (#865),
so no new Markdown mismatch record is minted. To re-run one, check out the
commit that added it (`7ca6af3d` and `011a9364`), not the commit it names:
both ran from a dirty tree, and `9e8a33a` predates the driver. Against
those records, a `klt yield` report states its limits, the observed
`distribution.min` / `max`, the first seed and the draw count, and leaves
out the rest:

- **A verdict on the observed extremes.** Its `status` is `reported`, not a
  pass or fail over min/max. The grade is the source `klt sim` report's
  (`mc_<corner>.json`: `status`, `passed` / `failed`, each measurement's
  `worst_case`), and `derive` and `sim/tests/test_run_yield.py` re-apply it
  to `distribution.min` / `max`.
- **Engine and model-staging provenance.** No ngspice version or build and
  no `models_staged`. Both are in the source `klt sim` reports
  (`environment.engine_version`, `engine_build`,
  `environment.remote.worker_environment.pdk.models_staged`), with the fleet
  job id (`environment.remote.job_id`), the body, DUT and fragment digests
  (`environment.netlist_closure`) and the PDK version (`provenance.pdk`).
  The samples document pins each source report by content hash.
- **Commit, author and time.** The campaign id carries the short commit at
  `write` time and the source reports carry the fleet's timestamps; no
  branch, dirty flag or author is recorded anywhere.
- **Raw per-sample logs.** The requests set `keep_artifacts: false`, so
  there is no artifact-store manifest, and no `netlist-snapshots/` copy of
  the fragment.

The mismatch-off reference (`nominal.json`) is committed, but no `klt yield`
report derives from it. A yield report's `stddev` is the sample standard
deviation; the records state the population one.

## Provenance notes for the reader

- **The item-5 `klt sim` envelopes and item-6 Monte Carlo reports carry one
  submitting-host path each.** `environment.client_ngspice_binary` is the
  client's own ngspice path, an absolute path under the dispatch host's
  home directory — `klt sim` batch reports emit it and a request cannot
  suppress it (klayout-tools#7381, open). Nothing else in them names a
  host: netlists and includes are repo-relative, the PDK is identified by
  its stamp (`open_pdks f6eeac7d…`, the same revision this repo's records
  cite), and artifacts were not kept, so no scratch path appears. Their
  producer builds differ from run to run and from the grading pin:
  "Regenerating the record" above distinguishes the older item-5 runs, the
  newer runs and the pin that grades them all. The grader validates shape,
  not producer version, and every citation reads `input_verified: true`.
- **Two warnings inside those envelopes are expected.** Each item-5
  envelope carries a `timeout_preflight_warning` (the 60 s per-corner
  budget "looks implausible" against a 50 timepoints/s floor), although
  every corner's `runtime_s` in the same report is well inside that budget.
  Each also carries a `batch_ngspice_init_unverified` diagnostic, explained
  under "T1 items 5 and 6 (analog)" above.
