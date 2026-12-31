#!/usr/bin/env python3
"""Remove dead ties from the synthesized netlist for OpenROAD (issue #384)."""

from __future__ import annotations

import re

#: A top-level continuous assignment in the written netlist, e.g.
#: `  assign cnt[0] = 1'h0;` or `  assign word_keep_s3[9:8] = { 1'h0, qm8_s3 };`.
ASSIGN_RE = re.compile(
    r"^  assign (?P<net>\w+)\[(?P<msb>\d+)(?::(?P<lsb>\d+))?\] = (?P<rhs>[^;]+);\n",
    re.MULTILINE,
)


class SynthAssignError(ValueError):
    """A top-level continuous assignment violates the dead-tie contract.

    Either it is not the recognized bit-select form, or one of the bits it
    drives is actually read somewhere else in the same netlist -- dropping
    it would lose its driver.
    """


def strip_dead_tie_assigns(text: str) -> str:
    """Strip top-level bit-select assignments or raise if any are unrecognized or live."""
    all_assigns = re.findall(r"^  assign .*$", text, re.MULTILINE)
    removed: list[re.Match[str]] = []

    def remove_assign(match: re.Match[str]) -> str:
        removed.append(match)
        return ""

    without_assigns, recognized = ASSIGN_RE.subn(remove_assign, text)
    if len(all_assigns) != recognized:
        raise SynthAssignError(
            f"netlist has {len(all_assigns)} top-level continuous assignment(s) but only "
            f"{recognized} match the bit-select dead-tie form -- an unrecognized "
            "assignment cannot be dropped; investigate the netlist before using it"
        )

    # Check individual bits even for a range LHS such as word_keep_s3[9:8].
    # A literal search also catches cell pins such as .A(cnt[0]).
    live = [target for target in assign_target_bits(removed) if target in without_assigns]
    if live:
        raise SynthAssignError(
            "netlist contains top-level continuous assignment(s) whose target bits "
            f"are actually read: {', '.join(live)} -- dropping the assignment would "
            "lose its driver; investigate the netlist before using it"
        )
    return without_assigns


def assign_target_bits(removed: list[re.Match[str]]) -> list[str]:
    """Every ``<net>[<bit>]`` the removed assignments drive."""
    targets: list[str] = []
    for m in removed:
        msb = int(m.group("msb"))
        lsb = int(m.group("lsb")) if m.group("lsb") is not None else msb
        lo, hi = min(msb, lsb), max(msb, lsb)
        targets.extend(f"{m.group('net')}[{bit}]" for bit in range(lo, hi + 1))
    return targets
