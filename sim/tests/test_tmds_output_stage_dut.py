"""Offline checks for the extracted mux and schematic driver used by both eye benches."""

import re
import sys
import tempfile
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from _dut_netlist import REPO_ROOT, _logical_cards  # noqa: E402
from _harness_fixtures import SIM_DIR, tb_mod  # noqa: E402
from harness.report import write_netlist_snapshot  # noqa: E402

DUT = REPO_ROOT / "layout/sim/tmds_output_stage_dut.spice"
MUX = DUT.with_name("tmds_final_mux_dut.spice")
BASELINE = SIM_DIR / "dut/tmds_output_stage.spice"
BENCHES = ("tmds-final-mux-eye", "cml-driver-eye-realmux")


class OutputStageTests(unittest.TestCase):
    def test_sources_are_inlined_verbatim(self):
        circuit = DUT.read_bytes()
        driver = re.search(
            rb"(?ims)^\.subckt cml_driver\b.*?^\.ends\b[^\n]*\n", BASELINE.read_bytes()
        )
        self.assertIsNotNone(driver)
        self.assertIn(driver[0], circuit)
        self.assertIn(MUX.read_bytes(), circuit)
        self.assertCountEqual(
            re.findall(rb"(?m)^\.subckt\s+(\S+)", circuit.lower()),
            [b"tmds_final_mux", b"tmds_final_mux_extracted", b"cml_driver"],
        )
        self.assertNotRegex(circuit.lower(), rb"(?m)^\s*\.(?:inc|include|lib)\b")

    def test_bench_instances_and_probes_resolve_through_dut_override(self):
        cells = {}
        for name, pins, body in re.findall(
            r"(?ms)^\.subckt (\S+) ([^\n]+)\n(.*?)^\.ends\b", DUT.read_text().lower()
        ):
            # In the two public cells the nodes belong to the wrapper's core
            # call or the driver's PDK MOS calls. Exclude ports and parameters.
            nets = re.findall(
                r"(?m)^x\S+ (.+?) (?:tmds_final_mux_extracted|nfet_03v3)\b", body
            )
            ports = pins.split()
            internal_nodes = set(" ".join(nets).split()) - set(ports)
            cells[name] = (len(ports), internal_nodes)

        for bench in BENCHES:
            with self.subTest(bench=bench), tempfile.TemporaryDirectory() as tmp:
                tb = tb_mod.load(SIM_DIR / bench, dut=DUT.relative_to(REPO_ROOT))
                self.assertEqual(tb.dut, DUT)
                self.assertEqual(tb.dut_provenance_class, "extracted")
                instances = {}
                for card in _logical_cards(tb.netlist_text):
                    if card.lower().startswith("x"):
                        instance, *nets, cell = card.lower().split()
                        self.assertIn(cell, cells, card)
                        self.assertEqual(len(nets), cells[cell][0], card)
                        instances[instance] = cell
                self.assertEqual(set(instances.values()), {"tmds_final_mux", "cml_driver"})

                expressions = " ".join(tb.measure.values()).lower()
                probes = set(re.findall(r"\bv\((x\w+)\.([^)]+)\)", expressions))
                self.assertTrue(probes)
                for instance, node in probes:
                    self.assertIn(node, cells[instances[instance]][1], f"v({instance}.{node})")

                snapshot = write_netlist_snapshot(tb, Path(tmp), "override")
                self.assertIn(DUT.read_bytes(), snapshot.read_bytes())


if __name__ == "__main__":
    unittest.main()
