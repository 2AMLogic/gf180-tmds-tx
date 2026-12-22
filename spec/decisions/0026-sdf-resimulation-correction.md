# DR-0026: Correction — the gate-level runs DR-0008 and DR-0009 cite were not SDF-annotated and not post-route

**Status: Proposed.** Corrects one sentence in each of DR-0008's and
DR-0009's "Measured outcome" in `spec/tmds-tx.md`. DR-0008's says "The
gate-level, SDF-annotated re-simulation
(`flow/gate_level_sim_tmds_encoder.py`) also passes against this pipelined,
routed netlist"; DR-0009's says "The gate-level, SDF-annotated
re-simulation of the *unmodified* cocotb bench against the routed netlist
passes (`20260817-110422-37e197a`)". Each credits a run of a driver that
never applied the SDF and never simulated a routed netlist. Relaxes no
ratified number and changes no requirement, decision, latency contract,
corner table, timing value or archived record; it records what the cited
runs established and names the result that does carry the post-route SDF.
Needs the usual ratification.

## Context

Both paragraphs report a flow re-run and cite its evidence records; the
re-simulation sentence is one supporting clause in each, beside the setup
and hold results that are the paragraphs' substance. The driver behind
those clauses, `flow/gate_level_sim_tmds_encoder.py`, wrote an
`sdf_loader` module holding an `$sdf_annotate` call and compiled the
netlist with `-gspecify`, and its records reported a PASS "timing-annotated
via Icarus Verilog's `$sdf_annotate`". Nothing in its build named that
module as an elaboration root, so the call was never elaborated and the SDF
file was never read, whatever the run reported. Issue #863 established
that; the operator ruled to retire the standalone run (2026-12-22), and
PR #920 removed the run, leaving the file as the vendor-model filter that
`flow/klt_fv_tmds_encoder.py` imports. The retired run also read
`tmds_encoder.synth.v`, the synthesized netlist, so it bore on neither
question the two sentences ask of it: SDF annotation and the routed
netlist.

PR #929 (issue #923) corrected every live reference that described the
driver as an existing command. Its third acceptance criterion kept `spec/`
and `measurements/characterization.md` unmodified, and it disclosed those
sites so they kept a home: this record is the `spec/` half, filed from that
review as issue #930.

