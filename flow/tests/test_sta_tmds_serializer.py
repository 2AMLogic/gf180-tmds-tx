"""PDK-free checks of the serializer STA driver and its committed netlist."""

from __future__ import annotations

import shutil
import sys
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _fixtures import SHA, tcl_path, touch  # noqa: E402
from test_sdf_record import DriverHarness, sha256  # noqa: E402
from flow import sta_tmds_serializer as sta  # noqa: E402
from flow import synth_tmds_serializer as synth  # noqa: E402
from flow.synth_tmds_encoder import cell_counts  # noqa: E402

ARCHIVED_STA_ID = "20261225-140706-96055957"
DIVIDER_CELL = f"{synth.enc.CELL_PREFIX}dffq_1"
COMMENTED_DIVIDER = f"/* example\n  {DIVIDER_CELL} spare (\n    .Q(clk_half)\n  );\n*/\n"


class RecordProvenance(unittest.TestCase):
    def test_full_and_short_sha_come_from_one_lookup(self) -> None:
        full = "0123456789abcdef" * 2 + "01234567"
        with (
            mock.patch.object(synth.enc, "_git", return_value=f"{full}\n{full[:11]}") as git,
            mock.patch.object(synth.harness, "working_tree_dirty", return_value=False),
        ):
            got = synth.record_provenance()
            _, rid = synth.enc.new_record_id(got["short"])
        git.assert_called_once()
        self.assertEqual(got, {"commit": full, "short": full[:11], "dirty": False})
        self.assertTrue(rid.endswith(f"-{full[:11]}"), rid)

    def test_no_commit_falls_back(self) -> None:
        with (
            mock.patch.object(synth.enc, "_git", return_value=""),
            mock.patch.object(synth.harness, "working_tree_dirty", return_value=False),
        ):
            got = synth.record_provenance()
        self.assertEqual((got["commit"], got["short"]), ("unknown", "nogit"))


class CommittedNetlist(unittest.TestCase):
    def test_sequential_cells(self) -> None:
        flops, latches = synth.sequential_counts(cell_counts(synth.NETLIST_PATH))
        self.assertEqual(latches, {})
        self.assertEqual(sum(flops.values()), 15)

    def test_constrained_flops_are_found_by_their_q_net(self) -> None:
        inst = sta.roles(synth.NETLIST_PATH.read_text())
        self.assertEqual(len(set(inst.values())), len(sta.ROLE_NETS))

    def test_comments_and_single_line_cells_preserve_all_session_templates(self) -> None:
        text = synth.NETLIST_PATH.read_text()
        expected = sta.roles(text)
        # Only the paths before link_design depend on the corner and checkout.
        archive = synth.REPORTS_DIR / f"{ARCHIVED_STA_ID}.sta_{sta.enc.TIMING_CORNER}.tcl"
        templates = {}
        for block in archive.read_bytes().split(b"# ##### session ")[1:]:
            key, script = block.split(b" #####\n", 1)
            commands = script.split(b"link_design tmds_serializer\n", 1)[1]
            templates[key.decode()] = commands.removesuffix(b"exit\n")

        for variant, netlist in (
            ("original", text),
            ("commented divider", text.replace("endmodule", COMMENTED_DIVIDER + "endmodule")),
            ("one line per cell", ";\n".join(" ".join(card.split()) for card in text.split(";"))),
        ):
            with self.subTest(variant=variant):
                inst = sta.roles(netlist)
                self.assertEqual(inst, expected)
                actual = {
                    key: (sta.build_sdc(kind, mhz, duty, inst) + sta.build_queries(kind, inst)).encode()
                    for key, kind, mhz, duty in sta.sessions()
                }
                self.assertEqual(actual, templates)

    def test_last_q_of_each_cell_and_last_driver_of_each_net_win(self) -> None:
        text = synth.NETLIST_PATH.read_text()
        extra = f"  {DIVIDER_CELL} later (\n    .Q(pix_d), .Q( clk_half ) // .Q(fake)\n  );\n"
        inst = sta.roles(text.replace("endmodule", extra + "endmodule"))
        self.assertEqual(inst, {**sta.roles(text), "div": "later"})

    def test_a_netlist_without_the_divider_is_refused(self) -> None:
        with self.assertRaises(sta.StaError):
            sta.roles("module tmds_serializer;\nendmodule\n")


