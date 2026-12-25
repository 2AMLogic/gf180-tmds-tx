# Work Log

Chronological record of merged PRs and closed issues, newest first.
Maintained automatically by the Guide triage agent's document-maintenance
phase — see `.claude/skills/loom-guide/guide.md` for how entries are
selected.

## Archives

- [2026-10](work_log/WORK_LOG_2026-10.md)
- [2026-09](work_log/WORK_LOG_2026-09.md)
- [2026-08](work_log/WORK_LOG_2026-08.md)

## Entries

### 2026-12-25

- **PR #951**: docs: state T1 item 7 per partition in README and re-attest item 10
- **PR #856**: docs(spec): propose DR-0021, a per-corner mismatch yield target
- **Issue #860** (closed): Retire the single-use Spot campaign runner now that the batch backend records full grids
- **Issue #912** (closed): Remove the sim harness --solver-method flag: no bench, record or run uses it
- **Issue #608** (closed): Build klt transcripts only when writing PVT logs
- **Issue #989** (closed): Retire the diode-clamp draft pad cell: pad_v2 now proves the same extraction, and nothing runs the draft
- **Issue #943** (closed): docs: README still grades T1 item 7 `no_evidence` on both partitions; digital is `met`
- **Issue #831** (closed): Draft DR-0021 (Proposed): a ratifiable yield target for DR-0013 rows 1, 2 and 9, the missing decision holding T1 item 6 (analog) at partial_coverage

### 2026-12-24

- **Issue #890** (closed): spec: DR-0023 leaves the DVI absolute low level without a row and `spec/tmds-tx.md` §2 out of the adoption list
- **PR #868**: docs(spec): add DR-0023 citing DVI 1.0 chapter 4 for rows 3, 5 and 6
- **Issue #843** (closed): Draft a Proposed decision record sourcing the rise/fall, eye and jitter spec rows from DVI 1.0 chapter 4
- **PR #992**: chore(loom): resync installed Loom to v0.20.176
- **PR #988**: chore: install ngspice in the harness job so gated suites run
- **Issue #985** (closed): CI skips the ngspice-gated harness tests, so the row 6 measure regression test never runs
- **PR #984**: feat(spec): add the power-sequencing contract and its PVT evidence
- **Issue #893** (closed): Resolve powered-sink standby when the transmitter rail is grounded
- **PR #983**: fix: grade the row 6 eye mask by the opening shared across its width
- **Issue #841** (closed): Grade the row 6 eye mask using the voltage opening shared across its full width

### 2026-12-23

- **PR #907**: feat(signoff): freshness-check the schematic DUT fragments
- **PR #978**: docs: explain each T1 grade once in signoff/README.md
- **PR #975**: fix(signoff): list the duty-eye bench in the item 9 inventory
- **PR #973**: docs: point roadmap row 10 at the HBM-sized pad and refresh holds
- **PR #972**: test: drop the bench count from the Spot default-grid check
- **PR #966**: feat: grade each output pad's total capacitance against 2 pF
- **Issue #977** (closed): Explain each T1 grade once in signoff/README.md: the repeated explanations needed two fix PRs, and three are wrong today
- **Issue #969** (closed): T1 item 9 (analog) attests 49/49 over an inventory missing sim/cml-driver-duty-eye's two testbench files
- **Issue #970** (closed): docs: docs/ROADMAP.md still says row 10 waits on #222 and #834; #834 is closed and #859 owns the gap
- **Issue #971** (closed): Remove the bench count from the Spot default-grid test: adding a bench fails it even when its grids agree
- **Issue #834** (closed): Grade the post-clamp assembly’s combined pad capacitance against the 2 pF limit
- **PR #963**: feat(sim): record the ss and sf extracted legs on both benches

### 2026-12-22

- **PR #962**: feat(sim): pair the extracted final mux with its schematic at ss, 125 C on both benches
- **PR #958**: docs: fix signoff guide's item-7 pex row and init-warning attribution
- **PR #954**: fix: make the P&R driver's --skip-gds imply --no-record
- **Issue #956** (closed): docs: signoff/README.md's item-7 analog row denies the committed extract-only klt pex report, and pins the init-unverified warning to the 0.9.0 runner
- **Issue #946** (closed): A P&R run with --skip-gds still mints a record that claims a merged GDS and links a merge log that was never written
- **PR #953**: docs: scope signoff guide's item 7 gap to the analog partition and correct item-5/6 producer versions
- **PR #947**: fix: resume a reclaimed Spot point once before recording the batch leg
- **Issue #949** (closed): docs: signoff/README.md still says T1 item 7 reads `no_evidence` on the digital partition
- **Issue #955** (closed): Per-point batch leg drops --resume when a resumed submit is refused for capacity
- **Issue #942** (closed): Resubmit a batch point whose Spot instance was reclaimed instead of writing an error record
- **PR #948**: docs: reduce P&R driver help to a command reference and correct three stale statements
- **PR #940**: chore: add characterization envelope freshness step to lint.sh
- **PR #937**: chore: remove stale transistor-level tmds_encoder netlist
- **Issue #939** (closed): Condense the P&R driver help to a command reference: its rationale is stated up to three times and three statements are stale
- **Issue #936** (closed): Run the characterization envelope freshness check in lint.sh, not only in CI
- **Issue #935** (closed): Remove layout/gds/tmds_encoder.spice: it is a netlist of the August encoder layout, and nothing reads it
- **PR #933**: test: remove unread klt report fixtures left by run_mc.py retirement
- **PR #926**: feat(sim): record the resistor-corner post-layout pairs of the output-stage benches
- **PR #934**: refactor: route both final mux layers in one gen-compose call
- **PR #929**: fix(flow): describe the routed-netlist SDF run in STA records and guides
- **PR #925**: refactor: split harness tests by module under test
- **Issue #932** (closed): Remove the two klt report fixtures under sim/tests/fixtures: their only reader was deleted with run_mc.py
- **Issue #931** (closed): Remove the two-pass gen-compose merge from gen_tmds_final_mux.py: the pinned klt routes both layers in one call
- **Issue #923** (closed): docs: correct the live references to the retired standalone gate-level SDF run
- **Issue #924** (closed): Split sim/tests/test_harness.py by module under test: 5,232 lines covering six harness modules
- **PR #922**: refactor(sim): sweep supply and rate inside one pex request per bench
- **PR #920**: refactor(flow): retire the standalone TMDS encoder SDF run
- **PR #921**: refactor: retire the run_mc.py mismatch driver and submit_request
- **PR #918**: docs(sim): keep run status out of the diode clamp C-V testbench
- **Issue #838** (closed): Generate one swept PEX request per bench instead of one per supply and rate
- **Issue #863** (closed): Retire the standalone gate-level sim run: it never applies the SDF (reopens #509 on new evidence)
- **Issue #865** (closed): Retire run_mc.py: keep run_yield.py as the single CML mismatch campaign driver
- **Issue #839** (closed): Keep record status out of the esd-diode-clamp-cv testbench files
- **PR #917**: docs: refresh roadmap tracker pointers for the analog campaigns
- **PR #913**: perf(sim): store a run's logs with one klt artifact put call
- **Issue #916** (closed): docs: docs/ROADMAP.md still lists #222 as unblocked on the gear method; it is blocked on #900
- **Issue #908** (closed): Store a run's logs with one klt artifact put call instead of one per log
- **PR #914**: docs: correct clamp-diode timestep abort and timeout evidence
- **PR #909**: fix(sim): prefer ~/.ciel over ~/.volare and warn on shadowed PDKs
- **PR #905**: feat(sim): diagnose the clamped-DUT eye abort as an ngspice diode charge step
- **PR #903**: fix(sim): resubmit capacity-refused batch points, stop a refused leg
- **Issue #911** (closed): clamp-diode-charge-step docs: "no tolerance moves the abort" and "seven aborts" overstate the evidence (follow-on from PR #905)
- **Issue #906** (closed): sim harness and klt resolve different open_pdks revisions of gf180mcuD on a worker that has both ~/.volare and ~/.ciel
- **Issue #899** (closed): Per-point batch grids lose points to fleet capacity refusals and cannot finish a leg on a busy fleet
- **PR #898**: feat(sim): re-record pad-clamp grid with 3.135 V sink and both legs
- **Issue #894** (closed): Re-record the sink-powered pad-clamp grid on the current extraction and add a 3.135 V sink point
- **PR #891**: chore(loom): resync installed Loom to v0.20.165
- **PR #889**: fix: re-sign off the analog layouts under the pinned klt release
- **PR #885**: chore(loom): resync installed Loom to v0.20.164
- **Issue #851** (closed): Re-sign off the three analog layouts under the pinned release before post-layout evidence is taken on them
- **PR #854**: refactor: drop never-read parameters from the yield request writer and record lint
- **Issue #830** (closed): Drop two never-read parameters from the yield request writer and the evidence record lint
- **PR #882**: docs: refresh stale tracker pointers in the roadmap
- **PR #864**: fix(rtl): stagger the serializer's two output bits by half a clock
- **PR #881**: fix: limit record-citation inventory to flat evidence records
- **Issue #836** (closed): docs: refresh the stale tracker references in docs/ROADMAP.md
- **Issue #849** (closed): Stagger the serializer's two output bits by half a clock period for the final mux
- **Issue #879** (closed): Limit characterization citation inventory to flat evidence records

