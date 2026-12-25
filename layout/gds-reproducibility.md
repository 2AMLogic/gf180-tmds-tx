# GDS reproducibility: can the committed layout streams be regenerated?

> **Resolved (issue #851, 2026-12-22).** Both stages this record recommends
> landed: the generator pins of §4.3 are recorded for every superseded
> stream in `layout/README.md` → "Reproducing a superseded stream", and the
> CML, final-mux and assembly pairs were regenerated and re-signed off under
> the pinned release `klayout-tools==0.10.0` ("The analog streams are signed
> off under one release"). The committed streams this record compared against
> (`6edcd0c3…`, `070f60f3…`, `8291810613…`, `4221266f2…`) are superseded; the
> findings below are left as written.

Investigation record for issue #720, run 2026-12-16 on `host-fc133512`.
Nothing under `layout/gds/`, `layout/drc_reports/`, `layout/lvs_reports/` or
`signoff/` was modified: every regeneration below was written to a temporary
directory and compared against the tracked files.

**Verdict.** Of the six committed streams, the `gf180_tmds_pad_v2` pair
regenerates exactly under today's tools. The `cml_driver_core` and
`tmds_final_mux` pairs do not: `klt gen`'s primitive geometry, sub-cell
naming and output database unit have all changed since those streams were
produced. The difference is entirely in klayout-tools source — the PDK
revision is not involved — and each pair regenerates exactly under one named
PyPI release (`klayout-tools==0.4.0` for the CML pair, byte-for-byte;
`klayout-tools==0.5.0` for the final mux). No single build reproduces both.

| stream | reference sha256 | under the current `klt` | reproduces under |
| --- | --- | --- | --- |
| `cml_driver_core.gds` | `6edcd0c38b80…1961b` | DIFFERENT, 1450 XOR polygons | `klayout-tools==0.4.0`, byte-identical |
| `cml_driver_core_shorted.gds` | `070f60f31776…bdbc2` | DIFFERENT, 1450 XOR polygons | `klayout-tools==0.4.0`, byte-identical |
| `tmds_final_mux.gds` | `829181061300…1c139` | DIFFERENT, 1736 XOR polygons | `klayout-tools==0.5.0`, LayoutDiff identical |
| `tmds_final_mux_shorted.gds` | `4221266f295d…eb3c4` | DIFFERENT, 1741 XOR polygons | `klayout-tools==0.5.0`, LayoutDiff identical |
| `gf180_tmds_pad_v2.gds` | `a21ae4f198fa…2df34` | LayoutDiff IDENTICAL, 0 XOR | `klayout==0.30.14` (also 0.30.13), no `klt` |
| `gf180_tmds_pad_v2_shorted.gds` | `d0b058e7c901…1bd23` | LayoutDiff IDENTICAL, 0 XOR | `klayout==0.30.14` (also 0.30.13), no `klt` |

"LayoutDiff identical" means KLayout's `LayoutDiff` reports the two streams
equal with default flags (cells, instances, shapes, texts, database unit);
the bytes still differ where a generator re-writes the stream through
`klayout.db`, because the GDS header carries the write time (§3.5).

## 1. Inputs

Build base: `e0a2744397c174bc728f9af02bbbb36bd15e4edb` (`origin/main`,
2026-12-16). Generators and references are the files at that commit. All
six generations were repeated after syncing with `origin/main` at
`1a9c5d65` (same day), whose `a416a12a` refactors the pad drawing helpers
`gen_pad_v2.py` imports: same verdicts and XOR counts as reported below,
the CML pair byte-for-byte.

| role | what ran | identity |
| --- | --- | --- |
| `klt` for the CML and final-mux generators | `klt` on `PATH` | `klt 0.10.6.dev52+ge789374b42b8`, git `e789374b42b8d54e363f1c83c1841348a96c313f`, `is_release: false`, `dirty: false`, expected and bundled engine klayout 0.30.14 on Python 3.13.17 — the PR #717 baseline, available as requested |
| Python with `klayout.db` (pad generator, the mux merge step, the comparisons) | throwaway venv | Python 3.12.3, `klayout` 0.30.14 from PyPI |
| PDK resolved by the `klt` generators | `klt pdk find --pdk gf180mcuD` | `gf180mcuD`, open_pdks `f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7`, install sha256 `307fa030469edc6d1f7b3b8fa42d10dc41d19525bad49cb26a8572bf45fa4918`, synced 2026-12-11 |
| DRC/LVS deck (dry run only, §5.1 and §5.3) | `klt drc --deck gf180mcu` | content hash `sha256:7c0dac6079468624089ff27ed55de0b45b9718653d7798c26fff1833df1f848c`, unreleased |

History of the six reference files, from this repository's git log: the CML
pair was first committed in `93ce81d2` (2026-08-14) and last rewritten in
`5e125e12` (2026-08-19, PR #133); the final-mux pair in `8578f8b3`
(2026-09-10); the pad pair in `41719dac` and `9b6a5f78` (2026-11-24). Each
reference re-hashes to the `layout_sha256` / `input.content_hash` its
committed DRC and LVS reports record, so the streams compared here are the
ones the evidence was graded against.

## 2. Commands

### 2.1 Regeneration

`$TMP` is the temporary directory; `python` is the venv interpreter above;
`klt` is the baseline build. Run from `layout/`, one process at a time:

```bash
python scripts/gen_cml_driver_core.py -o "$TMP/regen/cml_driver_core.gds" --pdk gf180mcuD
python scripts/gen_cml_driver_core.py -o "$TMP/regen/cml_driver_core_shorted.gds" --pdk gf180mcuD --shorted
python scripts/gen_tmds_final_mux.py -o "$TMP/regen/tmds_final_mux.gds" --pdk gf180mcuD
python scripts/gen_tmds_final_mux.py -o "$TMP/regen/tmds_final_mux_shorted.gds" --pdk gf180mcuD --shorted
python scripts/gen_pad_v2.py -o "$TMP/regen/gf180_tmds_pad_v2.gds"
python scripts/gen_pad_v2.py -o "$TMP/regen/gf180_tmds_pad_v2_shorted.gds" --shorted
```

All six exited 0 with an empty stderr. The pad generator takes no `--pdk`:
it draws with `klayout.db` from the layer table in
`layout/scripts/gf180_layers.py` and the pad helpers in
`layout/scripts/pad_ring_cells.py`.

### 2.2 Comparison

Three comparisons per stream, all run to completion:

```bash
klt diff layout/gds/<cell>.gds "$TMP/regen/<cell>.gds" --format json --max-items 1000
klt diff --flattened layout/gds/<cell>.gds "$TMP/regen/<cell>.gds" --format json
python compare.py layout/gds/<cell>.gds "$TMP/regen/<cell>.gds"     # Appendix A
```

`klt diff` is KLayout `LayoutDiff` plus per-item detail (cells, instances,
shapes and texts on each side); `compare.py` calls `db.LayoutDiff` directly
(default flags plus `Verbose`, exact coordinates) and computes the
flattened XOR, the hierarchy and the text differences independently. Where
both apply they agree on every count reported below. XOR figures are
merged-polygon counts of the flattened top cell over the union of the
layer/datatype pairs drawn on either side.

`klt diff` exit 3 ("layouts differ") was the documented outcome for the four
non-reproducing streams, not a failure. The one comparison that could not be
run as asked is `klt diff --flattened` on the final-mux pair, which omits the
XOR when the two database units differ (§6, gap 1); `compare.py` covers it.

## 3. Results

### 3.1 `cml_driver_core` pair

| | reference | regenerated |
| --- | --- | --- |
| sha256, intact | `6edcd0c38b80c5ffbe0c31872b5218a09ae3cbb13a1b66159c12204164e1961b` | `68de358ec3722b58f318aa7c92db51796b71d705b8c9977d69626158523e5533` |
| sha256, shorted | `070f60f31776bc915e5e25779c391056c7c29efd62d37cc3f8b2302e84ebdbc2` | `2528b00987b061dae60ccf7887c39d38d5a4d41c8eb23c119c8dac48577bea25` |
| database unit | 0.001 µm | 0.001 µm |
| cells | 9 | 9 |
| bbox, intact (µm) | −3.15, 0 … 234.64, 14.01 | −3.15, −1.23 … 278.92, 16.38 |
| bbox, shorted (µm) | −3.15, 0 … 235.29, 19.07 | −3.15, −1.23 … 279.57, 21.53 |

KLayout `LayoutDiff`: **DIFFERENT** for both variants. Items reported, intact
variant (shorted differs only where noted): 2 layers in the regenerated
stream only, 4 cells in the reference only and 4 in the regenerated only,
7 instances on each side, 5 paths on each side (6 shorted), 2 boxes on each
side, 9 texts on each side.

Hierarchy. The reference instantiates `mos_array`, `mos_array$1`,
`mos_array$2`, `mos_array$3` under the four `*__*_unit` wrapper cells; the
regenerated stream instantiates `mt_unit__core`, `mb_unit__core`,
`m1_unit__core`, `m2_unit__core` instead. The top cell keeps its four
wrapper instances but moves three of them: `m1__m1_unit` and `m2__m2_unit`
from x = 189.42 µm to x = 222.44 µm, and `m2__m2_unit` and `mb__mb_unit`
from y = 9.46 µm to y = 10.69 µm. `mt__mt_unit` stays at the origin.

Texts. Both sides carry the same nine labels on 34/10 (`IBIAS` ×2, `INN`,
`INP`, `OUTN`, `OUTP`, `TAIL` ×2, `VSS`); all nine sit at different
positions, for example `OUTN` at (234.43, 12.89) → (277.69, 14.12) and
`TAIL` at (186.92, 1.82) → (219.43, 1.82).

Flattened polygon XOR, identical per-layer counts for both variants:

| layer | reference polygons | regenerated polygons | XOR polygons | XOR area (µm²) |
| --- | --- | --- | --- | --- |
| 22/0 | 4 | 48 | 49 | 325.7588 |
| 30/0 | 4 | 4 | 239 | 651.742 |
| 31/0 | 0 | 44 | 44 | 24.0944 |
| 32/0 | 0 | 4 | 4 | 851.4 |
| 33/0 | 346 | 390 | 714 | 30.3424 |
| 34/0 | 7 (6 shorted) | 51 (50 shorted) | 400 | 686.4788 (852.6338 shorted) |
| 34/10 | texts only | texts only | 0 | 0 |
| **total** | | | **1450** | 2569.8164 (2735.9714 shorted) |

### 3.2 `tmds_final_mux` pair

| | reference | regenerated |
| --- | --- | --- |
| sha256, intact | `829181061300af920005617d961c7a36dbf74acab2c976a0fdfcd987ea71c139` | `c896419b5ddb9330e476beac3329df9ba64c1a007b4a3105a290c69a6598ee53` |
| sha256, shorted | `4221266f295d900e6040d9d51015a5542f25d6abd64fccf0a34729d89caeb3c4` | `edb18c111abfad8d8b448192a41371131c8c04b180080c202590af517201f5c9` |
| database unit | **0.0005 µm** | **0.001 µm** |
| cells | 25 | 25 |
| bbox, intact (µm) | −20.2, 0 … 250.2, 138.76 | −20.2, 0 … 250.2, 139.2 |
| bbox, shorted (µm) | −25.2, 0 … 250.2, 138.76 | −25.2, 0 … 250.2, 139.2 |

KLayout `LayoutDiff`: **DIFFERENT** for both variants, and the first item
it reports is the database unit. Then (intact / shorted): 12 cells in the
reference only (`mos_array`, `mos_array$1…$7`, `res_array`,
`res_array$1…$3`) and 12 in the regenerated only (`<block>_unit__core` for
the eight MOS and four resistor blocks); 24 instances on each side — the 12
top-level block placements plus each wrapper's one primitive instance; 17
(18) paths and 18 (24) reference boxes against 17 (18) paths and 14 (20)
regenerated boxes; 15 (16) texts on each side.

Hierarchy. The wrapper cells keep their names; every one of the 12
top-level placements moves, by +0.77 µm in x and +1.23 µm in y for the
MOS blocks and +0.22 µm in y for the resistor blocks (for example `mb`
from (0.25, 28.92) to (1.02, 30.15) µm).

Texts. Same label multiset on both sides (`CLKN`, `CLKP`, `D0N`, `D0P`,
`D1N`, `D1P`, `OUTN`, `OUTP`, `SA`, `SB`, `TAIL`, `TOP`, `VDD`, `VSS` on
34/10 and `IBIAS` on 36/10, plus `VSS` on 36/10 in the shorted twin); every
position differs, by 0.24 µm (`VDD`) to 1.45 µm (`CLKN`).

Flattened polygon XOR on the 0.0005 µm common grid (intact; shorted where
different):

| layer | reference polygons | regenerated polygons | XOR polygons | XOR area (µm²) |
| --- | --- | --- | --- | --- |
| 22/0 | 8 | 92 | 92 | 1538.2864 |
| 30/0 | 12 | 12 | 12 | 1396.0532 |
| 31/0 | 4 | 88 | 88 | 75.4924 |
| 32/0 | 8 | 8 | 8 | 1539.4688 |
| 33/0 | 682 | 766 | 1440 | 70.0832 |
| 34/0 | 18 | 102 | 75 | 1815.1076 |
| 34/10 | texts only | texts only | 0 | 0 |
| 35/0 | 4 (6) | 4 (6) | 7 (10) | 0.532 (0.7856) |
| 36/0 | 1 (2) | 1 (2) | 6 (8) | 59.5266 (106.2252) |
| 36/10 | texts only | texts only | 0 | 0 |
| 49/0 | 4 | 4 | 4 | 29.67 |
| 110/5 | 4 | 4 | 4 | 29.494 |
| **total** | | | **1736 (1741)** | 6553.7142 (6600.6664) |

### 3.3 `gf180_tmds_pad_v2` pair

| | reference | regenerated |
| --- | --- | --- |
| sha256, intact | `a21ae4f198fa4423fa7a42e6908da7aa628e9829828f9ddd3e4cc220f8d2df34` | `81d55a55fceadbc81674dabaacc12927d487b296a60cddccb8472255a573e524` |
| sha256, shorted | `d0b058e7c901fdbcc709a9e3ebd0f0e389396381112623921f6d4315a761bd23` | `37aeffee326a0c621d108b74ca9b8962cf503215b1e636a7681fe53f05195eb1` |
| database unit | 0.001 µm | 0.001 µm |
| cells | 1 | 1 |
| bbox (µm) | −0.4, −12 … 65.4, 13 | −0.4, −12 … 65.4, 13 |

KLayout `LayoutDiff`: **IDENTICAL** for both variants — no differing cell,
instance, shape or text. `klt diff` reports `equivalent` in both modes with
equal canonical hashes. The XOR is 0 on all 18 layer/datatype pairs in the
union (22/0, 31/0, 32/0, 33/0, 34/0, 34/10, 35/0, 36/0, 37/0, 38/0, 40/0,
41/0, 42/0, 46/0, 55/0, 81/0, 81/10, 115/5) and the five labels match.

The sha256 values differ because `Layout.write` stamps the GDS header:
exactly 20 bytes differ, all in the timestamp fields of the library and
structure header records. The same result was obtained with Python 3.13.17
and klayout 0.30.14, and with Python 3.12.3 and klayout 0.30.13 (the engine
the pad's committed reports record).

### 3.4 Does this reproduce the PR #717 observation?

Yes, exactly, for both CML variants: XOR counts `22/0` = 49, `30/0` = 239,
`33/0` = 714 and `34/0` = 400; layers `31/0` and `32/0` present only in the
regenerated streams; `*_unit__core` cells against the reference's
`mos_array` and `mos_array$1…$3`. The regenerated files also carry the same
sha256 values PR #717 reported (`68de358ec372…`, `2528b00987b06…`).

### 3.5 Are two runs of one build the same?

| generator | two consecutive runs | why |
| --- | --- | --- |
| CML core (`klt gen-compose` writes the stream) | byte-identical | `klt`'s GDS writer does not stamp the header |
| final mux (generator re-writes through `klayout.db` to merge pass 2) | bytes differ, geometry identical | `Layout.write` stamps the header |
| pad (generator writes through `klayout.db`) | bytes differ, geometry identical | same |

So a sha256 comparison is a valid gate only for streams `klt` writes itself;
for the other two a geometry comparison is required, and the reference
sha256 pins the artifact rather than a reproducible byte sequence.

### 3.6 Database units

The CML and pad pairs are at 0.001 µm on both sides, so integers compare
directly. The final-mux reference is at 0.0005 µm: it was produced after
klayout-tools began deriving the output dbu from the gf180mcu tech LEF
(`DATABASE MICRONS 2000`, commit `8b8c51466622`), and current builds write
0.001 µm again. `LayoutDiff` and `klt diff` therefore report the database
unit as the first difference, and `klt diff --flattened` declines to XOR.

`compare.py` compares every pair on the finer of the two database units.
Each side is converted to microns with its own dbu and re-sampled onto that
grid, which is exact because 1 nm is an integer multiple of 0.5 nm (the
script stops if it is not). The mux figures in §3.2 are on the 0.0005 µm
grid; XOR areas are reported in µm².

## 4. Where the difference comes from

### 4.1 The unit cells moved first

Comparing each tracked primitive cell with the regenerated one it became,
at a common origin:

| cell | tracked bbox (µm) | regenerated bbox (µm) | layers tracked → regenerated |
| --- | --- | --- | --- |
| CML `mos_array` (MT, 200 fingers) | 0, 0 … 184.42, 4.46 | −1.02, −1.23 … 217.44, 5.69 | 22/0, 30/0, 33/0, 34/0 → adds 31/0, 32/0; Comp 1 → 25 shapes |
| CML `mos_array$2` (M1, 64 fingers) | 0, 0 … 45.22, 4.46 | −1.02, −1.23 … 56.48, 5.69 | same pattern |
| mux `mos_array` (MU0P, 64 fingers) | −0.25, 0 … 55.71, 4.46 | −1.02, −1.23 … 56.48, 5.69 | adds 31/0; poly identical |
| mux `res_array` (RLP) | 0, 0 … 6.74, 20.0 | 0, −0.22 … 6.94, 20.22 | all six layers move |

`klt gen-compose` then places and routes around the changed port
positions, which is why the top-cell routing and every label move too. The
CML top cell's own shapes differ only on 34/0 (5 XOR polygons, 76.9 µm²);
the mux top cell's own shapes differ on 34/0, 35/0 and 36/0.

### 4.2 Which klayout-tools commits

`git bisect --first-parent` over klayout-tools main, each step installing
`klayout-tools @ git+https://github.com/2AMLogic/klayout-tools@<sha>` with
the engine the committed reports record, then regenerating and comparing
(method in Appendix B). The current PDK revision was used throughout, so a
reproduction under an older build also shows the PDK is not the cause.

| first-parent commit | date (UTC) | change | effect on the committed streams |
| --- | --- | --- | --- |
| `8b8c51466622a6b155ccfb9fb0bcb789c9c330e0` | 2026-09-06 | #1512: output dbu from the PDK tech LEF | CML pair: geometry unchanged, stream differs (dbu 0.0005) |
| `a4fe4edebe0918e1de81ef9b09cf47441b57b3c7` | 2026-09-09 | #1577: `mos_array` unit-device signoff-DRC fix (source/drain implant, gate-pad clearance, gate endcap, contact-to-gate spacing) | CML pair: geometry changes (1349 / 1348 XOR polygons) |
| `0130b8401a230df4ba85902574daaf9bc15bd6ab` | 2026-10-16 | PR #3504 (issue-3000): `res_array` SAB clear of contacts and poly body | mux pair: 40 / 42 XOR polygons |
| `516800bfab3e52608ef2dfab74a5595fb2e5acc3` | 2026-10-17 | PR #3675 (issue-3648): tap pads on ring-less `mos_array` / `diff_pair` | mux pair: 1736 / 1741 XOR polygons |
| between `69b0bf9540c3` (2026-10-20) and `01f9a0cc30e3` (2026-10-28), not bisected | — | primitive sub-cells renamed to `<unit>__core` (report field `subcell_naming_scheme: core-suffix-v1`) | hierarchy only |
| between `4b6027a0f5db` (2026-11-13) and `e789374b42b8` (2026-12-16), not bisected | — | output dbu back to 0.001 µm | stream only |

The final mux was produced between the second and third of these, which is
why its reference carries the post-#1577 MOS geometry on the pre-#3504
resistor geometry, and why the CML reference, three weeks older, carries
the pre-#1577 MOS geometry.

### 4.3 Proven regeneration builds

| pair | build | engine | result |
| --- | --- | --- | --- |
| CML core | PyPI `klayout-tools==0.4.0` (git `34548dc1353c`, tag `v0.4.0`) | `klayout==0.30.10` | both variants byte-identical to the tracked files; `LayoutDiff` IDENTICAL, 0 XOR, hierarchy and texts equal |
| final mux | PyPI `klayout-tools==0.5.0` (git `6bf5610939a0`, tag `v0.5.0`) | `klayout==0.30.12` | `LayoutDiff` IDENTICAL, 0 XOR, hierarchy and texts equal; bytes differ by the header timestamp |
| pad | `klayout==0.30.14` (also 0.30.13) | — | `LayoutDiff` IDENTICAL, 0 XOR |

```bash
uv venv "$TMP/venv-cml" --python 3.12
uv pip install --python "$TMP/venv-cml/bin/python" klayout-tools==0.4.0 klayout==0.30.10
"$TMP/venv-cml/bin/python" layout/scripts/gen_cml_driver_core.py \
  -o "$TMP/pin/cml_driver_core.gds" --pdk gf180mcuD --klt "$TMP/venv-cml/bin/klt"
"$TMP/venv-cml/bin/python" layout/scripts/gen_cml_driver_core.py \
  -o "$TMP/pin/cml_driver_core_shorted.gds" --pdk gf180mcuD --shorted --klt "$TMP/venv-cml/bin/klt"
```

The mux is the same with `klayout-tools==0.5.0 klayout==0.30.12` and
`layout/scripts/gen_tmds_final_mux.py`. `klt deck resolve` maps the deck
hash in the committed CML and mux reports (`sha256:79e71a1e…`) to release
`v0.4.0`, consistent with the 0.4.0 CML pin.

The CML pair is stable across a window, not one commit: every first-parent
commit the bisect tested from `ffcb5005f` (2026-08-11) to `72bfc7646`
(2026-09-05) reproduced it byte-for-byte. The two builds cannot be merged
into one pin: `klayout-tools==0.4.0` cannot route the final mux from the
committed generator (`RuntimeError: metal1: unrouted nets ['OUTP', 'OUTN',
'TAIL', 'VSS']`), and `klayout-tools==0.5.0` does not reproduce the CML
geometry. Two earlier builds, `5846fcf727af` (2026-08-04, the
`gate_contact` merge) and `49b326dc0` (2026-08-08), cannot generate the CML
pair either (`RuntimeError: unrouted nets: ['IBIAS', 'IBIAS']`, plus
`'OUTP'` in the shorted variant), so the CML reference cannot predate the
router changes of August 2026; its exact build was never recorded.

## 5. Recommendation

**Do both, in two stages.** First record the proven regeneration builds so
every committed stream can be regenerated today; then decide, as its own
proposal, whether to re-sign-off the CML and mux pairs under a current
release. The choice between "pin", "re-sign-off" and "both" is the
operator's; what follows is what the evidence supports.

### 5.1 What the evidence supports

- The pad pair is reproducible as committed. No action.
- The CML and mux drift is tool drift, fully explained by named upstream
  commits and reproduced exactly by named releases. A historical pin is
  therefore *proven*, not hypothetical: it meets the bar this issue set
  (hierarchy and text match, empty XOR for both CML variants) and goes
  further, since the CML pair is byte-identical.
- A pin must be two pins, one per pair, because no build reproduces both.
- Pinning alone has a cost the geometry makes plain: the tracked
  `cml_driver_core.gds` draws nothing on 31/0 or 32/0, so its unit
  transistors carry no implant shapes, and `gen_pad_ring_assembly.py`
  imports that stream into the block-level assembly that four T1 analog
  citations grade. The upstream fix (#1577) describes the earlier default
  as violating gf180mcu signoff-DRC rules including DF.12 implant
  coverage. That is klayout-tools' finding, cited rather than re-run here,
  and it is a reason the CML evidence should not stay pinned forever.
- All six regenerated **standalone** streams were DRC-clean under the §1
  deck. LVS matched the three intact cells and reported the expected
  mismatch for each shorted control.
- Both pad-ring assemblies built from the regenerated CML core failed DRC
  under the same deck. Stage 2 must resolve the assembly violations before
  refreshing the four T1 analog citations (§5.3).

### 5.2 Stage 1 — record the regeneration builds (no evidence changes)

State in `layout/README.md`, next to each "Regenerate and re-run signoff"
recipe, the build that reproduces the committed pair: the three rows of
§4.3. This makes the "generator-tool-backed, reproducible script committed
alongside its output" property true again without touching a GDS, a report
or a signoff reference. The `cml_driver_core` toolchain note should also
replace "a `klt` built from a post-`v0.2.0` checkout" with the exact
release, since "post-`v0.2.0`" now includes every build that does not
reproduce the cell.

### 5.3 Stage 2 — re-sign-off under a named current release

A later proposal that re-signs off should name a klayout-tools *release*
(never a dev build, for the reason `signoff/README.md` already gives), its
klayout engine and the PDK revision, and should expect to cover:

- Layouts: `layout/gds/cml_driver_core{,_shorted}.gds` and
  `layout/gds/tmds_final_mux{,_shorted}.gds`. The pad pair needs nothing.
- CML pair reports: `layout/drc_reports/cml_driver_core{,_shorted}.drc.{json,txt}`
  and `.extract.json`, `layout/gds/cml_driver_core{,_shorted}.spice`,
  `layout/lvs_reports/cml_driver_core{,_shorted}.lvs.{json,txt}`; the
  derived `layout/sim/cml_driver_core_dut.spice` (lint step 4 fails if it
  is not regenerated) and a new post-layout eye record, because
  `sim/cml-driver-eye/records/20260815-072956-34e5253.md` cites the
  current DUT.
- Both `layout/gds/gf180_tmds_pad_ring_assembly{,_shorted}.gds` import
  the intact CML core. Rebuild both assemblies and rerun DRC, LVS, extract,
  parasitics and ERC as applicable, then regenerate the assembly DUT
  fragment and its post-layout records. Once assembly DRC passes and LVS
  reproduces the intact match and shorted mismatch, update the assembly
  GDS hash `136ec1a3…` and evidence references for `2.analog`, `3.analog`,
  `4.analog` and `11.analog` in `signoff/manifest.json`. Regrade
  `signoff/signoff.json` with the pinned grading build in the same change.
- Mux pair reports: `layout/drc_reports/tmds_final_mux*.{drc,extract}.{json,txt}`,
  `layout/gds/tmds_final_mux{,_shorted}.spice`,
  `layout/lvs_reports/tmds_final_mux*.lvs.{json,txt}` and
  `layout/sim/tmds_final_mux_dut.spice`. The simulation input
  `layout/gds/tmds_final_mux_pdk.spice` and its report
  `layout/drc_reports/tmds_final_mux_pdk.extract.json` (issue #842) are a
  PDK-bound extraction of the same GDS and go with them, as does the
  composite `layout/sim/tmds_output_stage_dut.spice` that inlines the DUT.
- Preserving the superseded evidence: the old reports stay in git history
  and are never edited; records are append-only.
- `python3 layout/scripts/check_lvs_signoff.py` (lint step 6) stays green.

For the assembly dry run, `gen_pad_ring_assembly.py` read
`--driver-gds "$TMP/regen/cml_driver_core.gds"` from §2.1 for both variants.
Its own `--shorted` option adds the OUTP-to-VSS bridge. With the §1 build,
`klt drc --deck gf180mcu` exited 3 on all four assembly inputs below.

| Assembly input | `comp.tap_distance.nwell.mv.1` | `comp.tap_distance.psub.mv.1` | `comp.coverage.1` | Total |
| --- | ---: | ---: | ---: | ---: |
| Committed GDS, each variant | 30 | 40 | 4 | 74 |
| Rebuilt GDS, each variant | 30 | 40 | 0 | 70 |

All 70 tap-distance markers have the same rules and polygons in the
committed and rebuilt GDS for each variant. Scratch LVS matched the intact
assembly. Each shorted control reproduced the errors in its committed LVS
report when checked against its reference netlist.

| control | status | errors (committed) | errors (dry run) |
| --- | --- | --- | --- |
| `cml_driver_core_shorted` | `mismatch` | 1 × `net.merged` (`OUTP` into `VSS`), 1 × `device.unmatched` (nfet) | same |
| `tmds_final_mux_shorted` | `mismatch` | 1 × `net.merged` (`OUTP`), 3 × `device.unmatched` (`U0P`, `U1P`, `LP`) | same |
| `gf180_tmds_pad_v2_shorted` | `mismatch` | 1 × `device.unmatched` (`diode_nd2ps_06v0`), 3 × `net.unmatched` (layout `PAD\|VSS`, reference `PAD`, `VSS`) | same |
| `gf180_tmds_pad_ring_assembly_shorted` | `mismatch` | 3 × `device.unmatched`, 2 × `net.merged`, 1 × `net.split` | same |

Warnings stay warnings-only: one `device.body_unverified` and two
`topology` notes for the CML and mux cells (the dry run's mux adds one
`device.geometry_not_compared`), three `topology` notes for the pad and two
`topology` notes for the assembly.

### 5.4 If a CI regeneration check is wanted

Each job regenerates its intact and shorted streams with the inputs below.

| item | CML pair | final-mux pair | pad pair |
| --- | --- | --- | --- |
| generator tool build | `klayout-tools==0.4.0` | `klayout-tools==0.5.0` | Python pad generator |
| generator engine | `klayout==0.30.10` | `klayout==0.30.12` | `klayout==0.30.14` |
| PDK revision | `gf180mcuD` @ open_pdks `f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7` | same | none |
| reference pair | `6edcd0c3…1961b`, `070f60f3…bdbc2` | `8291810613…1c139`, `4221266f2…eb3c4` | `a21ae4f1…2df34`, `d0b058e7…1bd23` |

Use a separate comparator environment for all three jobs. Pin `klt` to
`0.10.6.dev52+ge789374b42b8` (full git SHA in §1) and its engine to
`klayout==0.30.14`. The 0.4.0 and 0.5.0 generator CLIs both reject
`klt diff` with exit 2 (`invalid choice: 'diff'`), and the pad generator
environment installs only the Python binding.

Set `KLT_COMPARE` to the comparator's `bin/klt`. For each variant, require
`"$KLT_COMPARE" diff "$reference" "$regenerated" --format json` to exit 0
and report `equivalent`. All six §4.3 outputs passed against the tracked
references. This comparison tolerates GDS header timestamps while checking
hierarchy, shapes and texts. The CML job can also require byte equality.
Provision the listed PDK revision for the CML and mux jobs. The existing
`signoff` job grades committed records. If Stage 2 establishes new references,
use the generation and comparison builds verified against those references.

## 6. Tooling gaps

1. **`klt diff --flattened` does not normalise database units.** With
   streams at 0.001 µm and 0.0005 µm it reports `xor_polygon_count: null`,
   a differing bbox and differing labels even when the micron geometry is
   identical, because bbox and label coordinates are compared as raw
   integers. Reproduced with two 3-box, 1-label streams. Filed as
   [klayout-tools#9949](https://github.com/2AMLogic/klayout-tools/issues/9949).
   This is why §3.2's XOR comes from
   `compare.py`.
2. **`LayoutDiff` callback arguments depend on the Python handler signature.**
   With `klayout==0.30.14` and two unequal boxes, assigning
   `def callback(box, prop_id)` to `on_box_in_a_only` delivered the
   reference box and property ID 0. The same event called Appendix A's
   `def fire(*_args)` with zero arguments. The collector counts events by
   kind. `klt diff --format json` supplied the per-item lists in §3.
3. **`klt deck resolve` only knows released decks.** The pad reports' deck
   hash (`sha256:778e9a4e…`) and the current one (`sha256:7c0dac60…`) come
   from unreleased builds and do not resolve.
4. Already filed and closed upstream, and the relevant background for §4:
   klayout-tools#5627 and #5808 (the inner-cell rename and the naming
   scheme becoming queryable), #5721 (the 0.0005 µm output dbu against the
   gf180mcu native runset), #5729 (the hierarchy-insensitive diff mode).

## Appendix A — `compare.py`

The comparison script of §2.2, verbatim (sha256
`d7e1f444400f9d7ce1fa58372beedcd70de5ff904d54211a0d2d5df4ba9b87d3`). It
needs a Python with `klayout`.

```python
#!/usr/bin/env python3
"""Compare a regenerated GDS stream against its committed reference (#720).

    compare.py REFERENCE.gds REGENERATED.gds

Prints one JSON object: the SHA-256 of both files, the KLayout `LayoutDiff`
verdict (default flags + `Verbose`, exact coordinates) with every item it
reported bucketed by kind, the hierarchy (cells, per-cell instances) and text
differences, and the flattened per-layer polygon XOR over the union of
layer/datatype pairs.

Database units: both streams are compared in the finer of their two database
units. Each side's geometry is converted to microns with its own dbu and
re-sampled onto that common grid, which is exact because the coarser dbu is
an integer multiple of the finer one (the script stops otherwise). XOR counts
are merged-polygon counts, as in PR #717.
"""
import hashlib
import json
import sys
from collections import Counter

import klayout.db as db

# `Verbose` makes LayoutDiff report every differing item individually instead
# of only begin/end markers, so the per-callback counts are item counts.
LAYOUTDIFF_FLAGS = int(db.LayoutDiff.Verbose)

CALLBACKS = {
    "on_dbu_differs": "database unit differs",
    "on_layer_in_a_only": "layer in reference only",
    "on_layer_in_b_only": "layer in regenerated only",
    "on_layer_name_differs": "layer name differs",
    "on_cell_in_a_only": "cell in reference only",
    "on_cell_in_b_only": "cell in regenerated only",
    "on_cell_name_differs": "cell name differs",
    "on_cell_meta_info_differs": "cell meta info differs",
    "on_instance_in_a_only": "instance in reference only",
    "on_instance_in_b_only": "instance in regenerated only",
    "on_polygon_in_a_only": "polygon in reference only",
    "on_polygon_in_b_only": "polygon in regenerated only",
    "on_box_in_a_only": "box in reference only",
    "on_box_in_b_only": "box in regenerated only",
    "on_path_in_a_only": "path in reference only",
    "on_path_in_b_only": "path in regenerated only",
    "on_text_in_a_only": "text in reference only",
    "on_text_in_b_only": "text in regenerated only",
}


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def load(path):
    ly = db.Layout()
    ly.read(path)
    return ly


def common_dbu(ly_a, ly_b):
    """The finer dbu; stops unless the coarser one is an integer multiple."""
    fine, coarse = sorted((ly_a.dbu, ly_b.dbu))
    ratio = round(coarse / fine)
    if abs(coarse / fine - ratio) > 1e-9:
        sys.exit("database units %r and %r are not integer multiples" % (ly_a.dbu, ly_b.dbu))
    return fine


def to_common(ly, coord, common):
    """One integer coordinate of `ly`, re-sampled onto the common grid."""
    return int(round(coord * ly.dbu / common))


class Collector:
    """`db.LayoutDiff` with every difference callback bucketed by kind.

    The variadic fire(*_args) handler counts events by kind. In klayout
    0.30.14 it receives no arguments for on_box_in_a_only. A handler with
    explicit (box, prop_id) parameters receives both values for that event.
    """

    def __init__(self):
        self.diff = db.LayoutDiff()
        self.counts = Counter()
        for name in CALLBACKS:
            setattr(self.diff, name, self._make(name))

    def _make(self, name):
        def fire(*_args):
            self.counts[CALLBACKS[name]] += 1

        return fire

    def compare(self, top_a, top_b):
        return self.diff.compare(top_a, top_b, LAYOUTDIFF_FLAGS, 0)


def layer_index(ly):
    """{(layer, datatype): layer_index} for every layer in the layout."""
    return {(ly.get_info(li).layer, ly.get_info(li).datatype): li for li in ly.layer_indexes()}


def flat_texts(ly, cell, common):
    """Every instantiated text under `cell`, placed in top-cell coordinates
    on the common grid: (layer, datatype, string, x, y)."""
    out = []
    for li in ly.layer_indexes():
        info = ly.get_info(li)
        it = cell.begin_shapes_rec(li)
        it.shape_flags = db.Shapes.STexts
        for cur in it.each():
            t = cur.shape().text.transformed(cur.trans())
            out.append(
                (
                    info.layer,
                    info.datatype,
                    t.string,
                    to_common(ly, t.x, common),
                    to_common(ly, t.y, common),
                )
            )
    return sorted(out)


def instance_list(ly, cell, common):
    """Every instance directly under `cell`: (child name, displacement x, y,
    angle, mirrored) on the common grid."""
    out = []
    for inst in cell.each_inst():
        tr = inst.trans
        disp = tr.disp
        out.append(
            (
                inst.cell.name,
                to_common(ly, disp.x, common),
                to_common(ly, disp.y, common),
                int(tr.angle),
                bool(tr.is_mirror()),
            )
        )
    return sorted(out)


def flat_region(ly, cell, li, common):
    """Merged polygons of everything instantiated under `cell` on layer index
    `li`, re-sampled onto the common grid."""
    reg = db.Region()
    it = cell.begin_shapes_rec(li)
    it.shape_flags = db.Shapes.SBoxes | db.Shapes.SPaths | db.Shapes.SPolygons
    for cur in it.each():
        poly = cur.shape().polygon.transformed(cur.trans())
        reg.insert(poly.to_dtype(ly.dbu).to_itype(common))
    return reg.merged()


def side(path, common):
    ly = load(path)
    top = ly.top_cell()
    bbox = top.bbox().to_dtype(ly.dbu)
    return {
        "path": path,
        "sha256": sha256(path),
        "dbu_um": ly.dbu,
        "top_cell": top.name,
        "cell_count": ly.cells(),
        "cells": sorted(c.name for c in ly.each_cell()),
        "bbox_um": [bbox.left, bbox.bottom, bbox.right, bbox.top],
    }, ly, top


def compare(ref_path, reg_path):
    ref, ly_a, top_a = side(ref_path, None)
    regen, ly_b, top_b = side(reg_path, None)
    common = common_dbu(ly_a, ly_b)

    col = Collector()
    identical = col.compare(top_a, top_b)
    cells_a, cells_b = set(ref["cells"]), set(regen["cells"])

    # Instance lists of the cells present on both sides (hierarchy differences
    # beyond the cells LayoutDiff found on one side only).
    inst_diff = {}
    for name in sorted(cells_a & cells_b):
        ia = instance_list(ly_a, ly_a.cell(name), common)
        ib = instance_list(ly_b, ly_b.cell(name), common)
        if ia != ib:
            sa, sb = set(ia), set(ib)
            inst_diff[name] = {
                "instances_ref_only": len(sa - sb),
                "instances_regen_only": len(sb - sa),
                "ref_only": sorted(sa - sb),
                "regen_only": sorted(sb - sa),
            }

    # Flattened texts, both sides, and their set differences.
    ta = flat_texts(ly_a, top_a, common)
    tb = flat_texts(ly_b, top_b, common)
    texts = {
        "ref_count": len(ta),
        "regen_count": len(tb),
        "ref_only": [list(x) for x in sorted(set(ta) - set(tb))],
        "regen_only": [list(x) for x in sorted(set(tb) - set(ta))],
        "same_string_multiset": sorted(x[2] for x in ta) == sorted(x[2] for x in tb),
    }

    # Flattened per-layer polygon XOR over the union of (layer, datatype).
    idx_a, idx_b = layer_index(ly_a), layer_index(ly_b)
    xor_rows = []
    for key in sorted(set(idx_a) | set(idx_b)):
        ra = flat_region(ly_a, top_a, idx_a[key], common) if key in idx_a else db.Region()
        rb = flat_region(ly_b, top_b, idx_b[key], common) if key in idx_b else db.Region()
        x = ra ^ rb
        xor_rows.append(
            {
                "layer": "%s/%s" % key,
                "ref_polygons": ra.count(),
                "regen_polygons": rb.count(),
                "xor_polygons": x.count(),
                "xor_area_um2": round(x.area() * common * common, 6),
            }
        )

    return {
        "reference": ref,
        "regenerated": regen,
        "common_dbu_um": common,
        "layout_diff": {
            "verdict": "IDENTICAL" if identical else "DIFFERENT",
            "flags": "Verbose",
            "item_counts": dict(col.counts),
            "cells_ref_only": sorted(cells_a - cells_b),
            "cells_regen_only": sorted(cells_b - cells_a),
            "cells_in_both": sorted(cells_a & cells_b),
            "instance_differences": inst_diff,
        },
        "texts": texts,
        "per_layer_xor": xor_rows,
        "xor_total_polygons": sum(r["xor_polygons"] for r in xor_rows),
        "xor_total_area_um2": round(sum(r["xor_area_um2"] for r in xor_rows), 6),
    }


if __name__ == "__main__":
    print(json.dumps(compare(sys.argv[1], sys.argv[2]), indent=1))
```

## Appendix B — historical-build probe

Each bisect step ran, for one klayout-tools commit:

```bash
uv venv "$TMP/venv-probe" --python 3.12
uv pip install --python "$TMP/venv-probe/bin/python" \
  "klayout-tools @ git+https://github.com/2AMLogic/klayout-tools@<sha>" "klayout==<engine>"
"$TMP/venv-probe/bin/python" layout/scripts/gen_cml_driver_core.py \
  -o "$TMP/probe/cml_driver_core.gds" --pdk gf180mcuD --klt "$TMP/venv-probe/bin/klt"
"$TMP/venv-probe/bin/python" layout/scripts/gen_cml_driver_core.py \
  -o "$TMP/probe/cml_driver_core_shorted.gds" --pdk gf180mcuD --shorted --klt "$TMP/venv-probe/bin/klt"
python compare.py layout/gds/cml_driver_core.gds "$TMP/probe/cml_driver_core.gds"
python compare.py layout/gds/cml_driver_core_shorted.gds "$TMP/probe/cml_driver_core_shorted.gds"
```

`git bisect start --first-parent <bad> <good>` then `git bisect run <probe>`
with this exit code: 0 when both variants are `LayoutDiff` IDENTICAL with
0 XOR, 1 when either differs, 125 when the build cannot install or the
generator fails. Ranges and results:

| question | good | bad | first bad commit |
| --- | --- | --- | --- |
| CML pair stops reproducing | `bd5c7f43288c1ca372eb2e57116de26882d132c4` | `916a843903ff4817231dfa24444430061a6c12d9` | `8b8c51466622` (dbu) |
| CML pair stops reproducing, database unit ignored | `8b8c51466622…` | `916a843903ff…` | `a4fe4edebe09` |
| mux pair stops reproducing | `916a843903ff…` | `e789374b42b8d54e363f1c83c1841348a96c313f` | `0130b8401a23` |
| mux MOS geometry moves (at most 50 XOR polygons counts as good) | `6ec25489ac882d204264426acec089b8305ab683` | `4b6027a0f5db192d4296c83674cf9c14fd7bdbed` | `516800bfab3e` |

The second row did not converge by itself: with the database unit ignored
the verdict is still DIFFERENT on both sides of the range, so the driver
skipped every commit it tried and the bisect walked the whole range. The
answer was read off that probe log instead — 0 XOR polygons on every
commit dated before 2026-09-09T01:23Z and 1349 / 1348 on every commit
after it — and then confirmed on the adjacent pair `2dd24b09e756` (0 XOR)
and `a4fe4edebe09` (geometry changed).
