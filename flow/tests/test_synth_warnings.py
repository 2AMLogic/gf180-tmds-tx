#!/usr/bin/env python3
"""Both synthesis drivers explain every warning in the Yosys log or refuse the run.

Issue #2047. A net with no driver reaches the log in one of two ways: ABC
ties it to 0 and says so on an ``ABC: Warning:`` line when logic reads it,
and Yosys's ``check`` reports it otherwise. The encoder driver used to skip
the first and excuse the second, and the serializer driver refused nothing.

A ``yowasp-yosys`` log can end before either line, so the recipe also has to
make Yosys itself fail: the recipe tests here hold a ``check -assert`` on each
side of mapping. The second can only tell a real missing driver from a
flip-flop's output once it knows the cells' pin directions, so they also hold
the ``read_liberty -lib`` line to its place just before it.

Stdlib only; runs with no PDK, Yosys or git. Each driver's ``main()`` runs
against a stubbed Yosys that writes a one-cell netlist and returns the log
under test.
"""

from __future__ import annotations

import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _fixtures import SHA, tcl_path  # noqa: E402
from flow import synth_tmds_encoder as synth  # noqa: E402
from flow import synth_tmds_serializer as serializer  # noqa: E402

# The two lines ABC prints on every run, as native Yosys relays them.
MULTI_OUTPUT = 'ABC: Warning: Detected 6 multi-output cells (for example, "gf180mcu_fd_sc_mcu9t5v0__addf_1").'
COMBINATIONAL = 'ABC: Warning: The network is combinational (run "fraig" or "fraig_sweep").'

# One undriven net, as each tool reports it: read by logic, driving a port
# bit, and read only by a cell input.
UNDRIVEN = (
    'ABC: Warning: Constant-0 drivers added to 1 non-driven nets in network "netlist":',
    "Warning: Wire tmds_serializer.\\ser [0] is used but has no driver.",
    "Warning: Wire tmds_serializer.\\pix_in is used but has no driver.",
)


class SynthesisWarningTest(unittest.TestCase):
    def run_driver(self, driver, warnings: tuple[str, ...], argv: tuple[str, ...] = ()):
        """``(exit status, stderr, records written)`` for a run whose log has ``warnings``."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        pdk = synth.Pdk(root / "pdk", "gf180mcuD", "test")
        lib = pdk.path / "libs.ref" / synth.STD_CELL_LIB / "lib"
        lib.mkdir(parents=True)
        for corner in (synth.STD_CELL_CORNER, synth.TIMING_CORNER):
            (lib / f"{synth.STD_CELL_LIB}__{corner}.lib").touch()
        # Include a valid area so the serializer cannot fail for a missing one.
        log = "\n".join([f"Chip area for module '\\{driver.TOP}': 12.34", *warnings, ""])

        def run_yosys(args, log_path):
            script = args[1] if args[0] == "-p" else Path(args[1]).read_text()
            netlist = tcl_path(script, "write_verilog -noattr")
            netlist.write_text(f"  {synth.CELL_PREFIX}inv_1 u1 (\n  );\n")
            return 0, log

        records = root / "records"
        netlist = root / "netlist" / "netlist.v"
        netlist.parent.mkdir()
        netlist.write_text("previous netlist\n")
        with (
            mock.patch.object(sys, "argv", [f"synth_{driver.TOP}.py", *argv]),
            mock.patch.multiple(
                driver,
                NETLIST_PATH=netlist,
                REPORTS_DIR=root / "reports",
                RECORDS_DIR=records,
                find_pdk=mock.Mock(return_value=pdk),
            ),
            mock.patch.multiple(
                synth,
                run_yosys=run_yosys,
                yosys_version=mock.Mock(return_value="stub"),
                _git=mock.Mock(return_value=SHA),
                working_tree_dirty=mock.Mock(return_value=False),
            ),
            mock.patch.object(
                serializer,
                "record_provenance",
                return_value={"commit": SHA, "short": SHA, "dirty": False},
            ),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()) as stderr,
        ):
            status = driver.main()
        if status:
            self.assertEqual(netlist.read_text(), "previous netlist\n")
        return status, stderr.getvalue(), sorted(records.glob("*.md"))

    def test_undriven_net_refuses_the_run(self) -> None:
        for driver in (synth, serializer):
            for warning in UNDRIVEN:
                for argv in ((), ("--no-record",)):
                    with self.subTest(top=driver.TOP, warning=warning, argv=argv):
                        log = (MULTI_OUTPUT, warning, COMBINATIONAL)
                        status, stderr, records = self.run_driver(driver, log, argv)
                        self.assertEqual(status, 1)
                        self.assertEqual(
                            stderr,
                            "ERROR: unexplained synthesis warning(s) -- fix the cause, or "
                            f"explain a benign one in _KNOWN_WARNINGS\n  {warning}\n",
                        )
                        self.assertEqual(records, [])

    def test_abc_notes_of_every_run_are_recorded_with_their_explanations(self) -> None:
        for driver in (synth, serializer):
            for prefix in ("ABC: ", ""):  # native Yosys, then yowasp-yosys
                with self.subTest(top=driver.TOP, prefix=prefix):
                    log = tuple(line.removeprefix("ABC: ") for line in (MULTI_OUTPUT, COMBINATIONAL))
                    log = tuple(prefix + line for line in log)
                    status, stderr, records = self.run_driver(driver, log)
                    self.assertEqual((status, stderr), (0, ""))
                    [record] = records
                    text = record.read_text()
                    for warning in log:
                        explanation = synth.explain_warning(warning)
                        self.assertIsNotNone(explanation)
                        self.assertEqual(text.count(f"  - `{warning}` -- {explanation}\n"), 1)
                    self.assertNotIn("no driver", text)

    def recipe(self) -> list[str]:
        return synth.build_yosys_script(
            rtl_source=Path("top.v"),
            top="top",
            abc_target_ps=1,
            netlist_path=Path("top.synth.v"),
            timing_liberty=Path("timing.lib"),
            nominal_liberty=Path("nominal.lib"),
            constr_path=Path("top.constr"),
        ).splitlines()

    def test_recipe_fails_on_an_undriven_net_before_mapping_can_hide_it(self) -> None:
        lines = self.recipe()
        mapping = lines.index("dfflibmap -liberty timing.lib")
        self.assertEqual(lines[mapping - 1], "check -assert")
        self.assertLess(mapping, next(i for i, line in enumerate(lines) if line.startswith("abc ")))

    def test_recipe_fails_on_an_undriven_net_in_the_mapped_netlist(self) -> None:
        self.assertEqual(
            self.recipe()[-3:],
            [
                "read_liberty -lib timing.lib",
                "check -noinit -assert",
                "write_verilog -noattr top.synth.v",
            ],
        )


if __name__ == "__main__":
    unittest.main()