### 2026-12-21

- **PR #828**: fix: verify a batch receipt's process and temperature per point
- **PR #875**: refactor: fold pex measurement translation into the graded helper
- **Issue #819** (closed): Verify the reported process and temperature before labeling a batch PVT point
- **Issue #871** (closed): Use one PEX measurement helper for node rewrites and limits
- **PR #877**: docs: correct serializer and final-mux maturity in Chipalooza brief
- **PR #876**: feat(sim): record the 180-point clock-duty grid and its controls
- **PR #872**: refactor(lvs): drop the utility-cell pre-filter from gate-level LVS
- **PR #867**: fix: build the final mux simulation DUT from a PDK-bound extraction
- **Issue #866** (closed): Brief's maturity claims: serializer and final mux exist, and §4's ESD cross-reference points at §7
- **Issue #869** (closed): Drop the gate-level LVS utility-cell pre-filter now that klt prunes the reference side
- **Issue #842** (closed): Use layout-derived poly resistor models for the final mux swing check
- **PR #833**: docs: correct the proposed 480p clock hookup in the Chipalooza brief
- **Issue #829** (closed): Correct the PLL hookup in the Chipalooza submission brief
- **PR #861**: feat(sim): measure both clamp legs across the HBM sizing window
- **Issue #850** (closed): Re-measure the 2 pF pad budget across the HBM sizing window with both clamp legs
- **PR #835**: feat: measure clock-duty jitter at the TMDS pads
- **PR #823**: feat(sim): report usable corner pairs beside each record delta
- **PR #855**: fix: grade the pex requests against the source benches' limits
- **PR #837**: feat: add opt-in --solver-method to the sim harness
- **PR #853**: fix: measure row-5 rise/fall against each edge's own levels
- **PR #852**: feat(sim): add pad-clamp-sink-powered DC bench for the pad clamps
- **PR #844**: fix: require the five named MOS corners for a full PVT grid
- **PR #845**: fix: reject zero capacitance on every pad-clamp probe
- **PR #821**: docs: refresh the roadmap to 2026-12-21
- **Issue #822** (closed): Show how many corner pairs contributed to each reported measurement delta
- **Issue #847** (closed): Carry eye-bench limits into the post-layout PEX verdict
- **Issue #857** (closed): DR-0013 row 5's evidence column still quotes the fixed-threshold rise/fall numbers
- **Issue #796** (closed): cml-driver-eye does not converge on the post-#210 assembly DUT: trapezoidal abort at the first switching edge, method=gear needed
- **Issue #827** (closed): Measure row 5 transition times between 10% and 90% of each observed output swing
- **Issue #848** (closed): Measure the output pads' clamp current when the sink is powered and this block is not
- **Issue #832** (closed): Require the five named MOS corners before labeling a PVT grid complete
- **Issue #826** (closed): Reject zero readings from the pad-clamp capacitance probes
- **Issue #820** (closed): Make the extracted final mux usable by both output-stage eye benches
- **PR #824**: feat: assemble the extracted final mux and schematic driver for eye benches
- **Issue #404** (closed): cml-driver-eye-realmux: row-5 rise/fall checks (added by #379) fail at 38/90 corners -- the TRIG/TARG edge indices do not fit the real-mux waveform
- **PR #817**: fix: measure realmux row-5 rise/fall on a windowed probe
- **PR #813**: docs: cite the landed pd2nw clamp C-V record on four stale surfaces
- **Issue #800** (closed): Batch fleet cannot provision: unresolved subnets, missing launch template, and credential/S3 denials lost 20 of 45 C-V points
- **Issue #810** (closed): Four surfaces still say the pd2nw clamp C-V is unmeasured after PR #797 committed its record
- **PR #811**: feat: record klt's error code for a failed batch sim submit
- **PR #797**: feat(sim): measure the VDD-side clamp junction on the batch fleet
- **Issue #807** (closed): Record klt's error.code beside error.message for a failed batch sim submit
- **PR #808**: refactor: pin yield signoff requests to one shared offline Pdk
- **PR #806**: refactor: parse envelope analyses through the batch parser
- **PR #803**: fix: record klt's JSON error message for a failed batch sim submit
- **PR #801**: refactor: share cml-driver-mismatch seed schedule and DC probes
- **PR #783**: refactor: build signoff envelopes through the shared klt sim builder
- **Issue #805** (closed): Reuse single-analysis parser in whole-grid envelopes
- **Issue #804** (closed): Generate yield signoff requests without discovering a local PDK
- **Issue #799** (closed): sim/harness: a failed klt sim records `no JSON report: }` instead of the real error
- **Issue #798** (closed): Share mismatch sweep seed and DC probe definitions
- **Issue #780** (closed): Reuse the deterministic request builder in whole-grid signoff envelopes
- **PR #793**: fix: create signoff envelope files exclusively, not check-then-write
- **PR #790**: refactor: share one exact-once check for returned PVT grids
- **PR #794**: docs: correct the report_points docstring on batch point grading
- **Issue #788** (closed): Reuse exclusive creation for signoff envelope files
- **Issue #786** (closed): Use one exact-once check for returned PVT grids
- **Issue #791** (closed): docs: report_points docstring says a batch point marked failed can still be graded
- **PR #792**: refactor: share cml-driver-mismatch campaign constants between drivers
- **PR #785**: refactor: share klt corner coverage and diagnostic decoding
- **PR #784**: refactor: share one record-id allocator across the signoff writers
- **Issue #789** (closed): Share cml-driver-mismatch campaign constants between run_mc.py and run_yield.py
- **Issue #782** (closed): Share klt corner measurement coverage and diagnostic decoding
- **Issue #779** (closed): Share record ID allocation across the analog signoff writers
- **PR #777**: refactor: reuse prepared node rewrite patterns in measurement translation
- **PR #778**: refactor: define GF180 ngspice model paths once in the PDK resolver
- **PR #774**: fix: translate per-point batch measurements via shared klt translator
- **PR #773**: refactor: reuse GF180 ngspice settings in signoff envelopes
- **PR #772**: refactor: reuse the shared PVT grid resolver in signoff envelopes
- **PR #768**: refactor: reuse batch corner_values in envelope report mapper
- **Issue #776** (closed): Reuse prepared node rewrite patterns in measurement translation
- **Issue #775** (closed): Share GF180 ngspice model paths across PDK validation and request generation
- **Issue #406** (closed): sim/harness batch per-point path: UI-normalised measures (trise_ui_*, tfall_ui_*, dj_ui_*) come back error in klt sim reports -- batch._measurements emits exprs that read .meas results
- **Issue #771** (closed): Import GF180 ngspice initialization from harness.pdk in the signoff request writer
- **Issue #769** (closed): Reuse the shared PVT grid resolver in signoff envelopes
- **Issue #766** (closed): Reuse the batch measurement decoder in envelope verification
- **PR #407**: feat(signoff): grade T1 items 5 and 6 (analog) from klt sim envelopes and klt yield reports
- **Issue #229** (closed): T1 items 5 and 6 (analog): klt sim envelopes per spec row and a klt yield report for the mismatch campaign
- **PR #763**: Bump Repo Skills 0.29.20 -> 0.29.29
- **Issue #408** (closed): Collect the corrected row-9 Monte Carlo evidence for PR #407 on a batch submit worker
- **Issue #370** (closed): sim/harness batch: opt in to options.stage_model_inputs and re-run the one-point fleet probe with the client's own model closure

