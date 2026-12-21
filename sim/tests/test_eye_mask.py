"""Exercise the bench's generated eye-mask expressions on synthetic ngspice vectors."""

import json
import shutil
import subprocess
import unittest
from pathlib import Path


TB = Path(__file__).resolve().parents[1] / "cml-driver-eye-mask/testbench/tb.json"


@unittest.skipUnless(shutil.which("ngspice"), "requires ngspice")
class EyeMaskTests(unittest.TestCase):
    def check_opening(self, rails, expected_height, expected_margin, passes):
        bench = json.loads(TB.read_text())
        # Two samples per phase bin, one for each bit value. Each comb selects
        # just its own sample of the differential waveform.
        samples = " ".join(f"({v})" for pair in rails for v in pair)
        deck = ["Synthetic eye", ".control", f"compose v(vd_c2) values {samples}"]
        for i in range(len(rails)):
            for offset, bit in enumerate((1, 0)):
                gate = " ".join(str(int(j == 2 * i + offset)) for j in range(2 * len(rails)))
                deck.append(f"compose v(comb{bit}_{i}) values {gate}")
        for name, expression in bench["measure"].items():
            if "_c2" in name:
                deck.append(f"let m_{name} = {expression}")
        floor = bench["checks"]["eyemask_margin_c2"]["min"]
        deck.extend([
            f"let passes = m_eyemask_margin_c2 >= {floor}",
            "print m_eyeh_max_c2 m_eyemask_margin_c2 passes",
            "quit", ".endc", ".end",
        ])
        result = subprocess.run(
            ["ngspice", "-n", "-b"], input="\n".join(deck) + "\n",
            text=True, capture_output=True, check=True,
        )
        values = dict(line.split(" = ") for line in result.stdout.splitlines() if " = " in line)
        self.assertAlmostEqual(float(values["m_eyeh_max_c2"]), expected_height)
        self.assertAlmostEqual(float(values["m_eyemask_margin_c2"]), expected_margin)
        self.assertEqual(bool(float(values["passes"])), passes)

    def test_alternating_rails_share_only_one_tenth_volt(self):
        self.check_opening([(0.25, -0.05), (0.05, -0.25)] * 4, 0.30, 0.10, False)

    def test_constant_opening_at_floor_passes(self):
        self.check_opening([(0.1, -0.1)] * 8, 0.20, 0.20, True)

    def test_last_six_bins_can_win(self):
        self.check_opening([(0.02, 0)] * 2 + [(0.4, 0.1)] * 6, 0.30, 0.30, True)
