"""``signoff/attest/item9-analog.json`` lists every shipped bench (issue #969).

    python3 -m unittest sim.tests.test_attest_inventory -v

``klt signoff --attest 9`` checks only the files the inventory declares, so a
bench left out of it is never checked and the attestation still passes. This
test fails on such a bench. The opposite case, a listed file that is not on
disk, already fails the attestation's own ``present`` check.
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
INVENTORY = REPO / "signoff" / "attest" / "item9-analog.json"


class Item9AnalogInventoryTests(unittest.TestCase):
    def test_every_testbench_file_is_listed(self):
        shipped = {
            path.relative_to(REPO).as_posix() for path in REPO.glob("sim/*/testbench/*")
        }
        self.assertTrue(shipped, "no sim/*/testbench/* file found")
        listed = json.loads(INVENTORY.read_text(encoding="utf-8"))["testbenches"]
        missing = sorted(shipped - set(listed))
        self.assertEqual(
            missing,
            [],
            f"not listed in {INVENTORY.relative_to(REPO)}: add each path, then "
            "re-attest item 9 (signoff/README.md, 'Regenerating the record')",
        )


if __name__ == "__main__":
    unittest.main()