### 2026-12-19

- **Issue #317** (closed): Filter ngspice's 'Reference value :' progress trace out of harness logs: 96% of what survives .options noinit
- **Issue #614** (closed): Red main: main-red-fix #600 is still unclaimed

### 2026-12-17

- **PR #756**: Bump Repo Skills 0.27.3 -> 0.29.20

### 2026-12-16

- **PR #757**: refactor(sim): share one corner-id formatter for PVT and Monte Carlo
- **PR #754**: test: share the klt artifact stub and refuse a noexec temp dir
- **PR #751**: fix: refuse a malformed PDK config cleanly on every non-Spot path
- **PR #753**: refactor: fold lint's generated-output checks into one function
- **Issue #755** (closed): Share corner ID formatting for PVT and Monte Carlo evidence
- **Issue #750** (closed): Share the artifact klt stub across simulation evidence tests
- **Issue #745** (closed): Map PdkConfigError to a clean refusal outside the Spot path
- **Issue #749** (closed): Share failure handling for generated DUT and PEX lint checks
- **PR #748**: refactor: split each PEX SPICE body once in structural checks
- **PR #746**: perf(sim): try merge-base first in the append-only evidence check
- **PR #741**: refactor: resolve the Spot PDK pin in the resolver from one read
- **PR #742**: perf(sim): list the git index once per manifest checker run
- **PR #744**: perf(sim): render the pex DUT adapter once per generation
- **PR #684**: perf: skip the working-tree git scan for --no-write PVT runs
- **Issue #747** (closed): Reuse one line split per body in PEX validation
- **Issue #743** (closed): Skip preflight Git probes when the evidence lint finds a merge base
- **Issue #738** (closed): Read the PDK config once per Spot discovery
- **Issue #740** (closed): List tracked files once per artifact manifest lint run
- **Issue #739** (closed): Render the pad-ring adapter once per PEX request generation
- **Issue #679** (closed): Skip the Git status scan for PVT debug runs
- **PR #735**: chore(loom): resync installed Loom to v0.20.144
- **PR #733**: refactor: land pad-ring VSS route on the substrate tap's drawn via
- **Issue #732** (closed): Use the drawn substrate-tap landing for pad-ring routing
- **PR #731**: docs: classify the pad-ring assembly's 74 deck-drift DRC findings
- **Issue #729** (closed): layout: current gf180mcu deck reports 74 DRC violations on the committed pad_ring_assembly pair that its signed-off reports record as clean
- **PR #728**: docs: add GDS reproducibility report with proven regeneration pins
- **PR #727**: fix: claim encoder flow evidence records by exclusive create
- **PR #726**: refactor: share one digest-and-text reader across the harness
- **PR #715**: refactor: share origin offsets across pad-ring drawers
- **Issue #720** (closed): layout: committed cml_driver_core GDS pair is not reproducible from its generator with the current klt
- **Issue #724** (closed): Reuse exclusive creation for append-only encoder flow records
- **Issue #723** (closed): Share the evidence file reader for manifest and SPICE digests
- **Issue #712** (closed): Share origin-offset drawing across the pad-ring generators

