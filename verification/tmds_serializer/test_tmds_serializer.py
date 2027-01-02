"""cocotb testbench for the TMDS serializer DUT (`tmds_serializer`), elaborated
together with the real encoder by `tmds_tx_chain.v`.

Two independent things are verified, both required by issue #159 and, for the
second, by DR-0012's own Consequences section ("its own testbench must verify
the resulting half-rate clock's phase alignment to the bit-rate clock and 50%
duty cycle directly"):

  Leg 1 -- **reduction correctness against the encoder's real output.** The
      bench drives the encoder with random active-video and blanking symbols,
      records the encoder's own `tmds` characters as they appear, records the
      serializer's `ser` word stream, and asserts the second is the LSB-first
      serialization of the first. The expected stream comes from
      `serializer_model.py`, which is written from the interface contract, not
      by transcribing the RTL's structure.

  Leg 2 -- **the divide-by-two's phase alignment and duty cycle**, measured
      directly in simulation time: every `clk_half` edge must coincide with a
      `clk_bit` rising edge, and the high and low half-periods must each be
      exactly one `clk_bit` period.

Both legs run at BOTH ratified operating points (720p60's 742.5 Mbps and
480p's 270 Mbps -- spec/tmds-tx.md #1), because a reduction shown to work at
one rate has not been shown to work at the other.

Leg 2.5 -- **the final multiplexer's input phase (DR-0022).** Both legs above
read `ser` once per `clk_half` period, so they cannot see where inside the
period a bit moves. The custom 2:1 multiplexer passes `ser[0]` while
`clk_half` is high and `ser[1]` while it is low, and needs each bit settled
for the whole half-period it is passed in. `tmds_tx_chain.v` therefore
attaches a behavioural mux (`final_mux_model.v`) with a non-zero delay on
`ser` and none on the clock, and the mux-model tests assert that its output
changes only AT a `clk_half` edge and, read once per half-period, is the
encoder's character stream LSB first. Before DR-0022 the RTL launched both
bits on the rising edge and these tests fail on it: every violation is
`ser[0]` moving a delay into the high half that selects it.

Leg 3 (negative control) is not in this file: runner.py runs this exact same
test module, unmodified, against negative_control/tmds_serializer_broken.v and
asserts it FAILS -- the same three-leg discipline verification/README.md
already applies to the encoder bench.

## On the clock periods used here

The bench uses 1348 ps / 13480 ps (720p60) and 3704 ps / 37040 ps (480p)
rather than the exact 1346.80 ps / 3703.70 ps the ratified rates imply. The
rounding is deliberate and harmless: what this bench checks is FUNCTION (bit
ordering, character cadence, divider ratio and duty cycle), all of which
depend only on the exact 10:1 clk_bit-to-clk_pix ratio, not on the absolute
frequency. Whether the logic closes timing at the real frequency is a static
timing question, not a simulation one -- `flow/serializer_rate_feasibility.py`
and DR-0014 answer that one with measured library arcs, and their answer is
the reason DR-0014 exists. The one absolute number in this bench is the
mux model's 337 ps delay on `ser` (DR-0022), picked to sit inside the
tightest half-period it runs, 1348 ps at 720p60: what it checks is the ORDER
of events -- a bit settles before the half-period that selects it opens --
and the real clock-to-Q budget is that script's half-period check.
"""

from __future__ import annotations

import asyncio
import os
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import cocotb  # noqa: E402
from cocotb.clock import Clock  # noqa: E402
from cocotb.triggers import RisingEdge, Timer  # noqa: E402
from cocotb.utils import get_sim_time  # noqa: E402

import serializer_model as model  # noqa: E402

#: The two ratified operating points, as (label, clk_bit period ps).
#: `ClockPair` derives the clk_pix period; see this module's docstring for why
#: the periods are rounded.
OPERATING_POINTS = (
    ("720p60", 1348),
    ("480p", 3704),
)

