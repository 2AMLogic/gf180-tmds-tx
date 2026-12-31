"""Every digital flow module loads under one name, ``flow.<name>``.

A sibling imported by its bare name is a second module object: a patch to one
copy misses the callers of the other, and ``except SynthError`` misses the
other copy's exception class.
"""

from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

#: Runs in a fresh interpreter: this process's ``sys.modules`` and
#: ``sys.path`` already carry whatever the other tests put there.
PROBE = """\
import importlib
import sys
from pathlib import Path

repo = Path(sys.argv[1])
sys.path.insert(0, str(repo))
stems = sorted(path.stem for path in (repo / "flow").glob("*.py"))
for stem in stems:
    importlib.import_module(f"flow.{stem}")
print(*(stem for stem in stems if stem in sys.modules))
"""


class ModuleIdentityTests(unittest.TestCase):
    def test_no_flow_module_is_also_loaded_under_its_bare_name(self):
        proc = subprocess.run(
            [sys.executable, "-c", PROBE, str(REPO_ROOT)],
            capture_output=True,
            text=True,
            check=False,
            cwd=REPO_ROOT,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.split(), [])


if __name__ == "__main__":
    unittest.main()
