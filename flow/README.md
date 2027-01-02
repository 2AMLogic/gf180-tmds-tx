# flow

Synthesis and place-and-route recipes (Yosys, OpenROAD) driven through `klt`.

## What's here

- `synth_tmds_encoder.py` -- cold-start Yosys synthesis driver for
  `rtl/tmds_encoder.v`. Maps the encoder to the gf180mcu standard-cell
  library and corner `spec/tmds-tx.md` DR-0003 names for the synthesized
  domain (`gf180mcu_fd_sc_mcu9t5v0`, the `tt_025C_3v30` 3.3 V nominal
  corner), and writes a gate-level netlist plus an append-only evidence
  record. See the module's own docstring for the full recipe and the
  cross-checks it runs.
- `synth_tmds_serializer.py` -- Yosys synthesis of `rtl/tmds_serializer.v`
  alone, on the encoder's library and recipe, for 480p. Writes
  `tmds_serializer/netlist/`, `reports/` and an append-only record
  (`tmds_serializer/records/20270101-204304-aaa144ce.md`).
- `sta_tmds_serializer.py` -- pre-layout OpenSTA of that netlist at the five
  3.3 V corners: `clk_half` paths at three duties, the divider in the
  `clk_bit` domain, both pixel-domain transfers, reset recovery/removal and a
  720p60 negative control. Current record:
  `tmds_serializer/records/20261225-140706-96055957.md`. Needs `openroad` and the PDK:
  `python3 flow/synth_tmds_serializer.py`, commit, then
  `python3 flow/sta_tmds_serializer.py`. All 30 sessions use one copy of the
  netlist under `flow/build/`. To replay a saved script elsewhere, put a
  netlist with the timing record's SHA-256 at its `read_verilog` path.
  To find the RTL hash, match that netlist hash to the "netlist written"
  entry in a synthesis record under `tmds_serializer/records/`.