#: Settling margin used whenever a signal is read after a clock edge, so the
#: read observes the post-edge value rather than racing the nonblocking
#: assignment. Small compared with any half-period used here.
READ_DELAY_PS = 1


def _now_ps() -> int:
    return int(round(get_sim_time(unit="ps")))


class ClockPair:
    """The bit-rate and pixel-rate clocks, started edge-aligned.

    Both are started with `start_high=True` (cocotb's default), so both go
    high at the same instant and their first rising edges land at one period
    later. Because the pixel period is exactly ten bit periods, every pixel
    rising edge then coincides with a bit rising edge -- which is what
    spec/tmds-tx.md #2's "10:1, edge-aligned" relationship means, and what the
    serializer's character-boundary detector assumes.
    """

    def __init__(self, dut, t_bit_ps: int) -> None:
        t_pix_ps = 10 * t_bit_ps  # spec/tmds-tx.md #2 fixes a 10:1 ratio
        self._bit = Clock(dut.clk_bit, t_bit_ps, unit="ps")
        self._pix = Clock(dut.clk_pix, t_pix_ps, unit="ps")

    def start(self) -> None:
        self._bit.start()
        self._pix.start()

    def stop(self) -> None:
        self._bit.stop()
        self._pix.stop()


#: rtl/tmds_tx_lane.v SEL_MODE this elaboration was built with (DR-0018);
#: set by runner.py. 2 = runtime select, 0 = encoder only, 1 = external only.
SEL_MODE = int(os.environ["TMDS_SEL_MODE"])


async def reset_dut(dut) -> None:
    """Assert reset, hold it across both domains, release on a bit-clock edge."""
    dut.rst.value = 1
    dut.data.value = 0
    dut.ctrl.value = 0
    dut.de.value = 0
    dut.ext_tmds.value = 0
    dut.ext_sel.value = 0
    for _ in range(3):
        await RisingEdge(dut.clk_pix)
    await RisingEdge(dut.clk_bit)
    dut.rst.value = 0
    await RisingEdge(dut.clk_bit)


# ---------------------------------------------------------------------------
# Leg 2: DR-0012 Decision 1's divide-by-two
# ---------------------------------------------------------------------------


async def _divider_edge_log(dut, n_edges: int) -> list[tuple[int, int]]:
    """Record (sim time ps, new level) for the next `n_edges` clk_half edges."""
    log: list[tuple[int, int]] = []
    while len(log) < n_edges:
        await dut.clk_half.value_change
        log.append((_now_ps(), int(dut.clk_half.value)))
    return log


@cocotb.test()
async def test_divider_duty_cycle_and_phase_alignment(dut):
    """DR-0012 Decision 1: exactly 50% duty, every edge on a clk_bit rising edge.

    Checked at both operating points. This is the check DR-0012's own
    Consequences section requires of this block's testbench, in its own words:
    "must verify the resulting half-rate clock's phase alignment to the
    bit-rate clock and 50% duty cycle directly".
    """
    for label, t_bit in OPERATING_POINTS:
        clocks = ClockPair(dut, t_bit)
        clocks.start()
        try:
            await reset_dut(dut)

            # Phase alignment is checked against the clk_bit rising-edge GRID
            # rather than against a concurrently-collected list of edge times:
            # a parallel collector races the divider observer within the same
            # timestep, and a race in the checker would make this test's own
            # verdict depend on scheduler order. One reference edge plus the
            # known period is exact and order-independent -- every clk_bit
            # rising edge is at t_ref + k * t_bit, by construction.
            await RisingEdge(dut.clk_bit)
            t_ref = _now_ps()
            edges = await _divider_edge_log(dut, 21)

            for t, _level in edges:
                assert (t - t_ref) % t_bit == 0, (
                    f"{label}: clk_half edge at {t} ps is {(t - t_ref) % t_bit} ps off "
                    f"the clk_bit rising-edge grid (reference edge {t_ref} ps, period "
                    f"{t_bit} ps) -- the divider is not clocked by clk_bit"
                )

            # Each logged edge is a level change, so the levels alternate and
            # this one assertion is the whole claim: equal high and low times
            # (50% duty) and a period of two clk_bit periods (divide-by-two).
            intervals = [b[0] - a[0] for a, b in zip(edges, edges[1:])]
            assert set(intervals) == {t_bit}, (
                f"{label}: clk_half half-periods {sorted(set(intervals))} ps are not "
                f"all exactly one clk_bit period ({t_bit} ps) -- this is not a "
                "50% duty divide-by-two"
            )

            dut._log.info(
                "%s: divider OK -- %d edges, all on clk_bit rising edges, "
                "every half-period %d ps",
                label,
                len(edges),
                intervals[0],
            )
        finally:
            clocks.stop()