- **Issue #718** (closed): Reuse the parsed default analysis in batch grid preflight
- **PR #722**: perf: reuse the parsed default analysis in batch grid preflight
- **Issue #713** (closed): Classify encoder STA cell-type changes in one pass
- **PR #719**: refactor: classify encoder STA resizes and retypes in one pass
- **Issue #714** (closed): Route gen_cml_driver_core's gen-compose call through its own _run_klt helper
- **PR #717**: refactor: route gen-compose through _run_klt in gen_cml_driver_core
- **PR #711**: perf: prepare the DUT provenance lines once per PVT grid
- **Issue #710** (closed): Prepare the DUT provenance lines once per PVT grid
- **PR #548**: chore(loom): resync installed Loom to v0.20.136

### 2026-12-15

- **PR #706**: fix(sim): hash the manifest from the bytes the loader parsed
- **Issue #704** (closed): Hash the testbench manifest from the bytes the harness loads
- **Issue #589** (closed): Retire the unused batch.engine_from_reports adapter
- **PR #703**: refactor: drop unused engine_from_reports adapter from sim harness
- **Issue #671** (closed): Drop the unused per-sample runtime copy from the Monte Carlo report mapper
- **PR #702**: fix(sim): preserve Monte Carlo diagnostics when runtime is unavailable
- **PR #700**: refactor(sim): order PEX measurements against one emitted-name set
- **Issue #699** (closed): Reuse the emitted-name set when ordering PEX measurements
- **PR #697**: refactor: share the pad-ring wrapper renderer between generators
- **PR #696**: perf(sim): prepare pex body options once per testbench
- **Issue #695** (closed): Share the pad-ring simulation wrapper between the PEX and extracted DUT generators
- **Issue #694** (closed): Prepare PEX body options once per testbench
- **PR #692**: refactor: share batch request rendering between preview and submit
- **PR #691**: fix: render pex bodies from the loader-validated fragment text
- **PR #688**: perf(sim): compute coverage and engine versions only for evidence
- **PR #682**: perf(sim): prepare ngspice options once per PVT grid
- **PR #599**: refactor(sim): parse each PEX measurement's dependencies once
- **PR #686**: refactor: split ngspice transcript once per local PVT point
- **Issue #690** (closed): Share batch PVT request rendering between preview and submission
- **Issue #689** (closed): Generate PEX bodies from the validated SPICE text
- **Issue #685** (closed): Compute matrix coverage and worker versions only when recording evidence
- **Issue #680** (closed): Prepare ngspice manifest options once per PVT grid
- **Issue #591** (closed): Reuse parsed measurement dependencies in the PEX request generator
- **Issue #683** (closed): Reuse ngspice output lines when a PVT point misses measurements
- **Issue #677** (closed): Remove unreachable command-field fallbacks from Spot envelopes
- **PR #681**: refactor: drop dead receipt fallbacks in Spot envelope builder
- **Issue #675** (closed): Read PDK version metadata once per PVT grid
- **PR #678**: perf: read PDK version metadata once per PVT grid
- **Issue #672** (closed): Reuse the formatted corner ID across PVT point consumers
- **PR #676**: refactor(sim): format each PVT point's corner id once and reuse it
- **Issue #667** (closed): Reuse lookup inputs in simulation record comparisons
- **PR #674**: refactor(sim): reuse lookup inputs in compare_records
- **Issue #593** (closed): Skip evidence record assembly for run_corners.py --no-write
- **PR #605**: perf(sim): skip evidence record assembly on --no-write corner runs
- **Issue #659** (closed): Store normalized Markdown text on RecordField
- **PR #664**: refactor(sim): assemble each evidence field value once in the parser
- **Issue #669** (closed): Reuse corner-ID parses across simulation evidence records
- **PR #673**: perf(sim): cache corner-ID grammar results across evidence records
- **Issue #665** (closed): Reuse parsed rate analyses when building batch grid requests
- **PR #670**: refactor(sim): reuse the batch preflight's parsed analyses per point
- **Issue #666** (closed): Select successful PVT results once per verdict
- **PR #668**: refactor(sim): select ok points once in the PVT verdict evaluator
- **Issue #658** (closed): Classify committed corner logs once in evidence lint
- **PR #663**: refactor(sim): classify each record's committed corner logs once
- **Issue #660** (closed): Share klt receipt job ID parsing across PVT and Monte Carlo
- **PR #662**: refactor(sim): read the receipt job id through one shared reader
- **Issue #654** (closed): Share captured SPICE inputs across PVT evidence writers
- **PR #657**: fix(sim): capture each PVT SPICE input once for record and snapshot
- **Issue #656** (closed): Render local ngspice measurement commands once per PVT grid
- **PR #661**: refactor(sim): prepare local deck measurement commands once per grid

### 2026-12-14