- `pnr_tmds_encoder.py` -- OpenROAD place-and-route driver for the netlist
  `synth_tmds_encoder.py` produced (issue #84). Before writing the OpenROAD
  input, it checks that every top-level assignment is a recognized bit-select
  and that its target bits are unused, then strips the dead ties (issue #384).
  OpenROAD handles floorplanning, tap/endcap insertion, power distribution,
  placement, and routing. The driver then merges DEF into GDS in-process
  with the `klayout` PyPI package. Writes the routed DEF, the merged block-level GDS
  (`layout/gds/tmds_encoder.gds`), and its own evidence record. The recipe
  is that module's `build_tcl`, saved with each run as
  `tmds_encoder/reports/<record-id>.pnr.tcl`. See the module's own docstring
  for the reason behind each decision -- including two real,
  found-and-fixed upstream DEF->GDS-merge defects (a DBU mismatch that
  silently dropped via-cut geometry, and a related standard-cell-library
  merge scale corruption) -- and `layout/README.md`'s `tmds_encoder`
  section for the DRC/LVS signoff this GDS was checked against.
- `sdf_tmds_encoder.py` -- OpenSTA back-annotated SDF extraction driver for
  the routed DEF `pnr_tmds_encoder.py` produced (issue #85). Extracts RC
  parasitics from the routed geometry (OpenRCX, gf180's own typical-corner
  rule deck) and writes a back-annotated SDF plus its underlying SPEF, at
  the same `tt_025C_3v30` corner #82/#84 used. No SDC/clock-period
  constraint is read or assumed -- `report_checks -unconstrained` is used
  only to log the worst-case combinational delay found, not to render a
  setup/hold verdict (issue #83's job). See the module's own docstring for
  the full recipe.
- `sta_tmds_encoder.py` -- multi-corner static timing analysis (setup **and**
  hold) driver (issue #83), and the first driver here that renders a
  timing-closure verdict at all. Runs OpenSTA over #82's netlist as
  physically realized by #84's routed DEF with #85's parasitics
  back-annotated, across all five 3.3 V liberty corners the
  `gf180mcu_fd_sc_mcu9t5v0` library ships, at both of `spec/tmds-tx.md`
  §2's pixel-clock rates (720p60's 74.25 MHz and 480p's 27.000 MHz). It
  generates the constraint file it analyses against
  (`tmds_encoder/sta/tmds_encoder.sdc`) rather than assuming one exists,
  mechanically asserts that the DEF really realizes *that* netlist
  (`assert_def_matches_netlist` -- which since issue #115 accepts a
  drive-strength-only difference, because `pnr_tmds_encoder.py` now runs
  `repair_timing -setup`, but still rejects any change of logic function and
  enumerates every resized instance by name in the record), and records
  the SHA-256 of each input copy the run read (see "Finding the run that
  wrote an input"). Every constraint assumption that shapes the verdict is
  stated in the module docstring, in the generated SDC, and in the evidence
  record. See that docstring for why the record reports two verdicts
  (register-to-register, and whole-design including the input-port paths).
- `klt_fv_tmds_encoder.py` -- produces the graded item 7 digital evidence
  by running the unmodified encoder cocotb bench against the routed netlist
  from `gen_pnr_netlist.py` with post-route SDF from `sdf_tmds_encoder.py`.
- `gate_level_sim_tmds_encoder.py` -- filters the vendor cell models for
  Icarus, locates `primitives.v`, and supplies the SDF run's test clock
  period (`CLOCK_PERIOD_NS`). Its docstring explains the Icarus limitation
  behind the filter.
- `tmds_encoder/` -- this module's synthesis, place-and-route, and
  post-layout-verification outputs:
  ```
  tmds_encoder/
    netlist/tmds_encoder.synth.v   current gate-level netlist (regenerated
                                    in place by re-running the driver --
                                    not append-only, same as rtl/ source)
    pnr/tmds_encoder.def           routed DEF (pnr_tmds_encoder.py)
    sta/tmds_encoder.sdf           back-annotated SDF (sdf_tmds_encoder.py)
    sta/tmds_encoder.spef          extracted parasitics (sdf_tmds_encoder.py)
    sta/tmds_encoder.sdc           timing constraints (sta_tmds_encoder.py --
                                    generated, regenerated in place, not
                                    append-only; edit the driver, not this file)
    reports/<record-id>.synth.ys   exact Yosys script run for that record
    reports/<record-id>.synth.log  full Yosys log for that record
    reports/<record-id>.pnr.tcl    exact OpenROAD script run for that P&R record
    reports/<record-id>.pnr.log    full OpenROAD log for that P&R record
    reports/<record-id>.gds_merge.log   DEF->GDS merge log for that P&R record
    reports/<record-id>.sta.tcl    exact OpenSTA script run for that SDF record
    reports/<record-id>.sta.log    full OpenSTA log for that SDF record
    reports/<record-id>.sta_<target>.sdc        exact constraints used for that
                                                 STA record's <target> runs
    reports/<record-id>.sta_<corner>_<target>.tcl  exact OpenSTA script run for
                                                 that STA record's corner x target
    reports/<record-id>.sta_<corner>_<target>.log  full OpenSTA log for it
    reports/<record-id>.gl_sim.build.log  Icarus build log for that gate-level-sim record
    reports/<record-id>.gl_sim.test.log   cocotb test log for that gate-level-sim record
    records/<record-id>.md         append-only evidence record (see below)
  ```

## Running it

Each run writes its netlist, routed DEF or SDF/SPEF pair in a private
directory. The driver checks the files there before replacing the shared
outputs, so a previous or overlapping run cannot supply a missing file.
Missing files, empty files, symlinks and hard links at the staged paths
leave the previous outputs in place, so check the driver's exit status
before using them. The DEF check also runs with `--skip-gds`.

If two runs try to create the same report script, only one launches the
tool. To replay a saved synthesis or extraction script directly, recreate
the temporary output directory named by `write_verilog` or by `write_sdf`
and `write_spef`.

Synthesis, post-route netlist export and SDF extraction check each
destination before launch and again before replacement. They refuse
read-only files and special files such as FIFOs, replace a symlink itself
and limit a regular file's permissions to the bits allowed by both the old
file and the tool's output. A lock on the output directory covers the last
check and the replacement, so overlapping runs cannot widen each other's
permissions.

From a clean checkout, with the gf180mcu PDK installed (same PDK-pinning
convention as `sim/` -- see `sim/README.md`'s "PDK variant" and
`sim/harness/README.md`'s "Prerequisites"; `sim/pdk.json` pins
`gf180mcuD` per DR-0010 (`spec/decisions/0010-pdk-variant.md`, issue #9),
and PDK resolution here reuses `sim/harness/pdk.py` unchanged). This does
not affect any digital-partition result already recorded under
`flow/tmds_encoder/records/` -- DR-0010 found the standard-cell library's
LEF/liberty are byte-identical between `gf180mcuC` and `gf180mcuD`, so only
the citation, not the STA/PnR numbers, is stale in those records:

```bash
python3 flow/synth_tmds_encoder.py
```

This requires Yosys on `PATH` (see "Pinned toolchain" below) and the PDK
resolvable via `GF180_PDK_PATH` / `PDK_ROOT`+`PDK` / `sim/pdk.local.json` /
`sim/pdk.json`, in that order -- exactly as `sim/env.sh` sets up for the
analog side. `source sim/env.sh` before running this script works too.

Exit status is non-zero (with an explanatory stderr message) if: the PDK
can't be found, the pinned standard-cell liberty file is missing from it,
Yosys itself fails, the written netlist contains any cell instance that
is not a `gf180mcu_fd_sc_mcu9t5v0__*` standard cell (an "unmapped cell" --
checked by re-parsing the written netlist, not merely assumed; see the
module docstring's "no unmapped cells" section), or the Yosys log has a
warning the driver has no explanation for. A clean run reports the
total cell count and writes the evidence record described below.

A net with no driver makes Yosys fail, in this driver and in
`synth_tmds_serializer.py` (issue #2047). The recipe runs `check -assert`
twice: before mapping, because ABC ties such a net to 0 and hides it from any
later check, and again on the mapped netlist. The cell library is read just
before the second one so that it knows which cell pins are outputs. The saved
log names the net, except that a `yowasp-yosys` log can end before the second
check: if that build exits 1 with no error in the log, run native Yosys to see
the net. The log check also refuses both tools' warnings about such a net. Do
not add either one to `_KNOWN_WARNINGS`: find the missing driver.

Place-and-route (requires OpenROAD on `PATH`, run via the pinned
`openroad/orfs` Docker image, plus the `klayout` PyPI package for the GDS
merge step -- see "Pinned toolchain" below):

```bash
python3 flow/pnr_tmds_encoder.py
```

Takes the netlist `synth_tmds_encoder.py` already wrote, as-is (never
re-synthesizes it). The recipe is the module's `build_tcl`, saved with each
run as `tmds_encoder/reports/<record-id>.pnr.tcl`; the module's own
docstring (also its `--help`) gives the inputs, outputs and flags and the
reason behind each decision. See `layout/README.md`'s `tmds_encoder`
section for how to regenerate the DRC/LVS reports against the GDS this
writes.

Back-annotated SDF extraction (requires OpenROAD on `PATH`, same
`openroad/orfs` Docker image as P&R; requires the routed DEF
`pnr_tmds_encoder.py` already wrote):

```bash
python3 flow/sdf_tmds_encoder.py
```

Extraction keeps its private DEF in `flow/build/` and stages the SDF and
SPEF together under `flow/tmds_encoder/sta/`, so scratch can be on another
filesystem. It requires both files to be nonempty before replacing either.
One lock covers both renames. If the SPEF rename fails, the driver
restores the prior SDF or removes the new one on a first run.

Multi-corner static timing analysis (requires OpenROAD/OpenSTA on `PATH`,
same `openroad/orfs` Docker image as P&R; requires the routed DEF and the
SPEF `pnr_tmds_encoder.py` / `sdf_tmds_encoder.py` already wrote):

```bash
python3 flow/sta_tmds_encoder.py
```

Runs ten OpenSTA passes (five liberty corners x two pixel-clock targets) and
writes one evidence record covering all of them. `--no-record` runs the
analysis and the per-run logs without minting a record, for iterating on
constraints. The driver stops if the routed DEF fails the netlist check.

Each run copies the netlist, the routed DEF and the SPEF once to its own
directory under `flow/build/`. The netlist/DEF check and the recorded hashes
use these copies. All ten passes read the same DEF and SPEF even if another
run replaces the shared files between passes. To replay a saved OpenSTA
script elsewhere, put files with the record's hashes at its `read_def` and
`read_spef` paths.

The driver copies each file separately and does not check whether the SPEF
was extracted from the copied DEF. For example, running STA after P&R but
before re-extraction can pair a new DEF with the previous layout's SPEF.

### Finding the run that wrote an input

An STA record gives the SHA-256 of its netlist, routed DEF and SPEF and names
no upstream run. Each upstream driver prints the hash of the file it wrote in
its own record, taken before the file reaches the shared path:

| Input | Written by | Hash is in that record's |
|---|---|---|
| `netlist/tmds_encoder.synth.v` | `synth_tmds_encoder.py` | "Netlist" link |
| `pnr/tmds_encoder.def` | `pnr_tmds_encoder.py` | "Routed DEF" link |
| `sta/tmds_encoder.spef` | `sdf_tmds_encoder.py` | "SPEF" link |

Search `tmds_encoder/records/` for the hash. The P&R record's "OpenROAD
script" link gives the timing configuration that produced the layout.
To check the DEF and SPEF pairing, find the SDF record whose "SPEF" hash
matches the STA record. Compare the DEF hash under "P&R revision cited"
in that SDF record with the STA record's "Routed DEF" hash. If they differ,
re-extract the parasitics from the intended DEF and rerun STA.

P&R records written before issue #1965, and synthesis and SDF records written
before issue #2150, print no hash. The committed netlist, DEF and SPEF come
from three such runs. STA record `20260817-110611-37e197a` is the link: it
printed each file's hash beside the ID of the run that wrote it.

| Input | SHA-256 | Record of the run that wrote it |
|---|---|---|
| netlist | `dea60b1b9d296a9467c60f9174737167b0ec160332e9b2f7745252ef09a719a6` | `20260817-105547-049c240` |
| routed DEF | `5a887d9a2bdcc15699340192b7568f41dcc01909b4f707e6110ecfbec502c890` | `20260817-105608-049c240` |
| SPEF | `e4c394358b7dc448186a6f1dcf6d39b850117feb41bc64bea0db98f761cd1e1e` | `20260817-105709-049c240` |

That record's three IDs were constants in the driver, so on their own they
do not prove which files it read. Two other sources agree with them here.
Commit `09827ceb` is the last to change any of the three files, and it added
those three records and no other synthesis, P&R or SDF record. The SPEF's
own `*DATE` header, 10:57:09 on August 17, 2026, is the SDF record's
timestamp.

**Item 7 digital (post-layout functional verification).** Run the SDF
simulation from the repository root with the gf180mcuD PDK and the
[pinned signoff toolchain](../signoff/README.md#regenerating-the-record).

```bash
python3 flow/klt_fv_tmds_encoder.py --only sdf
```

This runs the encoder bench on `flow/tmds_encoder/netlist/tmds_encoder.pnr.v`
with the committed post-route SDF. The signoff grader reads the resulting
[`flow/tmds_encoder/klt_fv_sdf.json`](tmds_encoder/klt_fv_sdf.json) envelope.

This is the one SDF simulation path. The standalone driver in
`flow/gate_level_sim_tmds_encoder.py` never applied the SDF and is retired
(issue #863). Its historical records and logs are under `tmds_encoder/`.

## Evidence record format

`tmds_encoder/records/<record-id>.md` follows the same append-only
discipline `sim/README.md` establishes for the analog side (never edited or
overwritten -- a re-run mints a new `<record-id>`), adapted for a
single-corner synthesis run rather than a PVT sweep. Each record cites:

- the Yosys version and the gf180mcu PDK variant/`open_pdks` version
  actually used;
- the standard-cell library and corner (`gf180mcu_fd_sc_mcu9t5v0`,
  `tt_025C_3v30`);
- the synthesis constraints applied -- for this issue's scope, that is
  *only* the technology-mapping recipe (`proc`/`opt`/`fsm`/`memory`/
  `techmap`/`dfflibmap`/`abc`); no `.sdc`, no clock-period constraint, no
  timing-closure claim (see "Synthesized/custom boundary and what this flow
  does not answer yet" below);
- the resulting cell count and breakdown, and the unmapped-cell check
  result;
- whether the working tree was clean at run time (excluding this run's own
  output under `tmds_encoder/`), for reproducibility.

`sim/check_records.py`'s schema lint does not cover this directory (it is
scoped to `sim/*/records`, per `.github/scripts/lint.sh`) -- this file is
the authoritative convention for `flow/`'s own evidence records, mirroring
`sim/README.md`'s role for `sim/`.

## Pinned toolchain

| Tool | Verified version | Pin mechanism |
|---|---|---|
| Yosys | 0.67 (`yowasp-yosys` locally); CI installs Ubuntu's `yosys` apt package and prints `yosys -V` (`.github/workflows/ci.yml`) | recorded per-record in `tmds_encoder/records/<record-id>.md` |
| OpenROAD | `26Q3-1278-g4421880472`, run via the `openroad/orfs:latest` Docker image (`docker run -v <repo>:<repo> -w <repo bind mount> openroad/orfs:latest bash -c 'source /OpenROAD-flow-scripts/env.sh && python3 flow/pnr_tmds_encoder.py'` -- bind-mount at the *same* absolute path both inside and outside the container, since `pnr_tmds_encoder.py` writes host-absolute paths) | recorded per-record in `tmds_encoder/records/<record-id>.md`; not on `brew`/`pip` |
| `klayout` PyPI package | `0.30.10` (`klayout.db`, `pnr_tmds_encoder.py`'s GDS merge step only) | `pip install klayout` -- not preinstalled in the `openroad/orfs` image |
| OpenSTA (bundled in the `openroad` binary above) | `26Q3-1278-g4421880472` for `sdf_tmds_encoder.py`'s SDF/SPEF extraction; `26Q3-1080-gab6fd26351` for `sta_tmds_encoder.py`'s timing analysis (the `openroad/orfs:latest` tag moved between the two runs -- each record cites the build it actually used, which is why the pin mechanism is the record, not this table) | recorded per-record in `tmds_encoder/records/<record-id>.md`; no separate install |
| `klt` | 0.10.0 for item 7 digital | [Signoff toolchain setup](../signoff/README.md#regenerating-the-record) |
| Icarus Verilog | 13.0 for the SDF simulation | same pin as `verification/README.md`'s "Pinned toolchain" |
| cocotb | 2.0.1 for the SDF simulation | same pin as `verification/requirements.txt` |
| gf180mcu PDK | `gf180mcuD` (DR-0010, issue #9), open_pdks `c6d73a35f524070e85faff4a6a9eef49553ebc2b` | `sim/pdk.json` (shared pin with the analog side) |
| Python | 3.11+ | stdlib only -- no venv, no requirements.txt (same rule `sim/harness/README.md` states for the analog harness) |

### A `yowasp-yosys` filesystem-sandboxing gotcha

The `yowasp-yosys` pip package (a WASM build of Yosys some dev/agent boxes
install, as opposed to the apt/native binary CI installs) can silently fail
to write output files under `/tmp` -- `write_verilog` reports
`Can't open output file ... No such file or directory` -- even though
`read_verilog`/`read_liberty` succeed against arbitrary absolute paths
outside the repo (confirmed directly while building this driver: identical
`write_verilog` calls succeeded when the output path was under this repo's
tree and failed, every time, under `/tmp`). This driver therefore never
writes anywhere outside `flow/tmds_encoder/` under the repo root, which
works with both the WASM build and a native `apt`/`brew`-installed Yosys.
If a future script in this directory needs scratch space, keep it under the
repo tree (e.g. a git-ignored `flow/.work/`), not `/tmp`.

## CI

Full synthesis (this driver) is not run in CI, deliberately, for the same
reason `sim/`'s PVT sweep isn't (`.github/workflows/ci.yml`'s header
comment): it needs the multi-GB gf180mcu PDK, which should not gate every
PR. CI does run a PDK-free Yosys *elaboration* smoke check against
`rtl/tmds_encoder.v` (`hierarchy -check`, no cell mapping) in the
`tmds-encoder-verification` job -- see `verification/README.md`'s "Yosys
smoke check". This driver is intended to be run, and its evidence record
committed, by whoever (human or agent) has the PDK installed, the same
workflow `sim/`'s corner runner already follows. SDF extraction, STA and
the SDF simulation also run outside CI because they need the PDK.
The signoff CI job re-grades the committed item 7 digital envelope.

## Synthesized/custom boundary and what this flow does not answer yet

Per `spec/tmds-tx.md` DR-0003, `rtl/` (and this directory's synthesis
output) is the **synthesized** side of the synthesized/custom boundary: the
TMDS encoder and a first-stage 10:1->2:1 parallel-to-serial reduction target
`gf180mcu_fd_sc_mcu9t5v0` standard cells at the 3.3 V corner. Everything
past that 2:1 reduction -- the final multiplexer and the custom CML output
driver -- is hand-drawn analog/custom work under `design/` and `layout/`,
not this directory.

This directory synthesizes the encoder (`rtl/tmds_encoder.v`) and, for 480p
only, the 10:1->2:1 serializer (`rtl/tmds_serializer.v`); the serializer has
pre-layout timing only (see `rtl/README.md`).
Synthesis (#82), place-and-route (#84) and SDF extraction / SDF-annotated
gate-level re-simulation (#85) each deliberately declined to make a
timing-closure claim, deferring it to a dedicated STA step
(`sta_tmds_encoder.py`, issue #83). Four rounds of work followed that first
verdict -- timing-driven synthesis + CTS + hold repair (#100), the DR-0008
stage1/stage2 pipeline register (#110), and the DR-0009 four-stage pipeline
plus two-corner setup repair (#115) -- so the honest summary of what this
flow now answers, per the current STA evidence record
(`tmds_encoder/records/20260817-110611-37e197a.md`), is:

- **Setup at the 720p60 target (74.25 MHz): PASS at all five 3.3 V corners.**
  Worst corner `ss_125C_3v00` at **+0.2799 ns**, i.e. 2.1% of the 13.4680 ns
  period -- a real pass, and a margin-limited one. Read that margin as the
  encoder's own: this flow's `set_input_delay 0`/`set_output_delay 0` boundary
  assumptions are the most optimistic legal choice, since zero input and
  output delay reserve the full cycle for the encoder's I/O paths. A positive
  external input or output setup budget reduces slack on the corresponding
  paths and can change which path limits the block. The archived worst path
  is register-to-register (flip-flop `_592_` to flip-flop `_599_`), so
  changing only the I/O delays would leave that internal path's slack intact
  -- but the result under zero I/O delay establishes no specific integration
  budget. Measured Fmax **75.83 MHz** worst-corner (148.96 MHz typical).
- **Setup at the 480p fallback (27.000 MHz): PASS** at every corner, with
  more than 23 ns of margin at the worst.
- **Hold: PASS** at every corner, at both targets -- and *post*-CTS, against
  the real propagated clock tree, not the pre-CTS approximation #83 could
  only give.
- **DR-0003's flagged open item** (does the standard-cell library close at
  the 5x-pixel intermediate rate, 371.25 MHz?) still has only a measurement
  of the *encoder* against it: no, not at that rate, by a wide margin. That
  rate is the serializer's half-rate clock domain
  (`rtl/tmds_serializer.v`): the Fmax above measures the pixel-clock encoder
  only, serializer timing requires its own analysis, and it is not claimed
  here either way.

The history is preserved rather than overwritten: every intermediate verdict
above still exists as its own append-only record under `tmds_encoder/records/`
(`20260816-172539-930e864` for #83's original no-constraint netlist, whose
22.70 MHz worst-corner Fmax this section used to report; `20260817-001614-064d550`
for #100's timing-driven/CTS result; `20260817-012556-7d9130d` for DR-0008's).