#: Longest wait for `ser` to read 0b11 in the reset test, in `clk_half`
#: periods: ten characters. Both sources get there within three.
SER_ONES_LIMIT = 50

#: `clk_bit` edges over which the reset test reads `clk_half` with `rst` held:
#: two full periods of a divider that kept running.
RESET_HOLD_EDGES = 4


@cocotb.test()
async def test_reset_forces_known_state(dut):
    """Reset clears `ser` with no clk_half edge in between and holds clk_half low.

    The datapath's reset is asynchronous-assert by necessity -- asserting
    `rst` stops `clk_half`, so a synchronous reset in that domain could never
    take effect (see rtl/tmds_serializer.v's "Reset" header section). This
    test is what makes that claim checkable rather than merely asserted: it
    raises `rst` mid-period, with both `ser` bits high, and reads `ser` back
    before any further `clk_half` edge can occur. It then reads `clk_half`
    after each of four `clk_bit` edges: `rst` goes up while `clk_half` is
    high, so a divider that ignores it is low after the first edge too, and
    only the later ones tell the two apart.
    """
    label, t_bit = OPERATING_POINTS[0]
    clocks = ClockPair(dut, t_bit)
    clocks.start()
    try:
        await reset_dut(dut)

        # Fixed inputs, not random ones, so `ser` is known to reach 0b11 and
        # the reset has both bits to clear. The external word is all ones. The
        # encoder sends 0xFF as 0x200 or 0x0FF, and 0x0FF is four 0b11 words;
        # the blanking character still in flight ends on one as well.
        dut.de.value = 1
        dut.data.value = 0xFF
        dut.ext_tmds.value = 0x3FF
        for _ in range(SER_ONES_LIMIT):
            await RisingEdge(dut.clk_half)
            await Timer(READ_DELAY_PS, unit="ps")
            if int(dut.ser.value) == 0b11:
                break
        else:
            raise AssertionError(
                f"{label}: ser never read 0b11 in {SER_ONES_LIMIT} clk_half periods of "
                "all-ones data -- there is no nonzero output for the reset to clear"
            )

        dut.rst.value = 1
        await Timer(READ_DELAY_PS, unit="ps")
        assert int(dut.ser.value) == 0, (
            f"{label}: ser = {dut.ser.value} immediately after rst was asserted, with "
            "no intervening clk_half edge -- the datapath reset is not taking effect"
        )

        for edge in range(1, RESET_HOLD_EDGES + 1):
            await RisingEdge(dut.clk_bit)
            await Timer(READ_DELAY_PS, unit="ps")
            assert int(dut.clk_half.value) == 0, (
                f"{label}: clk_half = 1 after clk_bit edge {edge} of {RESET_HOLD_EDGES} "
                "with rst held -- the divider's synchronous reset is not holding it low"
            )
    finally:
        clocks.stop()


# ---------------------------------------------------------------------------
# Leg 1: reduction correctness against the encoder's real output
# ---------------------------------------------------------------------------


async def _collect_characters(dut, n: int) -> list[int]:
    words: list[int] = []
    while len(words) < n:
        await RisingEdge(dut.clk_pix)
        await Timer(READ_DELAY_PS, unit="ps")
        words.append(int(dut.tmds.value))
    return words


