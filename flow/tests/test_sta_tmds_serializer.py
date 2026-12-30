"""PDK-free checks of the serializer STA driver and its committed netlist."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from flow import sta_tmds_serializer as sta  # noqa: E402
from flow import synth_tmds_serializer as synth  # noqa: E402
from flow.synth_tmds_encoder import cell_counts  # noqa: E402


class CommittedNetlist(unittest.TestCase):
    def test_sequential_cells(self) -> None:
        flops, latches = synth.sequential_counts(cell_counts(synth.NETLIST_PATH))
        self.assertEqual(latches, {})
        self.assertEqual(sum(flops.values()), 15)

    def test_constrained_flops_are_found_by_their_q_net(self) -> None:
        inst = sta.roles(synth.NETLIST_PATH.read_text())
        self.assertEqual(len(set(inst.values())), len(sta.ROLE_NETS))

    def test_a_netlist_without_the_divider_is_refused(self) -> None:
        with self.assertRaises(sta.StaError):
            sta.roles("module tmds_serializer;\nendmodule\n")


class Constraints(unittest.TestCase):
    INST = {role: f"_{role}_" for role in sta.ROLE_NETS}

    def test_duty_moves_only_the_falling_edge(self) -> None:
        for duty, shift in ((0.45, "-0.3704"), (0.5, "0.0000"), (0.55, "0.3704")):
            sdc = sta.build_sdc("half", 135.0, duty, self.INST)
            self.assertIn(f"-edge_shift {{0 {shift} 0}} [get_pins _div_/Q]", sdc)

    def test_clk_pix_port_gets_no_clock_or_delay(self) -> None:
        sdc = sta.build_sdc("half", 135.0, 0.5, self.INST)
        self.assertIn("create_clock -name clk_pix -period 37.0370\n", sdc)
        self.assertNotIn("get_ports clk_pix", sdc)

    def test_divider_session_declares_no_generated_clock(self) -> None:
        self.assertNotIn("generated", sta.build_sdc("div", 135.0, 0.5, self.INST))


class Parsing(unittest.TestCase):
    def test_slack(self) -> None:
        log = "=== A ===\nPrevious run: 1.0 slack (MET)\n   -0.3541   slack (VIOLATED)\n=== END ===\n"
        self.assertEqual(sta.slack(log, "A"), -0.3541)

    def test_a_section_with_no_path_is_an_error(self) -> None:
        with self.assertRaisesRegex(sta.StaError, "^section A reports no constrained path$"):
            sta.slack("=== A ===\nNo paths found.\n=== B ===\n 1.0 slack (MET)\n", "A")

    def test_missing_section(self) -> None:
        with self.assertRaisesRegex(sta.encsta.StaError, "^section 'A' missing from OpenSTA log$"):
            sta.slack("=== B ===\n 1.0 slack (MET)\n", "A")


if __name__ == "__main__":
    unittest.main()