class SharedInputRaceTest(DriverHarness):
    """Replay the archived sessions while synthesis replaces the shared netlist."""

    def setUp(self):
        super().setUp()
        self.original = synth.NETLIST_PATH.read_bytes()
        self.archive = synth.REPORTS_DIR
        self.replace(synth, "NETLIST_PATH", self.root / synth.NETLIST_PATH.name)
        self.replace(synth, "REPORTS_DIR", self.root / "reports")
        self.replace(synth, "RECORDS_DIR", self.root / "records")
        self.replace(synth, "record_provenance", lambda: dict(commit=SHA, short=SHA, dirty=False))
        self.replace(sta, "find_pdk", sta.pnr.find_pdk)
        self.replace(sta.floor, "mux2_i0_to_z_fall_ns", lambda text: 0.1)
        touch(sta.enc.liberty_path(sta.find_pdk()))
        synth.NETLIST_PATH.write_bytes(self.original)

    def archived_logs(self) -> dict[str, str]:
        """Each archived session's log, keyed by the stem of its log path."""
        logs = {}
        for corner in sta.CORNERS:
            path = self.archive / f"{ARCHIVED_STA_ID}.sta_{corner}.log"
            for block in path.read_text().split("##### session ")[1:]:
                key, log = block.split(" #####\n", 1)
                logs[f"{corner}_{key}"] = log
        return logs

    def test_netlist_replaced_between_sessions(self):
        logs = self.archived_logs()
        paths = []
        replacement = self.original + b"// later synthesis\n"

        def time(script, log_path):
            path = tcl_path(script, "read_verilog")
            paths.append(path)
            self.assertEqual(path.read_bytes(), self.original, log_path.name)
            if len(paths) == 12:
                synth.NETLIST_PATH.write_bytes(replacement)
            return 0, logs.pop(log_path.stem)

        with mock.patch.object(sta.pnr, "run_openroad", time):
            self.assertEqual(self.run_driver(sta), (0, ""))
        self.assertEqual(logs, {})
        self.assertEqual(synth.NETLIST_PATH.read_bytes(), replacement)
        (copy,) = set(paths)
        self.assertTrue(copy.is_relative_to(sta.pnr.BUILD_DIR))
        self.assertEqual(len(paths), 30)
        (record,) = synth.RECORDS_DIR.glob("*.md")
        text = record.read_text()
        netlist = "flow/tmds_serializer/netlist/tmds_serializer.synth.v"
        self.assertIn(f"`{netlist}`: `{sha256(self.original)}`", text)
        self.assertNotIn(sha256(replacement), text)
        self.assertNotIn("rtl/tmds_serializer.v", text)
        self.assertNotIn(sha256(synth.RTL_SOURCE.read_bytes()), text)

    def test_an_error_at_exit_zero_stops_before_the_record(self):
        corner, key = list(sta.CORNERS)[1], sta.sessions()[2][0]
        bad = f"{corner}_{key}"
        session = self.archived_logs()[bad].rstrip()
        self.assertTrue(session.endswith("=== END ==="))
        for name, log in (
            ("bracketed error joined to the end marker", session + "[ERROR STA-0123] cannot read"),
            ("Error: joined to the end marker", session + "Error: cannot read"),
            ("line-start Error without a colon", session + "\nError cannot read"),
            ("missing end marker", session.removesuffix("=== END ===")),
        ):
            with self.subTest(name):
                logs = {**self.archived_logs(), bad: log}
                launched = []

                def time(script, log_path):
                    launched.append(log_path.stem)
                    return 0, logs[log_path.stem]

                with mock.patch.object(sta.pnr, "run_openroad", time):
                    code, err = self.run_driver(sta)
                self.assertEqual(code, 1)
                self.assertIn(f"ERROR: openroad failed for {corner} {key} -- see ", err)
                self.assertEqual(launched[-1], bad)
                self.assertEqual(list(synth.RECORDS_DIR.glob("*.md")), [])

    def test_flip_flops_are_checked_on_the_copied_revision(self):
        # The shared netlist has all the flops, but the revision we copied lacks them.
        copy = self.root / "without_flops.v"
        copy.write_text(f"module tmds_serializer;\n{COMMENTED_DIVIDER}endmodule\n")
        with (
            mock.patch.object(sta.pnr, "copy_inputs", return_value=(copy,)),
            mock.patch.object(sta.pnr, "run_openroad") as launch,
        ):
            code, err = self.run_driver(sta)
        self.assertEqual(code, 1)
        self.assertEqual(err, f"ERROR: no flip-flop drives {sorted(sta.ROLE_NETS.values())} in the netlist\n")
        launch.assert_not_called()

    def test_failed_copy_stops_before_timing(self):
        with (
            mock.patch.object(shutil, "copyfile", side_effect=OSError("disk full")),
            mock.patch.object(sta.pnr, "run_openroad") as launch,
        ):
            self.assertEqual(self.run_driver(sta), (1, "ERROR: disk full\n"))
        launch.assert_not_called()
        self.assertEqual(list(synth.RECORDS_DIR.glob("*.md")), [])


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

    def test_a_lookup_parses_once_and_reads_its_own_logs(self) -> None:
        first = {("c", "k"): "=== A ===\n 1.0 slack (MET)\n=== END ===\n"}
        second = {("c", "k"): "=== A ===\n 2.0 slack (MET)\n=== END ===\n"}
        with mock.patch.object(sta, "slack", wraps=sta.slack) as parse:
            read = sta.slack_lookup(first)
            self.assertEqual((read("c", "k", "A"), read("c", "k", "A")), (1.0, 1.0))
            self.assertEqual(sta.slack_lookup(second)("c", "k", "A"), 2.0)
        self.assertEqual(parse.call_count, 2)


if __name__ == "__main__":
    unittest.main()
