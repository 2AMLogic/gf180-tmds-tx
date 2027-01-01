"""Every digital flow module loads under one name, ``flow.<name>``.

A sibling imported by its bare name is a second module object: a patch to one
copy misses the callers of the other, and ``except SynthError`` misses the
other copy's exception class. Importing them also leaves the caller's search
path alone: only a direct file launch adds the checkout root.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

#: Runs in a fresh interpreter: this process's ``sys.modules`` and
#: ``sys.path`` already carry whatever the other tests put there.
PROBE = """\
import importlib
import json
import sys
from pathlib import Path

repo = Path(sys.argv[1])
sys.path.insert(0, str(repo))
stems = sorted(
    path.stem for path in (repo / "flow").glob("*.py") if path.name != "__init__.py"
)
before = list(sys.path)
for stem in stems:
    importlib.import_module(f"flow.{stem}")
print(json.dumps([before, sys.path]))
print(*(stem for stem in stems if stem in sys.modules))
"""


class ModuleIdentityTests(unittest.TestCase):
    def test_direct_script_uses_local_flow_package(self):
        driver = REPO_ROOT / "flow" / "pnr_tmds_encoder.py"
        with tempfile.TemporaryDirectory() as tmp:
            other_flow = Path(tmp) / "flow"
            other_flow.mkdir()
            (other_flow / "__init__.py").touch()
            proc = subprocess.run(
                [sys.executable, str(driver), "--help"],
                cwd=tmp,
                env={**os.environ, "PYTHONPATH": tmp},
                capture_output=True,
                text=True,
            )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn(driver.name, proc.stdout)

    def test_package_imports_keep_qualified_names_and_search_path(self):
        proc = subprocess.run(
            [sys.executable, "-c", PROBE, str(REPO_ROOT)],
            capture_output=True,
            text=True,
            check=False,
            cwd=REPO_ROOT,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        paths, bare_names = proc.stdout.split("\n", 1)
        before, after = json.loads(paths)
        self.assertEqual(after, before, "importing flow modules changed sys.path")
        self.assertEqual(bare_names.split(), [])


if __name__ == "__main__":
    unittest.main()
