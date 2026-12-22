# DR-0022: Serializer output phase — the two `ser` bits launch half a `clk_half` period apart

**Status: Proposed.** Completes the synthesized/custom boundary DR-0003 and
DR-0014 leave between `rtl/tmds_serializer.v` and the custom final 2:1
multiplexer: the phase of the two `ser` bits relative to `clk_half`. Relaxes
no ratified number and changes no requirement, SDC constraint or archived
record. Needs the usual ratification.

## Context

The custom 2:1 multiplexer (`design/tmds_final_mux.sch`) passes `D0` while
its clock is high and `D1` while it is low. Both analog benches that verify
it give each word a half-period head start: `D0` changes on the clock's
falling edge and `D1` on its rising edge, "so each word is stable throughout
the half-UI in which it is selected"
(`sim/tmds-final-mux-eye/testbench/tmds_final_mux_eye.spice`,
`sim/cml-driver-eye-realmux/testbench/cml_driver_eye_realmux.spice`).

Before this record `rtl/tmds_serializer.v` did not deliver that timing. It
registered both bits on the same rising edge of `clk_half` and passed
`ser[0]` on the high half, so `ser[0]` changed a clock-to-Q after the edge
that started selecting it. Nothing checked the two against each other: the
multiplexer's sizing record listed measuring the real reduction-stage output
against the cell's input assumption as future work
(`design/tmds-final-mux-sizing.md`), and the serializer bench read `ser`
once per period, 1 ps after each rising edge, which sees the right pair
whatever happens inside the period. At 480p, the only rate with a clock
path, this RTL is the implementation and not only a reference model
(DR-0014 Decision 4), so the lane timing closure rests on the boundary.

Delaying the multiplexer's clock does not recover it. The two bits change
together and the two selection windows cover the whole period, so the only
alignment that keeps both clear is the clock landing exactly on the data
change, with no margin on either side; inverting it moves the problem to
`ser[1]`. That data change also moves with corner: in the vendored timing
libraries the clock-to-output delay of `dffrnq_1`, the cell a `ser` register
on the rising edge maps to, at a 15 fF load and the fastest input slew is
0.54 to 0.55 ns at `ff_n40C_3v60` and 1.78 to 1.89 ns at `ss_125C_3v00`, a
spread of about 0.35 UI at 270 Mbps before any buffering.

Issue #849's single-corner diagnostic made the consequence concrete at the
pad (see "Evidence").

## Decision

1. **`ser[1]` is registered on the rising edge of `clk_half`; `ser[0]` on its
   falling edge.** Each bit therefore changes only while the multiplexer is
   passing the other one, and each is stable throughout the half-period in
   which it is selected. The wire order is unchanged: LSB first, `ser[0]` on
   the high half and `ser[1]` on the low half. `rtl/tmds_serializer.v`
   implements this: the rising-edge block holds the boundary detector, the
   shift register and `ser_q1`; a falling-edge register takes `ser_q0` from
   `sh[0]`.
2. **This phase is part of the boundary a custom stage must reproduce.**
   DR-0014 Decision 4 names the bit ordering, the character-boundary
   cadence and the `ser[0]`/`ser[1]` framing as what a custom implementation
   of the merged stage must match, and does not state a phase. The phase is
   the one in paragraph 1: a reduction stage whose outputs reach the
   multiplexer must settle each bit before the half-period that selects it
   opens, and the multiplexer's input assumption is that each word does.
3. **Latency from character load.** Take the rising edge of `clk_half` that
   loads the character into `sh` as the reference. Bit 0 launches on
   `ser[0]` on the next falling edge. On the following rising edge, the mux
   first selects bit 0 and bit 1 launches on `ser[1]` for the ensuing low
   half. This advances the bit 0 launch by half a period and preserves the
   bit 1 launch and both mux selection windows.

   The divider phase after reset determines when the detector first samples
   `clk_pix` high. It loads `sh` one rising edge later. The table gives
   elapsed `clk_half` periods from the pixel rising edge for the current
   edge-aligned RTL clocks. It qualifies the three-cycle wording in DR-0014
   Decision 4.

   | `clk_half` edge at the pixel rising edge | Load `sh` | Launch bit 0 | Launch bit 1 and select bit 0 |
   | --- | ---: | ---: | ---: |
   | Rising | 1 | 1.5 | 2 |
   | Falling | 1.5 | 2 | 2.5 |