async def _collect_ser_words(dut, n: int) -> list[tuple[int, int]]:
    pairs: list[tuple[int, int]] = []
    while len(pairs) < n:
        await RisingEdge(dut.clk_half)
        await Timer(READ_DELAY_PS, unit="ps")
        value = int(dut.ser.value)
        pairs.append((value & 1, (value >> 1) & 1))
    return pairs


async def _drive_symbols(dut, n: int, rng: random.Random) -> None:
    for _ in range(n):
        # The external port carries unrelated random words so that, in the
        # external-only configuration, this legacy reduction check is not
        # trivially satisfied. ext_sel stays 0 (encoder) in runtime mode.
        dut.ext_tmds.value = rng.randrange(1024)
        if rng.random() < 0.2:
            dut.de.value = 0
            dut.ctrl.value = rng.randrange(4)
        else:
            dut.de.value = 1
            dut.data.value = rng.randrange(256)
        await RisingEdge(dut.clk_pix)


async def _capture_encoder_and_ser(
    dut, n_chars: int, rng: random.Random
) -> tuple[list[int], list[tuple[int, int]]]:
    """Drive symbols and capture the encoder characters and half-rate serializer words."""
    driver = cocotb.start_soon(_drive_symbols(dut, n_chars + 10, rng))
    chars_task = cocotb.start_soon(_collect_characters(dut, n_chars))
    ser_task = cocotb.start_soon(_collect_ser_words(dut, 5 * (n_chars + 4)))

    chars = await chars_task
    pairs = await ser_task
    await driver
    return chars, pairs


def _assert_stream_matches(
    observed: list[int],
    expected: list[int],
    *,
    label: str,
    never_appears: str,
    position: str,
    units: str,
    mismatch: str,
) -> int:
    """Assert `observed` carries the **whole** of `expected`, and return where.

    Finds the first match of the alignment probe, rejects a capture too short
    to hold all of `expected` from there, and reports the first unequal bit as
    an index into the aligned stream. The keyword arguments name the signal
    and its units in the failure messages.
    """
    offset = model.find_alignment(observed, expected)
    assert offset >= 0, (
        f"{label}: {never_appears}.\n"
        f"  expected (first 30 bits): {expected[:30]}\n"
        f"  observed (first {model.ALIGNMENT_PROBE_BITS} {units}): "
        f"{observed[:model.ALIGNMENT_PROBE_BITS]}"
    )

    end = offset + len(expected)
    assert end <= len(observed), (
        f"{label}: aligned at {position} {offset} but only {len(observed)} {units} were "
        f"captured for {len(expected)} expected -- capture too short"
    )
    assert observed[offset:end] == expected, (
        f"{label}: {mismatch} "
        + str(
            next(
                i
                for i, (a, b) in enumerate(zip(observed[offset:end], expected))
                if a != b
            )
        )
    )
    return offset


async def _reduction_check(dut, label: str, t_bit: int, n_chars: int) -> None:
    rng = random.Random(0xA5 ^ t_bit)
    clocks = ClockPair(dut, t_bit)
    clocks.start()
    try:
        await reset_dut(dut)

        chars, pairs = await _capture_encoder_and_ser(dut, n_chars, rng)

        # Skip the first two characters: they are emitted while the shift
        # register still holds reset zeros, which is a start-up artifact
        # rather than a reduction result.
        expected = model.chars_to_bitstream(chars[2:])
        observed = model.ser_words_to_bitstream(pairs)

        offset = _assert_stream_matches(
            observed,
            expected,
            label=label,
            never_appears="the encoder's own character stream never appears on ser",
            position="offset",
            units="bits",
            mismatch="reduction mismatch at bit",
        )

        dut._log.info(
            "%s: reduction OK -- %d encoder characters (%d bits) reproduced exactly "
            "on ser at offset %d",
            label,
            len(chars) - 2,
            len(expected),
            offset,
        )
    finally:
        clocks.stop()


