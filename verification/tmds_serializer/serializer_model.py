"""Independent reference model for `rtl/tmds_serializer.v`.

Written from the interface contract in the RTL's own header comment and in
`spec/decisions/0014-serializer-rate-ceiling-and-microarchitecture.md` --
deliberately NOT by transcribing the RTL's shift-register structure, so an
error in the structure cannot be reproduced identically here. This module
knows only:

  * a TMDS character is transmitted **LSB first** (bit 0 of the encoder's
    `tmds[9:0]` is the first bit on the wire);
  * the serializer emits it as five successive 2-bit words, `ser[0]` being
    the earlier bit of each pair;
  * the divide-by-two output is high for exactly one `clk_bit` period and
    low for exactly one, starting low out of reset.

Everything the bench asserts is derived from those three sentences.
"""

from __future__ import annotations

ALIGNMENT_PROBE_BITS = 60


def char_to_bits(word: int) -> list[int]:
    """One 10-bit TMDS character as its on-the-wire bit order (LSB first)."""
    if not 0 <= word < 1024:
        raise ValueError(f"not a 10-bit TMDS character: {word!r}")
    return [(word >> i) & 1 for i in range(10)]


def char_to_ser_words(word: int) -> list[tuple[int, int]]:
    """One character as the five (ser[0], ser[1]) pairs the DUT must emit."""
    bits = char_to_bits(word)
    return [(bits[2 * k], bits[2 * k + 1]) for k in range(5)]


def chars_to_bitstream(words: list[int]) -> list[int]:
    """Concatenate characters into the bit sequence that must appear on the wire."""
    stream: list[int] = []
    for word in words:
        stream.extend(char_to_bits(word))
    return stream


def ser_words_to_bitstream(pairs: list[tuple[int, int]]) -> list[int]:
    """Flatten observed (ser[0], ser[1]) pairs into a wire-order bit sequence."""
    stream: list[int] = []
    for lo, hi in pairs:
        stream.append(lo)
        stream.append(hi)
    return stream


def find_alignment(observed: list[int], expected: list[int]) -> int:
    """Index in `observed` where `expected` starts, or -1.

    The divider phase after reset affects the elapsed time from the pixel
    edge to the first bit. Match the prefix of `expected` in `observed`
    so the stream check can compare bit order in either phase.
    """
    probe = expected[:ALIGNMENT_PROBE_BITS]
    probe_len = len(probe)
    if probe_len < ALIGNMENT_PROBE_BITS:
        raise ValueError("expected stream shorter than the alignment probe")
    for offset in range(len(observed) - probe_len + 1):
        if observed[offset : offset + probe_len] == probe:
            return offset
    return -1
