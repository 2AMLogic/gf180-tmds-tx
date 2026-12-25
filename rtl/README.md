# rtl

Synthesized-domain sources for the DVI-mode TMDS transmitter. This is a
DVI-mode TMDS transmitter component, not an HDMI part -- see `CLAUDE.md`,
"On HDMI, and what may be said".

## What's here

- `tmds_encoder.v` -- one lane's TMDS encoder: transition-minimizing
  XOR/XNOR selection (stage 1) followed by DC-balancing against a
  running-disparity accumulator (stage 2), plus the four fixed control
  characters emitted during blanking. Registered output, one 10-bit TMDS
  character per pixel clock, at a **four-clock-cycle** latency from
  `data`/`de`/`ctrl` to `tmds` (a four-stage pipeline -- `spec/tmds-tx.md`
  DR-0009, superseding DR-0008's two-stage contract; `rst` itself keeps a
  one-cycle latency, see those decision records). Algorithm and
  control-character citation, the four stages' cut points, and the full
  interface/behavior description, are in the file's own header.

- `tmds_serializer.v` -- the 10:1->2:1 half-rate reduction (DR-0012, DR-0014);
  verified by `verification/tmds_serializer/`. Its two output bits launch
  half a `clk_half` period apart (DR-0022): `ser[1]` on the rising edge,
  `ser[0]` on the falling edge, so each is stable throughout the half-period
  the custom final multiplexer passes it in. That costs one half-period
  register transfer (`sh[0]` -> `ser_q0`), which
  `flow/serializer_rate_feasibility.py` checks against the library arcs at
  480p.
- `tmds_tx_lane.v` -- one TMDS lane (DR-0018): `tmds_encoder`, a registered
  2:1 character-source select, and `tmds_serializer`. Per lane it admits an
  external 10-bit character `ext_tmds` and a select `ext_sel` (parameter
  `SEL_MODE`: 2 runtime select, default; 0 encoder only; 1 external only).
  The external port's contract is the encoder's own: one registered character
  per `clk_pix`, bit 0 first. Every character comes wholly from one source;
  `ext_sel` may change at any `clk_pix` boundary; the mux register adds one
  `clk_pix` of latency to both paths (encoder to serializer input: 5 cycles).
  Three-lane use: instantiate it three times sharing `clk_bit`, `clk_pix`,
  `rst`. **Boundary**: this is the digital per-lane module only. It contains
  no HDMI-defined content (no TERC4, guard bands, preambles or packets -- that
  is the consumer's layer, DR-0016) and no claim of HDMI compliance.
  Physical/custom-domain integration and 720p60 timing closure are separate
  work under DR-0014; simulation here shows function, not timing closure.

Verified by `verification/tmds_encoder/` -- see `verification/README.md`
for the verification conventions this repo follows (three-leg plan,
cold-start invocation, pinned toolchain, negative-control rule).

## What's not here yet

- **A ratified full block-level top** (pad ring, custom domain, 720p60
  integration). `tmds_tx_lane.v` is the digital per-lane piece only.
- **Synthesis recipes.** Those live in `flow/`; see `flow/README.md` for a
  guide to the encoder flow. The encoder's synthesis driver invokes Yosys
  directly, and its place-and-route and static timing analysis drivers
  invoke OpenROAD directly
  (`flow/synth_tmds_encoder.py`, `flow/pnr_tmds_encoder.py`,
  `flow/sta_tmds_encoder.py`); these drivers and their append-only
  evidence records under `flow/tmds_encoder/records/` cover `rtl/tmds_encoder.v` alone: every
  synthesis, place-and-route and STA result recorded there is the encoder's.
  `flow/serializer_rate_feasibility.py` is a different kind of check --
  DR-0014's library-delay estimate of the serializer's minimum clock
  period, not a synthesis, P&R or STA run; no such run of `rtl/tmds_serializer.v` is
  recorded (DR-0014, "Consequences").

## The synthesized/custom boundary (DR-0003)

Per `spec/tmds-tx.md` DR-0003, this directory (`rtl/`) is the
**synthesized** side of the synthesized/custom boundary: the TMDS encoder
and a first-stage 10:1->2:1 parallel-to-serial reduction target
`gf180mcu_fd_sc_mcu9t5v0` standard cells at its 3.3 V corner. Everything
past that 2:1 reduction -- the final multiplexer and the custom CML output
driver -- is hand-drawn analog/custom work under `design/` and `layout/`,
not RTL.

DR-0003 also flagged its own open item: whether
`gf180mcu_fd_sc_mcu9t5v0` actually closes timing at the pixel-domain-
derived intermediate rate (5x pixel clock = 371.25 MHz @ 720p60). That
question has two halves, one per clock domain. The encoder is a
pixel-clock block (one 10-bit TMDS character per `clk_pix`), so the Fmax
`flow/sta_tmds_encoder.py` measures (see `flow/README.md`) is a
**pixel-clock** Fmax, checked against the ratified pixel-clock targets; it
says nothing about the 371.25 MHz intermediate rate, which belongs to the
serializer. `tmds_serializer.v` runs in its own half-rate clock domain
(`clk_half`, DR-0012 Decision 1: 371.25 MHz @ 720p60, 135 MHz @ 480p), and
its timing needs its own analysis. DR-0014 answers the rate question from
the library's own delay arcs, via `flow/serializer_rate_feasibility.py`:
the register-to-register sequential floor plus one `mux2_2` level is a
library-delay **lower bound** on any synthesized netlist's period in this
library, not an STA result. At 480p the bound sits comfortably inside the
135 MHz period; at 720p60 it already exceeds the 371.25 MHz period, so the
reduction cannot be synthesized on this library at that rate and DR-0014
moves it to the custom domain. The same script checks the one half-period
path DR-0022 adds (`sh[0]` -> `ser_q0`, rising edge to falling edge): at
480p it closes across the clock's 45-55 % duty band, with +0.21 ns to spare
at 45 % against the post-route floor.

The module has since been synthesized alone and timed **pre-layout** (ideal
clocks, no wire load) at 480p:
[`flow/tmds_serializer/records/20261225-140706-96055957.md`](../flow/tmds_serializer/records/20261225-140706-96055957.md).
The `clk_half`-domain data paths meet timing, but **the divider's own
`clk_bit` path violates by 0.354 ns at `ss_125C_3v00`**, the full-period
margin is smaller than the floor predicted, and `clk_pix` sampled by `pix_d`
is not timeable. No place-and-route or post-route STA of it exists. The
serializer's status is therefore: at 480p, synthesizable but **not shown to
close timing**; at 720p60, an executable reference model for the custom
stage.

No spec changes were made or needed while implementing the encoder: the
DVI 1.0 encoding algorithm did not contradict anything DR-0003 already
decided.
