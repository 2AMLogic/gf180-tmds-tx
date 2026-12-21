#!/usr/bin/env python3
"""Tests for the zero-I/O-delay reading in the encoder STA setup-margin text
(issue #477).

Stdlib ``unittest``, no PDK, no ``openroad`` -- run by
``python3 -m unittest discover -s flow/tests`` locally and by CI's PDK-free
``test`` job. Reuses the renderer fixture of ``test_sta_help`` (issue #471);
``render_record`` is a pure string renderer, so ``main()`` and every
OpenROAD-touching helper are never called.

``set_input_delay 0`` / ``set_output_delay 0`` give the encoder the whole
clock period for its I/O paths, which makes them the most optimistic legal
boundary assumptions -- the reading the driver docstring, the generated SDC
and the record's "Constraints applied" paragraph all give. The flow guide's
720p60 setup summary and the record's "Known limitations" item 4 used to call
the same choice *pessimistic*, so the +0.2799 ns worst-corner margin read as
money already set aside for surrounding logic. Both surfaces must now say
what zero I/O delay buys, what a positive external budget does to it, and
that the measurement establishes no integration budget -- while still
reporting the measured slack.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_sta_help as fixture  # noqa: E402

sta = fixture.sta
GUIDE = fixture.GUIDE
prose = fixture.prose

FULL_CYCLE = (
    r"zero input and output delay reserve the full cycle for the encoder's (own )?I/O paths"
)
POSITIVE_BUDGET = (
    r"positive external input or output setup budget reduces (the )?slack on "
    r"the corresponding paths and can change which path limits the block"
)
NO_INTEGRATION_BUDGET = r"result under zero I/O delay establishes no specific integration budget"
OPTIMISTIC = r"most optimistic legal choice"
PESSIMISTIC = r"(?i)pessimistic"
INTERNAL_PATH_INTACT = r"changing only the I/O delays would leave that internal path's slack intact"

WORST = ("ss_125C_3v00", "720p60")
FF = "(rising edge-triggered flip-flop clocked by clk)"


def render(slack: float, r2r_slack: float, startpoint: str, endpoint: str) -> str:
    """A passing record whose whole-design worst setup path is at ``WORST``,
    has ``slack`` and runs ``startpoint`` -> ``endpoint``. ``r2r_slack`` is
    the reported register-to-register slack at that corner. A boundary path
    can have the same reported slack."""
    results = []
    for target, _freq in sta.TARGETS:
        for corner, _desc in sta.CORNERS:
            is_worst = (corner, target) == WORST
            r = fixture.stub_result(corner, target, slack if is_worst else slack + 1.0)
            r.r2r_setup_slack = r2r_slack if is_worst else r.setup_slack + 1.0
            if is_worst:
                r.setup_startpoint, r.setup_endpoint = startpoint, endpoint
            results.append(r)
    return sta.render_record(
        fixture.RID, fixture.WHEN, fixture.PDK, "v0", results, 1000, 10, 5, [], False, "0123456789"
    )


def render_internal_worst(slack: float = 0.2799) -> str:
    """A passing record whose worst path is the archived one: register-to-
    register, flip-flop ``_592_`` -> ``_599_``."""
    return render(slack, slack, f"_592_ {FF}", f"_599_ {FF}")


def render_boundary_worst(slack: float = 0.2799, r2r_slack: float = 0.5) -> str:
    """A passing record whose worst path is an input-port-to-register path."""
    return render(slack, r2r_slack, "data[3] (input port clocked by clk)", f"_587_ {FF}")


def slice_between(text: str, start_marker: str, end_marker: str) -> str:
    start = text.index(start_marker)
    return text[start : text.index(end_marker, start)]


def item4(text: str) -> str:
    """The record's "Known limitations" item 4, as prose."""
    return slice_between(
        text, "The 720p60 setup margin at the worst corner is small", "5. repair_timing -setup upsizes"
    )