@cocotb.test()
async def test_reduction_matches_encoder_720p60(dut):
    """10-bit character -> 2-bit half-rate words, LSB first, at the 720p60 point."""
    await _reduction_check(dut, *OPERATING_POINTS[0], n_chars=48)


@cocotb.test()
async def test_reduction_matches_encoder_480p(dut):
    """The same check at the 480p fallback point (spec/tmds-tx.md #1)."""
    await _reduction_check(dut, *OPERATING_POINTS[1], n_chars=48)


@cocotb.test()
async def test_ser_word_pairs_are_lsb_first(dut):
    """`ser[0]` carries the earlier bit of each pair.

    The stream comparison accepts any bit offset. Here each character must
    start on `ser[0]`, which the DDR multiplexer emits on the high half of
    `clk_half`. Swapping the bits of every pair can prevent alignment entirely.
    """
    label, t_bit = OPERATING_POINTS[0]
    rng = random.Random(0x5A)
    clocks = ClockPair(dut, t_bit)
    clocks.start()
    try:
        await reset_dut(dut)

        chars, pairs = await _capture_encoder_and_ser(dut, 16, rng)

        expected = model.chars_to_bitstream(chars[2:])
        observed = model.ser_words_to_bitstream(pairs)
        offset = model.find_alignment(observed, expected)
        assert offset >= 0, f"{label}: could not align the ser stream to the encoder"
        # find_alignment matched 60 bits (six 10-bit characters). An even
        # offset preserves the captured (ser[0], ser[1]) boundaries, so the
        # match already proves the order of all 30 pairs in that prefix.
        assert offset % 2 == 0, (
            f"{label}: the encoder's character stream aligns to ser at an ODD bit "
            f"offset ({offset}) -- ser[0]/ser[1] are swapped relative to the "
            "LSB-first order the DDR multiplexer's high half emits"
        )
    finally:
        clocks.stop()


# ---------------------------------------------------------------------------
# DR-0022: the final multiplexer's input contract, watched for the whole of
# every half-period through a behavioural 2:1 mux
# ---------------------------------------------------------------------------

#: Every `clk_half` edge, as (time ps, level `clk_half` takes at that edge).
#: One window of the mux runs from one entry to the next.
Edge = tuple[int, int]

#: Every `wire_bit` change, as (time ps, new value).
Change = tuple[int, int]


async def _watch(handle, log: list) -> None:
    """Append (sim time ps, value) on every change of `handle`, forever."""
    while True:
        await handle.value_change
        log.append((_now_ps(), int(handle.value)))


async def _mux_window_log(dut, n_edges: int) -> tuple[list[Edge], list[Change], int]:
    """Record `clk_half` edges and `wire_bit` changes over `n_edges` edges.

    Returns the edge log, the change log, and the `wire_bit` value in effect
    when logging started (the value the first window inherits unless a
    change at its opening edge replaces it).
    """
    changes: list[Change] = []
    initial = int(dut.wire_bit.value)
    watcher = cocotb.start_soon(_watch(dut.wire_bit, changes))
    edges: list[Edge] = await _divider_edge_log(dut, n_edges)
    watcher.cancel()
    try:
        await watcher
    except asyncio.CancelledError:
        pass
    await Timer(READ_DELAY_PS, unit="ps")
    return edges, changes, initial