4. **The serializer bench holds the contract through a behavioural 2:1
   multiplexer.** `verification/tmds_serializer/final_mux_model.v` passes
   `ser[0]` on a high clock and `ser[1]` on a low one, with a non-zero delay
   on `ser` (337 ps, a quarter of the 720p60 UI, the tightest half-period
   the bench runs) and none on the clock, and the bench asserts that the
   wire bit changes only at a `clk_half` edge and carries the encoder's
   characters LSB first, at both operating points.

## Evidence

**Bench.** Run 2026-12-21 with the bench in this change, cocotb 2.0.1,
Icarus Verilog 13.0, all three `SEL_MODE` values.

- Against `rtl/tmds_serializer.v` as it was on `main` (`865ed218`): the two
  mux-model tests fail at both operating points, 101 to 126 violations per
  run, every one of them the wire bit moving 337 ps into a HIGH half, which
  is `ser[0]` moving while it is selected. The seven earlier tests pass on
  it, which is the gap this record closes.
- Against the revised RTL: 9 of 9 tests pass in every `SEL_MODE`; the
  existing stream tests and the source-select scoreboard are unchanged, and
  the stream aligns at the same offset (34 half-periods) as before. The
  negative control (swapped pair) now fails 7 of 9 instead of 5 of 7: the
  two new tests catch it as well.

Decision 3's latency table was checked in Icarus with a 3,704 ps bit-clock
period and a 37,040 ps pixel-clock period. Both clocks first rose at
1,852 ps. After a stream of zeros, the input register launched `10'h003`
at the 75,932 ps pixel edge, making both first-pair launches observable.
Releasing reset at 14,816 ps produced the rising-edge row and releasing
it one bit-clock period later produced the falling-edge row.

**The half-period path.** The phase costs one register-to-register transfer
with no logic between: `sh[0]` launches on the rising edge and is captured
in `ser_q0` on the falling edge, so it has only the HIGH half of the period
to close in. `flow/serializer_rate_feasibility.py` now checks it the way it
checks DR-0014's full-period path, at `ss_125C_3v00`, reading from the same
vendored liberty file the arcs of the cells the path maps to (Yosys
`synth -top tmds_serializer -noabc`, then `dfflibmap`): `sh[0]` and `ser_q1`
are `dffrnq_1`, and `ser_q0` is the falling-edge `dffnrnq_1` with
`clk_half` on `CLKN`. All arcs are at the 15 fF, 0.111 ns slew grid point.

| bound on the transfer | ns |
| --- | ---: |
| library arcs: `dffrnq_1` clock-to-Q 1.9100 (worst of rise/fall) + `dffnrnq_1` falling-edge setup 0.7210 + skew 0.0040 | 2.6350 |
| post-route sequential floor (DR-0014's 3.1199: a routed `dffq_1` instance's clock-to-Q and setup, from the encoder) | 3.1199 |

The floor is the tighter and is what the verdict follows. At 480p
(`clk_half` 135 MHz, period 7.4074 ns), against the clock's 45–55 % duty
band (DR-0012 Decision 3; DR-0017, `gf180-pll` row 13):

| duty | high half | margin against the floor | margin against the library arcs |
| ---: | ---: | ---: | ---: |
| 45 % | 3.3333 ns | **+0.2134 ns** (+6.4 %) | +0.6983 ns |
| 50 % | 3.7037 ns | +0.5838 ns (+15.8 %) | +1.0687 ns |
| 55 % | 4.0741 ns | +0.9542 ns (+23.4 %) | +1.4391 ns |

The check passes across the band. The 45 % end is thin: 0.21 ns against a
floor taken from a routed encoder path, not from this transfer's own light
load, but it is a floor this repository has measured and not an estimate.
The present RTL's internal divide-by-two is 50 % by construction (DR-0012
Decision 1); the 45 % and 55 % rows apply if DR-0017's 135 MHz clock becomes
`clk_half` directly.