class ZeroIoDelayReading:
    def assert_reads_zero_io_delay_as_optimistic(self, text: str) -> None:
        self.assertRegex(text, FULL_CYCLE)
        self.assertRegex(text, POSITIVE_BUDGET)
        self.assertRegex(text, NO_INTEGRATION_BUDGET)
        self.assertRegex(text, OPTIMISTIC)
        self.assertNotRegex(text, PESSIMISTIC)


class GuideSetupSummaryTest(ZeroIoDelayReading, unittest.TestCase):
    def setUp(self):
        text = prose(GUIDE.read_text())
        self.bullet = slice_between(text, "Setup at the 720p60 target", "Setup at the 480p fallback")

    def test_setup_summary_reads_zero_io_delay_as_optimistic(self):
        self.assert_reads_zero_io_delay_as_optimistic(self.bullet)

    def test_setup_summary_keeps_the_measurement(self):
        self.assertIn("ss_125C_3v00 at +0.2799 ns, i.e. 2.1% of the 13.4680 ns period", self.bullet)
        self.assertIn("75.83 MHz", self.bullet)

    def test_setup_summary_names_the_archived_worst_path_as_internal(self):
        self.assertRegex(self.bullet, r"register-to-register \(flip-flop _592_ to flip-flop _599_\)")
        self.assertRegex(self.bullet, INTERNAL_PATH_INTACT)


class RecordMarginParagraphTest(ZeroIoDelayReading, unittest.TestCase):
    def test_margin_paragraph_reads_zero_io_delay_as_optimistic(self):
        self.assert_reads_zero_io_delay_as_optimistic(item4(prose(render_internal_worst())))

    def test_margin_paragraph_reports_the_run_s_own_slack(self):
        text = item4(prose(render_internal_worst(slack=0.1234)))
        self.assertIn("(ss_125C_3v00) has +0.1234 ns of it against a 13.4680 ns period", text)
        self.assertNotIn("0.2799", text)

    def test_margin_paragraph_keeps_an_internal_worst_path_out_of_the_io_budget(self):
        text = item4(prose(render_internal_worst()))
        self.assertIn("_592_", text)
        self.assertIn("_599_", text)
        self.assertRegex(text, r"register-to-register, .*?" + INTERNAL_PATH_INTACT)
        self.assertNotIn("crosses a block boundary", text)

    def test_margin_paragraph_follows_a_worst_path_across_the_boundary(self):
        for r2r_slack in (0.5, 0.2799):
            with self.subTest(r2r_slack=r2r_slack):
                text = item4(prose(render_boundary_worst(slack=0.2799, r2r_slack=r2r_slack)))
                self.assert_reads_zero_io_delay_as_optimistic(text)
                self.assertIn("data[3]", text)
                self.assertIn("_587_", text)
                self.assertIn("crosses a block boundary", text)
                self.assertIn("an external budget on that boundary comes straight off this margin", text)
                self.assertNotIn("is register-to-register", text)

    def test_output_path_tied_with_internal_path(self):
        record = render(0.2799, 0.2799, f"_587_ {FF}", "q[0] (output port clocked by clk)")
        text = item4(prose(record))
        self.assertIn("crosses a block boundary", text)
        self.assertNotIn("is register-to-register", text)

    def test_missing_endpoint_leaves_path_unclassified(self):
        text = item4(prose(render(0.2799, 0.2799, f"_587_ {FF}", "unknown")))
        self.assert_reads_zero_io_delay_as_optimistic(text)
        self.assertNotIn("is register-to-register", text)
        self.assertNotIn("crosses a block boundary", text)

    def test_record_gives_one_reading_of_the_boundary_assumptions(self):
        text = prose(render_internal_worst())
        constraints = slice_between(text, "Constraints applied (", "Results -- 720p60 target")
        self.assertRegex(constraints, OPTIMISTIC)
        self.assertNotRegex(text, PESSIMISTIC)


if __name__ == "__main__":
    unittest.main()