def _mux_windows(edges: list[Edge], changes: list[Change], initial: int) -> tuple[list[int], list[tuple[int, int, int]]]:
    """Split the mux output into one bit per half-period, plus its violations.

    Window `i` opens at `edges[i]` and closes at `edges[i + 1]`. Its bit is
    the value in effect just after the opening edge -- a change AT an edge
    is the clock steering the mux to the other input and is exactly what a
    compliant serializer produces; a change strictly inside a window is the
    selected input moving under the mux, which is the defect this leg exists
    for. Returns `(bits, inside)` with one bit per window and, per
    violation, `(window index, ps after the opening edge, clk_half level)`.
    """
    bits: list[int] = []
    inside: list[tuple[int, int, int]] = []
    value = initial
    change_idx = 0
    for i in range(len(edges) - 1):
        t_open, level = edges[i]
        t_close = edges[i + 1][0]
        while change_idx < len(changes) and changes[change_idx][0] <= t_open:
            value = changes[change_idx][1]
            change_idx += 1
        bits.append(value)
        while change_idx < len(changes) and changes[change_idx][0] < t_close:
            inside.append((i, changes[change_idx][0] - t_open, level))
            value = changes[change_idx][1]
            change_idx += 1
    return bits, inside


async def _mux_phase_check(dut, label: str, t_bit: int, n_chars: int) -> None:
    rng = random.Random(0xD2A1 ^ t_bit)
    clocks = ClockPair(dut, t_bit)
    clocks.start()
    try:
        await reset_dut(dut)

        driver = cocotb.start_soon(_drive_symbols(dut, n_chars + 10, rng))
        chars_task = cocotb.start_soon(_collect_characters(dut, n_chars))
        mux_task = cocotb.start_soon(_mux_window_log(dut, 10 * (n_chars + 4)))

        chars = await chars_task
        edges, changes, initial = await mux_task
        await driver

        observed, inside = _mux_windows(edges, changes, initial)
        half_ps = t_bit
        assert not inside, (
            f"{label}: the bit the final multiplexer is passing changed {len(inside)} time(s) "
            "inside its own selection window instead of at a clk_half edge -- a ser bit "
            "is launched on the edge that selects it, so the mux output moves mid-half-UI "
            "(a late edge or a runt pulse at the pad). First violations "
            "(window, ps after the opening edge, clk_half level; ser[0] is passed on 1, "
            f"ser[1] on 0), half-period {half_ps} ps: {inside[:8]}"
        )

        # Same skip as _reduction_check: the first two characters are emitted
        # while the shift register still holds reset zeros.
        expected = model.chars_to_bitstream(chars[2:])
        offset = _assert_stream_matches(
            observed,
            expected,
            label=label,
            never_appears="the encoder's character stream never appears on the wire bit",
            position="window",
            units="half-periods",
            mismatch="wire stream mismatch at half-period",
        )

        # The character's FIRST bit is passed while clk_half is high (ser[0]),
        # and the halves alternate from there: LSB-first on the wire.
        levels = [edges[offset + k][1] for k in range(len(expected))]
        assert set(levels[0::2]) == {1} and set(levels[1::2]) == {0}, (
            f"{label}: the wire stream aligns to the mux's half-periods at window {offset} "
            f"(clk_half {'high' if levels[0] else 'low'}), but the even-position bits are "
            f"passed on levels {sorted(set(levels[0::2]))} and the odd on "
            f"{sorted(set(levels[1::2]))} -- a character's first bit must be passed on a "
            "high half (ser[0]), the second on a low half (ser[1])"
        )

        end = offset + len(expected)
        wire_changes = sum(1 for a, b in zip(observed[offset:end], observed[offset + 1 : end]) if a != b)
        dut._log.info(
            "%s: mux input phase OK -- %d half-periods, %d wire transitions, all at "
            "clk_half edges; %d encoder characters (%d bits) reproduced on the wire bit "
            "at window %d; ser delay through the mux model 337 ps of a %d ps half-period",
            label,
            len(observed),
            wire_changes,
            len(chars) - 2,
            len(expected),
            offset,
            half_ps,
        )
    finally:
        clocks.stop()


@cocotb.test()
async def test_mux_input_stable_while_selected_720p60(dut):
    """DR-0022: through a behavioural 2:1 mux with delayed `ser`, no bit moves
    while it is the selected input, and the wire stream is the encoder's
    characters LSB first. At the 720p60 point."""
    await _mux_phase_check(dut, *OPERATING_POINTS[0], n_chars=48)