The other side of the contract: each `ser` bit has the half-period it is NOT
selected in to settle, which is the opposite half less the launch flop's
clock-to-Q. At 480p the shortest such half is 3.3333 ns, leaving +0.9881 ns
against the post-route clock-to-Q (2.3452 ns). Against the library arcs it
leaves +1.0983 ns for `ser_q0` (`dffnrnq_1`, falling edge, 2.2350 ns) and
+1.4233 ns for `ser_q1` (`dffrnq_1`, 1.9100 ns).

At 720p60 the half-period transfer fails (−1.7731 ns at 50 % duty) for the
same reason its full-period path does, and that point has no clock path
(DR-0017).

**The pad.** `sim/serializer-output-phase/diagnose.py` drives the schematic
output stage (`sim/dut/tmds_output_stage.spice`: the real multiplexer
feeding the real driver into 50 Ω and 1 pF per pad) at ss, 125 °C, 2.97 V,
270 Mbps with one 32-bit pattern, 27 bits analysed at the pad differential.
Run 2026-12-21, ngspice-47, gf180mcuD `f6eeac7d`, with the benches' own
data and clock levels:

| data timing | pad zero crossings | edge displacement, p-p | shortest pulse |
| --- | ---: | ---: | ---: |
| half-period stagger, as the benches drive it | 12 (ideal 12) | 0.007 UI | 0.99 UI |
| both bits 1.5 ns after the rising edge, as the RTL launched them | 22 (ideal 12) | 0.402 UI | 0.40 UI |
| DR-0022's stagger with the same 1.5 ns behind each edge | 12 (ideal 12) | 0.000 UI | 1.00 UI |

Same-edge data turns the pattern's 12 edges into 22 crossings: five
full-swing pulses 0.40 UI wide where the wire should have held its level,
and three edges 0.40 UI late. Timed as the revised RTL launches it, the
second row returns the first row's figures. Rail-to-rail complementary
levels give the same three rows. This is one schematic point; it
establishes nothing across PVT and nothing was recorded.

## Alternatives considered

- **Delay or invert the multiplexer's clock instead.** Rejected: the two
  select windows cover the whole period, so no clock phase leaves margin on
  both bits, and the data change moves about 0.3 UI with corner.
- **Retiming latches drawn in the custom domain ahead of the multiplexer.**
  Not recommended. They would work, but they add new cells beside a
  signed-off layout to do what one standard-cell register does at this rate.
- **Register both bits on the falling edge.** Rejected: it moves the
  problem from `ser[0]` to `ser[1]` unchanged.
- **Leave the RTL and widen the benches' check only.** Rejected: the
  benches assume the stagger; at 480p this RTL is what feeds the cell.

## Consequences

- `rtl/tmds_serializer.v` changes as in Decision 1. The negative control is
  regenerated from it with the same single swapped-pair defect.
- `verification/tmds_serializer/` gains `final_mux_model.v`, a `wire_bit`
  port on `tmds_tx_chain.v` and two tests; `runner.py` and the CI Yosys
  smoke check elaborate the model.
- `flow/serializer_rate_feasibility.py` reports the half-period transfer and
  the settling budget beside DR-0014's full-period rows. Its 480p verdict
  stands: inside the envelope. The 0.21 ns at 45 % duty is a number for the
  lane timing closure to carry, once there is a clock constraint to close
  `tmds_tx_lane` against (`docs/ROADMAP.md`).
- `rtl/tmds_serializer.v` and the bench are in the pinned item 1 and item 9
  inventories, and this record's index line touches item 10
  (`signoff/attest/`), so those three items are re-attested in the same
  change.
- **Not included**, each following once the phase contract exists:
  generating the complements (`ser` and `clk_half` are single-ended; the
  multiplexer takes pairs) and their skew; aligning the multiplexer's clock
  with the serializer's clock tree; synthesis, place-and-route and timing
  analysis of the lane, which DR-0014 leaves open; PVT evidence at the
  boundary from standard-cell-driven inputs; the dormant 720p60 custom
  reduction. Related and separate: #825 measures the clock-duty term at the
  pads on the same staggered stimulus.

## Status

**Proposed.** Numbering note: DR-0021 is drafted in open PR #856 (issue
#831), so this record is DR-0022, the next available number and not a
renumbering of any prior draft. Cross-references: issue #849; DR-0003,
DR-0012, DR-0013 row 4, DR-0014, DR-0017.
