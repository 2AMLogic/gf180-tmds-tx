#!/usr/bin/env python3
"""Tests for the flow drivers' refusal of a malformed PDK config (issue #745).

Stdlib ``unittest``, no PDK, no ``klt``, no ``openroad`` -- run by
``python3 -m unittest discover -s flow/tests`` locally and by CI's PDK-free
``test`` job.

Every ``flow/`` driver resolves its PDK through ``sim/harness/pdk.py``'s
``find_pdk``, which raises ``PdkConfigError`` when a config file cannot be
read or is not JSON (#738) and ``PdkNotFound`` when no install can be
located. Each driver turned the latter into its environment refusal -- exit
3 with the resolver's message on stderr, for ``gen_pnr_netlist.py`` exit 1
behind an ``ERROR:`` prefix -- and caught that alone, so a typo in the
hand-edited, git-ignored ``sim/pdk.local.json`` escaped ``main()`` as exit 1
and a traceback.

The resolver's ``SIM_DIR`` is pointed at a temporary ``sim`` directory
holding a malformed ``pdk.local.json`` and every driver's ``main()`` is then
called with no stub beyond that: the refusal comes before any tool is
launched or file written. One driver is also run as a subprocess, the way a
user sees it, to pin that nothing reaches the terminal as a traceback.
"""

from __future__ import annotations

import ast
import contextlib
import importlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
FLOW_DIR = REPO_ROOT / "flow"
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(FLOW_DIR))

from sim.harness import pdk as pdk_mod  # noqa: E402

#: Every flow driver that calls ``find_pdk()``: the arguments that take it
#: straight to the lookup, its environment exit code and what its message
#: puts before the resolver's own text.
DRIVERS = (
    ("gen_pnr_netlist", (), 1, "ERROR: "),
    ("klt_fv_tmds_encoder", ("--only", "sdf"), 3, ""),
    ("pnr_tmds_encoder", (), 3, ""),
    ("sdf_tmds_encoder", (), 3, ""),
    ("serializer_rate_feasibility", (), 3, ""),
    ("sta_tmds_encoder", (), 3, ""),
    ("sta_tmds_serializer", (), 3, ""),
    ("synth_tmds_encoder", (), 3, ""),
    ("synth_tmds_serializer", (), 3, ""),
)

PDK_ENV = ("GF180_PDK_PATH", "PDK_ROOT", "PDK")

#: Runs one driver the way ``python3 flow/<name>.py`` does -- its
#: ``raise SystemExit(main())`` -- after redirecting the resolver's config
#: directory, the one hook a real invocation has no flag for.
AS_SCRIPT = """\
import runpy
import sys
from pathlib import Path

repo, sim_dir, driver, *argv = sys.argv[1:]
sys.path.insert(0, repo)
import sim.harness.pdk as pdk

pdk.SIM_DIR = Path(sim_dir)
sys.argv = [driver, *argv]
runpy.run_path(driver, run_name="__main__")
"""


def find_pdk_callers() -> list[str]:
    """Every ``flow/*.py`` script that calls ``find_pdk()``."""
    callers = []
    for path in sorted(FLOW_DIR.glob("*.py")):
        calls = (
            node
            for node in ast.walk(ast.parse(path.read_text()))
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "find_pdk"
        )
        if any(calls):
            callers.append(path.stem)
    return callers


class DriverPdkConfigRefusalTests(unittest.TestCase):
    def setUp(self):
        environ = mock.patch.dict(os.environ)
        environ.start()
        self.addCleanup(environ.stop)
        for name in PDK_ENV:
            os.environ.pop(name, None)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.sim_dir = Path(tmp.name) / "sim"
        self.sim_dir.mkdir()
        self.bad_config = self.sim_dir / pdk_mod.LOCAL_CONFIG
        self.bad_config.write_text("{")
        sim_dir = mock.patch.object(pdk_mod, "SIM_DIR", self.sim_dir)
        sim_dir.start()
        self.addCleanup(sim_dir.stop)
        #: What the resolver says: the file, then the parser's message.
        self.diagnostic = f"{self.bad_config} is not valid JSON: "

    def test_the_table_names_every_flow_script_that_calls_find_pdk(self):
        self.assertEqual(sorted(name for name, *_ in DRIVERS), find_pdk_callers())

    def test_every_driver_refuses_a_malformed_local_config_by_name(self):
        for name, argv, code, prefix in DRIVERS:
            with self.subTest(driver=name):
                module = importlib.import_module(name)
                out, err = io.StringIO(), io.StringIO()
                with (
                    mock.patch.object(sys, "argv", [name, *argv]),
                    contextlib.redirect_stdout(out),
                    contextlib.redirect_stderr(err),
                ):
                    self.assertEqual(module.main(), code, err.getvalue())
                self.assertTrue(
                    err.getvalue().startswith(prefix + self.diagnostic), err.getvalue()
                )
                self.assertEqual(err.getvalue().count("\n"), 1, err.getvalue())
                self.assertEqual(out.getvalue(), "")

    def test_a_driver_run_as_a_script_emits_no_traceback(self):
        """The issue's own reproduction: STA reaches PDK discovery before it
        invokes any external tool."""
        driver = FLOW_DIR / "sta_tmds_encoder.py"
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                AS_SCRIPT,
                str(REPO_ROOT),
                str(self.sim_dir),
                str(driver),
                "--no-record",
            ],
            capture_output=True,
            text=True,
            check=False,
            cwd=REPO_ROOT,
        )
        self.assertEqual(proc.returncode, 3, proc.stderr)
        self.assertTrue(proc.stderr.startswith(self.diagnostic), proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertEqual(proc.stdout, "")


if __name__ == "__main__":
    unittest.main()