@cocotb.test()
async def test_mux_input_stable_while_selected_480p(dut):
    """The same check at the 480p point (spec/tmds-tx.md #1)."""
    await _mux_phase_check(dut, *OPERATING_POINTS[1], n_chars=48)


# ---------------------------------------------------------------------------
# DR-0018: per-cycle source selection against an independent scoreboard
# ---------------------------------------------------------------------------

#: Words the external port must carry exactly: all-zero, all-one, alternating.
SPECIAL_WORDS = (0x000, 0x3FF, 0x2AA, 0x155, 0x001, 0x200)


def _expected_char(sample: dict) -> int:
    """Independent model of the lane's character mux, from sampled inputs.

    Written from the DR-0018 contract, not from the RTL: at each clk_pix edge
    the character presented to the serializer on the NEXT cycle is 0 if rst
    was high, else the whole external word or the whole encoder word per the
    configured select.
    """
    if sample["rst"]:
        return 0
    if SEL_MODE == 0:
        use_ext = 0
    elif SEL_MODE == 1:
        use_ext = 1
    else:
        use_ext = sample["sel"]
    return sample["ext"] if use_ext else sample["enc"]


async def _monitor(dut, samples: list[dict], chars: list[int], n: int) -> None:
    """Per clk_pix edge: sample inputs pre-edge, then read the output post-edge."""
    for _ in range(n):
        await RisingEdge(dut.clk_pix)
        sample = {
            "rst": int(dut.rst.value),
            "sel": int(dut.ext_sel.value),
            "ext": int(dut.ext_tmds.value),
            "enc": int(dut.tmds_enc.value),
        }
        await Timer(READ_DELAY_PS, unit="ps")
        samples.append(sample)
        chars.append(int(dut.tmds.value))