The SDF-annotated post-route result this repo does have is
`flow/tmds_encoder/klt_fv_sdf.json`, produced by
`flow/klt_fv_tmds_encoder.py --only sdf` (issue #228): one
`klt functional-verification` response of the same unmodified cocotb bench
against the routed gate-level netlist `flow/tmds_encoder/netlist/
tmds_encoder.pnr.v`, with the committed post-route SDF back-annotated
through `options.sdf`. `signoff/signoff.json` grades T1 item 7 (digital) on
it. Its SDF is the DR-0009 one and its netlist is the DR-0009 routing; it
is not evidence about DR-0008's two-stage netlist.

## Evidence

Read 2026-12-22 from `main` at `ee8ba392`.

| Fact | How it was checked |
|---|---|
| Every committed live version of the driver read the **synthesized** netlist | `NETLIST_PATH = REPO_ROOT / "flow" / "tmds_encoder" / "netlist" / "tmds_encoder.synth.v"` in all seven commits that touch the file before its retirement: `9eb6e35b`, `4eb2cf46`, `ec2fdb94`, `09827ceb`, `8cfc9864`, `1ac63b90`, `c091c473` (`git log -- flow/gate_level_sim_tmds_encoder.py`); the retirement is `8ba806c2` |
| No committed live version named the loader as an elaboration root | the same seven versions each write `module sdf_loader; initial $sdf_annotate(...)` in `write_sdf_loader` and build with `hdl_toplevel=TOP`, `build_args=["-g2005", "-gspecify"]`; no version passes `-s` |
| With that build, `$sdf_annotate` does not run | #863's measurement at `ff3e7a8d`: 0 occurrences of `sdf_annotate` in `sim.vvp`, and PASS 3/3 with the SDF replaced by the text `not an sdf file`; adding `-s sdf_loader` gave 1 occurrence with 27 `Unable to find` and 3 cell-type mismatch messages. **Not re-run at the historical records' own commits**; for those it is inferred from the source |
| Each record names the synthesized netlist as its input | the records' own "Gate-level netlist (input, unmodified)" line reads `flow/tmds_encoder/netlist/tmds_encoder.synth.v` in `20260816-080524-185a5d3`, `20260817-012736-7d9130d` and `20260817-110422-37e197a` |
| What delay the retired runs did carry | every module path in the vendor library `gf180mcu_fd_sc_mcu9t5v0.v` is the placeholder `(1.0,1.0)`: 2214 occurrences, one distinct value, the value `$sdf_annotate` was to overwrite. Read from the installed `gf180mcuD` copy (file sha256 `7dc2d657…`), not re-simulated |
| The one SDF-annotated result | `flow/tmds_encoder/klt_fv_sdf.json`: `status: pass`, `passed_count: 3` of `test_count: 3`, `environment.sdf.annotated: true`, `partial: true`, `corner: typ`, four `dropped` classes. Its SDF sha256 `5196…ee3d` equals the committed `flow/tmds_encoder/sta/tmds_encoder.sdf`, last changed in `09827ceb` (DR-0009, #121) |
| That run's netlist is the DR-0009 routing | the envelope's first source, sha256 `2ecd…9c4f`, is the committed `flow/tmds_encoder/netlist/tmds_encoder.pnr.v`, added in `88e758f1` by `flow/gen_pnr_netlist.py` reading the routed DEF `flow/tmds_encoder/pnr/tmds_encoder.def`, whose sha256 `5a887d9a…` is identical at `09827ceb`, `88e758f1` and `main` |
| The graded record | `signoff/signoff.json`: item 7 digital `status: met`, `citation.file: flow/tmds_encoder/klt_fv_sdf.json` |

The driver left three records, not one: `20260816-080524-185a5d3`
(pre-pipeline, the record the characterization report's row 6 cited),
`20260817-012736-7d9130d` (DR-0008) and `20260817-110422-37e197a`
(DR-0009, the record DR-0009's sentence cites). Each names the SHA its tree
sat on when it was written, not the commit that landed it: the first two on
a dirty tree at `185a5d3` and `7d9130d`, the third at `37e197ab`, which is
not an object in this repository's history. The records were first
committed in `9eb6e35b`, `ec2fdb94` and `09827ceb` respectively, and the
committed driver at each of those carries the build in the first two rows
above; at `7d9130d`, the DR-0008 record's own commit, it does too.

## Decision

Reword the two sentences to what the cited runs established, and say where
the SDF-annotated post-route result lives:

- **DR-0008.** The gate-level re-simulation
  (`flow/gate_level_sim_tmds_encoder.py`, `20260817-012736-7d9130d`)
  passes against the pipelined **synthesized** netlist
  (`tmds_encoder.synth.v`). It never applied the SDF and never simulated a
  routed netlist, so it is a functional check of the synthesized netlist,
  not a post-route or SDF-annotated result. No SDF-annotated run of this
  two-stage netlist exists.
- **DR-0009.** The gate-level re-simulation of the *unmodified* cocotb
  bench against the **synthesized** four-stage netlist passes
  (`20260817-110422-37e197a`) with the SDF file never applied. The
  SDF-annotated post-route result is the `klt` run of the same bench
  against the routed netlist (`flow/klt_fv_tmds_encoder.py --only sdf`,
  envelope `flow/tmds_encoder/klt_fv_sdf.json`: 3/3 pass, corner `typ`,
  partial annotation, under the limits `signoff/README.md` discloses for
  item 7), on which T1 item 7 digital is graded `met`.
- `klt_fv_sdf.json` is not attributed to DR-0008's netlist. Its SDF is the
  DR-0009 one and its netlist is the DR-0009 routing.
- Everything else in both paragraphs stands as recorded: the two pipeline
  decisions, both latency contracts, every setup, hold and Fmax figure, the
  corner table and both Status lines.

This record re-reads no timing result. The post-route unconstrained
combinational delays the paragraphs quote (5.18 ns, 13.27 ns, 18.30 ns) come
from the SDF extraction records, which this finding does not touch.

## Alternatives considered

- **Leave both sentences as historical record.** Issue #930 was filed with
  this as an acceptable outcome. Rejected: the ratified spec is what an
  integrator reads for the block's verification state, and as written both
  sentences assert an SDF-annotated, post-route result that no run produced.
  A "Measured outcome" paragraph is not an append-only record; it is the
  spec's own summary of those records, and DR-0020 reworded one of DR-0009's
  sentences on the same grounds.
- **Leave the sentences and add only a pointer** (DR-0019's approach to
  DR-0011). Rejected: DR-0019 shields a ratified *decision* whose numbers
  were transposed. Here the decisions and every number are right; only the
  characterization of one supporting run is wrong, so rewording the two
  sentences is the smaller change.
- **Attribute `klt_fv_sdf.json` to DR-0008's sentence so that it keeps its
  SDF-annotated claim.** Rejected: the envelope's SDF and netlist are
  DR-0009's. An SDF-annotated run of the two-stage netlist does not exist,
  and the sentence would then cite evidence of a different netlist.
- **Run an SDF-annotated simulation of the DR-0008 netlist to make the
  sentence true.** Rejected: that is new measurement, not a correction. The
  two-stage netlist was superseded by DR-0009 before any SDF path in this
  repo worked, and the #863 ruling retired the standalone run rather than
  repair it.

## Consequences

- `spec/tmds-tx.md`: one sentence in DR-0008's and one in DR-0009's
  "Measured outcome" are reworded, and this record is linked from "Further
  decision records (index)". No decision, Status line, corner table or
  timing number changes, and no Status is flipped by hand.
- `measurements/characterization.md` (outside `spec/`, revised in place
  under its own convention, in the same change): digital row 6 now cites
  `flow/tmds_encoder/klt_fv_sdf.json` and reads T1 item 7 digital as
  `met`, agreeing with `signoff/signoff.json`.
- No record, report or log under `flow/tmds_encoder/` changes. The three
  retired-run records stay committed, unchanged, and are read as what they
  were: functional checks of the synthesized netlists under the vendor
  models' placeholder delays, with no extracted delay. They are not timing
  evidence.
- `signoff/signoff.json`'s item 7 digital grade does not move: it never
  rested on the retired driver. The item 10 attestation envelope is
  re-minted for the `spec/tmds-tx.md` edit.
- The committed SDF is extracted from the routed netlist and names
  instances the synthesized netlist lacks (the clock and hold buffers and
  drive strengths #863 measured; `signoff/README.md`'s item 7 row records
  `klt` 0.10.0 refusing the synthesized netlist before compiling), which is
  why the graded run reads the routed netlist. An SDF-annotated run of a
  synthesized netlist would therefore be new evidence under a new record,
  not an edit to this one.

## Status

**Proposed.**