- **Issue #651** (closed): Use one fragment read for the Monte Carlo record digest and snapshot
- **PR #655**: fix(sim): snapshot the Monte Carlo fragment from its hashed bytes
- **Issue #594** (closed): Reuse the corner CLI coverage check in simulation records
- **PR #602**: refactor(sim): reuse the corner CLI's coverage check in its record
- **Issue #648** (closed): Classify ngspice manifest options in one pass
- **PR #653**: refactor(sim): classify manifest options once in the shared options renderer
- **Issue #597** (closed): Remove the redundant ngspice error-prefix scan
- **PR #601**: refactor(sim): drop the redundant ngspice error-prefix scan in run_point
- **Issue #610** (closed): Reuse rendered measurements across batch grid requests
- **PR #616**: refactor(sim): render batch grid measurements once per grid
- **Issue #639** (closed): Read each SPICE input once when writing PVT snapshots
- **PR #645**: fix(sim): read each PVT snapshot source once for text and sha256
- **Issue #644** (closed): Use captured OpenROAD output directly in the encoder flow
- **PR #650**: refactor(flow): return OpenROAD log text from the shared launcher
- **Issue #600** (closed): Fix missing overall_pass in the Monte Carlo record-display test on main
- **Issue #646** (closed): Classify added encoder DEF components in one pass
- **PR #649**: refactor: classify added encoder DEF components in one pass
- **Issue #642** (closed): Vary only the netlist field between PEX supply points
- **PR #647**: refactor: build each pex request envelope once per bench and rate
- **Issue #640** (closed): Share the Spot campaign log inventory check
- **PR #643**: refactor(sim): share the Spot campaign log inventory check
- **Issue #638** (closed): Resolve the shared PEX include path once per generation
- **PR #641**: refactor(sim): resolve the pex DUT include path once per generation
- **Issue #633** (closed): Create evidence lint experiment buckets only on first use
- **PR #636**: refactor(sim): build each evidence lint experiment bucket once
- **Issue #629** (closed): Hash the extracted SPICE bytes used to generate DUT fragments
- **PR #634**: fix(layout): read each DUT source once for text and sha256
- **Issue #632** (closed): Reuse tracked-file digests in the artifact manifest checker
- **PR #637**: perf(sim): hash each tracked file once in the manifest checker
- **Issue #627** (closed): Resolve the PEX process corners once per bench
- **PR #635**: refactor: resolve each pex bench's process corners once per bench
- **Issue #624** (closed): Resolve each evidence record supersession once
- **PR #631**: refactor(sim): parse each Supersedes value once in the evidence lint
- **Issue #623** (closed): Skip Git provenance in Monte Carlo debug runs
- **PR #630**: perf(sim): skip git provenance on Monte Carlo debug runs
- **Issue #621** (closed): Read each simulation record once in the comparison CLI
- **PR #625**: refactor(sim): read each record once in compare_records
- **Issue #619** (closed): Reuse the validated corner rate in evidence lint
- **PR #628**: refactor(sim): split each corner id once in the evidence lint
- **Issue #622** (closed): Publish the Spot job envelope from its checked JSON
- **PR #626**: refactor(sim): write the Spot job envelope from its checked JSON text
- **Issue #617** (closed): Share simulation evidence directories with Git provenance
- **PR #620**: refactor(sim): derive both evidence path patterns from one prefix
- **Issue #596** (closed): Reuse parsed artifact manifests in evidence lint
- **PR #603**: refactor(sim): parse each cited evidence manifest once per lint pass
- **Issue #611** (closed): Skip the working-tree status scan when recording Spot campaigns
- **PR #618**: perf(sim): skip the working-tree scan when recording Spot campaigns
- **Issue #607** (closed): Reuse verified testbench hashes in the Spot campaign record
- **PR #615**: refactor(sim): pass the verified testbench provenance to build_record
- **Issue #609** (closed): Classify each local deck measurement once
- **PR #613**: refactor(sim): classify each local deck measurement once
- **Issue #606** (closed): Format only the extrema corner IDs in PVT summaries
- **PR #612**: refactor(sim): format corner IDs only for PVT summary extrema
- **Issue #598** (closed): Skip unused sample log formatting in Monte Carlo debug runs
- **PR #604**: perf(sim): skip Monte Carlo sample log formatting on debug runs
- **Issue #587** (closed): Read each PEX netlist fragment once per bench
- **PR #590**: refactor: read each pex bench netlist fragment once per bench
- **Issue #583** (closed): Reuse one overall Monte Carlo verdict for the record and CLI exit
- **PR #592**: refactor(sim): pass one Monte Carlo verdict to the record renderer
- **Issue #584** (closed): Validate each selected rate once in batch grid preflight
- **PR #595**: refactor(sim): parse each distinct rate once in batch grid preflight
- **Issue #571** (closed): Reuse the reported extrema when grading Monte Carlo corners
- **PR #586**: refactor(sim): reuse one set of extrema per Monte Carlo corner
- **Issue #580** (closed): Build one result after parsing a completed local ngspice run
- **PR #588**: refactor(sim): build one PointResult per completed local ngspice run
- **Issue #575** (closed): Use exclusive creation for append-only simulation records and snapshots
- **PR #582**: fix: create simulation records and snapshots exclusively
- **Issue #578** (closed): Release Monte Carlo reports after extracting engine versions
- **PR #581**: perf: collect Monte Carlo engine versions without retaining reports
- **Issue #576** (closed): Index corner IDs once when assembling batch grids
- **PR #579**: refactor(sim): count batch grid corner IDs once in assemble
- **PR #574**: refactor: reuse the PEX request stem in SPICE headers
- **PR #572**: refactor(sim): track both record delta maxima in one corner scan
- **PR #568**: refactor(sim): render batch job lines from the point rows
- **Issue #573** (closed): Use one name for each generated PEX request and body
- **Issue #570** (closed): Calculate both record delta maxima in one corner scan
- **Issue #564** (closed): Render batch PVT provenance from the recorded point rows
- **PR #567**: refactor(sim): reuse supply_points for matrix conformance rails
- **PR #566**: refactor(sim): read each evidence record once per lint pass
- **PR #561**: refactor(sim): pass the prepared environment into build_record
- **PR #562**: refactor(sim): reuse one runtime environment per Monte Carlo record
- **PR #559**: refactor(sim): fold the ignored-stage check into evidence preflight
- **Issue #565** (closed): Reuse the PVT supply rail calculation in matrix conformance
- **Issue #563** (closed): Share parsed Markdown between supersession and validation checks
- **Issue #558** (closed): Use collected runtime provenance directly when recording Spot campaigns
- **Issue #560** (closed): Reuse one runtime environment per Monte Carlo evidence record
- **Issue #556** (closed): Make the ignored staging check part of evidence preflight
- **PR #555**: refactor(sim): share the PVT verdict between Spot run and record
- **PR #554**: refactor(sim): share the startup grid display across runners
- **PR #552**: refactor: share testbench manifest location checks between CLI and loader
- **Issue #553** (closed): Use one PVT verdict for Spot receipts and recorded results
- **Issue #551** (closed): Use the resolved PVT grid for both simulation startup displays
- **Issue #549** (closed): Share testbench manifest location checks between the simulation CLI and loader
- **PR #547**: refactor(sim): share per-point progress row formatting across runners
- **PR #545**: refactor(sim): share console summary and check-failure output
- **PR #543**: refactor(sim): share manifest grid defaults across runners
- **PR #537**: refactor(sim): build PEX requests via shared batch request builder
- **PR #541**: refactor(sim): share stored evidence paths across writer and linter
- **PR #539**: refactor(sim): share ordered worker loop across PVT grid runners
- **Issue #546** (closed): Share per-point progress row formatting in the simulation runners
- **Issue #544** (closed): Share the simulation measurement table and check-failure output
- **Issue #542** (closed): Share manifest grid defaults between the corner runner and Spot campaigns
- **Issue #536** (closed): Reuse the shared batch request builder for generated PEX requests
- **Issue #540** (closed): Share stored simulation evidence paths between the writer and linter
- **Issue #538** (closed): Share ordered worker collection across the PVT grid runners

### 2026-12-13

- **PR #533**: chore(loom): resync installed Loom to v0.20.125

### 2026-12-10

- **PR #531**: fix(sim): refuse a multi-analysis bench in the pex request generator
- **Issue #530** (closed): Reuse batch analysis validation in the PEX request generator

