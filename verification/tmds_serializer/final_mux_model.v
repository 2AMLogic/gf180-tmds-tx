// -----------------------------------------------------------------------
// final_mux_model.v -- VERIFICATION MODEL, not a design deliverable.
//
// A behavioural stand-in for the DR-0003 custom 2:1 multiplexer
// (design/tmds_final_mux.sch), for the one property of it the serializer's
// output must respect: it passes D0 while its clock is high and D1 while
// its clock is low, as sim/tmds-final-mux-eye and
// sim/cml-driver-eye-realmux verify it -- "each word is stable throughout
// the half-UI in which it is selected" (tmds_final_mux_eye.spice).
//
// The model is deliberately not a zero-delay ideal mux:
//
//   - `ser` reaches the mux through a NON-ZERO delay (`SER_DELAY_NS`), the
//     register clock-to-Q of the serializer's output stage. A serializer
//     that launches a bit on the same clock edge that selects it therefore
//     shows up here as that bit changing in the middle of its own
//     selection window -- which is what the real cell turns into a late
//     edge or a runt pulse at the pad.
//   - the clock path has no delay, so the selection windows open exactly
//     on `clk_half`'s edges and the bench can state the requirement
//     without a tolerance: `wire_bit` may change only AT a `clk_half` edge.
//
// `SER_DELAY_NS` = 337 ps is one quarter of the 720p60 UI (1348 ps), which
// is also the tightest `clk_half` selection window the bench runs: large enough that a bit
// launched on the edge that selects it changes squarely inside its own
// window, small enough that a bit launched on the other edge settles
// halfway through the half-period it is NOT selected in. It is a
// functional-model number, not a timing claim -- the real clock-to-Q budget
// is flow/serializer_rate_feasibility.py's half-period check. The unit is
// the bench's (runner.py builds with timescale 1ns/1ps), the same
// convention as every other source this bench elaborates.
//
// The real cell inverts and is cross-connected to the driver; neither
// matters for phase, so the model is non-inverting and single-ended.
//
// Verilog-2005, no vendor extensions -- same rule as the bench it serves.
// -----------------------------------------------------------------------

module tmds_final_mux_model #(
    parameter SER_DELAY_NS = 0.337
) (
    input  wire       clk_half,  // the mux's DDR clock: high selects ser[0]
    input  wire [1:0] ser,       // the serializer's 2-bit word
    output wire       wire_bit   // what the multiplexer puts on the wire
);

  wire [1:0] ser_d;

  assign #(SER_DELAY_NS) ser_d = ser;

  assign wire_bit = clk_half ? ser_d[0] : ser_d[1];

endmodule
