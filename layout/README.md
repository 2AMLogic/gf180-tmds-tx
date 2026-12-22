# layout

GDS, generator scripts, and DRC/LVS signoff reports.

**Which `klt` build, and why it matters (issue #127 finding):** the `klt`
binary a stock `pip install klayout-tools` / `uv tool install
klayout-tools` (no `--from <checkout>` override) resolves to reports the
same `klt --version` (`0.2.0`) as a build from the current `klayout-tools`
git checkout, but its bundled `gf180mcu` deck is a different, older
snapshot (`content_hash sha256:1256c45b…` vs. the checkout build's
`sha256:79e71a1e…`) that **has no diode device recognition at all** —
`diode_nd2ps_06v0`/`diode_pd2nw_06v0` are entirely absent from
`device_classes`, and a real diode structure silently extracts as
`device_count: 0` rather than erroring. Every diode-bearing cell below
(`gf180_tmds_pad_diode_draft`, `gf180_tmds_pad_v2`,
`gf180_tmds_pad_ring_assembly`) needs a `klt` built from a current
`klayout-tools` checkout (`uv tool install --from <checkout path>
klayout-tools --force`) to regenerate correctly — the same requirement
`cml_driver_core`'s own "Toolchain note" below already states for
`gate_contact`, now known to be necessary for a second, unrelated reason.
Filed generically at
[klayout-tools#1209](https://github.com/2AMLogic/klayout-tools/issues/1209).

That was the state at `klt 0.2.0`. The release every analog stream is
now signed off under, `klayout-tools==0.10.0` (next section), recognises
both diodes and carries `gate_contact`, so the "current checkout" the
paragraphs below ask for is that release; where a cell's own text still
names a `0.x.y+g<sha>` build, it is the build that produced the report
*before* #851, kept as the record of that report.

## Every LVS signoff is a pair, and the pair is enforced

Each drawn cell below is signed off with **two** `klt lvs` runs: the intact
cell, which must report `status: match`, and a deliberately-shorted twin
(`<cell>_shorted.gds`), which must report `status: mismatch`. The second run
is the negative control — the only evidence that the first run's `match`
means anything at all, rather than `klt lvs` having quietly lost the ability
to tell a short from an intact cell.

That invariant is checked mechanically, not just written down here:

```bash
python3 layout/scripts/check_lvs_signoff.py --list
```

It reads the committed reports only (stdlib, no PDK, no `klt`, no KLayout),
and runs on every PR as step 6/6 of `.github/scripts/lint.sh`. A `_shorted`
report that says `match`, a `.json`/`.txt` pair from two runs that disagreed,
or an intact cell's unexplained `mismatch` all fail the build. Issue #129 is
why: an upstream extraction-deck drift silently flipped one negative control
to `match` — a defeated control, reported by the tool as good news — and
nothing in this repo noticed. The full episode is written up in the
`gf180_tmds_pad_v2` section below.

## The analog streams are signed off under one release (issue #851)

Since 2026-12-22 every analog layout in this directory — the
`cml_driver_core` pair, the `tmds_final_mux` pair and the
`gf180_tmds_pad_ring_assembly` pair — is generated, checked and cited
under **`klayout-tools==0.10.0`**, the pinned grading build
(`signoff/README.md`): PyPI tag `v0.10.0`, commit `9152898a2cde`, engine
klayout 0.30.14 as the pin resolves it (every report carries
`klayout_version_mismatch: true` against the 0.30.13 the build was tested
with; the two engines give identical marker sets), PDK `gf180mcuD` at
open_pdks `f6eeac7dad08`, deck `gf180mcu`
`sha256:09232d1d451d53937b8796d243788049c5f3b124531b0d089f9e37b1fe1c5ea9`
(`released: true`).

**Why.** Until then the committed reports said `clean` on decks the pinned
release does not reproduce. `drc-deck-drift-assembly.md` (#729) and
`gds-reproducibility.md` (#720) ran the pinned deck on the committed streams
and found real violations of the rule text, and open work was about to take
post-layout evidence on those exact streams. The attended `/fleet:decide --yolo`
round on #851 selected option `both` automatically. It calls for recording
the historical builds first (below), then fixing and re-signing off the
replacement layouts under the pin before any new post-layout measurement.

| stream | superseded sha256 | pinned deck | sha256 now | pinned deck |
| --- | --- | ---: | --- | ---: |
| `cml_driver_core{,_shorted}.gds` | `6edcd0c3…1961b`, `070f60f3…bdbc2` | 4 `comp.coverage.1` each | `68de358e…e5533`, `2528b009…bea25` | clean |
| `tmds_final_mux{,_shorted}.gds` | `8291810613…1c139`, `4221266f2…eb3c4` | 24 each: 8 `comp.tap_distance.psub.lv.1`, 8 `poly2.enclosing.sab.1`, 8 `sab.separation.contact.1` | `8db92864…c0102`, `01f91e83…b7f83` | clean |
| `gf180_tmds_pad_ring_assembly{,_shorted}.gds` | `136ec1a3…f3fb2`, `a15ffbfb…dd383f` | 74 each: 4 `comp.coverage.1`, 30 `comp.tap_distance.nwell.mv.1`, 40 `comp.tap_distance.psub.mv.1` | `375d3fe2…d9fc7`, `6c6058c9…a2ab9` | clean |

The "superseded" column is this repository's streams at `1cdb4c00` re-run
under `klt 0.10.0 drc --deck gf180mcu`; every row exits 3. Every "now"
row exits 0 and is the committed `drc_reports/<cell>.drc.json`.

**What changed in the geometry.** Three things, none of them a design
change:

- **The driver core's transistors carry implants again.** The superseded
  `cml_driver_core.gds` drew nothing on 31/0 or 32/0 (klayout-tools#1577
  fixed the `mos_array` unit after that stream was produced); the pinned
  build draws the implants and a tap pad per unit, and the assembly, which
  imports the core, inherits them. The four `comp.coverage.1` findings on
  both the standalone core and the assembly are those four active strips.
- **The final mux's resistors and arrays pick up the upstream generator
  fixes** — klayout-tools#3504 (silicide block clear of the contacts and
  poly body) and #3675 (tap pads on a ring-less `mos_array`) — which is
  what the 16 resistor and 8 tap-distance findings were.
- **The assembly's clamp rows carry distributed taps** (`gen_pad_ring_assembly.py`,
  `TAP_ROW_GAP_UM`), the remedy `gen_pad_v2.py` has applied to the
  standalone pad since #422 and that the assembly never picked up. Each
  VSS-side `diode_nd2ps_06v0` row has a Pplus substrate row below it and
  each VDD-side `diode_pd2nw_06v0` row an Nplus row above it inside the
  same Nwell. The taps land on the 5 nm manufacturing grid. The substrate
  row clears the lower of the fingers and their Metal1 gather bus. Both
  rows use the farthest folded finger edge to set the maximum tap pitch.
  Folds deeper than one tap row can cover within 15 µm raise a placement
  error. On the committed 20-finger assembly the worst clamp finger sits
  9.75 µm from its nearest tap. Each row is one Metal1 bar landed on its
  supply strap through via1 / Metal2 / via2
  like the one-end taps it joins — a label alone is not a tie here, see the
  ERC section.

The pad pair (`gf180_tmds_pad_v2`) is unchanged: its streams re-hash to
their pins, and its generator is `LayoutDiff`-identical after the tap
arithmetic moved into `pad_ring_cells.py`.

**What else was re-run under the same build.** LVS: `status: match` on each
intact cell and the committed mismatch on each shorted control, with the
same error-severity findings as before (`check_lvs_signoff.py`, lint step
6). ERC on the assembly: clean, `VDD` and `VSS` one island each, both ties
checked and nothing skipped; the three negative controls each still raise
only their intended finding. The extract-only PEX prep report, the
parasitics extraction and the four `layout/sim/` DUT fragments are
regenerated from the new streams. `signoff/manifest.json` pins
`375d3fe2…d9fc7` on `2.analog`, `3.analog`, `4.analog` and `11.analog`, and
`signoff/signoff.json` is regraded under the pin: 18 of 22 `met` as before,
with every analog citation now `input_verified: true`.

Every committed analog report passes its own drift check under the pin —
`klt drc --check` on all six DRC reports, `klt lvs --check` on all six LVS
reports, `klt extract --check` and `klt erc --check` on the assembly's —
each printing `[OK]` for its input and deck (or spec) content hash. That is
the check the superseded reports failed: under the same build
`klt drc --check` on the old `3.analog` report printed `provenance.deck.
content_hash` **DRIFTED**, because the grader reads the committed verdict
and never re-runs the deck (`drc-deck-drift-assembly.md` §3.2).

**Evidence taken on the superseded streams.** No committed evidence record
is edited; `sim/*/records` are append-only. Every post-layout record that
cites a `layout/sim/` DUT, and the pad-node capacitance figures the assembly
section carried before this change, describe a superseded layout. The
superseded streams stay reproducible from the pins in the next table, so
that evidence can be re-read against the geometry it was taken on.

### Reproducing a superseded stream (the historical generator pins)

| superseded stream | sha256 | reproduces under | engine | PDK revision |
| --- | --- | --- | --- | --- |
| `cml_driver_core{,_shorted}.gds` | `6edcd0c3…1961b`, `070f60f3…bdbc2` | PyPI `klayout-tools==0.4.0` (tag `v0.4.0`, `34548dc1353c`), byte-for-byte | `klayout==0.30.10` | `gf180mcuD` @ open_pdks `f6eeac7dad08` |
| `tmds_final_mux{,_shorted}.gds` | `8291810613…1c139`, `4221266f2…eb3c4` | PyPI `klayout-tools==0.5.0` (tag `v0.5.0`, `6bf5610939a0`), `LayoutDiff` identical (the GDS header timestamp differs) | `klayout==0.30.12` | same |
| `gf180_tmds_pad_ring_assembly{,_shorted}.gds` | `136ec1a3…f3fb2`, `a15ffbfb…dd383f` | `layout/scripts/gen_pad_ring_assembly.py` as of `1cdb4c00` (no distributed taps), importing the `klayout-tools==0.4.0` `cml_driver_core.gds` above; `LayoutDiff` identical | `klayout==0.30.14` | none (the generator draws with `klayout.db`) |
| `gf180_tmds_pad_v2{,_shorted}.gds` | `a21ae4f1…2df34`, `d0b058e7…1bd23` | current `gen_pad_v2.py`; `LayoutDiff` identical | `klayout==0.30.14` (also 0.30.13) | none |

The two pairs cannot share one pin: `klayout-tools==0.4.0` cannot route the
final mux and `0.5.0` does not reproduce the driver core (`gds-reproducibility.md`
§4.3). The pin proof is that record's; the commands are its §4.3, with the
generators at the commit named. For the current streams, use the pinned
release:

```bash
uv venv /tmp/klt-pin --python 3.12 && uv pip install --python /tmp/klt-pin/bin/python klayout-tools==0.10.0
cd layout && K=/tmp/klt-pin/bin/klt
python3 scripts/gen_cml_driver_core.py -o gds/cml_driver_core.gds --pdk gf180mcuD --klt "$K"            # and --shorted
/tmp/klt-pin/bin/python scripts/gen_tmds_final_mux.py -o gds/tmds_final_mux.gds --pdk gf180mcuD --klt "$K"   # and --shorted; needs klayout.db for its merge step
/tmp/klt-pin/bin/python scripts/gen_pad_ring_assembly.py -o gds/gf180_tmds_pad_ring_assembly.gds --driver-gds gds/cml_driver_core.gds   # and --shorted
```

The driver-core pair is byte-stable across runs (`klt gen-compose` writes
it and does not stamp the header); the mux pair and the assembly pair are
written through `klayout.db`, which stamps the GDS header, so their sha256
moves on every regeneration while the geometry does not — compare with
`klt diff`, not a hash.

## `gf180_tmds_pad_min` — minimal custom pad cell (issue #2)

The program's first custom-drawn pad cell: a Metal5 bond pad wired down a
Metal1-Metal5 via stack to the drain of a grounded-gate NMOS (GGNMOS) ESD
clamp, gate and source tied to a separate VSS net. Not the final TMDS driver
pad — a deliberately minimal structure built to prove the `klt drc`/`klt
extract`/`klt lvs` flow actually works at the pad boundary before the real
driver exists. See `spec/pad-ring-esd-survey.md` for the full PDK survey,
the design rationale (including why this is an NMOS clamp rather than the
diode `gf180mcu_fd_io` itself uses), and the tool gaps this work surfaced.

```
scripts/gen_pad_min.py         generator (klayout.db, no PDK-PCell dependency)
gds/gf180_tmds_pad_min.gds             the pad cell
gds/gf180_tmds_pad_min_shorted.gds     LVS negative control (PAD shorted to VSS)
gds/gf180_tmds_pad_min.spice           klt extract's schematic-equivalent netlist
drc_reports/                   klt drc reports (text + json), both cells
lvs_reports/                   klt lvs reports (text + json), both cells
lvs/gf180_tmds_pad_min.ref.spice        hand-written reference netlist for LVS
lvs/lvs_request*.json          klt lvs request documents
```

Regenerate and re-run signoff:

```bash
cd layout
python3 scripts/gen_pad_min.py -o gds/gf180_tmds_pad_min.gds
python3 scripts/gen_pad_min.py -o gds/gf180_tmds_pad_min_shorted.gds --shorted
klt drc --deck gf180mcu gds/gf180_tmds_pad_min.gds
klt extract --deck gf180mcu gds/gf180_tmds_pad_min.gds -o gds/gf180_tmds_pad_min.spice
klt lvs lvs/lvs_request.json
klt lvs lvs/lvs_request_shorted.json   # expect status: mismatch (negative control)
```

Current signoff status: **DRC-clean** and **LVS-clean** (`status: match`)
against every rule/device class `klt`'s gf180mcu deck currently implements
— which, per the spec doc, is a real but curated subset (no ESD-implant
rules, no diode device recognition yet). Two tool gaps discovered along the
way are filed against klayout-tools:
[#539](https://github.com/2AMLogic/klayout-tools/issues/539) (device-less
circuits are dropped entirely by `klt extract`/`klt lvs`) and
[#541](https://github.com/2AMLogic/klayout-tools/issues/541) (no diode
device class, which is why this cell uses an NMOS clamp instead).

**Known regression (flagged, not fixed here — issue #9/DR-0011, 2026-08-19):**
re-running `klt drc --deck gf180mcu` against this committed GDS under the
currently-installed `klt` (built from a much newer `klayout-tools` checkout
than existed at this cell's original signoff) reports **8 violations** —
`pad.enclosing.metal5.1` (x4, a >=2.0 um Metal5-overlap-of-pad-opening rule
that did not exist in the deck at signoff time) and `via{1,2,3,4}.width.1`
(x1 each, a >=0.26 um via-size floor). The committed
`drc_reports/gf180_tmds_pad_min.drc.json` above still (correctly, for its
own time) reports `status: clean` — this is the deck gaining coverage after
the fact, not a defect introduced by this file. Left as a known finding for
whichever issue next redraws this cell (most likely #87's capacitance-budget
redesign, which must redraw the pad regardless); see
`spec/decisions/0011-pad-esd-strategy.md` for the full account.

**Re-signed-off against `gf180mcuD` (issue #127, DR-0010's amendment):** this
generator takes no `--pdk` argument at all (pure `klayout.db` drawing, no PDK
dependency), so its GDS is geometry-invariant by construction between
`gf180mcuC`/`gf180mcuD` — confirmed by `klt stats` reporting an identical
bbox/area/polygon/vertex count before and after regeneration (only the GDS
library header's wall-clock timestamp changed). Re-running `klt drc`/`klt
extract`/`klt lvs` reproduces the same **8-violation** known-regression
finding above, unchanged (same 4×`pad.enclosing.metal5.1` + 4×
`via{1,2,3,4}.width.1` set) — the deck-coverage gap is orthogonal to the C/D
question and remains open, not silently resolved or reintroduced.

## `gf180_tmds_pad_diode_draft` — diode-clamp verification draft (issue #9, DR-0011)

A `diode_nd2ps_06v0`-clamped counterpart to `gf180_tmds_pad_min` above,
drawn specifically to verify `2AMLogic/klayout-tools#542`'s diode-device
recognition (closed 2026-08-05) actually works end to end — the tool gap
that forced `gf180_tmds_pad_min`'s GGNMOS redraw in the first place. Not a
candidate final pad cell (no substrate tap, no ring continuity — see
DR-0011's own caveats); its only job is proving `klt drc`/`klt extract`/
`klt lvs` succeed against a real diode-clamp structure.

```
scripts/gen_pad_diode_draft.py          generator (klayout.db, no PDK-PCell dependency)
gds/gf180_tmds_pad_diode_draft.gds      the diode-clamp draft cell
gds/gf180_tmds_pad_diode_draft.spice    klt extract's schematic-equivalent netlist
drc_reports/gf180_tmds_pad_diode_draft.{drc,extract}.json  klt drc/extract reports
lvs_reports/gf180_tmds_pad_diode_draft.lvs.{json,txt}      klt lvs report
lvs/gf180_tmds_pad_diode_draft.ref.spice    hand-written reference netlist for LVS
lvs/pad_diode_draft.lvs_request.json        klt lvs request document
```

Regenerate and re-run signoff:

```bash
cd layout
python3 scripts/gen_pad_diode_draft.py -o gds/gf180_tmds_pad_diode_draft.gds
klt drc --deck gf180mcu gds/gf180_tmds_pad_diode_draft.gds
klt extract --deck gf180mcu gds/gf180_tmds_pad_diode_draft.gds -o gds/gf180_tmds_pad_diode_draft.spice
klt lvs lvs/pad_diode_draft.lvs_request.json
```

Signoff status: **DRC-clean** (0 violations, sized above every currently-
checked rule with margin, including the `pad.enclosing.metal5.1`/
`via*.width.1` rules the regression above surfaced), **extraction finds a
real device** (`device_counts: {diode_nd2ps_06v0: 1}`, vs. `device_count: 0`
the original survey measured against the pre-#542 deck), and **LVS-clean**
(`status: match` against a hand-written `D1 vsubs PAD diode_nd2ps_06v0`
reference). See `spec/decisions/0011-pad-esd-strategy.md` for the full
decision this verification supports.

**Re-signed-off against `gf180mcuD` (issue #127, DR-0010's amendment):** same
as `gf180_tmds_pad_min` above, this generator takes no `--pdk` argument
(geometry-invariant by construction) — `klt stats` confirms an identical
bbox/area/polygon/vertex count, and DRC/extract/LVS results are unchanged
(still DRC-clean, `device_counts: {diode_nd2ps_06v0: 1}`, LVS `status:
match`).

## `gf180_tmds_pad_v2` — realistic-pad-size, diode-clamped pad redesign (issue #87)

Redesign of `gf180_tmds_pad_min` against the DR-0005/DR-0011 ≤2 pF
pad-capacitance budget (`design/esd-capacitance-budget.md` Sec.9). Three
changes relative to `gf180_tmds_pad_min`/`gf180_tmds_pad_diode_draft`: a
real 25×25 µm Metal5 bond pad (the `gf180mcu_fd_io` I/O library's own
established bond-pad-opening size — both prior cells drew a tiny
via-landing or placeholder-sized pad only), a DR-0011-ratified
`diode_nd2ps_06v0` clamp drawn as a 20-finger array (cathodes tied together
on `PAD`, anodes on the deck's substrate global), and a real substrate tap
(`Pplus`-covered `Comp` outside every `Nwell`, tied to a real `VSS` net) —
closing DR-0011's flagged `device.body_unverified` gap: `klt extract`'s net
list for this cell is `PAD`/`VSS`, both real pins, no anonymous `vsubs`.

```
scripts/gen_pad_v2.py                   generator (klayout.db, no PDK-PCell dependency)
gds/gf180_tmds_pad_v2.gds               the redesigned pad cell
gds/gf180_tmds_pad_v2_shorted.gds       LVS negative control (PAD shorted to VSS)
gds/gf180_tmds_pad_v2.spice             klt extract's schematic-equivalent netlist
drc_reports/gf180_tmds_pad_v2{,_shorted}.drc.{json,txt}   klt drc reports
drc_reports/gf180_tmds_pad_v2.extract.json                klt extract report
drc_reports/gf180_tmds_pad_v2.parasitics.json              klt extract --parasitics report
lvs_reports/gf180_tmds_pad_v2{,_shorted}.lvs.{json,txt}    klt lvs reports
lvs/gf180_tmds_pad_v2.ref.spice             hand-written reference netlist for LVS
lvs/gf180_tmds_pad_v2.lvs_request{,_shorted}.json          klt lvs request documents
```

Regenerate and re-run signoff:

```bash
cd layout
python3 scripts/gen_pad_v2.py -o gds/gf180_tmds_pad_v2.gds
python3 scripts/gen_pad_v2.py -o gds/gf180_tmds_pad_v2_shorted.gds --shorted
klt drc --deck gf180mcu gds/gf180_tmds_pad_v2.gds
klt extract --deck gf180mcu gds/gf180_tmds_pad_v2.gds -o gds/gf180_tmds_pad_v2.spice
klt extract --deck gf180mcu --parasitics --pdk gf180mcuD gds/gf180_tmds_pad_v2.gds --format json
klt lvs lvs/gf180_tmds_pad_v2.lvs_request.json --format json > lvs_reports/gf180_tmds_pad_v2.lvs.json
klt lvs lvs/gf180_tmds_pad_v2.lvs_request.json --format text > lvs_reports/gf180_tmds_pad_v2.lvs.txt
# expect status: mismatch (negative control) from both of the next two:
klt lvs lvs/gf180_tmds_pad_v2.lvs_request_shorted.json --format json > lvs_reports/gf180_tmds_pad_v2_shorted.lvs.json
klt lvs lvs/gf180_tmds_pad_v2.lvs_request_shorted.json --format text > lvs_reports/gf180_tmds_pad_v2_shorted.lvs.txt
python3 scripts/check_lvs_signoff.py --list   # verdicts must still be match / mismatch
```

Signoff status: **DRC-clean** (0 violations, including the
`pad.enclosing.metal5.1`/`via*.width.1` rules DR-0011 flagged as a
regression on the older `gf180_tmds_pad_min` cell — this cell is sized to
clear both from the start; the `via*.width.1` half of that claim did not
survive deck coverage gaining the max-side check, see the redraw episode
below), **extraction finds 20 real
`diode_nd2ps_06v0` devices** on 2 real nets (`PAD`, `VSS` — no
`body_unverified` warning), and **LVS-clean** (`status: match`, via
`options.combine_devices` folding the 20-finger array back to one combined
`D1 VSS PAD diode_nd2ps_06v0 A=40P P=120U` reference card, same convention
`cml_driver_core.ref.spice` already established for folded MOS fingers).
The `_shorted` negative control correctly reports `status: mismatch`
(4 error-severity findings: the merged `PAD|VSS` net, both reference nets
left with no layout counterpart, and the unmatched combined `D` card).
`klt extract --parasitics` measures the real
`PAD`-net parasitic capacitance at **12.185 fF** (byte-identical between
`--pdk gf180mcuC`/`gf180mcuD`, confirming DR-0010) — see
`design/esd-capacitance-budget.md` Sec.9 for the full capacitance-budget
verdict (clamp capacitance swept separately in SPICE,
`sim/esd-diode-clamp-cv`, and summed with this real pad/interconnect
figure).

**Re-signed-off against `gf180mcuD` (issue #127, DR-0010's amendment):** this
generator takes no `--pdk` argument (geometry-invariant by construction,
like the two draft cells above) — GDS/DRC/extract were regenerated and are
unchanged (still DRC-clean, `device_counts: {diode_nd2ps_06v0: 20}`). The
`--pdk gf180mcuD` `extract --parasitics` invocation above reproduces the
same **12.185 fF** figure the byte-identical cross-check already
established. The LVS reports below were already re-signed-off against the
current (post-#1196-fix) deck by issue #129/#130 and are unchanged here.

**Deck-drift episode: this cell's negative control was silently defeated,
and is now re-verified (issue #129, 2026-08-19).** The `PAD`/`VSS`
extraction claim above is not a claim that has held continuously — it broke
and was restored upstream, and the episode is recorded here rather than
quietly overwritten, because the way it broke is the interesting part.

For a window of klayout-tools commits, the gf180mcu extraction deck bound
`diode_nd2ps_06v0`'s anode to the deck's synthesized `substrate_net` global
(`vsubs`) with no path for this cell's *drawn* `Pplus`/`Comp` substrate tap
to join that same global. The anode therefore resolved to `vsubs` and this
cell's real, labeled `VSS` tie was discarded — precisely the
`device.body_unverified` gap the tap was drawn to close. Filed generically
(tool-side, no design detail) at
[klayout-tools#1196](https://github.com/2AMLogic/klayout-tools/issues/1196).

The damage was not that LVS started failing. It is that LVS *stopped*
failing where it had to: with the anode moved onto `vsubs`, the shorted
cell extracted as two nets (`PAD|VSS`, `vsubs`) against the reference's two
(`PAD`, `VSS`), a coincidental size match — so `klt lvs` reported
`status: match` on a cell whose drawn geometry still shorts `PAD` to `VSS`.
The negative control had been defeated, and it reported that as good news.
The intact cell also passed, on three nets against the reference's two.

Reproduced exactly, against the **unmodified** committed GDS, reference
netlist, and request document — the deck is the only variable:

| | broken | restored (current) |
|---|---|---|
| klayout-tools commit | `74a1bb0` (`e5763f3~1`) | `e5763f3` and later |
| deck `content_hash` | `sha256:e2726af8…` | `sha256:79e71a1e…` |
| intact cell | `match`, 3 nets/3 pins, `PAD`/`vsubs`/`VSS` | `match`, 2 nets/2 pins, `PAD`/`VSS` |
| `_shorted` control | **`match`** (0 error findings) | `mismatch`, 4 error findings |

The upstream fix is klayout-tools `e5763f3` (PR #1113, issue #1084), which
derives the well/substrate tap from the `Nplus`/`Pplus` implants and ties it
into the same `substrate_net` global, so a drawn tap's real net once again
carries the anode. **No workaround was applied in this repo**: the reference
netlist still names the anode `VSS`, because `VSS` is what the cell draws.
Renaming it to `vsubs` to match the broken deck would have encoded a tool
bug into the golden reference and broken the intact cell's own signoff once
the deck was fixed. The committed reports above were re-run against the
restored deck (`sha256:79e71a1e…`), and the broken report pair is kept as
evidence under `tests/fixtures/klayout_tools_1196/`.

Two things changed here as a result, both structural:

- `scripts/check_lvs_signoff.py` (wired into `.github/scripts/lint.sh` step
  6/6, so every PR runs it) asserts that **every** `_shorted` report is
  still a `mismatch` carrying at least one error-severity finding, that
  every intact report is a `match` unless explicitly allowlisted with a
  rationale, and that each report's `.json`/`.txt` pair agrees. A committed
  report that says a negative control passed is now a red build, not a green
  one.
- `tests/test_check_lvs_signoff.py` runs that guard against the captured
  broken report pair and requires it to be rejected — so the guard itself
  has a negative control.

Neither is a substitute for re-running signoff; both exist so that the next
deck drift has to announce itself.

**Re-verifying a committed LVS report** against the currently-installed
`klt` (cheap mode: re-hashes the layout, reference, and deck and diffs
against what the report recorded — exit 3 on drift):

```bash
cd layout/lvs      # report paths are relative to the request document
klt lvs --check ../lvs_reports/gf180_tmds_pad_v2.lvs.json
klt lvs --check ../lvs_reports/gf180_tmds_pad_v2_shorted.lvs.json
```

**Do not add `--rerun`** (full mode: re-run the compare and diff the
verdict) to either command above — it does not work for this cell in either
direction, and its failure mode on the intact cell is misleading rather than
loud. Full mode reconstructs the request from the report's own echoed
fields, which record a single `top` and no `options`:

- on the `_shorted` control, that one `top` is applied to both sides, so it
  exits 1 with `top cell/subcircuit 'gf180_tmds_pad_v2_shorted' not found in
  reference netlist` — every negative control in this repo compares a
  `…_shorted` layout against the *intact* cell's reference netlist, so this
  is structural, not a quirk of this cell;
- on the intact cell, the dropped `options.combine_devices` makes it compare
  all 20 un-folded fingers against the one combined `D1` reference card and
  report `status: drifted` with 27 fresh mismatches — a confident,
  detailed drift verdict about a compare nobody asked for, on evidence that
  has not drifted at all (cheap mode on the same report says `[OK]` on all
  three hashes).

Filed generically at
[klayout-tools#1205](https://github.com/2AMLogic/klayout-tools/issues/1205).
Until it lands, `scripts/check_lvs_signoff.py` plus cheap-mode `--check` are
the machine re-verification this repo relies on.

**Regeneration episode: the committed GDS pair was one label stale, and the
DRC deck has since gained coverage (issue #420, 2026-11-24).** Regenerating
this pair with the current `scripts/gen_pad_v2.py` showed the committed
files were missing one `PAD` text label (34/10 at 1.0, 0.5 µm) that the
generator has emitted since the `_draw_production_pad` move into
`pad_ring_cells.py` (#350 era) — every polygon layer XOR-clean, same bbox,
same drawn layer set, so a provenance defect (committed artifact ≠
generator output), not an electrical one. Both GDS were regenerated and
every evidence report re-run (not hand-edited), so the recorded
`layout_sha256`/`content_hash` pins track the new files; the pre-#420
reports and GDS (`6fb14679…`/`38a7321d…`) remain recoverable in git
history.

Re-running signoff reproduced everything the geometry pins: extraction
still finds 20 `diode_nd2ps_06v0` on the 2 real `PAD`/`VSS` nets, LVS is
still `match` (intact) / `mismatch` with 4 error findings (`_shorted`
control), and `extract --parasitics` still measures the `PAD` net at
**12.185218 fF** (byte-identical capacitance; the `PAD` net's lumped
resistance moved 10.38 → 10.36 Ω, engine-version rounding — klayout
0.30.10 → 0.30.13). One thing did not reproduce, and it is deck-side:
`klt drc` under every deck now available — the installed `klt`
0.9.3.dev/klayout 0.30.13 (deck `sha256:778e9a4e…`) and the CI-pinned
`klayout-tools` 0.8.0/klayout 0.30.14 (deck `sha256:0eb6df1b…`) — reports
**17 violations** where the committed report (deck `sha256:79e71a1e…`)
recorded `clean`: 13× `comp.tap_distance.psub.mv.1` and 1× each
`via{1,2,3,4}.width.1`. The violations are identical on the
pre-regeneration committed GDS (0-polygon XOR, so they cannot differ):
the deck gained coverage after this cell's signoff, the same
known-regression pattern `gf180_tmds_pad_min` documents above. The re-run
reports record the current deck's findings honestly; the geometry findings
themselves are flagged, not fixed here, and tracked in #422.

**Redraw episode: the #422 findings were fixed in geometry, not waived
(issue #422, 2026-11-24).** Two changes in `scripts/gen_pad_v2.py`, both
sized against the now-covered rules rather than argued around them (a
waiver is a human decision-record call, and both findings were real):

- **Via cuts 0.30 → 0.26 µm**: the cell's own `VIA_HALF_UM = 0.15`
  override (a "0.30 µm vias as recorded" artifact of the pre-#262 split)
  was itself the `via{1,2,3,4}.width.1` finding — the rule is a fixed
  0.26 × 0.26 µm square, min *and* max, so the cut was genuinely
  oversize. The override is gone and the pad's via stack now takes the
  shared `pad_ring_cells` 0.26 µm default. Re-checked after the redraw:
  the rule's min/max semantics are consistent (0 violations on 0.26 µm
  cuts), so no klayout-tools issue was warranted on it.
- **One substrate tap → three**, distributed along the 51.4 µm finger
  row (tap x-origins 0 / 24.7 / 49.4 µm, one per ≤ 25 µm of row): the
  single one-end tap left 13 of the 20 `diode_nd2ps_06v0` fingers beyond
  DRM DF.14_MV's 15 µm NCOMP-to-PCOMP reach. Worst finger point is now
  ~11.4 µm from a tap. The taps keep this cell's own Metal1-only,
  `VSS`-labelled idiom — `pad_ring_cells._draw_substrate_tap` was *not*
  reused because it lands via1/via2 + Metal2 on a caller-drawn Metal3
  ring strap this cell deliberately does not draw (its scope note below),
  which would trade the tap-distance findings for via2-enclosure ones.

Both GDS were regenerated and every evidence report re-run: `klt drc` is
**clean (0 violations)** under both the installed `klt`
0.9.3.dev5396/klayout 0.30.13 (deck `sha256:778e9a4e…`) and the CI-pinned
`klayout-tools` 0.8.0/klayout 0.30.14 (deck `sha256:0eb6df1b…`);
extraction still finds 20 `diode_nd2ps_06v0` on the 2 real `PAD`/`VSS`
nets; LVS is still `match` (intact) / `mismatch` with 4 error findings
(`_shorted` control), and cheap-mode `klt lvs --check` is `[OK]` on all
three hashes for both reports. `extract --parasitics` measures the
**`PAD` net unchanged at 12.185218 fF** (0.00 % delta — the ≤5 %
C-V-grid re-run trigger in #422's criteria is not met); the redraw's only
parasitic movement is on the `VSS` rail itself (0.109321 → 0.327963 fF
net capacitance, total 12.294539 → 12.513181 fF — the two extra taps'
own Metal1/Comp), which is not a term of the ≤2 pF pad-node budget
(`design/esd-capacitance-budget.md` Sec.9). The substrate-spreading
resistors in the extracted netlist moved accordingly (e.g. `RVSS_t0`
0.00855 → 0.02565 Ω; all twenty legs rise by a uniform ×3, with no extra
parallel legs in the extracted model). That is the extractor's lumped
substrate model only, not a tie-resistance measurement: total tie
conductance was not measured here, so no improvement is claimed.

**Scope**: this cell answers the capacitance-budget question at a real pad
size with a real DR-0011-ratified clamp; it does not draw pad-ring
continuity straps (DVDD/DVSS at DR-0011's 350/75 µm pitch) or a second
(P-toward-VDD) clamp leg — both are block-level pad-ring assembly concerns
(issue #86's scope, coordinated with, not duplicated, here; the straps and the
VDD-side leg are drawn in `gf180_tmds_pad_ring_assembly`, issues #86/#210).

## `cml_driver_core` — CML output driver core cell (issue #22)

The differential switch pair (M1/M2) + tail current source (MT) + 1:20
bias-mirror reference device (MB) from the sized schematic
(`design/cml_driver.sch` / `design/netlist/cml_driver.spice`, issue #11),
laid out via `klt gen`'s `mos_array` generator (one folded multi-finger NMOS
per schematic device — `gate_contact=True` on a single-unit (`rows=1,
cols=1`) call for a real strapped source-rail/drain-rail/gate-comb device,
not the bare uncontactable stripes the generator's pre-strapping default
draws) composed
into one circuit with `klt gen-compose`. Unlike `gf180_tmds_pad_min` (which
predates `klt gen`'s generator family and draws every shape by hand), this
is the first cell in this repo built through that generator machinery — see
`scripts/gen_cml_driver_core.py`'s module docstring for the full device
mapping and a floorplan hazard the bring-up found (filed generically at
[klayout-tools#999](https://github.com/2AMLogic/klayout-tools/issues/999):
`klt gen-compose`'s same-facing-port obstacle check tests the route's
centerline against block bboxes, not the drawn path's actual
`routing.width_um`-inflated footprint, which let one route's drawn metal
silently clip back into its own origin block and short two of that block's
internal rails together — worked around here with an explicit
`waypoints_um` detour, not a design defect).

**Scope**: core driver cell only — ESD/pad-ring integration was explicitly
out of scope for this cell when it was drawn (downstream work, per the
issue). That downstream work now exists: see
`gf180_tmds_pad_ring_assembly` below (issue #86), which imports this GDS
directly and integrates it with a drawn ESD/pad-ring structure.

**Toolchain note**: `mos_array`'s `gate_contact` param this generator relies
on landed in klayout-tools after the `v0.2.0` PyPI tag (klayout-tools#497) —
a `klt` built only from the released `v0.2.0` package (`klt gen mos_array
--list` shows no `gate_contact` param) cannot regenerate this cell. The
committed pair is generated under **`klayout-tools==0.10.0`** (the pinned
release; see "The analog streams are signed off under one release" above).
The stream before #851 is reproduced exactly by PyPI
`klayout-tools==0.4.0` with `klayout==0.30.10`; that section's table lists
that build beside every other superseded stream.

```
scripts/gen_cml_driver_core.py          generator (klt gen + klt gen-compose, subprocess-driven)
gds/cml_driver_core.gds                 the driver core cell
gds/cml_driver_core_shorted.gds         LVS negative control (OUTP shorted to VSS)
gds/cml_driver_core.spice               klt extract's schematic-equivalent netlist
gds/cml_driver_core_shorted.spice       klt extract's schematic-equivalent netlist (shorted variant)
drc_reports/                            klt drc (+ klt extract) reports (text + json), both cells
lvs_reports/                            klt lvs reports (text + json), both cells
lvs/cml_driver_core.ref.spice           hand-written reference netlist for LVS
lvs/cml_driver_core.lvs_request*.json   klt lvs request documents
scripts/gen_cml_driver_core_dut.py      extracted netlist -> simulatable DUT fragment (issue #34)
sim/cml_driver_core_dut.spice           the DUT fragment sim/cml-driver-eye's post-layout records use
```

Regenerate and re-run signoff (under `klayout-tools==0.10.0`; `--klt` names
that build's `klt` when it is not the one on `$PATH`):

```bash
cd layout
K=/tmp/klt-pin/bin/klt
python3 scripts/gen_cml_driver_core.py -o gds/cml_driver_core.gds --pdk gf180mcuD --klt "$K"
python3 scripts/gen_cml_driver_core.py -o gds/cml_driver_core_shorted.gds --pdk gf180mcuD --shorted --klt "$K"
"$K" drc gds/cml_driver_core.gds --deck gf180mcu
"$K" extract gds/cml_driver_core.gds --deck gf180mcu --top cml_driver_core -o gds/cml_driver_core.spice
"$K" lvs lvs/cml_driver_core.lvs_request.json          # options.combine_devices folds the per-finger
                                                       # extraction back into one device per schematic line
"$K" lvs lvs/cml_driver_core.lvs_request_shorted.json  # expect status: mismatch (negative control)
```

Current signoff status: **DRC-clean** and **LVS `status: match`** (3
`severity: warning` findings only — one `device.body_unverified`, the same
deck-synthesized-substrate-net finding `gf180_tmds_pad_min` already
documents, since gf180mcu has no distinct substrate-tap layer; two
unused-device-class `topology` notes) against
`design/netlist/cml_driver.spice`, checked via a hand-written
schematic-equivalent reference netlist
(`lvs/cml_driver_core.ref.spice` — see that file's own header for the two
required, documented translations: folded `nf`/`m` into a single per-device
`W`, and bulk = `vsubs` not `VSS`). The `_shorted` negative control (OUTP
wired directly to VSS instead of left independent) correctly reports
`status: mismatch` (a `net.merged` finding) against the same reference,
confirming the LVS check actually distinguishes connected from
disconnected.

**Re-signed off under the pinned release (issue #851).** The committed
streams are `68de358e…e5533` and `2528b009…bea25`, DRC `clean` on 30 rules
against deck `09232d1d…`, LVS as above. What changed in the geometry: the
four `mos_array` units now draw their source/drain implants and a tap pad
each, where the superseded stream (`6edcd0c3…1961b`) drew none — the four
`comp.coverage.1` findings the pinned deck reports on it. The extracted
devices' junction geometry moved with the unit (`AS`/`AD` `0.58P`,
`PS`/`PD` `2.58U` per finger, against `0.42P`/`2.42U` before), so
`layout/sim/cml_driver_core_dut.spice` and every post-layout record taken
on it before #851 describe a superseded layout.

**Re-signed-off against `gf180mcuD` (issue #127, DR-0010's amendment):**
`DEFAULT_PDK` in `scripts/gen_cml_driver_core.py` now reads `"gf180mcuD"`
(previously `"gf180mcuC"`), and the committed GDS was actually regenerated
against that new default, not just the constant flipped in place. This is
the one cell in this repo whose generator *does* resolve real PDK-checkout
paths per variant (`klt gen mos_array --pdk`), so the flip was verified, not
assumed: a full per-layer `Region` XOR between a `--pdk gf180mcuC` build and
a `--pdk gf180mcuD` build of this cell is empty on every layer, and `klt
stats` reports an identical bbox/area/polygon/vertex count either way —
expected, since `mos_array` here draws only diffusion/poly/contact/metal1/
metal2 geometry, none of which is on the Metal5 layer DR-0010's survey found
actually differs between the two variants. DRC/extract/LVS re-signoff above
is unchanged (still DRC-clean, LVS `status: match`/`mismatch` as documented).

### Post-layout simulation of this cell (issue #34)

`gds/cml_driver_core.spice` is an **LVS signoff artifact, not a simulatable
deck**: every device is an `M`-card naming klt's own extraction-deck class
label `nfet`, which is not a model any PDK ships (gf180mcu ships its
primitive MOS as a `.subckt nfet_03v3`), and the extracted cell boundary
carries an extra deck-synthesized body pin (`vsubs`) plus the promoted
internal node `TAIL`.

`scripts/gen_cml_driver_core_dut.py` mechanically derives a simulatable DUT
fragment from it — model binding, the `vsubs`→`VSS` body tie, and a wrapper
presenting the schematic cell boundary — so that `sim/cml-driver-eye`'s
testbench runs unchanged against either netlist:

```bash
python3 layout/scripts/gen_cml_driver_core_dut.py   # writes layout/sim/cml_driver_core_dut.spice
python3 layout/scripts/gen_cml_driver_core_dut.py --check   # CI: committed output is not stale
python3 sim/run_corners.py cml-driver-eye --dut layout/sim/cml_driver_core_dut.spice
```

Nothing in that fragment is hand-written: `sim/tests/test_extracted_dut.py`
re-derives it, and independently asserts the translated netlist against
`lvs/cml_driver_core.ref.spice` (folded per-finger widths, 1:20 mirror
ratio, matched differential pair, body net, wrapper pin order) — the class
of mistake that would otherwise converge in ngspice and produce
plausible-looking numbers.

**What that netlist does not model**: it is a *schematic-equivalent*
extraction — devices and connectivity, no interconnect parasitics
(`klt extract --parasitics` was not used for the committed netlist) and no
NRD/NRS diffusion sheet counts. The evidence record taken against it states
this explicitly; see `measurements/characterization.md`.

**Tool gap (friction protocol)**: `klt extract --pdk <variant>` performs the
same model binding itself, but the `klt` **0.2.0** this repo has installed
**drops the per-device `AS`/`AD`/`PS`/`PD`** that the deck-class `M`-card
form carries — verified on this cell, 2026-08-15:

```
# klt extract --deck gf180mcu                (committed as gds/cml_driver_core.spice)
M$1 TAIL IBIAS VSS vsubs nfet      L=0.5U W=2U AS=0.42P AD=0.42P PS=2.42U PD=2.42U
# klt extract --deck gf180mcu --pdk gf180mcuD
X$1 TAIL IBIAS VSS vsubs nfet_03v3 L=0.5U W=2U
```

`nfet_03v3` declares `as=0 ad=0 ps=0 pd=0` defaults, so a `--pdk` netlist
simulates with **no junction capacitance at all** — silently, since it
converges. This is already filed and fixed upstream
([klayout-tools#695](https://github.com/2AMLogic/klayout-tools/issues/695),
closed 2026-08-11), after the `v0.2.0` PyPI tag; no new filing was made.
Until this repo's `klt` moves past that tag, the generator here rewrites the
`AS`/`AD`/`PS`/`PD`-bearing form itself rather than using `--pdk`, and
`sim/tests/test_extracted_dut.py` asserts every simulated device carries
non-zero junction area and perimeter so the gap cannot silently reappear.

## `tmds_final_mux` — DR-0003 custom final 2:1 (DDR) multiplexer (issue #177)

The DR-0003 custom final 2:1 (DDR) multiplexer from the sized schematic
(`design/tmds_final_mux.sch` / `design/netlist/tmds_final_mux.spice`, issue
#159, with issue #169's `RLP`/`RLN` `r_length=5.90u` widening already in the
committed netlist), laid out via the same `klt gen` + `klt gen-compose`
pattern `cml_driver_core` above established — one `mos_array` unit per
schematic NMOS (`gate_contact=True`, folded `nf`/`m` into a single strapped
device) — extended here with `res_array` for this cell's four `ppolyf_u`
poly resistors, the first use of that generator family in this repo
(`gf180-rcosc`'s `layout/build_cells.py` is the sibling-repo precedent for
`res_array` on gf180mcu; see `scripts/gen_tmds_final_mux.py`'s own module
docstring for the full device mapping, the `MT` m=20 tiling-choice
rationale, and why this cell needs two `klt gen-compose` passes merged by
hand — its net graph is provably non-planar, filed generically as
[klayout-tools#1655](https://github.com/2AMLogic/klayout-tools/issues/1655)
and
[klayout-tools#1656](https://github.com/2AMLogic/klayout-tools/issues/1656)).

```
scripts/gen_tmds_final_mux.py           generator (klt gen + klt gen-compose, subprocess-driven, two-pass merge)
gds/tmds_final_mux.gds                  the composed cell
gds/tmds_final_mux_shorted.gds          LVS negative control (OUTP shorted to VSS via a Metal2 jumper)
gds/tmds_final_mux.spice                klt extract's schematic-equivalent netlist (deck-only: the LVS reference)
gds/tmds_final_mux_pdk.spice            klt extract's PDK-bound netlist of the same GDS (the simulation input, #842)
gds/tmds_final_mux_shorted.spice        klt extract's schematic-equivalent netlist (shorted variant)
drc_reports/tmds_final_mux*.{drc,extract}.{json,txt}  klt drc / klt extract reports, both cells
drc_reports/tmds_final_mux_pdk.extract.json          klt extract report of the PDK-bound netlist
lvs_reports/tmds_final_mux*.lvs.{json,txt}            klt lvs reports, both cells
lvs/tmds_final_mux.ref.spice            hand-written reference netlist for LVS (see that file's own header)
lvs/tmds_final_mux.lvs_request*.json    klt lvs request documents
tests/test_gen_tmds_final_mux.py        port list + device/resistor inventory vs. design/netlist/tmds_final_mux.spice
scripts/gen_tmds_final_mux_dut.py       PDK-bound netlist -> simulatable DUT fragment (issues #311, #842)
sim/tmds_final_mux_dut.spice            the DUT fragment post-layout re-simulation of this cell uses
```

Regenerate and re-run signoff (under `klayout-tools==0.10.0`; the merge
step needs `klayout.db`, so run the generator with that build's Python, and
`--klt` names its `klt` when it is not on `$PATH`):

```bash
cd layout
PY=/tmp/klt-pin/bin/python
K=/tmp/klt-pin/bin/klt
"$PY" scripts/gen_tmds_final_mux.py -o gds/tmds_final_mux.gds --pdk gf180mcuD --klt "$K"
"$PY" scripts/gen_tmds_final_mux.py -o gds/tmds_final_mux_shorted.gds --pdk gf180mcuD --shorted --klt "$K"
"$K" drc gds/tmds_final_mux.gds --deck gf180mcu --format json > drc_reports/tmds_final_mux.drc.json
"$K" drc gds/tmds_final_mux.gds --deck gf180mcu --format text > drc_reports/tmds_final_mux.drc.txt
"$K" drc gds/tmds_final_mux_shorted.gds --deck gf180mcu --format json > drc_reports/tmds_final_mux_shorted.drc.json
"$K" drc gds/tmds_final_mux_shorted.gds --deck gf180mcu --format text > drc_reports/tmds_final_mux_shorted.drc.txt
"$K" extract gds/tmds_final_mux.gds --deck gf180mcu --top tmds_final_mux \
  -o gds/tmds_final_mux.spice --format json > drc_reports/tmds_final_mux.extract.json
"$K" extract gds/tmds_final_mux_shorted.gds --deck gf180mcu --top tmds_final_mux_shorted \
  -o gds/tmds_final_mux_shorted.spice --format json > drc_reports/tmds_final_mux_shorted.extract.json
"$K" lvs lvs/tmds_final_mux.lvs_request.json --format json > lvs_reports/tmds_final_mux.lvs.json
"$K" lvs lvs/tmds_final_mux.lvs_request.json --format text > lvs_reports/tmds_final_mux.lvs.txt
"$K" lvs lvs/tmds_final_mux.lvs_request_shorted.json --format json > lvs_reports/tmds_final_mux_shorted.lvs.json   # expect status: mismatch
"$K" lvs lvs/tmds_final_mux.lvs_request_shorted.json --format text > lvs_reports/tmds_final_mux_shorted.lvs.txt    # expect status: mismatch
python3 scripts/check_lvs_signoff.py --list
# The simulation input, separate from the LVS artifacts above (#842): the
# same GDS, extracted PDK-bound, then translated into the simulatable DUT.
"$K" extract gds/tmds_final_mux.gds --deck gf180mcu --top tmds_final_mux --pdk gf180mcuD \
  -o gds/tmds_final_mux_pdk.spice --format json > drc_reports/tmds_final_mux_pdk.extract.json
python3 scripts/gen_tmds_final_mux_dut.py
python3 scripts/gen_tmds_output_stage_dut.py
```

**Toolchain**: regenerated and signed off for issue #851 under the pinned
release, `klayout-tools==0.10.0` (PyPI `v0.10.0`, KLayout engine
`0.30.14`), deck `gf180mcu` `content_hash
sha256:09232d1d451d53937b8796d243788049c5f3b124531b0d089f9e37b1fe1c5ea9`
(`released: true`), `--pdk gf180mcuD` per DR-0010. The committed streams
are `8db92864…c0102` and `01f91e83…b7f83`. The streams before #851
(`8291810613…1c139`, `4221266f2…eb3c4`) were produced by `klt
0.4.0+g916a843903ff` on the deck `79e71a1e…` and are reproduced by PyPI
`klayout-tools==0.5.0` with `klayout==0.30.12` ("Reproducing a superseded
stream", above); under the pinned deck they carry 24 violations each — 16
on the four poly resistors (klayout-tools#3504's silicide-block fix) and 8
`comp.tap_distance.psub.lv.1` (#3675's tap pads), which the pinned build
draws clear.

**Current signoff status**: **DRC-clean** (0 violations, both cells) and
**LVS `status: match`** for the intact cell (nets 16/16, devices 12/12,
pins 16/16 matched — the device count is 8 folded MOS +
4 `ppolyf_u` resistors after `options.combine_devices`, confirming the
resistors were recognized as real devices rather than the extraction
silently collapsing into a coincidental-count short) against
`design/netlist/tmds_final_mux.spice`, checked via a hand-written
schematic-equivalent reference netlist (`lvs/tmds_final_mux.ref.spice` —
see that file's own header for the three required, documented
translations: folded `nf`/`m` into a single per-device `W`, `ppolyf_u`
resistors as plain `R`-elements carrying the deck's own `rsh`-derived
ohms value rather than `r_width`/`r_length`, and bulk = `vsubs` not `VSS`
— the same convention `lvs/cml_driver_core.ref.spice` established). 4
`severity: warning` findings only (identical shape to `cml_driver_core`'s
own three — one `device.body_unverified`, the deck-synthesized-substrate-
net finding, since gf180mcu has no distinct substrate-tap layer, and two
unused-device-class `topology` notes — plus, since the #851 re-sign-off
under the 0.10.0 deck, one `device.geometry_not_compared`: the resistors'
`A`/`L`/`P`/`W` are secondary parameters the comparer leaves aside, so the
`match` verifies each body's ohms and not its drawn geometry; the geometry
is what `klt drc` and `gen_tmds_final_mux_dut.py`'s own check against the
PDK-bound extraction pin). The `_shorted` negative control
(the `MB`-`VSS`-to-`RLP`-`OUTP` Metal2 jumper the generator draws for
`--shorted`, per its module docstring's routing-corridor rationale)
correctly reports `status: mismatch` (a `net.merged` finding plus three
`device.unmatched` findings — the mux devices whose terminals the short
collapses out of correspondence), confirming the LVS check actually
distinguishes connected from disconnected for this cell too. Both cells
are enrolled in `check_lvs_signoff.py --list`'s consistency check (step
6/6 of `.github/scripts/lint.sh`).

**Simulatable DUT fragment**: as with `cml_driver_core`, the deck-only
extraction is an LVS signoff artifact and is not directly simulatable — the
device cards name klt's extraction-deck classes (`nfet`, `ppolyf_u`) rather
than models the PDK ships, and the extracted boundary carries an extra
deck-synthesized body pin (`vsubs`) plus the promoted internal nodes
`IBIAS`/`SA`/`SB`/`TAIL`/`TOP`. `gds/tmds_final_mux_pdk.spice` is the same
GDS extracted with `--pdk gf180mcuD`, which binds every device to the PDK
subcircuit it simulates as: 658 `nfet_03v3` `X`-cards carrying their drawn
`L`/`W`/`AS`/`AD`/`PS`/`PD`, and the four `ppolyf_u` bodies as `X`-cards
carrying their drawn `r_length`/`r_width`. `scripts/gen_tmds_final_mux_dut.py`
mechanically derives the simulatable form from that file — the device cards
pass through unchanged (line-wrapped cards folded), each checked for the
geometry it must state; the `vsubs`→`VSS` body tie; and a wrapper presenting
the schematic's own 10-pin boundary:

```bash
python3 layout/scripts/gen_tmds_final_mux_dut.py   # writes layout/sim/tmds_final_mux_dut.spice
python3 layout/scripts/gen_tmds_final_mux_dut.py --check   # CI: committed output is not stale
```

Unlike the driver core, the extracted cell and the schematic cell **share
the name** `tmds_final_mux`, so the generator renames the inner extracted
subcircuit to `tmds_final_mux_extracted` — two same-named `.subckt`
definitions in one deck are resolved *silently* by ngspice rather than
reported. Nothing in the fragment is hand-written:
`sim/tests/test_tmds_final_mux_dut.py` re-derives it and independently
asserts the wrapper boundary against `design/netlist/tmds_final_mux.spice`'s
`**.subckt` line, the resistor network against
`lvs/tmds_final_mux.ref.spice`, and that `sim/tmds-final-mux-eye`'s
`v(xmux_m.sa)` / `v(xmux_m.tail)` probes still resolve. It also binds the
PDK-bound input to the files it must agree with: its 658 MOS cards are the
deck-only extraction's devices, terminal for terminal and parameter for
parameter (the LVS signoff was taken on that file under an earlier deck, so
this is the check that deck drift moved nothing); its four resistor bodies
are the LVS reference's and the schematic's node pairs at the schematic's
drawn geometry; and its `klt extract` report names the committed netlist and
hashes to the committed GDS. The generator refuses the deck-only extraction,
a MOS card without `AS`/`AD`/`PS`/`PD`, and a resistor without
`r_length`/`r_width` outright.

**Why the simulation input is not the LVS artifact (#842).** The deck-only
extraction reports each `ppolyf_u` body as ohms at the deck's own sheet
resistance (`rsh = 350 Ω/sq`) with no `r_width`/`r_length`, and until #842
the DUT built from it placed the four bodies as plain ngspice `R` elements on
those ohms — the convention `lvs/tmds_final_mux.ref.spice` uses, which is
right for LVS and wrong for a multi-corner run. A fixed-ohm resistor does not
move with `rsh_ppolyf_u` (`res_typical`/`res_ss`/`res_ff` = 350/420/280
Ω/sq) the way the sized schematic's `ppolyf_u` does, so `RC`/`RLP`/`RLN`/
`RREF` stop cancelling as `design/tmds-final-mux-sizing.md` §3 argues they
do. That moved a verdict, not a digit. The PDK model is not the deck's
`rsh·L/W` either — with its width delta and two end resistances a body reads
4–13 % above the deck's ohms at `res_typical`, 25 °C, and 24–31 % above at
`res_ss`, 125 °C — and the sized schematic's `ppolyf_u` calls read exactly
the same, which is why the PDK-bound DUT lands on the schematic's number
and the fixed-resistor one does not. Same bench, stimulus and schematic
driver load, ngspice-47, gf180mcuD, 270 Mbps, `ss`, 125 °C, 2.97 V (volts,
one leg, `main` at `ff3e7a8d`):

| Mux in `sim/tmds-final-mux-eye` | `vswing_m` | `vswing_s` | 0.8 V floor |
| --- | ---: | ---: | --- |
| Schematic (`sim/dut/tmds_output_stage.spice`) | 0.830797 | 0.834727 | pass |
| Fixed-resistor DUT as #311 wrote it | 0.775182 | 0.779338 | **fail** |
| PDK-bound DUT (this file) | 0.831007 | 0.836135 | pass |

Reproduce the last row with `python3 sim/run_corners.py tmds-final-mux-eye
--corners ss --temps 125 --supply 2.97 --supply-tol 0 --rates 270 --dut
layout/sim/tmds_output_stage_dut.spice --no-write`, without `--dut` for the
schematic row. These are diagnostic measurements at one operating point, not
records: the full PVT campaigns remain the roadmap deliverable, and they are
to be taken against this DUT, not the fixed-resistor one.

**What that fragment does and does not model**: no interconnect parasitics
(`klt extract --parasitics` was not used), no NRD/NRS diffusion sheet
counts, and no drawn body-tap geometry (`vsubs` is the deck's synthesized
global net, not a net read off the taps; `klt lvs` reports this as
`device.body_unverified`). Poly sheet-rho corner dependence **is** modelled:
the bodies are the PDK's `ppolyf_u`, so a multi-corner run against this
fragment sweeps the `rsh_ppolyf_u` axis rather than omitting it, and
`design/tmds-final-mux-sizing.md` §3's process-invariance argument is
exercised, not assumed. The generator's header states all of this so a later
re-simulation does not misread the remaining schematic-vs-extracted
difference as a layout effect.

**Toolchain of the PDK-bound extraction**: regenerated for issue #851 under
the pinned release, `klt 0.10.0` on the KLayout `0.30.14` engine, deck
`gf180mcu` `content_hash
sha256:09232d1d451d53937b8796d243788049c5f3b124531b0d089f9e37b1fe1c5ea9`
(`released: true`, the same deck as every other analog report), PDK
`gf180mcuD` at open_pdks
`f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7`, install sha256
`307fa030469edc6d1f7b3b8fa42d10dc41d19525bad49cb26a8572bf45fa4918`. Both
extract reports' input hash is the committed GDS's (`8db92864…c0102`), and
`klt extract --check layout/drc_reports/tmds_final_mux_pdk.extract.json`
(from the repo root) re-hashes `match` under the pin. One
spelling change from the 0.10.0 deck: the deck-only extraction now writes
each `ppolyf_u` body PDK-bound (`X$659 OUTP TOP vsubs ppolyf_u r=103.25
L=5.9U W=20U`) where it wrote an `R`-card before; the ohms, the terminals
and the four bodies are the same, and `lvs/tmds_final_mux.ref.spice` keeps
its `R`-cards. The driver-core caveat above — that
`--pdk` binding drops `AS`/`AD`/`PS`/`PD` (klayout-tools#695) — does not
apply at this build: every MOS card carries its junction geometry, and the
generator refuses a card that does not.

For either `tmds-final-mux-eye` or `cml-driver-eye-realmux`, pass
`--dut layout/sim/tmds_output_stage_dut.spice` to `sim/run_corners.py`.
This file embeds the extracted mux above and the `cml_driver` definition
from the benches' shared schematic baseline, `sim/dut/tmds_output_stage.spice`.
The harness snapshot therefore contains both cells. The extraction limits
above apply to the mux.

```bash
python3 layout/scripts/gen_tmds_output_stage_dut.py
python3 layout/scripts/gen_tmds_output_stage_dut.py --check
```

**Friction filed (CLAUDE.md's friction protocol)**: this cell's net graph
(`OUTP`/`OUTN`/`TAIL` on one side, `SA`/`SB`/`TOP` on the other, joined
pairwise through the switch/commutation devices plus the `IBIAS` reference
path) is a K3,3 subdivision — non-planar by Kuratowski's theorem — so no
single-layer `gen-compose` call can route it without a crossing. Filed
generically (no design-specific detail, per CLAUDE.md) as
[klayout-tools#1655](https://github.com/2AMLogic/klayout-tools/issues/1655)
(`gen-compose`'s `routing.layer_role` is one value per whole composition,
with no per-net/per-leg override, so a non-planar graph needs N separate
`gen-compose` calls over the same blocks plus a caller-side GDS merge) and
[klayout-tools#1656](https://github.com/2AMLogic/klayout-tools/issues/1656)
(the obstacle-overlap check that motivates routing the second pass on a
different metal layer is itself layer-agnostic — it rejects a route for
crossing a block's bounding box even when that block draws nothing at all
on the route's own layer and cannot physically short to it).

## `gf180_tmds_pad_ring_assembly` — block-level layout with pad-ring/ESD integration (issue #86)

The analog partition's first block-level assembly: `cml_driver_core.gds`
(above) imported as a flattened GDS instance and integrated with a drawn
ESD/pad-ring structure for its two differential outputs (`OUTP`/`OUTN`) —
the gap `cml_driver_core`'s own "ESD/pad-ring integration is explicitly out
of scope for this cell" disclosure (and `gf180_tmds_pad_min`'s "not the
final TMDS driver pad" disclosure, still accurate for that specific
minimal verification cell, which this assembly does not use) both flagged,
and #65's item 2 checklist re-read FAILed on for exactly that reason.

Structure, per DR-0011 (`spec/decisions/0011-pad-esd-strategy.md`):

- **Two integrated, diode-clamped bond pads** (`diode_nd2ps_06v0`, pad
  cathode / VSS anode), one per driver output, placed at DR-0011's ratified
  **350 um pad pitch**. Each pad is a **production 25×25 µm Metal5 bond pad**
  with a 20×20 µm opening (2.5 µm `pad.enclosing.metal5.1`-clearing margin)
  and a 20-finger `diode_nd2ps_06v0` clamp array folded onto a shared Metal1
  gather bus — `gen_pad_v2.py`'s own DRC/LVS-verified geometry (issue #87),
  landed here via `pad_pitch_fit_study.py`'s already-validated block-level
  reference implementation (issue #143/#149), translated and relabelled per
  pad rather than re-derived.
- **A VDD-side clamp per pad (issue #210)**: DR-0011's symmetric
  `diode_pd2nw_06v0` leg — a 20-finger Pplus/Dualgate/`diode_mk` Comp array in
  its own Nwell above each pad's `diode_nd2ps_06v0` array, anode on the pad net
  (Metal1 spine) and the Nwell (cathode) tied by an Nplus Nwell tap through
  Metal1/Metal2/via2 onto the DVDD strap, which is labelled `VDD` at those
  taps. The reference netlist gains the `VDD` port and two `diode_pd2nw_06v0`
  cards; the supply spec keeps its `VDD` assertion and adds an `nwell_vdd_tap`
  tie.
- **DVDD/DVSS ring continuity**: Metal3/Metal4/Metal5 supply straps drawn
  continuously across the full two-pad span (not stopping at either pad's
  own footprint) and via-stitched every 50 um so the three metal levels
  form one electrically continuous conductor per net — the requirement
  DR-0011 flagged as not yet exercised by any previously-committed cell.
- **A substrate tap on a real net**: an explicit Pplus/Comp region outside
  every Nwell, contacted and wired directly into the DVSS strap. Per
  `klayout_tools/decks/gf180mcu.py`'s issue-#1084 `tap_pplus` derivation,
  this ties the deck's synthesized `vsubs` global into the real, drawn VSS
  net — confirmed by `klt extract`'s own output, where every driver NMOS's
  body terminal reports `VSS` directly (no separate `vsubs` net exists in
  the extracted netlist at all), closing the `device.body_unverified`-class
  gap DR-0011 left open for "the eventual driver-integrated pad."
- **Distributed taps on every clamp row (issue #851)**: the single
  substrate tap at the pad-pair gap left all 40 VSS-side clamp fingers
  beyond DRM DF.14_MV's 15 µm reach, and the one west-end Nwell tap 30 of
  the 40 VDD-side fingers beyond DF.13_MV's — the tap-distance findings the
  pinned deck reports on the pre-#851 stream
  (`drc-deck-drift-assembly.md`). Each VSS-side row now has a Pplus
  substrate row `TAP_ROW_GAP_UM` below it and each VDD-side row an Nplus row
  above it inside the same Nwell, placed by `pad_ring_cells.tap_positions`
  (the `gen_pad_v2.py` arithmetic, #422). Each row is one Metal1 bar landed
  on its supply strap through via1 / Metal2 / via2, the way the gap tap and
  the west Nwell tap already were, so `VSS` and `VDD` each stay a single
  electrical island. The worst clamp finger sits 9.75 µm from its nearest
  tap.

**Scope, deliberately bounded** (see `scripts/gen_pad_ring_assembly.py`'s
own module docstring for the full reasoning): two pads only (this driver's
own outputs), not a full multi-lane TMDS ring — three data lanes plus clock,
each needing its own differential pair, is a follow-up increment once this
pattern is proven. Clamp topology is DR-0011's dual-diode pair per output:
`diode_nd2ps_06v0` (pad-to-VSS) and, since issue #210, the symmetric
`diode_pd2nw_06v0` VDD-side leg (the driver itself still has no VDD pin; VDD
is carried by the ring clamps and the Nwell tap only).
`INP`/`INN`/`IBIAS` (driver inputs) are not routed to pads — out of scope
for the *output* pad-ring integration this issue targets. Clamp size is
`N_FINGERS` (20 fingers, `gf180_tmds_pad_v2`'s own as-drawn array) — a
representative, DRC/LVS-provable size, not yet the final HBM-qualified one
(`design/esd-capacitance-budget.md` §2a/9.6, still literature-bounded); the
row-fold `gen_pad_ring_assembly.py` ports from `pad_pitch_fit_study.py`
(`clamp_rows`, plus a hard `ValueError` guard if a requested clamp cannot be
folded to fit DR-0011's ratified pitch — the fold widens, never the pitch)
means a future larger clamp is a constant change, not a redesign. Sizing the
VDD clamp leg and the multi-lane ring remain follow-up work.

**Update (issue #149): the production pad geometry is now landed.** Issue
#143's `pad_pitch_fit_*` study (below) established that `gf180_tmds_pad_v2`'s
production 25×25 µm pad **fits DR-0011's ratified 350 µm pitch**, drawn and
DRC-clean, across the whole HBM clamp-sizing window — folding that geometry
into *this* generator was deferred only because the block-level LVS signoff
did not reproduce under the `klt` build current at that time (see "The
block-level LVS signoff regression" below, now resolved). Once
[klayout-tools#1380](https://github.com/2AMLogic/klayout-tools/pull/1380)
landed the fix, this generator was redrawn on the current geometry — see
"Current signoff status" below for the fresh DRC/LVS/capacitance evidence
against the *landed* GDS.

```
scripts/gen_pad_ring_assembly.py                     generator (klayout.db; imports gds/cml_driver_core.gds)
gds/gf180_tmds_pad_ring_assembly.gds                  the assembled block
gds/gf180_tmds_pad_ring_assembly_shorted.gds          LVS negative control (OUTP shorted to VSS)
gds/gf180_tmds_pad_ring_assembly.spice                klt extract's schematic-equivalent netlist
gds/gf180_tmds_pad_ring_assembly_shorted.spice        klt extract's schematic-equivalent netlist (shorted variant)
drc_reports/gf180_tmds_pad_ring_assembly*.{drc,extract}.json(.txt)  klt drc/extract reports, both cells
drc_reports/gf180_tmds_pad_ring_assembly.parasitics.json            klt extract --parasitics report (pad-node capacitance)
lvs_reports/gf180_tmds_pad_ring_assembly*.lvs.{json,txt}            klt lvs reports, both cells
lvs/gf180_tmds_pad_ring_assembly*.ref.spice           hand-written reference netlists for LVS
lvs/gf180_tmds_pad_ring_assembly*.lvs_request.json    klt lvs request documents
scripts/pad_cap_totals.py, gds/*_n222.gds, drc_reports/*_n222.*  the 444 µm two-leg candidate (issue #859; its own section below)
```

Regenerate and re-run signoff (under `klayout-tools==0.10.0`; the
generator draws with `klayout.db`, so run it with that build's Python; the
ERC and PEX steps run from the repo root so their report paths resolve, see
the two sections at the end of this file):

```bash
cd layout
PY=<pinned venv>/bin/python; K=<pinned venv>/bin/klt
$PY scripts/gen_pad_ring_assembly.py -o gds/gf180_tmds_pad_ring_assembly.gds --driver-gds gds/cml_driver_core.gds
$PY scripts/gen_pad_ring_assembly.py -o gds/gf180_tmds_pad_ring_assembly_shorted.gds --driver-gds gds/cml_driver_core.gds --shorted
$K drc --deck gf180mcu gds/gf180_tmds_pad_ring_assembly.gds --format json > drc_reports/gf180_tmds_pad_ring_assembly.drc.json
$K drc --deck gf180mcu gds/gf180_tmds_pad_ring_assembly.gds --format text > drc_reports/gf180_tmds_pad_ring_assembly.drc.txt
# the committed .spice is the parasitics extraction the DUT fragment is derived from
$K extract --deck gf180mcu --parasitics --pdk gf180mcuD gds/gf180_tmds_pad_ring_assembly.gds \
    --top gf180_tmds_pad_ring_assembly -o gds/gf180_tmds_pad_ring_assembly.spice --format json > drc_reports/gf180_tmds_pad_ring_assembly.extract.json
$K lvs lvs/gf180_tmds_pad_ring_assembly.lvs_request.json --format json > lvs_reports/gf180_tmds_pad_ring_assembly.lvs.json   # expect status: match
$K lvs lvs/gf180_tmds_pad_ring_assembly.lvs_request.json --format text > lvs_reports/gf180_tmds_pad_ring_assembly.lvs.txt
$K lvs lvs/gf180_tmds_pad_ring_assembly_shorted.lvs_request.json --format json > lvs_reports/gf180_tmds_pad_ring_assembly_shorted.lvs.json   # expect status: mismatch (negative control)
$K lvs lvs/gf180_tmds_pad_ring_assembly_shorted.lvs_request.json --format text > lvs_reports/gf180_tmds_pad_ring_assembly_shorted.lvs.txt
$K extract --deck gf180mcu --parasitics --pdk gf180mcuD gds/gf180_tmds_pad_ring_assembly.gds \
    --top gf180_tmds_pad_ring_assembly --format json > drc_reports/gf180_tmds_pad_ring_assembly.parasitics.json
$PY scripts/gen_pad_ring_assembly_dut.py
```

The shorted twin's DRC, extraction and parasitics reports are produced the
same way with `_shorted` and `--top gf180_tmds_pad_ring_assembly_shorted`.

**Current signoff status** (re-signed off under the pinned release for issue
#851): **DRC-clean** — 0 violations on both the clean assembly and its
`_shorted` negative control, `clean` on 76 rules against the released deck
`09232d1d…`, where the superseded streams (`136ec1a3…f3fb2`,
`a15ffbfb…dd383f`) carry 74 each — and **LVS `status: match`** (nets 8/8,
devices 8/8, pins 8/8; 2 `severity: warning` `topology` findings only — the
same "unused device
class" informational notes every other cell's own clean LVS run already
carries) against a hand-written schematic-equivalent reference
(`lvs/gf180_tmds_pad_ring_assembly.ref.spice`, `design/netlist/cml_driver.spice`
plus two `diode_nd2ps_06v0` and two `diode_pd2nw_06v0` `D` cards, `VDD` a
port). The `_shorted` negative control
(OUTP bridged directly to VSS) correctly reports `status: mismatch`
(`net.merged`/`net.split` findings, plus cascading device mismatches) against
the same reference, confirming the LVS check actually distinguishes
connected from disconnected. `klt extract`'s `dead_metal` list is now empty:
the DVDD strap is tied to the VDD-side clamps and the Nwell taps (issue #210;
before it, the strap's three 700x4um Metal3/Metal4/Metal5 rectangles were
disclosed "dead metal"). `klt extract`'s `device_counts` reports
`diode_nd2ps_06v0: 40` and `diode_pd2nw_06v0: 40` (20 fingers per pad × 2 pads
each) and
`nfet: 338`, unchanged from `cml_driver_core`'s own device count.

**Pad-node capacitance vs. DR-0005's ≤ 2 pF budget (issue #149)**: `klt
extract --parasitics --pdk gf180mcuD` against the landed assembly measures
each output net's own interconnect capacitance — on the #851 re-signed-off
assembly (`375d3fe2…d9fc7`), **56.893 fF (`OUTP`)** and **35.595 fF
(`OUTN`)** (the superseded `136ec1a3…` stream measured 54.548 fF /
36.268 fF, and the pre-#210 assembly this paragraph first described
48.733 fF / 30.453 fF) — which, unlike `pad_pitch_fit_study.py`'s idealized
two-slot tile (§ below, `OUTP`/`OUTN` measure identically there), also
includes `cml_driver_core`'s own internal M1/M2 output routing on that net,
as well as the bond pad and its via stack. The routes differ in length.
At `ss`, 125 °C, with the pad at the 2.97 V supply, the 20-finger
junctions add 45.030 fF per pad on the VSS side and 64.759 fF on the
VDD side. Including both legs gives **166.682 fF on OUTP and 145.384 fF
on OUTN**, leaving **91.7% and 92.7%** of the 2 pF budget, respectively.

Across the HBM sizing window, the two-leg estimate fits through 444 µm
per leg. At 668 µm per leg with the pad at the 3.3 V receiver rail, even
the lower-bound totals exceed the budget at 2.223 pF on OUTP and 2.205 pF
on OUTN. The junction measurements, bias conditions and metal estimates
are in [the capacitance budget, §10.5b](../design/esd-capacitance-budget.md#105b-issue-850-the-two-leg-pad-across-the-hbm-sizing-window).
The 444 µm candidate below replaces that estimate with a measurement.

**The block-level LVS signoff regression (issue #143 finding) is resolved
(issue #149).** The redraw below was blocked on a `klt lvs`
`Netlist.combine_devices()` regression under which the committed `status:
match` on the *pre-#149 placeholder geometry* stopped reproducing (40/40
consecutive runs returned `mismatch`, see the historical record in the next
section). The fix landed upstream as
[klayout-tools#1380](https://github.com/2AMLogic/klayout-tools/pull/1380)
(merged, closing
[klayout-tools#1370](https://github.com/2AMLogic/klayout-tools/issues/1370)),
and this generator was redrawn on the current geometry against a `klt` build
carrying that fix. Re-running the *identical* `klt lvs` invocation against
the landed assembly **15 of 15** consecutive times returns `status: match`
with the same `2`-finding, `0`-error result each time — no flakiness
observed, a marked change from the pre-fix behaviour the historical section
below documents. `klt lvs` still emits one format per invocation (`--format
text` or `--format json`, no combined mode), so the committed
`.txt`/`.json` pair is still produced by two separate runs; both were
checked to agree (`status: match`, `2` findings, both `severity: warning`
`topology`, `nets 7/7 matched 7`, `devices 6/6 matched 6`, `pins layout=7
reference=6 matched=7`) before committing, per the same discipline the
historical section describes — that discipline is retained even though the
underlying flakiness this build exhibits appears resolved, since a
regenerated report pair should always be cross-checked regardless.

Note also that `scripts/gen_pad_ring_assembly.py` writes GDSII, whose header
carries a modification timestamp, so a regenerated GDS has a different
`sha256` (and hence a different `environment.layout_sha256` in the report)
even when the geometry is byte-for-byte equivalent — the committed report's
`layout_sha256` matches the committed GDS as of this commit, but do not read
a hash difference after a regen as a geometry change on its own.

The `_shorted` negative control's `mismatch` result reproduced correctly on
every repeated run observed (`net.merged`/`net.split` findings force
`status: mismatch` regardless of how `combine_devices` resolves).

Also re-verified while assembling this block, per DR-0011's own flagged
regression: `klt drc --deck gf180mcu` against the already-committed
`gf180_tmds_pad_min.gds` still reports the same **8 violations**
(`pad.enclosing.metal5.1` x4, `via{1,2,3,4}.width.1` x1 each) under the
currently-installed `klt` build — unchanged from DR-0011's own finding, and
still out of scope to fix here since this assembly does not build on that
cell (it uses the diode-clamped pad structure above instead, which is
DRC-clean under the same current deck).

**Re-signed-off against `gf180mcuD` (issue #127, DR-0010's amendment):** this
generator takes no `--pdk` argument and imports `cml_driver_core.gds`
(itself re-verified geometry-invariant between variants, see that section
above), so this assembly's own geometry is unaffected by the C/D question.
Regenerated GDS/DRC/extract/LVS above against the current, post-#1196-fix
deck (`content_hash sha256:79e71a1e…`, the same "restored" deck
`gf180_tmds_pad_v2`'s own episode section documents) — `status: match`/
`mismatch` reproduced as documented, with the diode anode correctly binding
to the drawn `VSS` net rather than a synthesized `vsubs` global (five
repeated `klt lvs` re-runs against the intact cell all agreed `match`, no
`#1185` flakiness observed this round).

### The 444 µm two-leg candidate (issue #859, DR-0024)

DR-0024 (Proposed, `spec/decisions/0024-clamp-sizing-444um-both-legs.md`)
sizes both clamp legs of every output pad at 444 µm — 222 fingers each —
and leaves this signed-off assembly at 20 fingers until it is ratified.
The sized clamp is drawn as a **separate candidate stream** from the same
generator: `--n-fingers` (default 20, so the committed streams above do
not move — re-drawn, they are `klt diff` `status: equivalent`) draws both
legs per pad and gives any other size its own top-cell name,
`gf180_tmds_pad_ring_assembly_n` followed by the finger count. It also
prints each slot's whole two-leg extent, measured from the flattened GDS.

```
scripts/gen_pad_ring_assembly.py --n-fingers N     the candidate's generator switch
scripts/pad_cap_totals.py                          per-PVT-point pad totals: the #850 junction records + the candidate's measured metal
gds/gf180_tmds_pad_ring_assembly_n222.gds           the 444 µm two-leg candidate (not signed off)
drc_reports/gf180_tmds_pad_ring_assembly_n222.drc.{json,txt}      klt drc reports
drc_reports/gf180_tmds_pad_ring_assembly_n222.extract.json        klt extract report (device recognition, connectivity)
drc_reports/gf180_tmds_pad_ring_assembly_n222.parasitics.json     klt extract --parasitics report (pad-node metal capacitance)
```

Regenerate and re-measure under `klayout-tools==0.10.0`, from `layout/`
with `PY` the pinned venv's Python (the generator needs its `klayout.db`)
and `K` its `klt`:

```bash
PY=<pinned venv>/bin/python; K=<pinned venv>/bin/klt; C=gf180_tmds_pad_ring_assembly_n222
$PY scripts/gen_pad_ring_assembly.py -o gds/$C.gds --driver-gds gds/cml_driver_core.gds --n-fingers 222
$K drc --deck gf180mcu gds/$C.gds --format json > drc_reports/$C.drc.json
$K drc --deck gf180mcu gds/$C.gds --format text > drc_reports/$C.drc.txt
$K extract --deck gf180mcu --pdk gf180mcuD gds/$C.gds --top $C --format json > drc_reports/$C.extract.json
$K extract --deck gf180mcu --parasitics --pdk gf180mcuD gds/$C.gds --top $C --format json > drc_reports/$C.parasitics.json
rm -f gds/$C.spice    # klt extract's default netlist; not committed for the candidate
$K drc --check drc_reports/$C.drc.json                  # status: match
$K extract --check drc_reports/$C.extract.json          # status: match
$K extract --check drc_reports/$C.parasitics.json       # status: match
cd .. && python3 layout/scripts/pad_cap_totals.py --parasitics layout/drc_reports/$C.parasitics.json --fingers 222
```

A regenerated GDS carries a new header timestamp, so its sha256 and every
report's `provenance.input.content_hash` move together: regenerate all
four reports from the one stream, never mix them.

**Committed result (2026-12-22).** Stream sha256
`0c359202c2141928b0348eccdf3d5f84367c422ea09851439c281beaebfbb980`; each
report's `provenance.input.content_hash` is that hash, and each `--check`
above prints `status: match` under the pin.

- **DRC**: `status: clean`, 0 violations, 76 rules checked, the deck
  `09232d1d…` the signed-off assembly is clean on.
- **Extraction**: `diode_nd2ps_06v0: 444`, `diode_pd2nw_06v0: 444`,
  `nfet: 338`; every finger `A = 2.0 µm²`, `P = 6.0 µm`; per pad 222
  nd2ps (a = `VSS`, c = `OUTP` or `OUTN`) and 222 pd2nw (a = `OUTP` or
  `OUTN`, c = `VDD`); 8 nets, 8 pins, no dead metal. LVS and ERC are not
  run on the candidate: their requests and references exist for the
  20-finger stream only.
- **Slot**: the whole two-leg structure is **329.500 µm of the 350 µm
  slot** per pad (x 8.200–337.700 and 358.200–687.700; 8.2 µm west and
  12.3 µm east spare), 27.1 µm deep above the supply straps (y
  18.800–45.900). The committed 20-finger structure measures 69.500 µm.
  Under DR-0019 (Proposed) the stock cell is 75 µm along the ring, which
  329.5 µm does not fit.
- **Metal** (`capacitance_ff`, Metal1–Metal5): **164.027 fF (`OUTP`),
  142.728 fF (`OUTN`)**, against 56.893 / 35.595 fF at 20 fingers.
- **Pad totals** at the binding corner `ss_125c_2.97v`, both legs'
  junctions from the #850 records: **1.383 / 1.361 pF with the pad at
  VDD** and **1.551 / 1.529 pF with it at 3.3 V**; below 2 pF at all 45
  PVT points, 22.5 % headroom in the worst case.

The 45-point table, the model-coverage limits and what this does not
establish are in [the capacitance budget, §10.5c](../design/esd-capacitance-budget.md).

### Post-layout electrical/PVT simulation of this assembly (issue #154)

Everything above is structural signoff (DRC/LVS/parasitic-capacitance
extraction) — until issue #154 (Epic #542 Phase 3A), no electrical/PVT
simulation of this *assembled* block existed; only `cml_driver_core`'s bare
device-level extraction had one (see that cell's own "Post-layout
simulation" section above).

`gds/gf180_tmds_pad_ring_assembly.spice` is a `klt extract --deck gf180mcu
--parasitics` netlist, not a simulatable deck: every device is already
bound to a real PDK subcircuit (`nfet_03v3`, `diode_nd2ps_06v0` — unlike
`cml_driver_core.spice`'s bare `nfet`/no-parasitics extraction), but the
diode cards carry the extraction deck's own `A`/`P` parameter names, which
`nfet_03v3`'s ngspice model does not recognize (it wants `AREA`/`PJ`), and
the per-finger parasitic-resistance star gives every device terminal its
own uniquely-suffixed node (`OUTP__t16`, not `OUTP`) rather than the
schematic net name directly.

`scripts/gen_pad_ring_assembly_dut.py` mechanically derives a simulatable
DUT fragment: renames the diode parameters, and wraps the extraction in a
`cml_driver`-named subcircuit presenting the schematic cell boundary — the
same `sim/cml-driver-eye` testbench that already produced the schematic and
core-extracted records runs unchanged against this assembly DUT too, one
level deeper (assembly, not just the bare core):

```bash
python3 layout/scripts/gen_pad_ring_assembly_dut.py   # writes layout/sim/gf180_tmds_pad_ring_assembly_dut.spice
python3 layout/scripts/gen_pad_ring_assembly_dut.py --check   # CI: committed output is not stale
python3 sim/run_corners.py cml-driver-eye --dut layout/sim/gf180_tmds_pad_ring_assembly_dut.spice
```

Nothing in that fragment is hand-written: `sim/tests/test_pad_ring_assembly_dut.py`
re-derives it (25 tests) and independently asserts the translation against
`lvs/gf180_tmds_pad_ring_assembly.ref.spice` (folded per-finger nfet widths
and diode area/perimeter, correct diode parameter renaming, no transposed
leg, correct VSS-star body handling, the internal `vsubs` DC-tie surviving
unedited) — the same class of translation mistake
`sim/tests/test_extracted_dut.py` guards against for the core-only cell.

**What this newly models, relative to the existing `cml_driver_core`
post-layout record**: the real diode-clamp ESD structure in circuit with the
driver (previously simulated only in isolation,
`sim/esd-diode-clamp-cv`), and the real interconnect R/C
`klt extract --parasitics` measures (DR-0005's budget itself, §10.5 above)
— a genuine interconnect-RC extraction, unlike `cml_driver_core.spice`'s
device-only extraction. **What it still does not model**: package, board,
or bond wire (only the drawn on-die pad's own parasitics are captured), and
no HBM/CDM ESD pulse event (the clamp diodes sit in the small-signal/
operating-point circuit only — issue #145's separate, pre-silicon-only gap).

**Record**: see `measurements/characterization.md`'s DR-0002 "block-level
(assembly, extracted-with-parasitics) corroboration" subsection for the
result — the full 5-corner `mos` set (`tt`/`ff`/`ss`/`fs`/`sf`), each an
18-point × rate grid, 90/90 PASS (issue #154 landed `tt`; issue #161 landed
the remaining four corners) — and its own stated coverage limits.

### The block-level LVS signoff regression (issue #143 finding), historical record — resolved (issue #149)

**Resolved as of issue #149** (see the "block-level LVS signoff regression
... is resolved" note above) via
[klayout-tools#1380](https://github.com/2AMLogic/klayout-tools/pull/1380).
This section is kept as the historical record of the regression that
blocked issue #143's redraw from landing directly — it describes the
*pre-#149 placeholder geometry's* `klt lvs` behaviour under the build
current at the time, not the landed assembly's current status (see "Current
signoff status" above for that).

Under `klt 0.3.0+g634e074ff484` (git commit `634e074f`, KLayout 0.30.10, the
build installed as of 2026-08-24), the committed `status: match` above
**did not reproduce**. This was a regression in the tool, not in the layout —
it was measured against the *unchanged, committed* GDS, and it is stated here
rather than left for the next reader to rediscover:

- `klt lvs` against `lvs/gf180_tmds_pad_ring_assembly.lvs_request.json`
  returned `status: mismatch` on **40 of 40** consecutive runs. Every run
  carries `device.combine_incomplete`, i.e. klayout-tools#1185's
  `Netlist.combine_devices()` internal-consistency error, cascading into
  spurious `device.property`/`device.unmatched` findings against an unchanged
  reference. `klt lvs` already retries that call five times against
  independent `Netlist.dup()` copies, so 40 invocations is ~200 sampled
  attempts, all failing. The ~1-in-5 flake this README documented above has
  become deterministic for this netlist.
- `klt lvs --rerun --check lvs_reports/gf180_tmds_pad_ring_assembly.lvs.json`
  agrees: the layout/reference/deck hashes are all `[OK]` (nothing about the
  inputs drifted) while the fresh compare returns 362 mismatches / 360 errors
  against the committed report's 2 warnings / 0 errors.
- It is **not** the ESD diodes. Removing every `diode_nd2ps_06v0` device from
  the extracted netlist before combining still fails; so does rebinding the
  NMOS body terminals off the drawn `VSS` tap onto a separate net; so does
  keeping `cml_driver_core` as an unflattened subcircuit instance. Each of
  the two constituent cells combines cleanly on its own — `cml_driver_core`
  (338 `nfet`) and `gf180_tmds_pad_v2` (20 `diode_nd2ps_06v0`) both still
  report `status: match` under this same build — and their extracted `nfet`
  parameter multisets are identical inside and outside the assembly, so the
  trigger is purely a connectivity/ordering property of the combined
  block-level netlist.

Filed generically (tool gap only, no design detail) at
[klayout-tools#1370](https://github.com/2AMLogic/klayout-tools/issues/1370),
closed by the merged
[klayout-tools#1380](https://github.com/2AMLogic/klayout-tools/pull/1380).
At the time, the committed report pair (for the pre-#149 placeholder
geometry) was left exactly as it was: it was internally consistent, and it
was produced by a build that did reproduce it. Replacing it with a fresh
pair would have defeated the negative control outright — under the
regression-era build the `_shorted` twin still reported `mismatch`
(correctly, on `net.merged`/`net.split`, checked 3/3) but so did the intact
cell, so a fresh pair would have said `mismatch` on **both** halves and
proven nothing about `klt lvs`'s ability to tell a short from an intact
cell. That is the precise failure `scripts/check_lvs_signoff.py` (issue
#129) exists to catch, and exactly why issue #143's pad redraw waited for
the upstream fix rather than landing against this cell while the regression
held. See "Current signoff status" above for the redrawn assembly's own
report pair, produced under the fixed `klt` build.

## `pad_pitch_fit_*` — does the production pad fit DR-0011's 350 µm pitch? (issue #143)

**The question, and why it needed drawing rather than estimating.**
`design/esd-capacitance-budget.md` §9 established that a production 25×25 µm
bond pad plus DR-0011's ratified `diode_nd2ps_06v0` clamp fits DR-0005's
≤ 2 pF budget — but it established it against `gf180_tmds_pad_v2`, a
*standalone* cell that deliberately draws no ring straps, no substrate tap in
a ring context, and no second pad at pitch (§9.2's own scope note). The
block-level ring above still carries a 2×2 µm placeholder opening. So the
load-bearing question — *does that validated geometry survive being tiled at
DR-0011's ratified 350 µm pitch / 75 µm depth, next to the DVDD/DVSS straps
and an HBM-sized clamp array?* — had never been checked. CLAUDE.md's framing
("the pad ring is the point, and the risk") makes an estimate the wrong
answer here, so it was drawn.

```
scripts/pad_pitch_fit_study.py                     generator (klayout.db; no PDK-PCell dependency)
gds/pad_pitch_fit_n{20,111,222,334}.gds            two-slot ring tile, one per clamp size
gds/pad_pitch_fit_n334_wide_bus.gds                the same top-of-window tile with a 4 µm gather bus
drc_reports/pad_pitch_fit_*.fit.json               computed fit report (x/y margins, fold, clearances)
drc_reports/pad_pitch_fit_*.drc.{json,txt}         klt drc reports
drc_reports/pad_pitch_fit_*.parasitics.json        klt extract --parasitics reports
drc_reports/pad_pitch_fit_n{20,334}.parasitics_critical_net.json  the same, re-run requesting lateral (same-layer) coupling on both pad nets (--critical-net OUTP/OUTN) — unmeasured on this deck; see the 20-finger note below
drc_reports/pad_pitch_fit_n{20,334}.components.json  klt components ring-continuity reports
```

No separate `*.extract.json` is committed for these tiles, and no extracted
`*.spice`: `klt extract --parasitics`'s report is a strict superset of the
plain `klt extract` report (same `device_counts`/`devices`/`nets`, plus the
`parasitics` block), and the netlist itself is re-derivable with `-o` and is
cited by nothing here. At 668 diodes per tile the duplicates are ~1 MB of
committed JSON that no claim in this section rests on.

```
```

Reproduce (from `layout/`, `klt` built from a current `klayout-tools`
checkout — see this file's opening note on which build):

```bash
for n in 20 111 222 334; do
  python3 scripts/pad_pitch_fit_study.py -o gds/pad_pitch_fit_n$n.gds \
      --clamp-fingers $n --report drc_reports/pad_pitch_fit_n$n.fit.json
  klt drc --deck gf180mcu gds/pad_pitch_fit_n$n.gds --format json > drc_reports/pad_pitch_fit_n$n.drc.json
  klt drc --deck gf180mcu gds/pad_pitch_fit_n$n.gds --format text > drc_reports/pad_pitch_fit_n$n.drc.txt
  klt extract --deck gf180mcu --parasitics --pdk gf180mcuD gds/pad_pitch_fit_n$n.gds \
      --top gf180_tmds_pad_pitch_fit --format json > drc_reports/pad_pitch_fit_n$n.parasitics.json
done

# The top-of-window tile again with an 8.3x wider Metal1 gather bus.
python3 scripts/pad_pitch_fit_study.py -o gds/pad_pitch_fit_n334_wide_bus.gds \
    --clamp-fingers 334 --bus-width 4.0 --report drc_reports/pad_pitch_fit_n334_wide_bus.fit.json

# Ring continuity, and the lateral-coupling runs: the critical-net
# extraction requests same-layer coupling on OUTP/OUTN, but on this deck
# it measures none (see the 20-finger note below).
for n in 20 334; do
  klt components gds/pad_pitch_fit_n$n.gds --top gf180_tmds_pad_pitch_fit \
      --conductors '[{"name":"m3","layer":[42,0]},{"name":"m4","layer":[46,0]},{"name":"m5","layer":[81,0]}]' \
      --vias '[{"name":"via3","layer":[40,0],"between":["m3","m4"]},{"name":"via4","layer":[41,0],"between":["m4","m5"]}]' \
      --format json > drc_reports/pad_pitch_fit_n$n.components.json
  klt extract --deck gf180mcu --parasitics --pdk gf180mcuD --critical-net OUTP --critical-net OUTN \
      gds/pad_pitch_fit_n$n.gds --top gf180_tmds_pad_pitch_fit --format json \
      > drc_reports/pad_pitch_fit_n$n.parasitics_critical_net.json
done
```

The fit report itself needs no `klt` and no KLayout — `pad_pitch_fit_study.py`
without `-o` prints it from stdlib arithmetic alone, and
`layout/tests/test_pad_pitch_fit_study.py` re-derives every committed
`*.fit.json` in CI's PDK-free job.

Each finger contributes 2.0 µm of clamp width, so 111 / 222 / 334 fingers are
the 222 / 444 / 667 µm points `design/esd-capacitance-budget.md` §2b/§9.4
grades the HBM sizing window at (334 fingers is 668 µm — the nearest integer
above 667, i.e. very slightly conservative), and 20 is `gf180_tmds_pad_v2`'s
own as-drawn array.

### The answer: **yes, with two required changes**

| Clamp | Rows | Structure width in the 350 µm slot | Slot margin | Metal5 plate | DVDD-strap clearance | `klt drc` |
|---|---|---|---|---|---|---|
| 20 fingers (40 µm) | 1 | 65.4 µm | 284.6 µm (142.3 each side) | y 18.0–43.0 | 2.0 µm | `clean`, 0 |
| 111 fingers (222 µm) | 1 | 302.0 µm | 48.0 µm (24.0 each side) | y 18.0–43.0 | 2.0 µm | `clean`, 0 |
| 222 fingers (444 µm) | 2 | 325.4 µm | 24.6 µm (12.3 each side) | y 18.8–43.8 | 2.8 µm | `clean`, 0 |
| 334 fingers (668 µm) | 3 | 325.4 µm | 24.6 µm (12.3 each side) | y 19.6–44.6 | 3.6 µm | `clean`, 0 |

The two changes are not optional, and neither was visible before drawing:

1. **The clamp array must fold into rows above ~125 fingers.** A single row
   of `n` 2.0 µm fingers on a 2.6 µm pitch spans `(n-1)·2.6 + 2.0` µm, and the
   structure needs a further 14.0 µm of x past the last finger for the via
   stack and the Metal5 plate centred on it. At the top of the HBM window
   (334 fingers) a single row is **881.8 µm — 2.5× DR-0011's ratified
   pitch**. `pad_pitch_fit_study.py` folds at 120 fingers/row, which holds
   every point in the window to 325.4 µm with 24.6 µm of slot margin. The
   study raises `ValueError` rather than silently overrunning if a clamp
   cannot be folded to fit: DR-0011 is ratified, so the fold widens, never
   the pitch.
2. **The pad structure must sit higher in the ring depth than the current
   assembly places it.** The 25 µm-tall Metal5 plate is centred on the clamp
   array; at the pre-#143 y-origin its lower edge would land at y = 13.0 µm,
   straight through the DVDD strap band (y 12–16). Moving the array origin to
   y = 30 µm puts the plate at y 18.0–43.0, clearing the strap by 2.0 µm
   (7× `metal5.space.1`'s 0.28 µm floor) and leaving 30–32 µm of the 75 µm
   ring depth still unused at every clamp size.

**Ring continuity is intact, checked mechanically not by eye.** `klt
components` over the M3/M4/M5 conductor stack with via3/via4 declared reports
exactly **four** components on the largest tile
(`drc_reports/pad_pitch_fit_n334.components.json`): the DVSS strap as one
connected component spanning the full two-slot span (`bbox` x 0→700, y 2→6),
the DVDD strap likewise (x 0→700, y 12→16), and the two 25×25 µm pad plates
as their own separate components. The production-size pads neither bridge the
two supply straps nor interrupt either one — DR-0011's ring-continuity
requirement survives the larger pad. The same check on the tightest-clearance
tile (`n20`, 2.0 µm plate-to-DVDD gap) gives the same four-component answer.

**No spec change is needed, and none is made.** DR-0011's ratified 350 µm
pitch / 75 µm depth and its ring-continuity and substrate-tap requirements
are all met by the production geometry as drawn. This study checks against
DR-0011; it does not amend it.

### Block-level capacitance, measured for the first time

`klt extract --parasitics --pdk gf180mcuD` against these tiles gives the
pad-node interconnect capacitance the block-level ring has never had a number
for (per pad; `OUTP` and `OUTN` are symmetric and measure identically):

| Clamp | Pad-node C (pad plate + via stack + gather bus) | Pad-node R | Clamp C, `ss_125c_2.97v`, operating bias (§9.4) | Total | vs. 2 pF |
|---|---|---|---|---|---|
| 20 fingers (40 µm) | 12.185 fF | 10.4 Ω | 45.03 fF | 57.2 fF | fits (not HBM-sized) |
| 111 fingers (222 µm) | 34.251 fF | 54.7 Ω | 213.14 fF | 247.4 fF (0.247 pF) | **fits, 88 % headroom** |
| 222 fingers (444 µm) | 65.752 fF | 117.6 Ω | 425.94 fF | 491.7 fF (0.492 pF) | **fits, 75 % headroom** |
| 334 fingers (668 µm) | 95.071 fF | 176.0 Ω | 640.0 fF (extrapolated) | 735.1 fF (0.735 pF) | **fits, 63 % headroom** |
| 334 fingers, 4 µm gather bus | 195.627 fF | 21.6 Ω | 640.0 fF (extrapolated) | 835.6 fF (0.836 pF) | **fits, 58 % headroom** |

Two things worth reading off that table rather than skipping:

- **The 20-finger row reproduces §9.3's cell-level 12.185 fF exactly.** The
  same geometry measures the same capacitance placed in a 350 µm ring slot
  beside the straps as it does standing alone — agreement between two runs
  of the same extraction model, and a bounded one. Pad-to-strap *lateral*
  coupling is **unmeasured** in these runs, not measured zero: re-running
  with lateral coupling requested on both pad nets
  (`--critical-net OUTP --critical-net OUTN`,
  `drc_reports/pad_pitch_fit_n{20,334}.parasitics_critical_net.json`, `klt`
  0.3.0) returns `cc_count: 0`, `total_coupling_capacitance_ff: 0.0` and
  identical per-net figures because the `gf180mcu` deck's
  `PARASITICS.metal_sidewalls` table curates no lateral (same-layer)
  coupling coefficient for any metal level — the reports' own `warnings[]`
  record that the pass reports zero for every requested net regardless of
  geometry, and their `metals_without_coefficient` /
  `overlap_pairs_without_coefficient` lists are empty, isolating the
  sidewall table as the one gap. An earlier version of this note explained
  the zero geometrically — the Metal5 pad plate 2.0 µm from the Metal5
  straps, outside the lateral pass's minimum-spacing lookback. That
  explanation is retired (issue #326's operator ruling): the lateral pass
  never ran a geometric test on this deck, so the gap's size proves
  nothing. The vertical (crossover) pass, which this deck does support and
  `klt` computes unconditionally, genuinely found no pad-to-strap term
  (each pad net's `coupled` list is empty). Whether a physical ring has
  pad-to-strap lateral coupling is therefore not settled by these
  artifacts; `design/esd-capacitance-budget.md` §6's coverage limitations
  record the missing coefficients. Upstream has since curated gf180mcu
  sidewall coefficients
  ([klayout-tools#5742](https://github.com/2AMLogic/klayout-tools/issues/5742),
  closed by [PR #6309](https://github.com/2AMLogic/klayout-tools/pull/6309)),
  so a re-run on a newer `klt` would measure it.
- **The wide-bus row closes §9.3's open caveat with a measurement.** §9.3
  said an HBM-sized clamp "would need a somewhat longer/wider Metal1 bus …
  which would add some additional routing capacitance beyond this figure …
  not literally re-measured at every clamp size". It now is: an 8.3× wider
  (4.0 µm) gather bus at the top of the window costs **+100.6 fF** of pad-node
  capacitance and buys an **8.1× lower** gather-bus resistance (176.0 → 21.6 Ω).
  Both endpoints fit the budget with ≥ 58 % headroom, so the bus-width choice
  is an ESD-current-density decision, not a capacitance-budget one. Note the
  0.48 µm default bus is `gf180_tmds_pad_v2`'s own and its 176 Ω is **not** a
  defensible HBM current path — sizing it is part of the clamp design that
  `design/esd-capacitance-budget.md` §2a still flags as literature-bounded,
  not PDK-bounded.

### What this study is not

It draws no CML driver, no driver→pad routing, and no LVS negative control —
it answers a geometric-fit and parasitic-capacitance question, not "is this
the final integrated block". There is therefore **no `klt lvs` signoff for
these tiles and none is claimed**; `check_lvs_signoff.py` correctly sees no
report pair for them. Folding this geometry into `gen_pad_ring_assembly.py`
— where it *does* need an LVS pair — is **#149**, landed once the `klt lvs`
regression documented in the previous section was resolved upstream; see the
`gf180_tmds_pad_ring_assembly` section above for the integrated block's own
DRC/LVS/capacitance evidence.

## `tmds_encoder` — digital block-level place-and-route (issue #84)

The digital partition's block-level layout: `flow/pnr_tmds_encoder.py`
place-and-routes the gate-level netlist issue #82 synthesized
(`flow/tmds_encoder/netlist/tmds_encoder.synth.v`) against the gf180mcu
`gf180mcu_fd_sc_mcu9t5v0` standard-cell library via OpenROAD (floorplan,
tap/endcap, power distribution network, placement, routing, filler), then
merges the routed DEF into a final GDS in-process via the `klayout` PyPI
package's `klayout.db` module. See that module's own docstring for the full
recipe, and `flow/tmds_encoder/records/*.md` for the append-only evidence
record convention (same as `flow/README.md`'s synthesis records).

```
flow/pnr_tmds_encoder.py                driver (OpenROAD P&R + in-process GDS merge)
flow/tmds_encoder/pnr/tmds_encoder.def  routed DEF
flow/gen_pnr_netlist.py                 routed DEF -> post-P&R gate-level netlist
flow/tmds_encoder/netlist/tmds_encoder.synth.v  pre-P&R synthesized netlist (P&R's input)
flow/tmds_encoder/netlist/tmds_encoder.pnr.v    post-P&R netlist (the SPICE reference's input, and itself the
                                         gate-level-verilog compare's reference, issue #869)
layout/gds/tmds_encoder.gds             the merged block-level GDS
layout/gds/tmds_encoder.spice           klt extract's plain (transistor-level) netlist
layout/gds/tmds_encoder.lvs_extracted.spice   klt extract --abstract-cells netlist (LVS side)
layout/gds/tmds_encoder_shorted.gds     the committed GDS plus one Metal4 bridge shorting
                                         ctrl[0]/data[3] -- the layout-side negative control
                                         (issue #146), top cell renamed tmds_encoder_shorted
layout/gds/tmds_encoder_shorted.lvs_extracted.spice   its klt extract --abstract-cells netlist
layout/lvs/tmds_encoder.ref.spice       LVS reference, mechanically derived from the
                                         post-P&R netlist (layout/scripts/gen_tmds_encoder_ref.py)
layout/lvs/tmds_encoder_negctl.ref.spice      the same reference with one deliberate
                                         break -- the reference-side negative control (issue #142)
layout/lvs/tmds_encoder.lvs_request.json      klt lvs request document
layout/lvs/tmds_encoder.lvs_request_negctl.json  reference-side negative-control request document
layout/lvs/tmds_encoder.lvs_request_shorted.json layout-side negative-control request document
layout/lvs/tmds_encoder.lvs_request_gate.json  gate-level-verilog LVS request document -- reads
                                         tmds_encoder.pnr.v directly (issues #190, #869)
layout/scripts/gen_tmds_encoder_ref.py  reference-netlist generator (+ --negative-control)
layout/scripts/gen_tmds_encoder_shorted.py  layout-side negative-control GDS generator (issue #146)
drc_reports/tmds_encoder.drc.{json,txt}       klt drc reports
lvs_reports/tmds_encoder.lvs.{json,txt}       klt lvs reports
lvs_reports/tmds_encoder_negctl.lvs.{json,txt}   reference-side negative-control reports
lvs_reports/tmds_encoder_shorted.lvs.{json,txt}  layout-side negative-control reports
lvs_reports/tmds_encoder_gate.lvs.{json,txt}  gate-level-verilog LVS reports -- the T1 item 11
                                              digital-column power verdict (issue #190)
erc-supply-spec.json                          klt erc supply spec -- the T1 item 11 (structural power
                                              delivery) declared-supply read (issue #188, see below)
erc-tie-spec.known-gap.json                   HISTORICAL: klt erc spec that reproduced klayout-tools#2169 (NOT a signoff spec)
erc-tie-spec.negctl.json                      negative control: the production spec with nwell_vdd_tap pointed at VSS
erc_reports/tmds_encoder.negctl_tie.erc.json  control: 18 erc.missing_tie -- committed negative-control report (issue #337)
erc_reports/tmds_encoder.erc.json             klt erc supply report -- VDD and VSS each one island,
                                              both ties checked, zero findings (issue #206)
erc-supply-spec.pad-ring.json                 klt erc supply spec for the analog pad-ring assembly (issue #207)
erc-supply-spec.pad-ring.negctl-tie.json      negative control spec: substrate tie pointed at signal net OUTP
erc-supply-spec.pad-ring.negctl-vdd-tie.json  negative control spec: Nwell (VDD) tie pointed at signal net OUTP (issue #210)
erc-supply-spec.pad-ring.negctl-short.json    negative control spec: OUTP/OUTN declared as signal nets (for the shorted GDS)
erc_reports/gf180_tmds_pad_ring_assembly.erc.json   positive pad-ring report (cited as 11.analog)
erc_reports/gf180_tmds_pad_ring_assembly.negctl_tie.erc.json   control: erc.missing_tie
erc_reports/gf180_tmds_pad_ring_assembly.negctl_vdd_tie.erc.json   control: erc.missing_tie (Nwell tap)
erc_reports/gf180_tmds_pad_ring_assembly_shorted.negctl_short.erc.json   control: erc.multiply_driven_net
erc_reports/tmds_encoder_tie_known_gap.erc.json   the #2169 reproduction -- evidence of the tool gap,
                                              not evidence about this design
```

Regenerate (requires OpenROAD on `PATH`, run via the pinned `openroad/orfs`
Docker image -- see `flow/README.md`'s "Pinned toolchain" -- plus the
`klayout` PyPI package for the GDS merge step):

```bash
python3 flow/pnr_tmds_encoder.py
klt drc --deck gf180mcu layout/gds/tmds_encoder.gds --format json > layout/drc_reports/tmds_encoder.drc.json
klt extract --deck gf180mcu layout/gds/tmds_encoder.gds --top tmds_encoder \
  --abstract-cells 'gf180mcu_fd_sc_mcu9t5v0__*' -o layout/gds/tmds_encoder.lvs_extracted.spice

# Post-P&R netlist, derived from the committed routed DEF -- no P&R re-run.
python3 flow/gen_pnr_netlist.py

python3 layout/scripts/gen_tmds_encoder_ref.py \
  --netlist flow/tmds_encoder/netlist/tmds_encoder.pnr.v --from-pnr \
  --subckt-headers-from layout/gds/tmds_encoder.lvs_extracted.spice \
  -o layout/lvs/tmds_encoder.ref.spice
python3 layout/scripts/gen_tmds_encoder_ref.py \
  --netlist flow/tmds_encoder/netlist/tmds_encoder.pnr.v --from-pnr --negative-control \
  --subckt-headers-from layout/gds/tmds_encoder.lvs_extracted.spice \
  -o layout/lvs/tmds_encoder_negctl.ref.spice

klt lvs layout/lvs/tmds_encoder.lvs_request.json --format json > layout/lvs_reports/tmds_encoder.lvs.json
klt lvs layout/lvs/tmds_encoder.lvs_request.json --format text > layout/lvs_reports/tmds_encoder.lvs.txt
klt lvs layout/lvs/tmds_encoder.lvs_request_negctl.json --format json > layout/lvs_reports/tmds_encoder_negctl.lvs.json
klt lvs layout/lvs/tmds_encoder.lvs_request_negctl.json --format text > layout/lvs_reports/tmds_encoder_negctl.lvs.txt

# Layout-side negative control (issue #146): a real Metal4 bridge shorting
# ctrl[0]/data[3], derived from the routed DEF's own PINS block, not
# hardcoded (see gen_tmds_encoder_shorted.py's own docstring).
python3 layout/scripts/gen_tmds_encoder_shorted.py \
  --def flow/tmds_encoder/pnr/tmds_encoder.def \
  --gds layout/gds/tmds_encoder.gds \
  -o layout/gds/tmds_encoder_shorted.gds
klt extract --deck gf180mcu layout/gds/tmds_encoder_shorted.gds --top tmds_encoder_shorted \
  --abstract-cells 'gf180mcu_fd_sc_mcu9t5v0__*' -o layout/gds/tmds_encoder_shorted.lvs_extracted.spice
klt lvs layout/lvs/tmds_encoder.lvs_request_shorted.json --format json > layout/lvs_reports/tmds_encoder_shorted.lvs.json
klt lvs layout/lvs/tmds_encoder.lvs_request_shorted.json --format text > layout/lvs_reports/tmds_encoder_shorted.lvs.txt

# T1 item 11 (structural power delivery) supply read -- see the ERC section
# at the end of this tmds_encoder writeup. NOTE: the committed reports were
# produced by a klt build carrying klayout-tools #1968/#2036 (the report
# `provenance` + spec content-hash fields, not yet in PyPI's 0.5.0); a
# klt from source at or after v0.5.0-101-gfe6fe526 reproduces them.
# NOTE (issue #320): --findings-only --omit-antenna-tables drops the
# antenna half of the report. With no --pdk (gf180 is not in klt erc's
# built-in antenna-limit table) nothing antenna-side is graded, so the
# per-gate/per-level antenna tables are all-"unchecked" scaffolding;
# this drops them (gate_count keeps the real count) and marks the
# report antenna_tables_omitted: true. Every verdict, erc_findings and
# the exit code are identical to the full run -- verified at the pinned
# klayout-tools==0.8.0: exit 4 both ways, erc_status clean, and
# erc_coverage.checked byte-identical to both the full run at the pin
# and the committed artifact. Two caveats. (1) At that pin the omit
# flag requires --findings-only, which rewrites coverage.skipped's
# reason from missing_antenna_pdk to findings_only -- the report then
# records that the run opted out, not that gf180 lacks an antenna
# table; a pin that accepts the flag alone restores the aggregated
# reason. (2) The committed artifact predates these flags, so a fresh
# run is NOT byte-identical to it (gates[]/coverage shape differs);
# regenerating -- and re-pinning signoff/manifest.json + signoff.json
# -- is a separate, deliberate decision, not part of this recipe fix.
klt erc layout/gds/tmds_encoder.gds layout/erc-supply-spec.json \
  --findings-only --omit-antenna-tables \
  --format json > layout/erc_reports/tmds_encoder.erc.json
# Negative control (issue #337): the committed erc.missing_tie control
# report -- same flagged recipe as the supply read; expect exit 3 with
# 18 erc.missing_tie findings.
klt erc layout/gds/tmds_encoder.gds layout/erc-tie-spec.negctl.json \
  --findings-only --omit-antenna-tables \
  --format json > layout/erc_reports/tmds_encoder.negctl_tie.erc.json
klt erc layout/gds/tmds_encoder.gds layout/erc-tie-spec.known-gap.json \
  --format json > layout/erc_reports/tmds_encoder_tie_known_gap.erc.json

# T1 item 11 digital column (issue #190): the gate-level-verilog LVS read --
# see the "gate-level-verilog LVS read" section at the end of this
# tmds_encoder writeup for what each verdict means and for the tool-build
# note (a klt carrying klayout-tools#10160, merge cb299d592 -- no PyPI
# release has it. The reference is the unfiltered post-P&R netlist, read
# directly: the interim utility-cell pre-filter is gone, issue #869).
klt lvs layout/lvs/tmds_encoder.lvs_request_gate.json --format json > layout/lvs_reports/tmds_encoder_gate.lvs.json
klt lvs layout/lvs/tmds_encoder.lvs_request_gate.json --format text > layout/lvs_reports/tmds_encoder_gate.lvs.txt
```

> **`klt` 0.3.0 needed the `klayout-tools#1366` fix (upstream PR #1374,
> commit `01c86d1`) before any of the recipe above -- extraction included --
> could be trusted.** Every artifact and report in this section was
> regenerated against a `klt` build carrying that fix, and re-verified
> byte-for-byte against the previously-committed, 0.2.0-produced
> `tmds_encoder.lvs_extracted.spice` before being trusted (issue #146's own
> required "control on the control" step -- see that issue for the exact
> command). **This is no longer a do-not-regenerate warning**: a pre-#1374
> `klt` 0.3.0 mis-bound abstracted-cell pins on this design (26 instances
> with a ground pin bound to the power net, 100 with an output bound to one
> of their own inputs -- neither physically realizable, and neither present
> in the fixed build's output), which is why this section used to tell
> readers not to re-extract under 0.3.0 at all. Filed upstream as
> [klayout-tools#1366](https://github.com/2AMLogic/klayout-tools/issues/1366),
> now closed. If you are re-running this recipe with an older `klt` build,
> re-do that byte-for-byte check yourself before trusting the result --
> `klt --version` should report a build at or after `01c86d1`.

**Scope**: place-and-route only, per issue #84 (issue #100 added
clock-tree synthesis and hold repair to this same driver; issue #115 added a
two-corner timing view and a `repair_timing -setup` pass for the four-stage
(DR-0009) netlist) -- no timing-closure *claim* is made here either way
(issue #83/#110/#115 own static timing analysis). This does not integrate
with the analog pad ring (#86's scope, separate for the analog partition).

**Current signoff status** (regenerated for issue #115's four-stage (DR-0009)
GDS -- superseding the DR-0008 numbers this section used to cite, same
`klt` version, 0.2.0, and deck): **DRC clean** (0 violations -- unchanged
from the DR-0008 GDS; the `mim.space.1` false positives this section used to
report before that, 188 of them, remain absent, consistent with
[klayout-tools#1033](https://github.com/2AMLogic/klayout-tools/issues/1033)
having been addressed upstream) and **LVS match** (`status: match`, 0
mismatches; nets 384/384, pins 25/25), with a negative control that
correctly fails.

**LVS was a disclosed 18-mismatch FAIL until issue #142; here is what
changed.** The mismatches were never a layout defect — they were an
artifact of comparing a *routed* layout against a **pre**-P&R reference
netlist. `gen_tmds_encoder_ref.py` derived the reference from
`tmds_encoder.synth.v`, which by construction contains none of the cells
place-and-route inserts: fill, tap/endcap, CTS buffers, hold-repair delay
cells and inverters, and setup-repair resized gates. Every one of those
showed up as a layout-only cell type with no counterpart.

The fix is to compare against the netlist the layout was actually built
from. `flow/gen_pnr_netlist.py` reads the committed routed DEF — the same
DEF `layout/gds/tmds_encoder.gds` was streamed from — and writes
`tmds_encoder.pnr.v`, the post-P&R gate-level netlist, which does contain
all 1339 instances. `gen_tmds_encoder_ref.py --from-pnr` then derives the
reference from that. No layout, no netlist, and no P&R setting changed;
only which netlist the layout is graded against.

**What this LVS run does and does not prove.** It proves the DEF -> GDS
merge and the extraction preserved connectivity: every one of the 1339
instances and 384 nets in the routed DEF is present, with the same
topology, in the extracted layout. That is not a vacuous check — this exact
step has had two real, found-and-fixed DBU-mismatch defects (below) that
silently dropped via geometry. It does **not** prove that place-and-route
preserved the *synthesized* netlist's intent; that is a different question,
answered separately by the SDF-back-annotated post-route gate-level
re-simulation (`flow/gate_level_sim_tmds_encoder.py`, 3/3 tests pass
against the unmodified RTL bench) and by
`flow/sta_tmds_encoder.py`'s `assert_def_matches_netlist`. Neither question
subsumes the other, and neither is being claimed here as the other.

**Negative controls, two of them** (`layout/README.md`'s "Every LVS signoff
is a pair" invariant, enforced by `layout/scripts/check_lvs_signoff.py`):

- `tmds_encoder_negctl` (issue #142) compares the **unchanged** committed
  layout netlist against a reference with exactly one deliberate fault — the
  `ctrl[0]` top-level input merged into `data[3]` — and correctly reports
  `status: mismatch` with 3 error-severity findings, the first being
  `net.unmatched: CTRL[0]`. This breaks the *reference*, not the layout, so
  it exercises only `klt lvs`'s netlist-vs-netlist comparison — it never
  runs `klt extract --abstract-cells` at all.
- `tmds_encoder_shorted` (issue #146) is the layout-side twin every other
  cell in this repo ships: the committed GDS plus one real Metal4 bridge
  shorting the same `ctrl[0]`/`data[3]` pair, generated by
  `layout/scripts/gen_tmds_encoder_shorted.py`. Unlike `_negctl`, this one
  *does* run `klt extract --abstract-cells` on the modified geometry, so it
  is the control that can catch an extraction-side regression — which is
  exactly what klayout-tools#1366 was, and exactly why this twin could not
  be shipped until that issue was fixed (see the `klt` 0.3.0 note above).
  Extracting the shorted GDS correctly reports `net 'ctrl[0]|data[3]' merges
  2 distinct labels`, and `klt lvs` against the unshorted reference reports
  `status: mismatch` with 2 error-severity findings (`net.merged`,
  `topology`).

`gen_tmds_encoder_shorted.py` derives the bridge geometry from the routed
DEF's own `PINS` block every time it runs, rather than hard-coding
coordinates — and fails loudly (`ShortGeometryError`) if `ctrl[0]`/`data[3]`
have moved, changed layer, stopped being row-aligned, or stopped being
laterally adjacent (a third pin between them), or if the DEF-implied pin
location no longer lands on real drawn metal in the GDS. This is deliberate:
a bridge that silently shorts nothing produces a negative control that
*passes*, which is the failure mode issue #129 is about, applied to this
control's own generator rather than to the tool.

**Both controls are kept, rather than retiring `_negctl` now that
`_shorted` exists.** They test different paths — `_negctl` is the narrower,
extraction-independent check that `klt lvs`'s comparison itself can tell two
netlists apart; `_shorted` is the fuller, drawn-geometry check that the
whole extract-then-compare pipeline can. Keeping both costs one extra
committed report pair and one extra `check_lvs_signoff.py` entry, and buys
back exactly the coverage klayout-tools#1366 showed can silently go missing
from the fuller check alone (a tool that returns a `_shorted` control's own
`status: mismatch` for a spurious reason unrelated to the injected short
would still leave `_negctl` unaffected, since it never re-extracts).

For the record, the 18 mismatches that used to be reported here — 17
standard-cell *types* present in the layout that the pre-P&R reference had
no counterpart for, plus one top-level rollup (17 + 1 = 18). Diffed
directly against the reference netlist's own `.subckt` set, not assumed.
All are now matched, since the post-P&R reference contains them:
  - **13 P&R-inserted utility/clock-tree/timing-repair types** that carry no
    logic or that no netlist instance names --
    `gf180mcu_fd_sc_mcu9t5v0__fill_{1,2,4,8,16,32,64}`, `__filltie`,
    `__endcap`, `__clkbuf_12` and `__clkbuf_16` from clock-tree synthesis,
    `__dlyc_1` and `__clkinv_2` from hold repair. Same root cause as the
    DR-0008 GDS's 12 (see `flow/gen_pnr_netlist.py`'s docstring,
    "Relationship to `tmds_encoder.synth.v`"); the specific CTS/hold-repair
    cells differ because issue
    #115 names an explicit CTS root/tree buffer instead of taking
    TritonCTS's default.
  - **2 hold-repair inverter types** (`__inv_3`, `__inv_4`) — the same
    class as the DR-0008 GDS's `__inv_2`, at the sizes this layout's hold
    repair chose.
  - **2 setup-repair *resized* types** (`__oai21_2`, `__oai31_2`). These are
    the three instances `repair_timing -setup` upsized (`_278_`, `_322_`,
    `_339_`), enumerated by name in issue #115's own STA evidence record.
    The reference netlist derives from the pre-P&R synthesized netlist,
    which names the `_1`-strength originals, so the `_2` variants appear
    here as layout-only types. This is the same disclosed netlist-vs-layout
    difference `flow/sta_tmds_encoder.py`'s `assert_def_matches_netlist`
    accepts and enumerates — a drive-strength change, never a function
    change — surfacing in a second place rather than a new one.

**Two real, upstream DEF->GDS-merge defects were found and fixed while
building this driver** (not worked around) -- a DBU mismatch between
OpenROAD-flow-scripts' bundled gf180 KLayout tech file and this design's own
tech LEF that silently dropped most via-cut geometry, and a second,
related DBU-mismatch corruption when merging the standard-cell GDS library
afterward. See `flow/pnr_tmds_encoder.py`'s "GDS streamout" docstring
section for the full root-cause finding and the klayout-tools issues filed
([#1029](https://github.com/2AMLogic/klayout-tools/issues/1029),
[#1031](https://github.com/2AMLogic/klayout-tools/issues/1031) (superseded),
[#1032](https://github.com/2AMLogic/klayout-tools/issues/1032)).

**PDK-variant sensitivity, explicitly checked, not assumed (issue #127,
DR-0010's amendment):** unlike the analog cells above, this cell's own PDK
resolution goes through `sim/harness/pdk.py` (`flow/pnr_tmds_encoder.py`'s
own docstring, "same PDK-pinning convention as `sim/`"), which has cited
`gf180mcuD` in every `flow/tmds_encoder/records/*.md` evidence record from
the start — this flow was never actually run against `gf180mcuC`, so there
is nothing to flip here (unlike `cml_driver_core`'s `DEFAULT_PDK`). DR-0010's
own survey found the standard-cell library's LEF/liberty (P&R's only
PDK-derived inputs — floorplan, placement, routing, and timing all read
these, not raw PDK geometry) are byte-identical between `gf180mcuC`/
`gf180mcuD`; only the library's `.gds`/`.mag` differ, and only on Metal5,
which standard cells do not route on. Re-running `python3
flow/pnr_tmds_encoder.py` (P&R stage) reproduces a **byte-identical** routed
DEF (`flow/tmds_encoder/pnr/tmds_encoder.def`, diffed directly against the
committed file — zero bytes changed), confirming determinism and
`gf180mcuD`-invariance directly rather than by inference alone. The DRC/LVS
reports above were regenerated against `layout/gds/tmds_encoder.gds`
unchanged (the GDS itself needs no regeneration, since P&R -- its only
variant-sensitive stage -- reproduces byte-identically) under the klt deck
current at the time (0.2.0), reproducing the same DRC-clean / 18-mismatch
LVS status this section documented then. The 18 mismatches were closed by
issue #142 by re-pointing the reference netlist at the post-P&R netlist (see
above); that change touched no layout artifact, so this determinism finding
is unaffected by it. The DEF -> GDS merge step itself (`merge_gds`, above) requires the
pinned `openroad/orfs` Docker image's bundled KLayout tech file
(`/OpenROAD-flow-scripts/flow/platforms/gf180/KLayout/gf180mcu_5LM_1TM_9K_9t.lyt`)
and was not re-run in this pass (the image was not pullable in this
environment) — not needed for this confirmation, since that step reads
ORFS's own bundled, PDK-variant-agnostic tech file plus the (Metal5-free,
byte-identical) standard-cell GDS library, and the DEF it would consume is
itself confirmed unchanged.

### T1 item 11 (structural power delivery): the `klt erc` supply read (issue #188)

The T1 checklist grew an eleventh item on 2026-09-17 (approved as
[klayout-tools#2025](https://github.com/2AMLogic/klayout-tools/issues/2025)
and now written into that repo's
[docs/design-evidence-tiers.md](https://github.com/2AMLogic/klayout-tools/blob/main/docs/design-evidence-tiers.md)):
*Power delivery (structural)* — is the supply actually connected to what it
powers? The evidence is a `klt erc` supply-spec run over the routed GDS,
which this repo previously did not have. `erc-supply-spec.json` is that
spec, and `erc_reports/tmds_encoder.erc.json` is its committed report
against `layout/gds/tmds_encoder.gds` (its `provenance.input.content_hash`
matches the committed GDS byte-for-byte).

**Reading the verdict.** The spec declares `VDD` and `VSS` as
`"kind": "supply"` `nets[]` entries over a Metal1-Metal5 stackup -- every
layer this block's PDN actually routes on, per `flow/tmds_encoder/pnr/pdn.tcl`
(Metal1 follow-pin rails, Metal4/Metal5 straps, `-pins {Metal5}`), so every
strap layer is covered as item 11's digital column requires. Zero findings
*is* the verdict, not an absence of one: `erc.unconnected_net` fires when a
declared net matches **zero** islands (nothing carries that label) **or
more than one** (the rail is split into pieces that never touch), and
`erc.supply_short` fires when two declared supplies resolve to the same
island. The committed report has `erc_finding_count: 0` over 1019 gate
nets — exactly one electrical island per supply, and the two are distinct.
The split-rail case is the no-PDN signature `klayout-tools#2025`'s fleet
survey actually found in 2 of 7 committed digital layouts; this block
does not have it (the survey itself already recorded `VDD 1 / VSS 1` here).

**Well ties (`erc.missing_tie`), closed by issue #206.**
`erc-supply-spec.json` now declares both ties. The earlier omission was
forced by [klayout-tools#2169](https://github.com/2AMLogic/klayout-tools/issues/2169)
(a declared tie collapsed the routed design into one island and reported a
false `erc.supply_short`); the fix, klayout-tools#2186 (merge `62fb705c`),
is an ancestor of the pinned grading build `e8ca621a6961` (`klt
0.5.0+ge8ca621a6961`, KLayout 0.30.12), so no pin move was needed. All runs
below use that build and the committed GDS,
`sha256:cd02b5e30ed676863118389d80828b82502923d2c954f10fd86d281d659abe8d`
(independently re-hashed with `sha256sum`; matches each report's
`provenance.input.content_hash` and the manifest citation).

1. *Historical reproduction re-run, unchanged* (`klt erc layout/gds/tmds_encoder.gds
   layout/erc-tie-spec.known-gap.json --format json`): exit 4, **gate_count
   1019** (was 1), **0 findings, no `erc.supply_short`**. The bug is gone. That
   spec's Contact-only taps are now graded `skipped /
   degenerate_tap_declaration` (both ties), so it is still not a usable
   signoff spec. `erc-tie-spec.known-gap.json` and
   `erc_reports/tmds_encoder_tie_known_gap.erc.json` are retained
   **unchanged as historical, append-only evidence** of the tool gap as
   produced by the earlier build (report spec hash `sha256:14b9ee32...`);
   they say nothing about the current build.
2. *Tap derivation, measured in the committed GDS* (KLayout region
   booleans over the flattened top cell): Comp 22/0 AND Nplus 32/0 inside
   Nwell 21/0 gives 91 merged n-tap regions, with 201 Contact 33/0 shapes
   on them; Comp AND Pplus 31/0 inside LVPWELL 204/0 gives 91 merged p-tap
   regions, again with 201 Contacts. Wrong-polarity overlaps (Nplus Comp in
   LVPWELL, Pplus Comp in Nwell; 553 each) are source/drain diffusion and
   are excluded by the well intersection. Hence `tap_layer: 22/0` with
   `tap_requires: [32/0]` (to VDD) and `[31/0]` (to VSS), both
   `connect_to: Metal1`. The flat text inventory on 21/10 / 204/10 measured
   1248 `VNW` / 1248 `VPW` texts in this pass (the 1292 quoted below is the
   earlier #188-era count); neither number feeds the graded check, which
   reads the tie geometry.
3. *Same-build no-ties vs production-ties* (`klt erc ... --format json`,
   both exit 4, i.e. antenna not checked, no PDK antenna rules): identical
   `gates[]` (1019) and identical `coverage`; **ties add nothing but the two
   `erc.missing_tie` coverage entries**. Committed report
   `erc_reports/tmds_encoder.erc.json`: `erc_finding_count 0` (zero
   `erc.unconnected_net`, `erc.supply_short`, `erc.missing_tie`),
   `erc_status: clean`, `erc.missing_tie:["nwell_vdd_tap"]` and
   `["lvpwell_vss_tap"]` both in `erc_coverage.checked`, `skipped: []`.
4. *Negative control* -- `erc-tie-spec.negctl.json` is the production spec
   with `nwell_vdd_tap.net` changed to `VSS`:
   `klt erc layout/gds/tmds_encoder.gds layout/erc-tie-spec.negctl.json
   --findings-only --omit-antenna-tables --format json` exits 3 with **18
   `erc.missing_tie`** findings ("well/tub tap is not connected to declared
   net 'VSS'", layer `nwell_vdd_tap`). A
   tie pointed at an absent net (`VDD_ABSENT`) likewise gave 18. The tie
   check can fail. The control report is committed --
   `erc_reports/tmds_encoder.negctl_tie.erc.json`, 51 KB (issue #337) --
   and is the first committed ERC report in `findings_only` shape: no
   `gates[]`/antenna table, and `coverage.skipped`'s reason reads
   `findings_only` (the run opted out of the aggregated antenna check,
   which gf180 has no table for anyway -- see the issue-#320 note in the
   regeneration block above). Every other committed report keeps
   `findings_only: false` with per-antenna `missing_antenna_pdk` skips;
   the shape difference is the flag, not a tool regression.

The earlier standing-in evidence (kept for context, no longer load-bearing
for ties) was:

1. **The taps were actually placed.** `flow/pnr_tmds_encoder.py` runs
   `tapcell -distance 100 -tapcell_master gf180mcu_fd_sc_mcu9t5v0__filltie
   -endcap_master gf180mcu_fd_sc_mcu9t5v0__endcap`, and the merged GDS
   contains both `gf180mcu_fd_sc_mcu9t5v0__filltie` and
   `gf180mcu_fd_sc_mcu9t5v0__endcap` cells.
2. **The tap instances' own well-tap pins are in the merged GDS**: 1292
   `VNW` texts on Nwell pin (21/10) and 1292 `VPW` texts on LVPWELL pin
   (204/10) — the filltie instances' well-tap pins, the same evidence shape
   `gf180-drone-fc`'s item-11 claim cites.
3. **The rails took part in the LVS compare**:
   `lvs_reports/tmds_encoder.lvs.json` reports `status: "match"` with
   `VDD`→`VDD` and `VSS`→`VSS` pairs in `net_correspondence` — its SPICE
   reference carries the supply nets, so the rails' connectivity was part
   of that compare rather than absent from it.

**Item 11's digital column was still partial when this ERC section landed
(issue #191), and that pass did not claim otherwise.** The item's own text
additionally requires the LVS report's `power_connectivity.status` to read
`"match"` — a per-instance PG-pin-to-net verdict (`klt lvs` #1964, graded
on `gate-level-verilog` compares) that this block's committed LVS report
does not carry (the field postdates the `klt` 0.2.0-era run that produced
it, and this block LVSes against a SPICE reference, where the verdict is
inapplicable rather than `"unchecked"`). That sub-criterion was the same
class of gap as the digital LVS note item 4 already tracks; it was filed as
its own issue (#190) rather than being tuned away — and it is now landed:
the gate-level-verilog LVS read that supplies the verdict is documented in
the next subsection. The committed ERC report's antenna verdicts are all
`unchecked` (`--pdk` intentionally omitted — gf180 is not in `klt erc`'s
built-in antenna-limit table), which per the item's own text does not
block item 11. Those ungraded antenna tables are additionally *omitted
by flag* from any report the current recipe produces (issue #320):
`--findings-only --omit-antenna-tables` drops the all-`unchecked`
`gates[]` array (`gate_count` keeps the real count) and collapses the
per-gate antenna coverage entries to one aggregate each, so
`antenna_tables_omitted: true` is the marker a reader should see in a
report from the current recipe — the tables are omitted deliberately,
not missing by accident. The committed artifact predates the flag and
still carries the full scaffolding (2.67 MB, ~67% of it all-`unchecked`
antenna tables); regenerating it under the current recipe — measured at
the pinned 0.8.0 as ~44 KB with every graded field identical (exit 4,
`erc_findings`/`erc_status`/`erc_coverage.checked` byte-identical to
the committed report) — re-pins signoff hashes and is a separate,
deliberate decision.

**Tool-version note.** The two committed reports carry
`provenance.klt_version: "0.5.0"` from a klayout-tools source build at
`v0.5.0-101-gfe6fe526` — the first build with the report `provenance` +
spec content-hash fields (#1968/#2036), which PyPI's published `0.5.0`
does not yet have; a klt from source at or after that commit reproduces
both reports verbatim. `gate_count` and every verdict were confirmed
identical under both the installed 0.5.0 binary and the source build.

### T1 item 11 digital column: the gate-level-verilog `klt lvs` read (issue #190)

The ERC supply read above settles item 11's first digital sub-criterion
(production with a power grid — `flow/pnr_tmds_encoder.py`'s `tapcell` +
`pdngen`, evidenced by the `klt erc` islands read). This read settles the
second: the **per-instance PG-pin-to-net verdict** the item's digital column
requires, which `klt lvs` reports as `power_connectivity` and grades only on
`reference.form: "gate-level-verilog"` compares (`klt lvs` #1964/#2003, see
`docs/cli/lvs.md` → "Power/ground connectivity"). Per the upstream contract
a digital power-delivery claim gates on **both** `status` (the
signal-connectivity compare) **and** `power_connectivity.status`, and the
two are reported independently — a `match` on one proves nothing about the
other.

**The committed verdict**
(`lvs_reports/tmds_encoder_gate.lvs.{json,txt}`, request
`layout/lvs/tmds_encoder.lvs_request_gate.json`):

- `status: "match"`, 0 errors. Both `severity: "warning"` findings are
  disclosed, in-report markers, not errors: the `topology.power_only_pruned`
  entry (`side: "both"`) naming the 9 fill/tap/endcap master types the
  compare removed from *each* side — 18 circuits in all (see below) — and
  the `topology.top_level_pins_anchored` entry recording that the 23
  top-level pin names declared on both sides were anchored by name before
  comparing, so two boundary nets of identical topology are not
  interchangeable.
- `power_connectivity.status: "match"` — zero findings — across **all 1339
  instances** (every webbed `klt extract --abstract-cells` instance in the
  committed extraction, fill/tap cells included: `klt lvs` runs the check
  *before* the power-only prune, by design), `power_pins: ["VDD", "VSS"]`,
  `unchecked_expected_pins: []`. That power-pin set is *derived* per run
  (`power_pins_derivation`: rule `declared-by-every-instantiated-master`,
  46 masters — the 37 logic masters plus the 9 fill/tap/endcap ones —
  `corroborated: true`) and comes out as `VDD` and `VSS` only: no signal
  pin was admitted as a supply.

The check is declared in the **absolute** form the upstream docs recommend
for signoff — `options.power_connectivity.expected_nets: {VDD: "VDD", VSS:
"VSS"}` — which upgrades the default cross-instance *consistency* rule (every
same-named supply pin agrees on its net) to a per-instance *absolute* one
(each named pin must reach the named net). This is strictly stronger than
the `power_connectivity: true` form the gf180-drone-fc precedent committed:
a design uniformly miswired the same way satisfies the consistency rule
while violating `expected_nets`, and `unchecked_expected_pins: []`
additionally proves both declared expectations were exercised (a declared
pin no instance actually carried reads identically to "checked and found
correct" without that field).

**The reference side: the committed post-P&R netlist, unfiltered.** The
compare's reference is `flow/tmds_encoder/netlist/tmds_encoder.pnr.v`
itself — the same netlist `gen_tmds_encoder_ref.py --from-pnr` derives the
SPICE reference from — read directly as `reference.form:
"gate-level-verilog"`. It carries all 1339 instances, the 970 P&R-inserted
power-only ones included (72 `endcap`, 19 `filltie`, 879 `fill_*`), each as
an empty-connection line (`<master> <inst> ();`). No derived copy of it is
committed.

Why no pre-filter is needed. OpenROAD's `write_verilog`, as run against a
routed DEF, *emits* the physical-only fillers, unlike `klt
place-and-route`'s own `verilog_path` writer, which skips them. `klt lvs`
prunes a power-only circuit — one whose *library-declared* pins are all
power/ground, decided from the library's own pin order, never by cell name
or by what one instance happens to connect — from **every side that
instantiates it** before the compare, and discloses it as the single
`topology.power_only_pruned` warning above
([klayout-tools#2244](https://github.com/2AMLogic/klayout-tools/issues/2244),
completed by
[#10160](https://github.com/2AMLogic/klayout-tools/issues/10160), PR
#10164, merge `cb299d592`). Before the #10160 half landed the reference
side kept its `fill_*` and `endcap` masters — the 951 instances plus their
8 master types are the 959 errors a `klt` without it reports on this
request (re-measured at the signoff pin `0.10.0` and at the newest PyPI
release `0.10.9`): each reported "circuit could not be matched to a
counterpart", and the signal verdict flipped to `mismatch` on a design
whose two sides are equivalent. The interim workaround — a utility-cell
pre-filter script dropping exactly those 970 lines into a committed
derived copy of the netlist — was removed once the prune covered both sides
(issue #869): every change to the routed netlist needed the copy
regenerated, and a unit test existed only to catch a stale one.

**The layout side is the existing committed extraction** —
`layout/gds/tmds_encoder.lvs_extracted.spice`, the same netlist the
SPICE-reference pair compares. `klt lvs` reads it directly (no re-extract,
the request's `layout.netlist` pre-extracted shape), so this read inherits
that pair's trust in the extraction rather than re-establishing it — and
`check_lvs_signoff.py` picks the new report pair up under its existing
rules intact (`tmds_encoder_gate` is an intact cell: `match` + the .txt
twin must agree; negative controls stay their own entries).

**The check is live, not vacuous.** Serving the same
role a `_shorted` twin serves for the signal compare, the
`power_connectivity` verdict was probed with a deliberately wrong
expectation (swap the two expected_nets in a throwaway copy of the request,
run, discard — repeated when the unfiltered reference became the committed
one): the power half flips to
`power_connectivity.status: "mismatch"` with two `power.unexpected_pin_net`
findings — one per pin — each confirming the pin reaches its actual (and
deliberately-not-expected) net **on all 1339 instances**, while the signal
half stays `"match"` exactly as upstream's independent-verdicts contract
prescribes. The committed report is the clean run of the same request
document — the only parameter that differs from the probe run is the
expected_nets values — which ties the two results together: the `match`
comes from having checked 1339 instances against declared expectations,
not from a check that compared nothing.

**So is the signal half — and the removed filter's guard has a successor.**
Each of the following ran once on a throwaway copy — the committed request
with only its reference path pointed at a seeded copy of the netlist — and
was then discarded (issue #869); none is a committed report:

- *Seeded signal defect.* Swapping one input net between two `nand2_1`
  instances reports `mismatch` (2 `topology` errors, exit 3); deleting one
  `nand2_1` instance reports `mismatch` (4 errors, exit 3).
  `power_connectivity` stays `"match"` in both — the halves are independent
  verdicts in this direction too.
- *A utility-cell line that carries a connection*, which the removed filter
  aborted on rather than drop, is not silently pruned either. Connected to
  a pin the library declares (`fill_2 FILLER_0_145 (.VDD(qm8_s3));`): the
  reference now carries the pin name `VDD`, which drops it from the derived
  power-pin set (`power_pins: ["VSS"]`), so no fill/tap/endcap master is
  pruned and the compare reports `mismatch` (559 errors, exit 3) — while
  the power half discloses the same fact as
  `unchecked_expected_pins: ["VDD"]`. Connected to a pin the library does
  not declare (`.ZN`): refused at conversion, exit 1 ("instantiated with
  connection(s) to pin(s) ['ZN'] that are not in its resolved PDK pin
  list").

The limit that remains is the derivation's own, documented upstream and
closed as not planned
([klayout-tools#10190](https://github.com/2AMLogic/klayout-tools/issues/10190)):
a connectionless *logic* cell whose only non-supply pin dangles on every
signal-bearing master is indistinguishable from a supply-only one, so a
missing cell on that shape would be pruned and report `match`. It does not
reach this netlist — the derived set is `VDD` and `VSS` only — and the
committed report's `power_pins` / `power_pins_derivation` show that
directly: were the limit ever to bite here, the admitted signal pin would
appear in `power_pins`.

**Re-verification.** `klt lvs --check` on the committed gate report passes
in **both** modes under the producing build, run from the repository root
(the reports echo their inputs as repo-root-relative paths,
`scope: "repo"`): cheap mode re-hashes the layout netlist, the reference
netlist and the pin-order source — `environment.layout_sha256`,
`environment.reference_sha256` and
`provenance.pin_order_sources[0].sha256`, all `match` — and full mode
(`--check --rerun`) replays the compare and reports `status: "match"`. Full
mode works because the report carries the `reference_conversion` echo
(`form`, `library`, `pdk`) that `--rerun` reconstructs a
`gate-level-verilog` read from; the pre-#869 report predated that echo and
was verifiable in cheap mode only.

**What this read does not prove.** Exactly what upstream scopes out:
`power_connectivity` is per-instance *pin-to-net*, not rail/grid
*continuity* — a broken rail segment enters the verdict only through the
per-instance pin resolution (`klt power`'s IR-drop/EM analysis and
`klt ring-check` are the tools for the grid questions, and stay outside
item 11 by its own text). The ERC well-tie half is now closed (issue #206, see the ERC
subsection above); the known-gap reproduction is retained as historical
evidence. The SPICE-reference signoff pair
(`tmds_encoder.lvs.json` + its `_negctl`/`_shorted` controls) is also
untouched: this read adds a report, it does not regenerate theirs (their
reference derives from *unfiltered* `tmds_encoder.pnr.v`, unchanged in
this pass).

**Tool-version note.** The committed reports record
`provenance.klt_version: "0.10.11.dev23+gcb299d592246"` with
`klt_git_commit: cb299d592246bc8ea71cb64f503c05ea88eb7642` — the merge of
klayout-tools PR #10164 (issue #10160) — and KLayout 0.30.14. Reproduce
with the `klt_reinstall_spec` the report carries:
`uvx --from git+https://github.com/2AMLogic/klayout-tools@cb299d592246bc8ea71cb64f503c05ea88eb7642 klt`.
Neither the signoff pin `klayout-tools==0.10.0` nor the newest PyPI
release, `0.10.9`, carries #10160: both report `mismatch` on the unfiltered
reference, so neither can produce the committed reports — and the pin is
deliberately not moved for this read (issue #869), in `signoff/` or in CI.
The `power_connectivity` contract itself dates from `e8ca621a`
(`v0.5.0-224`; PyPI's `0.5.0` does not carry the check at all), which the
pre-#869 reports were produced with. `reference.pdk: "gf180mcuD"` in the
request pins the same PDK variant every other flow in this repo resolves
(`sim/harness/pdk.py`'s convention); the report's `provenance.pdk` records
the install it resolved (open_pdks `f6eeac7d`, via search root `~/.ciel`)
and `provenance.pin_order_sources` the hashed 229-cell
`gf180mcu_fd_sc_mcu9t5v0.spice` the power-pin derivation read.

### T1 item 11 (analog): `klt erc` supply read of the pad-ring assembly (issues #207, #210)

Producing build: the pinned grading build, `klt 0.10.0` (KLayout 0.30.14),
since the #851 re-sign-off — the same build produces and reads the ERC
reports, and every other analog report beside them. (Before that the reports
came from `klt 0.7.1.dev524+g2dd587bd4185`, because the then-pinned
`e8ca621a6961` rejected `ties[].well_layer: null`; the undrawn-substrate
form, klayout-tools#2255, is in 0.6.0 and newer.) Reproduce (from the repo
root, so the report's `file`/`spec` paths resolve for `klt signoff`):

```
klt erc layout/gds/gf180_tmds_pad_ring_assembly.gds layout/erc-supply-spec.pad-ring.json \
  --top gf180_tmds_pad_ring_assembly --format json > layout/erc_reports/gf180_tmds_pad_ring_assembly.erc.json   # exit 4 (no findings; antenna not checked)
klt erc layout/gds/gf180_tmds_pad_ring_assembly.gds layout/erc-supply-spec.pad-ring.negctl-tie.json \
  --top gf180_tmds_pad_ring_assembly --format json > layout/erc_reports/gf180_tmds_pad_ring_assembly.negctl_tie.erc.json
klt erc layout/gds/gf180_tmds_pad_ring_assembly.gds layout/erc-supply-spec.pad-ring.negctl-vdd-tie.json \
  --top gf180_tmds_pad_ring_assembly --format json > layout/erc_reports/gf180_tmds_pad_ring_assembly.negctl_vdd_tie.erc.json
klt erc layout/gds/gf180_tmds_pad_ring_assembly_shorted.gds layout/erc-supply-spec.pad-ring.negctl-short.json \
  --top gf180_tmds_pad_ring_assembly_shorted --format json > layout/erc_reports/gf180_tmds_pad_ring_assembly_shorted.negctl_short.erc.json
```

Note: 0.6.0+ rejects unknown spec keys, so the pad-ring specs carry no
`_comment` (the digital `erc-supply-spec.json` does and is read by the pinned
build only; filed upstream as klayout-tools#2822). Rationale lives here.

**`common_native_substrate` (issue #851).** The four pad-ring specs declare
`"common_native_substrate": true`. The 0.10.0 `erc` adds a substrate-path
`erc.supply_short` pass, and it decides that pass only when isolation is
derived from the deck, asserted with `ties[].isolation_boxes`, or declared
this way; otherwise it reports the rule `inapplicable` with reason
`substrate_isolation_undecidable`, and `klt signoff` grades an undecided
question `unmet` — the first #851 regrade read `11.analog` exactly so. The
declaration states what is drawn: gf180mcu has no isolation layer in this
deck, and the block is NMOS in the shared native P-substrate with no
isolated well (`design/cml-driver-sizing.md` §0); the Nwells here are the
VDD-side clamps' cathodes, not isolation. It conflicts with nothing in the
spec (the substrate tie's `well_boxes` is a different field) and changes no
finding.

**History.** Issue #207 produced the first read of the assembly: one finding,
`erc.unconnected_net` on `VDD` (the DVDD strap carried no label and touched no
device), and `11.analog` rendered `unmet` / `supply_not_continuous`. Issue #210
(owner ruling: complete DVDD integration per DR-0011, no exemption, no weakened
assertion) drew the VDD-side clamp and Nwell taps; the numbers below are the
re-read against the new GDS. The #207 report is superseded in this tree, not
edited by hand; it remains in git history. Issue #851 added the distributed
tap rows and re-produced all four reports under the pin.

**Inventory (measured from the GDS, flat single cell).** Routing layers
Poly2 30/0, Metal1-Metal5 (34, 36, 42, 46, 81 /0) and Contact/Via1-Via4
(33, 35, 38, 40, 41 /0) -- the stackup/vias in the spec. Labels: Metal1 34/10
`VSS`x8 `VDD`x8 `OUTP`x2 `OUTN`x2 `TAIL`x2 `IBIAS`x2 `INP` `INN`; Metal5 81/10
`OUTP`, `OUTN`. Straps: DVSS at y 2-6 um and DVDD at y 12-16 um, each x 0-700 um
on Metal3/4/5. Taps: the Comp&Pplus substrate tap (349.5,2)-(350.5,3) at the
pad-pair gap, wired to the DVSS strap; per pad, a row of three Pplus
substrate taps (y 27-29 um) below the VSS-side clamp, one Metal1 bar landed
on the DVSS strap through via1/Metal2/via2; and inside each pad's Nwell a
row of four Comp&Nplus taps (y 40-42 um) above the VDD-side clamp, one bar
landed on the DVDD strap the same way (`gen_pad_ring_assembly.py`,
`TAP_ROW_GAP_UM`). No resistors/caps
on conductor layers (`provenance.devices: []`). Intentionally ungraded: Nplus
32/0 is now a tie layer; Nwell 21/0 is the `nwell_vdd_tap` well layer; Dualgate
55/0, 37/0, 115/5 are reported under `layers_in_stream_without_declaration`.

**Result: 0 findings.** `VDD` and `VSS` each resolve to exactly one island, no
`erc.supply_short` — and since #851 the substrate-path `erc.supply_short.substrate`
is *evaluated* rather than disclosed undecidable — and both
`erc.missing_tie:["nwell_vdd_tap"]` and
`erc.missing_tie:["substrate_vss_tap"]` are in `erc_coverage.checked`
(`skipped: []`, `inapplicable: []`). `provenance.input.content_hash` is
`sha256:375d3fe2...`, the committed GDS. The substrate tie's `well_boxes`
(230,-31)-(470,5) um is a caller assertion covering the driver devices and the
gap tap; a box spanning the whole die is graded degenerate by the tool, so the
substrate cannot honestly be asserted die-wide. That is the coverage boundary:
the tie proves the tap reaches `VSS` inside that region, not that the whole die
substrate is biased — the clamp rows' own taps sit outside the box, which the
report's `well_assertion_coverage` discloses (39 % of the drawn tap area
uncovered, against 22 % before #851 added the rows). DRC's
`comp.tap_distance.*.mv.1`, not this tie, is what bounds those rows.
The `VDD` assertion is unchanged from #207 (still a declared supply); only the
`nwell_vdd_tap` tie was added.

**LVS pairing.** The item-4 LVS report (`status: match`) now carries `VDD`
paired to the reference's `VDD` in `net_correspondence`, so the supply is part
of the compare (not `lvs_supply_unproven`).

**Grade.** `klt signoff` (pinned build): `11.analog` is `met`, regenerated
from the cited evidence (`signoff/signoff.json`, not edited by hand);
`t1_met_count` 7 -> 8. The record also now lists `nwell.space.1` and
`nwell.enclosing.comp.1` among the DRC rules actually checked on the analog
layout (they were skipped while the layout had no Nwell). Since the #851
regrade the citation's `power_delivery` block carries
`substrate_continuity: {checked: true, by_assertion: true}` and
`ties_checked_by_assertion: ["erc.supply_short.substrate"]` — the common-
native-substrate declaration is a caller assertion, named as such in the
verdict of record — where the #210 record had no substrate-path entry at
all.

**Negative controls (separate envelopes, each otherwise as clean as the
positive).** (1) `negctl-tie`: substrate tie net set to declared signal net
`OUTP` on the real GDS -> `erc.missing_tie` ("tap is not connected to declared
net 'OUTP'"), 1 finding. (2) `negctl-vdd-tie` (issue #210): the same for the
Nwell tie -> `erc.missing_tie` on `OUTP`, one per pad's Nwell tap (2
findings); proves the new VDD tie assertion can fail. (3) `negctl-short`: the
shorted assembly GDS (OUTP wired to VSS) with `OUTP`/`OUTN` declared as signal
nets -> `erc.multiply_driven_net` ("'OUTP' and 'VSS' are electrically the same
net"), 1 finding. The shorted GDS is **not** an `erc.supply_short` control
(OUTP is not a supply), and under the *production* spec it raises nothing (the
short joins an undeclared signal to VSS), so the production spec alone does not
detect that short; LVS does. A VDD-to-VSS short control on the layout side was
not drawn: the `negctl-vdd-tie` spec control stands in for "VDD tap removed or
mis-tied", and the `_shorted` LVS control keeps proving LVS distinguishes
connected from disconnected on this reference.

### T1 item 7 prep (issue #371): the extract-only PEX report of the assembly

`layout/pex_reports/gf180_tmds_pad_ring_assembly.pex_extract.json` is the
committed `klt pex --extract-only` report for the #851 re-signed-off assembly
GDS, regenerated under the pinned build, klt `0.10.0` (klayout 0.30.14, PDK
gf180mcuD, deck gf180mcu `09232d1d…`, `released: true`) against the
simulatable schematic DUT
`sim/pex/gf180_tmds_pad_ring_assembly.spice` as `--reference-netlist`
(`--pins IBIAS,INN,INP,OUTN,OUTP,VDD,VSS`). It exits 4 / `status:
"not_checked"` / `measurement.mode: "extract-only"` with empty `delta` and
`testbenches`, exactly as extract-only mode defines. `provenance.input.
content_hash` is `sha256:375d3fe24cd06c91ade10e0048955c99dc36cf448225a86c028c5fd7452d9fc7`
— the same GDS content hash `signoff/manifest.json` cites for items
2-4 and 11 analog — and `reference_netlist_sha256` is
`sha256:581c87aebd4293b488912cd3bd3163c332b17916d5aee00933ed3c872885902e`,
the committed DUT (unchanged by #851: it is the schematic leg). The extracted
`.SUBCKT` header and the DUT's are identical,
`gf180_tmds_pad_ring_assembly IBIAS INN INP OUTN OUTP VDD VSS` — same seven
names in the same order (compare directly; extract-only mode checks neither
the bench instance nor pin order itself). Regenerate from the repo root with
`-o` naming a scratch path: under 0.10.0 `klt pex` writes its own extracted
netlist to `<layout>.spice` by default, which would overwrite the signoff
extraction above and, restricted to the seven `--pins`, drop the promoted
`TAIL` pin it carries. (The report before #851 was produced by klt
`0.9.3.dev2575+g6bd18bbc8637`, which wrote no netlist into the tree.)

**Body bias — every device body lands on a biased net.** The report's
`body_bias` block, verbatim:

```json
{
 "status": "biased",
 "unbiased_device_count": 0,
 "unbiased_nets": [],
 "unbiased_pmos_body_nets": []
}
```

**`extraction.model`** (verbatim from the report; four fields, quoted
exactly):

- capacitance: `net-to-ground for every net's own (non-coupled) area/perimeter, plus net-to-net for the vertical-overlap coupling `coupling` describes below -- a coupled net pair gets a direct capacitor between their two hub nodes, not just capacitors to the deck's ground/substrate net`
- coupling: `vertical overlap (crossover) unconditionally -- where one net's conductor on an adjacent metal level sits directly over another *distinct* net's conductor, that overlap area is charged between the two nets instead of to ground (issue #760) -- plus lateral (same-layer, sidewall) coupling, but only for a net pair naming one of the caller's declared `--critical-net` nets (issue #976): facing-edge length within that layer's own minimum-spacing lookback is charged between the two nets, *additively* (not deducted from either net's substrate fringe term, unlike the vertical case -- a known simplification). Any same-layer pair with neither side named `--critical-net`, and fringe shielding in general, are still not modelled`
- resistance: `single lumped series resistance per net, distributed as a star across that net's device terminals (issue #592) -- not a per-segment, distributed RC ladder, *unless* `--distributed-rc` names this net via `--critical-net` (issue #977, Epic #709 Phase 2b): then the net's terminals are ordered along their approximate physical spread and its total R/C is broken into a chain of per-segment resistors (segment length proportional to inter-terminal distance) with a ground capacitor at each terminal node (proportional to its adjacent segment length/2), instead of one star hub -- still an approximation (terminal position is a device-placement proxy, not true per-segment routing geometry), but a strictly finer-grained one than the single-hub star`
- frequency: `quasi-static -- one frequency-independent R and C per net; no skin effect, no distributed transmission-line behavior`

**`model_mismatch`** against the simulation DUT is `kind: "count_only"`
(`reference_only: []`, `extracted_only: []`): both legs instantiate exactly
`nfet_03v3` / `diode_nd2ps_06v0` / `diode_pd2nw_06v0` — the `model_set`
mismatch the LVS reference produced (reference-only `nfet` vs extracted-only
`nfet_03v3`) is gone — and the remaining difference is instance
multiplicity only (reference 4/2/2 vs extracted 338/40/40), the expected
finger/multiplier decomposition of the drawn layout. #371's requests and
this report are the prep for #230's multi-corner PEX delta; the item-7
citation itself stays with #230 (`signoff/manifest.json` and
`signoff/signoff.json` are unchanged by #371).