### 2026-12-08

- **PR #526**: chore(loom): resync installed Loom to v0.20.112

### 2026-12-07

- **PR #524**: chore(loom): resync installed Loom to v0.20.108
- **PR #507**: feat(sim): record the esd-clamp-cv grid as a Spot repo-script campaign, manifest-forward
- **PR #505**: fix(sim): run the batch grid preflight in the --dry-run preview
- **PR #520**: refactor(sim): collect local grid results from worker returns
- **Issue #254** (closed): Adopt the common artifact store for sim evidence (manifests in git, bytes via klt artifact)
- **Issue #504** (closed): Share batch analysis validation between dry-run and submission
- **Issue #518** (closed): Collect local PVT grid results directly from the workers
- **PR #516**: refactor(sim): derive run_mc job ids from the fleet staging rows
- **PR #517**: docs: distinguish graded and historical TMDS encoder SDF runs
- **PR #512**: chore(loom): resync installed Loom to v0.20.103
- **Issue #513** (closed): Derive Monte Carlo fleet job IDs from staging rows
- **Issue #509** (closed): flow: retire gate_level_sim_tmds_encoder.py's hand-rolled SDF run, superseded by the graded klt envelope (#502); keep the library filter
- **PR #514**: refactor: drop unused SPICE form from filter_pnr_utility_cells.py
- **Issue #508** (closed): Remove the SPICE half of layout/scripts/filter_pnr_utility_cells.py: no caller since #190, and the default --form is a silent no-op
- **Issue #228** (closed): T1 items 5 and 7 (digital): emit klt sta and klt functional-verification envelopes, including the SDF-annotated run

### 2026-12-06

- **PR #502**: feat(signoff): grade T1 item 7 digital via routed-netlist SDF run

### 2026-12-05

- **PR #498**: chore(loom): resync installed Loom to v0.20.92

### 2026-12-04

- **PR #497**: chore(loom): resync installed Loom to v0.20.87
- **PR #493**: chore(loom): resync installed Loom to v0.20.84

### 2026-12-03

- **PR #490**: chore(loom): resync installed Loom to v0.20.82
- **PR #480**: chore(loom): resync installed Loom to v0.20.79
- **PR #489**: fix: cite the upstream P&R Tcl in encoder STA records, not its recipe
- **Issue #488** (closed): Cite the upstream timing script in encoder STA records and drop the conflicting corner count
- **Issue #483** (closed): spec/tmds-tx.md still calls the zero I/O delay STA assumptions pessimistic
- **PR #485**: docs(spec): read zero I/O delay as optimistic in DR-0009, add DR-0020
- **Issue #478** (closed): rtl/README.md still says flow/ is empty and has nothing to synthesize
- **PR #482**: docs: replace rtl/README.md's stale "flow/ is empty" claim with the encoder flow inventory
- **PR #484**: fix: read zero I/O delay as optimistic in the STA setup-margin text
- **Issue #477** (closed): Correct the interpretation of zero I/O delay in the encoder STA setup-margin summary
- **PR #481**: docs: condense GDS streamout help in P&R driver, drop stale DRC claim
- **Issue #473** (closed): Condense the GDS streamout history that reports stale DRC results in P&R help
- **PR #479**: docs: state serializer as written per DR-0014; scope encoder Fmax to the pixel clock
- **Issue #474** (closed): Spec and rtl/README still describe the serializer as not-yet-written
- **PR #475**: fix: trim encoder STA help to a command reference and scope Fmax to the encoder
- **Issue #471** (closed): Trim encoder STA command help and remove the stale serializer status
- **PR #472**: fix: cite the run's Tcl instead of a restated recipe in P&R records
- **Issue #469** (closed): Shorten the duplicated timing recipe in encoder place-and-route records

### 2026-12-02

- **PR #460**: Bump Repo Skills 0.26.1 -> 0.27.3
- **PR #459**: refactor: consolidate batch, per-rate and point fixtures in sim/tests
- **Issue #458** (closed): Consolidate remaining temp-dir, dry-run, MC-request, and per-rate testbench scaffolding in sim/tests
- **PR #444**: refactor: share one request builder and one klt sim submit path in batch.py
- **Issue #442** (closed): Consolidate duplicated request building, corner extraction, and klt sim invocation in sim/harness/batch.py

### 2026-12-01

- **PR #450**: refactor: share temp-dir, git-repo and CLI-runner fixtures across sim/tests
- **Issue #449** (closed): Consolidate remaining git-repo, temp-dir, and CLI test scaffolding into sim/tests/_harness_fixtures.py

### 2026-11-30

- **PR #447**: refactor: single-source pad-structure width and DR-0011 pitch guard in pad_ring_cells
- **Issue #445** (closed): Consolidate pad-structure width, DR-0011 pitch guard, and StructWidthTest into pad_ring_cells
- **PR #438**: chore(loom): resync installed Loom to v0.20.59
- **PR #443**: refactor: share extracted-DUT test assertions via _dut_netlist helpers
- **Issue #441** (closed): Consolidate duplicated regeneration, wrapper, and topology-fold helpers across extracted-DUT tests

### 2026-11-29

- **PR #439**: refactor: drop never-read parameters and dead locals in flow/layout
- **Issue #436** (closed): Remove unused function parameters in flow/sdf_tmds_encoder.py and layout/scripts/
- **Issue #435** (closed): Installed Loom Guide surfaces emit no WORK_PLAN render receipt, so every Guide docs PR misses the Judge docs-only fast path
- **PR #433**: chore: resync installed Loom surfaces

### 2026-11-24

