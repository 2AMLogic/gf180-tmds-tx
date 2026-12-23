# Work Log Archive — 2026-10

Sections moved byte-for-byte from [WORK_LOG.md](../WORK_LOG.md) by `loom-daemon work-docs archive`.

### 2026-10-23

- **PR #258**: refactor: share gf180mcu layer table and _box across layout generators
- **Issue #255** (closed): Consolidate duplicated gf180mcu layer table and _box helper across layout generators

### 2026-10-22

- **PR #252**: refactor: import shared pad-fold geometry from pad_pitch_fit_study
- **Issue #242** (closed): Consolidate duplicated pad-fold geometry: gen_pad_ring_assembly.py vs pad_pitch_fit_study.py

### 2026-10-21

- **PR #249**: Bump Repo Skills 0.24.3 -> 0.24.7

### 2026-10-20

- **PR #247**: refactor: share append-only evidence-record tail across flow drivers
- **Issue #246** (closed): Dedupe append-only record-write tail across the five flow/*_tmds_encoder.py drivers
- **PR #244**: refactor: share DUT-translator CLI scaffolding in one helper module
- **Issue #243** (closed): Dedupe DUT-translator CLI scaffolding shared by gen_cml_driver_core_dut and gen_pad_ring_assembly_dut
- **PR #240**: refactor: route flow git-provenance helpers through sim.harness.report
- **Issue #239** (closed): Consolidate duplicate git-provenance helpers: flow/synth_tmds_encoder.py vs sim/harness/report.py

### 2026-10-17

- **PR #235**: docs(spec): correct transposed fd_io pad pitch/depth via DR-0019
- **Issue #234** (closed): docs: pad pitch and depth transposed in pad-ring survey and DR-0011
- **PR #232**: feat(signoff): grade T1 item 5 digital from a klt sta envelope
### 2026-10-16

- **PR #225**: Bump Repo Skills 0.24.1 -> 0.24.3
### 2026-10-15

- **PR #221**: feat(layout): draw VDD-side pd2nw clamp and Nwell tap on the pad-ring DVDD strap
- **Issue #210** (closed): Pad-ring assembly: DVDD ring strap is unlabelled dead metal, so VDD cannot be a proven supply (T1 item 11 analog unmet)
- **PR #218**: Bump Repo Skills 0.19.5 -> 0.24.1
### 2026-10-13

- **PR #216**: chore(loom): drop onIdle [auditor] — follow the fleet idle-role setting

### 2026-10-08

- **PR #211**: T1 item 11 (analog): klt erc supply spec + report for pad-ring assembly (#207)
- **Issue #207** (closed): T1 item 11 (analog): add a klt erc supply spec and report for the pad-ring assembly and cite it
- **PR #208**: feat(erc): declare well ties in digital supply spec; item 11 digital met (#206)
- **Issue #206** (closed): T1 item 11 (digital): declare well and substrate ties[] in layout/erc-supply-spec.json and re-run klt erc
- **PR #204**: feat: per-lane external 10-bit character input + select (DR-0018); ratify DR-0016
- **Issue #186** (closed): Define the block-level top's external 10-bit character input (DR-0016 Option A enabler)

### 2026-10-02

- **Issue #194** (closed): 2am: reuse rule 9 — the PLL this block takes its 270/742.5 MHz bit clock from is unnamed, and gf180-pll is ratified to 200 MHz
- **PR #202**: spec: DR-0017 PLL sourcing — name gf180-pll, 135 MHz half-rate retarget, 720p60 deferred (#194)

