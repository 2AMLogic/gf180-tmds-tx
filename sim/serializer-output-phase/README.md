# serializer-output-phase: one-corner diagnostic for DR-0022

Not an experiment of record. This directory exists so the one schematic
point `spec/decisions/0022-serializer-output-phase.md` quotes can be re-run;
it has no `tb.json`, so `sim/run_corners.py` does not load it, and it writes
nothing under `sim/*/records/`. It establishes nothing across PVT.

## What it asks

The serializer hands the custom 2:1 multiplexer two words, and the
multiplexer passes `D0` while its clock is high and `D1` while it is low.
Before DR-0022 `rtl/tmds_serializer.v` launched both words on the same
rising edge, so `D0` moved a clock-to-Q after the edge that started
selecting it. The analog benches that verify the cell
(`sim/tmds-final-mux-eye`, `sim/cml-driver-eye-realmux`) never saw that:
they stagger the two words by half a period. This diagnostic drives the real
schematic output stage -- `sim/dut/tmds_output_stage.spice`'s
`tmds_final_mux` feeding its `cml_driver` into 50 ohm and 1 pF per pad, the
same cells and load `sim/cml-driver-eye-realmux` uses -- three ways:

| launch style | when each word moves |
| --- | --- |
| `bench-stagger` | `D0` on the clock's falling edge, `D1` on its rising edge: the half-period stagger the analog benches drive, and DR-0022's contract |
| `same-edge` | both a clock-to-Q after the rising edge: how the serializer launched them before DR-0022, so `D0` moves inside its own high half |
| `rtl-stagger` | DR-0022's contract with that same clock-to-Q behind it: `D1` after the rising edge, `D0` after the falling edge |

At the pad differential it counts zero crossings against the ideal count,
measures the peak-to-peak displacement of the edges from the ideal bit grid,
and the shortest pulse between consecutive crossings. A word that moves
while it is selected shows up as extra crossings and short pulses where the
wire should have held its level.

## Running it

```bash
python3 sim/serializer-output-phase/diagnose.py
```

One `ngspice -b` per case, sequentially, under the git-ignored
`sim/.work/serializer-output-phase/<style>-<levels>/` (deck, log and the
`wrdata` the analysis reads). A trace that stops early is refused, and so is
a time or pad voltage that is not a finite number, named by file and line:
either is exit 1 with no table printed. `--styles` and `--levels` select a
subset. It needs the PDK (`sim/harness/pdk.py`'s resolution) and ngspice; the deck
seeds the scratch directory's `.spiceinit` with the same two settings the
harness uses (`sim/harness/README.md`, issue #415).

The corner is fixed: ss, 125 °C, 2.97 V, 270 Mbps, the slow point of
DR-0013's matrix at the 480p rate. The pattern is the 32-bit
`11111000101001011100000111100011` (bit 0 first), 27 bits analysed. The
clock-to-Q behind the RTL launch styles is 1.5 ns, a stand-in for the
slow-corner flip-flop with nothing after it; the library's own figure is
`flow/serializer_rate_feasibility.py`'s half-period check.

## What it showed (2026-12-21, ngspice-47, gf180mcuD `f6eeac7d`)

| Launch style | Levels | Pad zero crossings | Edge displacement, p-p | Shortest pulse |
| --- | --- | ---: | ---: | ---: |
| `bench-stagger` | bench | 12 (ideal 12) | 0.007 UI | 0.99 UI |
| `same-edge` | bench | 22 (ideal 12) | 0.402 UI | 0.40 UI |
| `rtl-stagger` | bench | 12 (ideal 12) | 0.000 UI | 1.00 UI |
| `bench-stagger` | CMOS | 12 (ideal 12) | 0.007 UI | 0.99 UI |
| `same-edge` | CMOS | 22 (ideal 12) | 0.402 UI | 0.40 UI |
| `rtl-stagger` | CMOS | 12 (ideal 12) | 0.000 UI | 1.00 UI |

"bench" levels are the analog benches' own (data 0.85/0.55 × vdd, clock
0.60/0.30 × vdd); "CMOS" is rail-to-rail complementary data and clock.

Same-edge data turns the 12 edges of the pattern into 22 crossings: five
full-swing pulses 0.40 UI wide (1.5 ns of the 3.704 ns UI) where the wire
should have held its level, and three edges that arrive 0.40 UI late. The
timed-as-revised-RTL row returns the staggered row's figures, and the levels
make no difference at this point.
