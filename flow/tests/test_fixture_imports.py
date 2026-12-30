"""Every user of ``_fixtures`` must import by its dotted name too.

Discovery puts ``flow/tests`` on the import path, which hides a consumer that
relies on it; ``python3 -m unittest flow.tests.<module>...`` does not.
"""

from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent


class DottedNameImportTest(unittest.TestCase):
    def test_fixture_consumers_import_from_the_repo_root(self) -> None:
        consumers = [
            path.stem
            for path in sorted(TESTS.glob("test_*.py"))
            if "\nfrom _fixtures import " in path.read_text(encoding="utf-8")
        ]
        self.assertTrue(consumers)
        for name in consumers:
            with self.subTest(module=name):
                # A fresh interpreter: this one already has flow/tests on its path.
                proc = subprocess.run(
                    [sys.executable, "-c", f"import flow.tests.{name}"],
                    capture_output=True,
                    text=True,
                    cwd=TESTS.parents[1],
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)


if __name__ == "__main__":
    unittest.main()