- **Issue #429** (closed): docs: retire post-#422 pad_v2 deck-drift caveats in characterization and budget §9.6
- **PR #431**: docs: resolve stale pad_v2 DRC caveats and refresh signoff envelope
- **Issue #424** (closed): Consolidate duplicated harness, Monte Carlo, and git test fixtures across sim/tests
- **PR #426**: refactor: consolidate duplicated sim/tests fixtures into _harness_fixtures.py
- **PR #425**: layout: fix pad_v2 DRC findings from new deck coverage (0.26um via cuts, distributed substrate taps)
- **Issue #422** (closed): layout: current gf180mcu DRC decks flag 17 violations on gf180_tmds_pad_v2 (coverage gained since signoff)
- **PR #423**: layout: regenerate stale pad_v2 GDS pair and re-run its evidence reports
- **PR #421**: refactor: consolidate folded diode-clamp array drawing into pad_ring_cells
- **Issue #420** (closed): layout: committed gf180_tmds_pad_v2 GDS pair is stale by one PAD label vs gen_pad_v2.py output
- **Issue #413** (closed): Consolidate duplicated folded diode-clamp array drawing in gen_pad_ring_assembly.py and pad_ring_cells.py
- **PR #416**: fix(sim): seed the local grid's .spiceinit from a shared GF180 startup tuple
- **Issue #415** (closed): Initialize local ngspice runs with the shared GF180 settings before MOS model binding
- **PR #414**: docs(sim): record the per-finger-binning fleet probe receipt in the batch paragraph
- **PR #412**: fix(sim): per-rate transient windows so cml-driver-eye-mask finishes 742.5 Mbps on Linux ngspice-47
- **PR #411**: refactor: share DUT-translator SPICE-card parsing in _dut_translator_cli
- **PR #387**: refactor: share the synth dead-tie assign check between P&R and the LVS reference generator
- **Issue #409** (closed): Consolidate duplicated netlist-parsing helpers across the three DUT translators
- **Issue #405** (closed): cml-driver-eye-mask aborts at 742.5 Mbps on Linux ngspice-47 (timestep too small at 300 x tbit, in the dead time after the pattern); the bench's records came from macOS builds
- **Issue #402** (closed): Verify per-finger binning for the clamp probe on a batch submit worker
- **Issue #384** (closed): Share the synth assignment check between P&R and the encoder LVS reference generator
- **Issue #299** (closed): sim/harness: add a `--backend batch` path that runs PVT points through `klt sim`
- **PR #403**: fix(sim): select GF180 MOS bins by finger width in batch requests
- **PR #397**: refactor(flow): drop never-interpolated params from render_record
- **Issue #396** (closed): flow: four never-referenced params remain in sibling render_record() signatures (sdf, synth, gate-level)

### 2026-11-23

- **PR #395**: test: keep testbench fixture files alive through assertions
- **PR #393**: docs: mark pad-to-strap lateral coupling unmeasured in the retained pad-pitch reports
- **PR #392**: refactor: drop unused params from pnr render_record
- **PR #391**: sim(pex): reject mixed card/expr measurement deps; check node rewrite on every emitted form
- **PR #390**: refactor: share ngspice version rendering between batch and MC report paths
- **PR #388**: fix(sim): regenerate pex eye requests with rise/fall UI measurements
- **PR #386**: test(signoff): guard analog target text and closes_with liveness; add digital-spec map guard
- **Issue #394** (closed): Share the temporary testbench fixture and keep its files alive through assertions
- **Issue #385** (closed): lint step 4 fails on main: sim/pex requests stale after #379's tb.json edits
- **Issue #383** (closed): Signoff spec maps: guard target text and closes_with liveness, and give digital-spec.json any guard at all
- **Issue #382** (closed): sim/pex/gen_requests.py: a measurement depending on both a raw .meas card and an expr result is emitted as an unreadable expr (no guard, no test)
- **Issue #381** (closed): Share ngspice version formatting between batch points and Monte Carlo reports
- **Issue #378** (closed): render_record in flow/pnr_tmds_encoder.py takes three parameters it never uses
- **Issue #326** (closed): Document unmeasured pad-to-strap lateral coupling in the retained pad-pitch reports

### 2026-11-22

- **PR #376**: flow: drop stale DRC/LVS verdicts from P&R record template
- **Issue #373** (closed): Remove obsolete DRC and LVS verdicts from new place-and-route records

### 2026-11-21

- **PR #380**: sim(pex): add generated klt pex requests, schematic assembly DUT, and extract-only report
- **PR #379**: feat(signoff): map DR-0013 rows to bench checks and grade row 5 rise/fall in UI units
- **Issue #372** (closed): T1 item 5 (analog) prep: commit the DR-0013 row-to-measure map and give row 5 (rise/fall) a graded check
- **Issue #371** (closed): T1 item 7 (analog) prep: klt pex-shaped testbench requests for the post-#210 pad-ring assembly, plus an extract-only body-bias report

### 2026-11-20

- **PR #375**: feat(sim): add --stage-models opt-in for batch model staging, record worker staging state

### 2026-11-18

- **PR #367**: test(sim): pin nominal seed=None in run_all request and samples
- **PR #365**: test(sim): pin MC seed-block corner order against a literal
- **PR #363**: test(sim): pin ids and seeds supplied by run_all
- **PR #360**: fix(sim): read MC provenance from klt sim reports
- **PR #361**: test(sim): cover run_mc's klt sim report-to-Sample mapping
- **PR #357**: feat(sim): run the mismatch Monte Carlo as klt sim monte_carlo requests
- **PR #356**: ci: run the append-only evidence gate on merge_group against the queue's recorded base
- **Issue #366** (closed): Pin the nominal request's seed=None in test_run_all_supplies_ids_and_seeds
- **Issue #364** (closed): The record's k-to-corner seed-block mapping ("k: 0=tt, 1=ff, ...") is not pinned by any test
- **Issue #362** (closed): run_all's sample label and seed lambdas are untested: four off-by-one mutations leave the suite green
- **Issue #358** (closed): run_mc.py re-derives provenance the klt sim report already states (ngspice version, per-sample seed/index)
- **Issue #359** (closed): No unit test for run_mc.py's klt sim report -> Sample mapping (_samples_from_report)
- **Issue #347** (closed): Retire run_mc.py's hand-rolled local ngspice pool in favour of klt sim monte_carlo
- **Issue #355** (closed): Merge queue: add the merge_group trigger to the required-check workflow(s)

### 2026-11-17

- **PR #354**: chore(loom): resync installed Loom to v0.19.1306

### 2026-11-16

- **PR #352**: chore(loom): resync installed Loom to v0.19.1302

### 2026-11-15