async def _drive_selection(dut, n: int, rng: random.Random) -> None:
    """Arbitrary words, special words, consecutive characters, select toggling."""
    for k in range(n):
        dut.de.value = int(rng.random() < 0.8)
        dut.data.value = rng.randrange(256)
        dut.ctrl.value = rng.randrange(4)
        phase = (k // 8) % 4
        if rng.random() < 0.15:
            dut.ext_tmds.value = rng.choice(SPECIAL_WORDS)
        else:
            dut.ext_tmds.value = rng.randrange(1024)
        if phase == 0:  # select flips every cycle: adjacent-boundary changes
            dut.ext_sel.value = k & 1
        elif phase == 1:  # long run of external characters
            dut.ext_sel.value = 1
        elif phase == 2:  # random
            dut.ext_sel.value = rng.randrange(2)
        else:  # long run of encoder characters
            dut.ext_sel.value = 0
        await RisingEdge(dut.clk_pix)


@cocotb.test()
async def test_source_select_scoreboard(dut):
    """Every character is wholly the selected source's, and reaches `ser`.

    Per-cycle scoreboard on the 10-bit word presented to the serializer, then
    the same words are checked on `ser` through the independent model (a
    mixed-source or mistimed character would corrupt the stream). Includes a
    mid-stream reset; the post-reset segment is checked end to end.
    """
    for label, t_bit in OPERATING_POINTS:
        rng = random.Random(0xC0DE ^ t_bit)
        clocks = ClockPair(dut, t_bit)
        clocks.start()
        try:
            await reset_dut(dut)
            n_pre, n_post = 90, 64
            samples: list[dict] = []
            chars: list[int] = []
            total = n_pre + 4 + n_post
            mon = cocotb.start_soon(_monitor(dut, samples, chars, total))
            await _drive_selection(dut, n_pre, rng)

            # Mid-stream reset while the external source is selected.
            dut.ext_sel.value = 1 if SEL_MODE == 2 else 0
            dut.rst.value = 1
            for _ in range(4):
                await RisingEdge(dut.clk_pix)
            dut.rst.value = 0
            await RisingEdge(dut.clk_pix)
            start_post = len(chars)
            pairs_task = cocotb.start_soon(_collect_ser_words(dut, 5 * (n_post + 4)))
            await _drive_selection(dut, n_post, rng)
            await mon
            pairs = await pairs_task

            expected = [_expected_char(sm) for sm in samples]
            assert len(chars) == len(expected)
            # chars[i] is observed after edge i, so it is a function of sample i.
            for i, (got, want) in enumerate(zip(chars, expected)):
                assert got == want, (
                    f"{label} SEL_MODE={SEL_MODE}: cycle {i}: serializer input "
                    f"0x{got:03x}, expected 0x{want:03x} from sample {samples[i]} "
                    "-- character not wholly from the selected source"
                )
            assert any(sm["rst"] for sm in samples) and chars[n_pre + 1] == 0

            used_ext = {sm["ext"] for sm in samples if not sm["rst"]}
            used_enc = {sm["enc"] for sm in samples if not sm["rst"]}
            if SEL_MODE == 2:
                srcs = [sm["sel"] for sm in samples if not sm["rst"]]
                assert 0 in srcs and 1 in srcs
                assert any(a != b for a, b in zip(srcs, srcs[1:])), "select never changed"
            assert {0x000, 0x3FF, 0x2AA} <= used_ext or len(used_ext) > 40
            assert len(used_enc) > 4

            # Serial stream of the post-reset segment, from the scoreboard words.
            post = expected[start_post : start_post + n_post]
            want_bits = model.chars_to_bitstream(post[2:])
            got_bits = model.ser_words_to_bitstream(pairs)
            _assert_stream_matches(
                got_bits,
                want_bits,
                label=f"{label} SEL_MODE={SEL_MODE}",
                never_appears="post-reset words not on ser",
                position="offset",
                units="bits",
                mismatch="ser stream mismatch after reset at bit",
            )
            dut._log.info("%s SEL_MODE=%d: scoreboard OK over %d cycles", label, SEL_MODE, total)
        finally:
            clocks.stop()
            await Timer(READ_DELAY_PS, unit="ps")


@cocotb.test()
async def test_external_path_is_identical_to_encoder_path(dut):
    """The same character stream gives the same `ser` stream from either source.

    Runtime mode: first run with the encoder selected; record the encoder's
    own characters; replay exactly those words through `ext_tmds` (one cycle
    per word, same cadence) with `ext_sel` = 1 and compare the two `ser`
    streams bit for bit. Static modes cover the single source they elaborate.
    """
    if SEL_MODE != 2:
        return
    label, t_bit = OPERATING_POINTS[1]
    rng = random.Random(0x1D)
    clocks = ClockPair(dut, t_bit)
    clocks.start()
    try:
        await reset_dut(dut)
        n = 40
        chars, pairs = await _capture_encoder_and_ser(dut, n, rng)
        internal_bits = model.ser_words_to_bitstream(pairs)

        await reset_dut(dut)
        dut.ext_sel.value = 1
        ser_task = cocotb.start_soon(_collect_ser_words(dut, 5 * (n + 4)))
        for word in chars:
            dut.ext_tmds.value = word
            await RisingEdge(dut.clk_pix)
        dut.ext_tmds.value = 0
        pairs2 = await ser_task
        external_bits = model.ser_words_to_bitstream(pairs2)

        want = model.chars_to_bitstream(chars[2:])
        o_int = model.find_alignment(internal_bits, want)
        o_ext = model.find_alignment(external_bits, want)
        assert o_int >= 0 and o_ext >= 0, f"{label}: replayed words not found on ser"
        assert internal_bits[o_int : o_int + len(want)] == external_bits[o_ext : o_ext + len(want)]
        assert o_int % 2 == 0 and o_ext % 2 == 0
    finally:
        clocks.stop()
        await Timer(READ_DELAY_PS, unit="ps")
