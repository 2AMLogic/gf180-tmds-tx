# gf180mcu deck drift on the committed pad-ring assemblies: the 74 findings, classified

> **Resolved (issue #851, 2026-12-22).** Both remedies this record names
> landed: the assembly imports the regenerated driver core (0
> `comp.coverage.1`), and each clamp row carries a distributed tap row (0
> `comp.tap_distance.nwell.mv.1`, 0 `comp.tap_distance.psub.mv.1`). Under
> `klayout-tools==0.10.0` `klt drc --deck gf180mcu` exits 0 on both assembly
> variants, and `signoff/manifest.json` pins the new stream on all four
> analog citations (`layout/README.md` → "The analog streams are signed off
> under one release"). The `136ec1a3…` stream this record classified is
> superseded; the findings below are left as written.

Investigation record for issue #729, run 2026-12-16 on `loom-crew-1`
against `cee448db` (`main`, the merge of PR #728). Nothing under
`layout/gds/`, `layout/drc_reports/`, `signoff/` or `spec/` was modified:
every run below wrote its report to a scratch directory.

**Verdict.** A released build reproduces the findings. `klayout-tools==0.10.0`
reports 74 violations on each committed variant, the same 74 marker polygons
as the development build the issue names. The PDK's own `gf180mcu.drc`
reports those same 74 polygons as `DF.12`, `DF.13_MV` and `DF.14_MV`. All
three rules are **real violations of the rule text**: none is a deck
artifact and none is a mis-assigned voltage-domain marker.

| curated id / DRM id | per variant | classification | where |
| --- | ---: | --- | --- |
| `comp.coverage.1` / DF.12 | 4 | real, inherited from the imported `cml_driver_core` stream | the driver's four MOS active strips carry no implant |
| `comp.tap_distance.nwell.mv.1` / DF.13_MV | 30 | real, in the assembly's own VDD-side clamps | 15 of 20 `diode_pd2nw_06v0` fingers per pad lie beyond the one Nwell tap at the row's west end |
| `comp.tap_distance.psub.mv.1` / DF.14_MV | 40 | real, in the assembly's own VSS-side clamps | all 20 `diode_nd2ps_06v0` fingers per pad lie 144–207 µm from the assembly's single substrate tap |

The tap-distance findings therefore call for distributed taps, the remedy
`9b6a5f78` applied to `gen_pad_v2.py` for #422 and never carried into the
assembly. The four DF.12 findings disappear once the assembly imports the
regenerated driver core (`gds-reproducibility.md` §5.3). Neither is done
here. The committed GDS, reports and `signoff/manifest.json` are unchanged:
`3.analog` stays a true record of the deck it names, and stops being a
statement about the current deck.

## 1. Inputs

| role | what ran | identity |
| --- | --- | --- |
| released pin (primary) | `uvx --from "klayout-tools==0.10.0" [--with "klayout==0.30.13"] klt drc` | `klt 0.10.0`, git `9152898a2cde84ba0ec2d95b1053ba3274053108`, tag `v0.10.0`; deck content hash `sha256:09232d1d451d53937b8796d243788049c5f3b124531b0d089f9e37b1fe1c5ea9` (`released: true`, 127 registered rules, 75 checked on this layout); engine klayout 0.30.14 as `uvx` resolves it, and 0.30.13, the engine the build was tested against |
| earlier releases | `uvx --from "klayout-tools==0.6.0"` (also `0.7.0`, `0.8.0`) | `klt 0.6.0`, `0.7.0`, `0.8.0`; engine 0.30.14 as resolved |
| development build named in the issue | host `klt` | `0.10.6.dev52+ge789374b42b8`, git `e789374b42b8d54e363f1c83c1841348a96c313f`, engine 0.30.14; deck `sha256:7c0dac6079468624089ff27ed55de0b45b9718653d7798c26fff1833df1f848c` (`released: false`) |
| PDK-native deck | `klt 0.10.0 drc --engine klayout` | `gf180mcuD` @ open_pdks `f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7`, `gf180mcu.drc`, standalone KLayout 0.30.12; deck content hash `sha256:e7c7d2597890cfcb4cf0e5312f5652051a119fb3e1cc1772a6e5c04594bc65d8` |
| attribution arithmetic | throwaway venv | `klayout` 0.30.13 from PyPI |

`klayout-tools==0.10.0` is also this repo's pinned grading build
(`signoff/README.md`). No host tool was installed or changed.

## 2. Commands

Run from `layout/`; `$TMP` is a scratch directory, never
`layout/drc_reports/`.

```bash
K='uvx --from klayout-tools==0.10.0 --with klayout==0.30.13 klt'
for v in "" _shorted; do
  $K drc "gds/gf180_tmds_pad_ring_assembly${v}.gds" --deck gf180mcu \
    --expect-deck-hash sha256:09232d1d451d53937b8796d243788049c5f3b124531b0d089f9e37b1fe1c5ea9 \
    --format json -o "$TMP/gf180_tmds_pad_ring_assembly${v}.drc.json" >/dev/null; echo $?   # 3
done
$K drc --check drc_reports/gf180_tmds_pad_ring_assembly.drc.json             # 3
$K drc --check drc_reports/gf180_tmds_pad_ring_assembly.drc.json --rerun     # 3
```

Each run is one layout, so all ran locally. `-o` writes the file and also
prints the report to stdout. Two consecutive runs of the first command are
byte-identical: sha256 `44fae374719b…` (intact) and `744677011a08…`
(shorted). The PDK-native cross-check, on the same pinned build, took 7–8 s
per variant:

```bash
$K drc gds/gf180_tmds_pad_ring_assembly.gds --engine klayout --pdk gf180mcuD \
  --pdk-root <PDK root> --format json -o "$TMP/native.json" >/dev/null; echo $?   # 3
```

Its report embeds deck-log timestamps, so compare its marker set, not its
bytes.

## 3. Results

### 3.1 Per-rule counts, each variant

| build | engine | deck content hash | intact | shorted |
| --- | --- | --- | ---: | ---: |
| `klt 0.6.0` | 0.30.14 | `95c2eb91…` | clean, 0 | clean, 0 |
| `klt 0.7.0` | 0.30.14 | `9babf6fd…` | clean, 0 | clean, 0 |
| `klt 0.8.0` | 0.30.14 | `0eb6df1b…` | 74 | 74 |
| `klt 0.10.0` | 0.30.14 | `09232d1d…` | 74 | 74 |
| `klt 0.10.0` + `klayout==0.30.13` | 0.30.13 | `09232d1d…` | 74 | 74 |
| `klt 0.10.6.dev52+ge789374b42b8` | 0.30.14 | `7c0dac60…` | 74 | 74 |
| `klt 0.10.0`, PDK-native `gf180mcu.drc` | 0.30.12 | `e7c7d259…` | 1441 (DF.12 4, DF.13_MV 30, DF.14_MV 40) | 1441 (same) |

Every row that reports violations gives 74 = 4 + 30 + 40, and the three
rules' marker sets are identical across those rows and across variants
(compared as rule plus polygon). The intact and `_shorted` streams differ
only in the OUTP-to-VSS bridge (Metal1, Metal2, via1), so no front-end rule
can see a difference.

The deck grew on this layout as follows: 0.6.0 checked 40 rules and had
none for 31/0 or 32/0; 0.7.0 checked 50; 0.8.0 checked 75, the three rules
among them; 0.10.0 checks the same 75. Every release since 0.8.0, this
repo's previous grading pin, reports the 74.

### 3.2 The committed `clean` grade reproduces under a release too

Both committed reports record `klt 0.5.0+ge8ca621a6961.dirty`, klayout
0.30.12, deck `sha256:95c2eb91…`, `released: false`. Under `klt 0.10.0`,
`klt deck resolve --deck gf180mcu --content-hash sha256:95c2eb91…` returns
`git_tag: v0.6.0`, `package_version: 0.6.0`, commit
`c622e8addb362491664d44ba4d717f354ca88bbd`. Re-running under the released
`klayout-tools==0.6.0` reproduces the committed grade on both variants:
`status: clean`, 0 violations, the same deck hash, the same 40 checked
rules, the same skipped list. Both ends of the drift are therefore pinned to
a release.

`klt drc --check` under 0.10.0 shows the drift on each committed report
without re-running the deck: exit 3, `provenance.input.content_hash` OK,
`provenance.deck.content_hash` DRIFTED. With `--rerun` it also reports
`status` clean → violations and `violation_count` 0 → 74.

### 3.3 Marker polygons

Coordinates are µm in the top cell's frame (database unit 0.001 µm). Every
marker is an axis-aligned box equal to its bounding box and exactly one COMP
(22/0) polygon of the stream. `#` is the violation's index in the report.
`dist.` is the box-to-box Euclidean distance to the nearest tap polygon:
the Nwell tap of that pad's clamp for DF.13_MV, the substrate tap for
DF.14_MV. Distances are rounded once to the nearest 0.01 µm. The tables
use the intact variant's report. The shorted variant has the same 74
(rule, polygon) pairs.

#### DF.12 — `comp.coverage.1` (4 markers, both variants)

| # (report index) | marker bbox (µm) | size (µm) | Nplus overlap (µm²) | Pplus overlap (µm²) | owning cell in the committed `cml_driver_core.gds` |
| ---: | --- | --- | ---: | ---: | --- |
| 0 | (234.255, -29.18)–(418.675, -27.18) | 184.42 × 2 | 0 | 0 | `cml_driver_core/mt__mt_unit/mos_array` |
| 1 | (234.255, -19.72)–(243.875, -17.72) | 9.62 × 2 | 0 | 0 | `cml_driver_core/mb__mb_unit/mos_array$1` |
| 2 | (423.675, -29.18)–(468.895, -27.18) | 45.22 × 2 | 0 | 0 | `cml_driver_core/m1__m1_unit/mos_array$2` |
| 3 | (423.675, -19.72)–(468.895, -17.72) | 45.22 × 2 | 0 | 0 | `cml_driver_core/m2__m2_unit/mos_array$3` |

#### DF.13_MV — `comp.tap_distance.nwell.mv.1` (30 markers, both variants)

| finger | # | OUTP (west) marker bbox (µm) | dist. (µm) | # | OUTN (east) marker bbox (µm) | dist. (µm) |
| ---: | ---: | --- | ---: | ---: | --- | ---: |
| 5 | 4 | (155.3, 38)–(157.3, 39) | 15.40 | 19 | (505.3, 38)–(507.3, 39) | 15.40 |
| 6 | 5 | (157.9, 38)–(159.9, 39) | 18.00 | 20 | (507.9, 38)–(509.9, 39) | 18.00 |
| 7 | 6 | (160.5, 38)–(162.5, 39) | 20.60 | 21 | (510.5, 38)–(512.5, 39) | 20.60 |
| 8 | 7 | (163.1, 38)–(165.1, 39) | 23.20 | 22 | (513.1, 38)–(515.1, 39) | 23.20 |
| 9 | 8 | (165.7, 38)–(167.7, 39) | 25.80 | 23 | (515.7, 38)–(517.7, 39) | 25.80 |
| 10 | 9 | (168.3, 38)–(170.3, 39) | 28.40 | 24 | (518.3, 38)–(520.3, 39) | 28.40 |
| 11 | 10 | (170.9, 38)–(172.9, 39) | 31.00 | 25 | (520.9, 38)–(522.9, 39) | 31.00 |
| 12 | 11 | (173.5, 38)–(175.5, 39) | 33.60 | 26 | (523.5, 38)–(525.5, 39) | 33.60 |
| 13 | 12 | (176.1, 38)–(178.1, 39) | 36.20 | 27 | (526.1, 38)–(528.1, 39) | 36.20 |
| 14 | 13 | (178.7, 38)–(180.7, 39) | 38.80 | 28 | (528.7, 38)–(530.7, 39) | 38.80 |
| 15 | 14 | (181.3, 38)–(183.3, 39) | 41.40 | 29 | (531.3, 38)–(533.3, 39) | 41.40 |
| 16 | 15 | (183.9, 38)–(185.9, 39) | 44.00 | 30 | (533.9, 38)–(535.9, 39) | 44.00 |
| 17 | 16 | (186.5, 38)–(188.5, 39) | 46.60 | 31 | (536.5, 38)–(538.5, 39) | 46.60 |
| 18 | 17 | (189.1, 38)–(191.1, 39) | 49.20 | 32 | (539.1, 38)–(541.1, 39) | 49.20 |
| 19 | 18 | (191.7, 38)–(193.7, 39) | 51.80 | 33 | (541.7, 38)–(543.7, 39) | 51.80 |

#### DF.14_MV — `comp.tap_distance.psub.mv.1` (40 markers, both variants)

| finger | # | OUTP (west) marker bbox (µm) | dist. (µm) | # | OUTN (east) marker bbox (µm) | dist. (µm) |
| ---: | ---: | --- | ---: | ---: | --- | --- | ---: |
| 0 | 34 | (142.3, 30)–(144.3, 31) | 206.97 | 54 | (492.3, 30)–(494.3, 31) | 144.35 |
| 1 | 35 | (144.9, 30)–(146.9, 31) | 204.39 | 55 | (494.9, 30)–(496.9, 31) | 146.90 |
| 2 | 36 | (147.5, 30)–(149.5, 31) | 201.81 | 56 | (497.5, 30)–(499.5, 31) | 149.46 |
| 3 | 37 | (150.1, 30)–(152.1, 31) | 199.24 | 57 | (500.1, 30)–(502.1, 31) | 152.02 |
| 4 | 38 | (152.7, 30)–(154.7, 31) | 196.66 | 58 | (502.7, 30)–(504.7, 31) | 154.58 |
| 5 | 39 | (155.3, 30)–(157.3, 31) | 194.09 | 59 | (505.3, 30)–(507.3, 31) | 157.14 |
| 6 | 40 | (157.9, 30)–(159.9, 31) | 191.51 | 60 | (507.9, 30)–(509.9, 31) | 159.70 |
| 7 | 41 | (160.5, 30)–(162.5, 31) | 188.94 | 61 | (510.5, 30)–(512.5, 31) | 162.26 |
| 8 | 42 | (163.1, 30)–(165.1, 31) | 186.37 | 62 | (513.1, 30)–(515.1, 31) | 164.83 |
| 9 | 43 | (165.7, 30)–(167.7, 31) | 183.79 | 63 | (515.7, 30)–(517.7, 31) | 167.39 |
| 10 | 44 | (168.3, 30)–(170.3, 31) | 181.22 | 64 | (518.3, 30)–(520.3, 31) | 169.96 |
| 11 | 45 | (170.9, 30)–(172.9, 31) | 178.65 | 65 | (520.9, 30)–(522.9, 31) | 172.53 |
| 12 | 46 | (173.5, 30)–(175.5, 31) | 176.08 | 66 | (523.5, 30)–(525.5, 31) | 175.09 |
| 13 | 47 | (176.1, 30)–(178.1, 31) | 173.51 | 67 | (526.1, 30)–(528.1, 31) | 177.66 |
| 14 | 48 | (178.7, 30)–(180.7, 31) | 170.95 | 68 | (528.7, 30)–(530.7, 31) | 180.23 |
| 15 | 49 | (181.3, 30)–(183.3, 31) | 168.38 | 69 | (531.3, 30)–(533.3, 31) | 182.80 |
| 16 | 50 | (183.9, 30)–(185.9, 31) | 165.81 | 70 | (533.9, 30)–(535.9, 31) | 185.38 |
| 17 | 51 | (186.5, 30)–(188.5, 31) | 163.25 | 71 | (536.5, 30)–(538.5, 31) | 187.95 |
| 18 | 52 | (189.1, 30)–(191.1, 31) | 160.68 | 72 | (539.1, 30)–(541.1, 31) | 190.52 |
| 19 | 53 | (191.7, 30)–(193.7, 31) | 158.12 | 73 | (541.7, 30)–(543.7, 31) | 193.10 |

`finger` is the finger's index in its array, west to east from 0, at the
2.6 µm pitch of `pad_ring_cells.FINGER_PITCH`.

### 3.4 Owning structure

Both committed streams are flat: one cell, no child instances, because
`gen_pad_ring_assembly.build` ends with `top.flatten(True)`
(`layout/scripts/gen_pad_ring_assembly.py:455`). So `klt drc` reports
`cell` as the top cell and `source_cell` and `source_path` as null for all
74 markers on each variant. The owning structure was recovered
geometrically:

- The implant, well and marker layers over each marked COMP identify the
  ring structure that drew it.
- The four DF.12 markers were matched by bounding box against the committed
  `cml_driver_core.gds` placed at (234.255, −30.0), where the generator
  places it, and independently by running the same deck on that stream
  alone. That stream is hierarchical, and its report names `mos_array`,
  `mos_array$1`, `mos_array$2` and `mos_array$3` for the same four polygons,
  translated.

The deck's regions, derived as the PDK's `generic_layers.rb` derives them.
Nplus is 32/0 and Pplus 31/0 in this PDK (`gf180mcu.lyp`,
`gf180_layers.py`).

| region | polygons | bbox (µm) |
| --- | ---: | --- |
| Nwell tap (`ntap`: COMP ∧ Nplus, inside Nwell) | 2 | (138.9, 38)–(139.9, 39); (488.9, 38)–(489.9, 39) |
| substrate tap (`ptap`: COMP ∧ Pplus, outside Nwell) | 1 | (349.5, 2)–(350.5, 3) |
| Nwell | 2 | (138.2, 37.3)–(194.4, 39.7); (488.2, 37.3)–(544.4, 39.7) |
| NCOMP outside Nwell (`nactive`) | 40 | the VSS-side clamp fingers, 20 per pad |
| PCOMP inside Nwell (`pactive`) | 40 | the VDD-side clamp fingers, 20 per pad |
| COMP under neither implant (the DF.12 expression) | 4 | 568.96 µm², 77.7 % of the stream's 731.96 µm² of COMP, all of it in the driver |

`nactive` overlapping Dualgate (55/0) has 40 polygons and `pactive`
overlapping Dualgate has 40, so the MV selection is exactly the 80 clamp
fingers. With `klayout.db` available this re-derives the taps and the four
DF.12 polygons:

```python
import klayout.db as db
ly = db.Layout(); ly.read("layout/gds/gf180_tmds_pad_ring_assembly.gds")
top = ly.top_cell()
R = lambda l, d=0: db.Region(top.shapes(ly.layer(l, d))).merged()
comp, nwell, pplus, nplus = R(22), R(21), R(31), R(32)
ncomp, pcomp = comp & nplus, comp & pplus
print([str(p.bbox().to_dtype(ly.dbu)) for p in (ncomp & nwell).merged().each()])
print([str(p.bbox().to_dtype(ly.dbu)) for p in (pcomp - nwell).merged().each()])
print([str(p.bbox().to_dtype(ly.dbu)) for p in (comp - nplus - pplus).merged().each()])
```

## 4. Classification

Rule text is quoted from the PDK-native deck's own output strings for DRM
7.5 (`rule_decks/comp.rb` in the installed PDK). The curated deck's rule
descriptions paraphrase the same rules and report the same markers.

### 4.1 `comp.coverage.1` (DF.12): real, inherited from the imported driver

> COMP not covered by Nplus or Pplus is forbidden (except those COMP under marking).

The deck evaluates `comp.not_interacting(schottky_diode).not(nplus).not(pplus)`
flat on merged regions, with no voltage split.

The four markers are the driver's four MOS active areas: `mos_array`
(184.42 × 2.0 µm), `mos_array$1` (9.62 × 2.0 µm), `mos_array$2` and
`mos_array$3` (45.22 × 2.0 µm each). The standalone
`cml_driver_core.gds` has 0 µm² of implant geometry on each of layers
31/0 (Pplus) and 32/0 (Nplus). The assembly's clamps and taps draw on both
layers. The committed assembly reports list them under
`layers_in_stream_without_rules` because the historical deck lacked rules for
those layers. The PDK-native deck reports the same four DF.12 polygons.

The committed standalone report, `layout/drc_reports/cml_driver_core.drc.json`,
records a `clean` grade from `klt 0.2.0` against deck `sha256:79e71a1e…`.
A fresh DRC run on that driver stream with `klayout-tools==0.6.0` (KLayout
0.30.14) exits 0 with `status: clean` and zero violations. The pinned
`klayout-tools==0.10.0` and KLayout 0.30.13 run exits 3 and reports the
same four DF.12 markers seen in the assembly.

The finding is inherited in the sense that the assembly's own COMP (80
clamp fingers, two Nwell taps and one substrate tap, 163 µm²) is fully
implanted; every un-implanted COMP in the stream belongs to the driver.
`gds-reproducibility.md` §5.1 attributes the missing implants to the
pre-#1577 `mos_array` geometry, and §5.3 records 0 `comp.coverage.1`
markers on the assembly rebuilt with the regenerated driver core (measured
there, cited here).

### 4.2 `comp.tap_distance.nwell.mv.1` (DF.13_MV): real, the VDD-side clamps

> Max distance of Nwell tap (NCOMP inside Nwell) from (PCOMP inside Nwell): 15um

The native deck sizes `ntap` by 15 µm in 0.5 µm octagon steps clipped to the
Nwell, and flags the `pactive.overlapping(dualgate)` polygons that do not
touch it.

The 30 markers are fingers 5 to 19 of each pad's VDD-side
`diode_pd2nw_06v0` array: Pplus, Dualgate and `diode_mk` COMP, 2.0 × 1.0 µm
at y 38–39, drawn by `pad_ring_cells._draw_diode_clamp_array` through
`gen_pad_ring_assembly._draw_vdd_clamp`. Each array sits in one Nwell with a
single Nplus tap at the west end of the row (`NWELL_TAP_X_UM = -3.4`,
`gen_pad_ring_assembly.py:155`). Fingers 0–4 lie 2.4–12.8 µm from the tap
and pass. Finger 5 lies 15.4 µm away and finger 19 lies 51.8 µm away. For
example, finger 5 of the west pad starts at x = 142.3 + 5 × 2.6 = 155.3 µm
and the tap ends at x = 139.9 µm: 155.3 − 139.9 = 15.4 µm, beyond 15 µm.

### 4.3 `comp.tap_distance.psub.mv.1` (DF.14_MV): real, the VSS-side clamps

> Max distance of substrate tap (PCOMP outside Nwell) from (NCOMP outside Nwell): 15um

The native deck flags the `nactive.overlapping(dualgate)` polygons that
neither touch the 15 µm diamond around `ptap` nor lie within 15 µm of it.

The 40 markers are all 20 fingers of each pad's VSS-side
`diode_nd2ps_06v0` array (Nplus, Dualgate and `diode_mk` COMP at y 30–31).
The assembly draws one substrate tap, the 1 × 1 µm Pplus COMP at the
pad-pair gap (`tap_x = PAD_PITCH_UM - 0.5`,
`gen_pad_ring_assembly.py:343`), and the nearest finger is 144.35 µm from
it.

This is the defect `9b6a5f78` fixed in `gen_pad_v2.py` for #422: a single
tap leaves fingers beyond DF.14_MV's reach. That fix distributes taps along
the 51.4 µm row (`TAP_WIDTH_UM`, `TAP_MAX_PITCH_UM`, `tap_count`,
`gen_pad_v2.py:105-116`). The assembly draws its clamps through the shared
helper in `pad_ring_cells.py`, which has no taps, so it kept the pre-fix
geometry.

### 4.4 Voltage-domain markers: correctly assigned

- Dualgate (55/0) is drawn deliberately over each of the four clamp arrays.
  `gf180_layers.py` records it as the 5 V/6 V marker required by
  `diode_nd2ps_06v0`, and the committed LVS and extraction evidence rests on
  it (40 `diode_nd2ps_06v0` and 40 `diode_pd2nw_06v0` recognised).
- The deck reads Dualgate as the MV selector, so the 15 µm column applies.
  The stream has no 112/1 (`v5_xtor`), so the deck's recorded D3
  approximation (LV and MV selections that are not complements) has no
  purchase here: every Dualgate-overlapping COMP polygon is evaluated by the
  MV column and nothing by the LV column.
- The DRM prescribes the 15 µm MV limit for these 6 V clamps. For the
  hypothetical 20 µm LV comparison, we cleared only Dualgate (55/0) in
  scratch copies of both streams and ran the two LV tap-distance rules with
  `klayout-tools==0.10.0` and KLayout 0.30.13. Four Nwell findings cleared on
  each variant, corresponding to fingers 5 and 6 on each pad at 15.40 and
  18.00 µm from their tap. The other 26 Nwell findings and all 40 substrate
  findings persisted, for 66 tap-distance violations per variant.
- The deck's D1 approximation selects whole polygons that do not touch the
  tap reach, so it under-reports: a flagged finger is wholly outside the
  reach. The distances above were measured independently of the deck and
  agree with it.

The LV tap-distance rules need a statement of their own. On both committed
variants `comp.tap_distance.nwell.lv.1` and `comp.tap_distance.psub.lv.1`
are `inapplicable_empty_checked_region`: with no implant layers the
driver's COMP is neither NCOMP nor PCOMP, so none of its 338 NMOS devices
is evaluated in either tap-distance column. That is not a pass for the
driver. The #720 dry run reports 70 findings (30 + 40 + 0) and no other
rule on the assembly rebuilt with the regenerated driver core, whose
`mos_array` units draw implants and their own tap pads.

## 5. What this means for the signoff citations

`signoff/manifest.json` pins the assembly GDS hash `136ec1a3…` on four
analog citations: `2.analog` (line 13), `3.analog` (21), `4.analog` (29) and
`11.analog` (92).

| citation | evidence | effect of the drift |
| --- | --- | --- |
| `3.analog` | `layout/drc_reports/gf180_tmds_pad_ring_assembly.drc.json` | **Affected.** The cited `clean` is true for deck `95c2eb91…` (v0.6.0 content, 40 rules). Under the pinned grading build's own deck the same GDS has 74 violations. Read it as "clean under the 0.6.0-era deck", not as DRC-clean today. |
| `2.analog` | `signoff/envelopes/item2-analog.json` | Unaffected. It claims the provenance of the stream, not its DRC cleanliness, and the GDS still re-hashes to `136ec1a3…`. |
| `4.analog` | `layout/lvs_reports/gf180_tmds_pad_ring_assembly.lvs.json` | Unaffected by these rules: it cites an LVS `match`, and no DRC verdict is involved. Not re-run here. |
| `11.analog` | the ERC report and the same LVS report | Unaffected by these rules: it cites zero ERC findings and the LVS `match`. Not re-run here. |

What holds, and what does not:

- **The hash pin holds.** `klt drc --check` prints `[OK] provenance.input.content_hash`
  on both committed reports, and the fresh runs record the same two input
  hashes, `136ec1a3…` and `a15ffbfb…`.
- **The grade of record reproduces and says nothing about the drift.**
  `klt 0.10.0 signoff --manifest signoff/manifest.json --format json` emits
  `signoff/signoff.json` byte-for-byte: 18 of 22 met, `3.analog` `met` with
  `check_status: clean` and `input_verified: null`. In 0.10.0 the grader
  reads the committed verdict; it neither re-runs the deck nor compares the
  report's deck hash with its own.
- **No CI job can see it.** `.github/workflows/ci.yml` runs only
  `klt signoff` (attest and manifest) and never `klt drc` on the committed
  GDS.

So the analog partition is not DRC-clean under any released deck since
0.8.0, the pinned grading build included, while its T1 item 3 row reads
`met`.

For the re-sign-off increment, which this report does not start:

- The remediation changes geometry, so it changes `136ec1a3…`. All four
  citations share that pin and must be refreshed together, with
  `signoff/signoff.json` regraded in the same change, as
  `gds-reproducibility.md` §5.3 already specifies.
- Until then the committed reports are correct for the deck they name and
  stay as they are.

## 6. klt gaps

Each gap met was checked against the `2AMLogic/klayout-tools` tracker
before filing. All are already filed, so no new issue was opened.

1. **A stale-deck DRC citation grades `met`.**
   [klayout-tools#9550](https://github.com/2AMLogic/klayout-tools/issues/9550)
   (closed 2026-12-09) and #9650 for LVS and ERC citations. The fix
   postdates the 0.10.0 release of 2026-12-05: `klt signoff --manifest`
   under the host development build adds `deck_drift` to the analog
   citations, `stale` on `3.analog` and `4.analog` (cited deck `95c2eb91…`
   against the running deck) and `unverifiable` on `11.analog`, with the
   verdict unchanged, report-only as designed. Consumers on the PyPI pin do
   not have it. The caller-side workaround #9550 records is to run
   `klt drc --check` on each cited DRC report in CI and fail on exit 3.
2. **A `klayout-tools` pin does not pin the engine.** klayout-tools#8511
   and #5601, both closed. Observed here: `uvx --from "klayout-tools==0.10.0"`
   resolves klayout 0.30.14, the build was tested against 0.30.13, and
   every such report carries `klayout_version_mismatch: true`. The two
   engines give identical marker sets on both variants.
3. **Per-cell attribution of tap-distance markers: not a gap.** Checked on
   a hierarchical test stream (a child finger cell instanced directly and
   through a wrapper) carrying 13 DF.13_MV markers and one DF.12 marker:
   `klt 0.10.0` populates `source_cell` and `source_path` for both rules.
   The nulls on the assembly come from its flatness.
4. Observed, not filed: the `klt 0.6.0` release build records
   `released: false` for its own deck; 0.6.0 and 0.7.0 reject `drc --list-rules`
   without a layout and reject `drc -o`. These are properties of superseded
   releases, and `klt 0.10.0 deck resolve` already maps the 0.6.0 deck hash
   to `v0.6.0`.

## 7. Out-of-scope notes

- The PDK-native deck reports 1441 findings in 16 categories on each
  committed variant. Only DF.12, DF.13_MV and DF.14_MV are classified here.
  Of the other 1367 markers, CO.7 (676), DF.6_LV (338) and PL.4_LV (338)
  fall in the imported driver and are rule classes klayout-tools #1577 is
  recorded as having fixed in the `mos_array` unit (`gds-reproducibility.md`
  §4.2); whether the regenerated driver clears them was not measured. The
  other 15 were not examined: the whole-die density rules DCF.1b, M1.4 to
  M5.4, MT.3 and PL.8 (one marker each), CUP.2 (6) and CO.11 (1).
- Remediation, regenerating the GDS or any report, editing
  `signoff/manifest.json` and spec changes are out of scope for this issue.
- The standalone driver's DF.12 findings in §4.1 belong to the CML
  re-sign-off in #720's Stage 2.