- **PR #351**: refactor: single-source DR-0011 pad constants in pad_ring_cells.py, dedupe their tests
- **PR #349**: Move cml-driver-mismatch MC logs to the artifact store, forward-only
- **PR #348**: test: pin provenance-extractor non-vacuity in the shared-composition guard
- **PR #346**: erc: commit the tmds_encoder well-tie negative-control report (51 KB findings-only shape)
- **PR #331**: fix: narrow sim/*/corners log negation to the un-migrated bench, drop stale committed-log comments
- **PR #343**: fix: rewrite negctl ERC spec comment to describe its own control
- **PR #344**: test: fold SPICE continuations in the shared DUT parser and convert the mux suite to it
- **PR #327**: refactor(verification): one cocotb pin file, one shared three-leg runner skeleton
- **PR #322**: feat: add extracted-DUT generator for tmds_final_mux
- **PR #338**: docs: add --findings-only --omit-antenna-tables to the tmds_encoder ERC recipe
- **PR #342**: docs: qualify harness log-location docstrings for manifest-forward storage
- **PR #339**: test: compare composer provenance comments in the shared-composition guard
- **PR #335**: layout: drop blanket noqa:F401 and six dead imports from layout/scripts
- **PR #336**: feat(sim/harness): drop ngspice's Reference value trace from corner logs
- **PR #315**: refactor(sim/harness): assemble both backends' netlists from one set of helpers
- **PR #323**: refactor(flow): source klt sta constants from their flow-family single source
- **PR #333**: chore: remove dead worktree:return npm script
- **PR #328**: refactor: single-source extracted-DUT test scaffolding into _dut_netlist
- **PR #330**: test: guard the klt sta request against the committed graded envelope
- **Issue #350** (closed): Single-source DR-0011 pad constants and drop duplicated ClampRows/DR0011 tests
- **Issue #345** (closed): Migrate sim/cml-driver-mismatch/run_mc.py to the artifact store and drop its .gitignore carve-out
- **Issue #340** (closed): sim/tests: the new provenance guard goes silently vacuous if _dut_lines renames its comment prefix
- **Issue #337** (closed): Commit the ERC negative-control reports now that the flagged recipe keeps them at ~51 KB (follow-on to #320)
- **Issue #314** (closed): Remove the dead sim/*/corners .gitignore negation and two comments that still claim logs are committed
- **Issue #341** (closed): layout/erc-supply-spec.json's own Run: block still shows the pre-flag klt erc recipe (follow-on to #320/#338)
- **Issue #329** (closed): Convert test_tmds_final_mux_dut.py onto sim/tests/_dut_netlist.py (landed with #328)
- **Issue #307** (closed): Collapse duplicated cocotb bench scaffolding in verification/: one pin file, one three-leg runner skeleton
- **Issue #311** (closed): Generate a simulatable extracted DUT for tmds_final_mux (layout/sim/tmds_final_mux_dut.spice)
- **Issue #320** (closed): Drop 2.53 MB of all-unchecked antenna scaffolding from tmds_encoder.erc.json: add --omit-antenna-tables to the klt erc recipe
- **Issue #332** (closed): Harness docstrings still claim raw logs are committed (report.py, corners.py, harness/README.md)
- **Issue #334** (closed): sim/tests: the composer drift guard does not compare the DUT provenance comment
- **Issue #309** (closed): Drop the blanket `# noqa: F401` in layout/scripts: it suppresses a linter CI never runs, and 6 imports have already rotted behind it
- **Issue #308** (closed): sim/harness: one netlist-assembly path for both backends — compose_body re-implements compose_deck line for line
- **Issue #319** (closed): flow/klt_sta_tmds_encoder.py retypes the cell library, corner list, and clock period the flow family already single-sources
- **Issue #321** (closed): Remove dead npm script worktree:return: its target was deleted by a Loom resync
- **Issue #318** (closed): Single-source the extracted-DUT test scaffolding: sim/tests duplicates 67 lines the generators already share
- **Issue #324** (closed): flow/ has no test suite, so nothing guards the klt sta request against the graded envelope it produced

### 2026-11-14

- **PR #310**: docs: roadmap as of 2026-11-13
- **PR #316**: feat(sim/harness): emit .options noinit from one shared options builder
- **PR #325**: sim: probe the VDD-side diode_pd2nw_06v0 clamp in esd-diode-clamp-cv
- **Issue #305** (closed): Suppress ngspice's initial-transient node table in harness logs: 76.8 MB of 92.7 MB no tool reads
- **Issue #312** (closed): sim/esd-diode-clamp-cv: add diode_pd2nw_06v0 probes to the testbench (testbench half of #222)

### 2026-11-12

- **PR #302**: Bump Repo Skills 0.25.10 -> 0.26.1

### 2026-11-07

- **PR #300**: feat(sim): add klt batch backend to the PVT harness
- **PR #298**: Bump Repo Skills 0.25.1 -> 0.25.10

### 2026-11-06

- **PR #297**: feat(signoff): record not_applicable for item 6 digital partition
- **Issue #296** (closed): T1 item 6 (digital): record the not_applicable outcome for the tmds_encoder partition

### 2026-11-01

- **PR #256**: feat(sim): store raw run logs via klt artifact, commit only a manifest
- **PR #290**: Bump Repo Skills 0.24.7 -> 0.25.1

### 2026-10-30

- **PR #287**: refactor: drop 35 unused re-exported imports from pad-ring generators
- **Issue #282** (closed): Trim 32 unused re-export imports from pad_pitch_fit_study.py and gen_pad_ring_assembly.py

### 2026-10-29

- **PR #281**: refactor: draw gen_pad_v2 pad and clamp via shared _draw_production_pad
- **PR #270**: docs: qualify post-layout verification claims against signoff item 7
- **Issue #277** (closed): Dedupe gen_pad_v2.py pad/clamp drawing onto pad_ring_cells._draw_production_pad
- **Issue #269** (closed): T1 status: correct README status-line claim 'electrically post-layout-verified' — item 7 is no_evidence on both partitions

### 2026-10-28

- **PR #279**: docs: add missing verb to README status serializer/final-mux clause
- **Issue #278** (closed): docs: README status line lost its verb after the signoff.json qualification
- **PR #276**: refactor: share DBU, CONTACT_SIZE and drawing closures in gf180_layers
- **Issue #274** (closed): Consolidate layout generators' duplicated drawing closures and DBU/CONTACT_SIZE constants
- **PR #273**: docs: qualify digital T1 row 6 against klt item 7 no_evidence
- **Issue #272** (closed): characterization.md digital T1 table: qualify local item 6 'PASS, scope-limited' against klt T1 item 7 (no_evidence)

### 2026-10-27

- **PR #267**: refactor: share the I/O-boundary timing constants across synth, pnr and sta drivers
- **PR #265**: chore: pin klayout-tools to the 0.8.0 release and regenerate the signoff record
- **PR #263**: refactor: share pad-ring drawing helpers between fit study and assembly
- **Issue #266** (closed): Consolidate I/O-boundary timing constants (inv_1 driver, 4x load) triplicated across synth/pnr/sta flow drivers
- **Issue #264** (closed): Bump klayout-tools pin 44cc42323184 → 0.8.0
- **Issue #262** (closed): Dedupe pad drawing helpers shared by pad_pitch_fit_study and gen_pad_ring_assembly
- **PR #231**: feat(signoff): artifact-anchored evidence for T1 items 1, 2, 9, 10
- **Issue #227** (closed): T1 items 1, 2, 9, 10: bump the signoff grading pin and attest with artifact-anchored envelopes (klt signoff --attest)

