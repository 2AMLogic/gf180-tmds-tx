"""The two simulation launchers load the harness under one name.

``sim/run_corners.py`` and ``sim/run_spot_campaign.py`` are launched by file
path (CI, ``sim/env.sh``, the Spot fleet). Only that launch puts ``sim/`` on
the search path and loads the harness as bare ``harness``. Imported as
``sim.<launcher>``, or run with ``-m``, a launcher takes ``main`` from
``sim.harness`` and leaves the caller's search path alone: a bare ``harness``
loaded beside ``sim.harness`` is a second copy of every harness module's
state.

    python3 -m unittest discover -s sim/tests -v
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

#: Launcher stem -> the harness module whose ``main`` it runs.
LAUNCHERS = {"run_corners": "cli", "run_spot_campaign": "spot_campaign"}

#: Runs in a fresh interpreter: this process's ``sys.modules`` and
#: ``sys.path`` already carry whatever the other tests put there.
PROBE = """\
import importlib
import json
import sys

sys.path.insert(0, sys.argv[1])
launchers = json.loads(sys.argv[2])
mains = {
    stem: importlib.import_module(f"sim.harness.{entry}").main
    for stem, entry in launchers.items()
}
before = list(sys.path)
other_main = [
    stem for stem in launchers
    if importlib.import_module(f"sim.{stem}").main is not mains[stem]
]
bare = sorted(name for name in sys.modules if name.split(".")[0] == "harness")
print(json.dumps({"before": before, "after": sys.path, "other_main": other_main, "bare": bare}))
"""


def _python(*argv: str, cwd: Path | str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, *argv], capture_output=True, text=True, check=False, cwd=cwd
    )


class LauncherImportTests(unittest.TestCase):
    def test_package_import_keeps_one_harness_and_the_search_path(self):
        with tempfile.TemporaryDirectory() as outside:
            proc = _python("-I", "-c", PROBE, str(REPO_ROOT), json.dumps(LAUNCHERS), cwd=outside)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        seen = json.loads(proc.stdout)
        self.assertEqual(seen["after"], seen["before"], "importing a launcher changed sys.path")
        self.assertEqual(seen["other_main"], [], "main is not sim.harness's own")
        self.assertEqual(seen["bare"], [], "the harness was loaded a second time")

    def test_file_and_module_launches_run_the_same_command(self):
        """Isolated Python from outside the checkout has neither the script's
        directory nor the caller's on its path, so the file launch resolves
        the harness only through the launcher's own startup setup."""
        for stem in LAUNCHERS:
            with self.subTest(launcher=stem), tempfile.TemporaryDirectory() as outside:
                by_file = _python(
                    "-I", str(REPO_ROOT / "sim" / f"{stem}.py"), "--help", cwd=outside
                )
                by_module = _python("-m", f"sim.{stem}", "--help", cwd=REPO_ROOT)
                self.assertEqual(by_file.returncode, 0, by_file.stderr)
                self.assertEqual(by_module.returncode, 0, by_module.stderr)
                self.assertTrue(by_file.stdout.startswith(f"usage: {stem}.py"), by_file.stdout)
                self.assertEqual(by_module.stdout, by_file.stdout)


if __name__ == "__main__":
    unittest.main()
