#!/usr/bin/env python3
"""Guard: the recipes the netlist drivers emit vs the ones behind the netlists.

T1 item 1 does not pin the source hash of `flow/synth_tmds_encoder.py` or
`flow/gen_pnr_netlist.py` (issue #974): most driver edits do not touch the
recipe. These tests run each driver up to the point where it would launch its
tool, and compare the script it wrote with the expected one, ignoring the
checkout and PDK path prefixes.

A deliberate recipe change must regenerate both netlists and point
`SYNTH_RECORD` and `SERIALIZER_RECORD` at the new runs' records: both
synthesis drivers render the one recipe, `synth_tmds_encoder.build_yosys_script`.

Stdlib only; runs with no PDK, Yosys or OpenROAD. The PDK is a tree of empty
files and everything is written under a temporary directory.
"""

from __future__ import annotations

import contextlib
import io
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "flow"))

import gen_pnr_netlist as gen_pnr  # noqa: E402
import synth_tmds_encoder as synth  # noqa: E402

from flow import synth_tmds_serializer as serializer  # noqa: E402

# A run whose saved scripts make the committed synthesized netlist.
SYNTH_RECORD = "20261225-195811-e08c592b"

# The same for the serializer netlist.
SERIALIZER_RECORD = "20261225-214606-0eea7190"

# The liberty corners the synthesis drivers look up.
SYNTH_CORNERS = ("tt_025C_3v30", "ss_125C_3v00")

# gen_pnr_netlist.py saves no script with its output, so its recipe is here.
PNR_RECIPE = """\
read_lef <pdk>/libs.ref/gf180mcu_fd_sc_mcu9t5v0/techlef/gf180mcu_fd_sc_mcu9t5v0__nom.tlef
read_lef <pdk>/libs.ref/gf180mcu_fd_sc_mcu9t5v0/lef/gf180mcu_fd_sc_mcu9t5v0.lef
read_def <repo>/flow/tmds_encoder/pnr/tmds_encoder.def
write_verilog <out>
exit
"""


def fake_pdk(root: Path, corners: tuple[str, ...] = ()) -> SimpleNamespace:
    """The two LEFs, plus a liberty file for each of ``corners``."""
    lib = "gf180mcu_fd_sc_mcu9t5v0"
    libs = [f"lib/{lib}__{corner}.lib" for corner in corners]
    for rel in [f"techlef/{lib}__nom.tlef", f"lef/{lib}.lef", *libs]:
        path = root / "libs.ref" / lib / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    return SimpleNamespace(path=root)


class NetlistRecipeTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.pdk = fake_pdk(self.tmp / "pdk")

    def run_driver(self, driver, argv: list[str]) -> None:
        output = io.StringIO()
        with (
            mock.patch.object(driver, "find_pdk", return_value=self.pdk),
            mock.patch.object(sys, "argv", argv),
            contextlib.redirect_stdout(output),
            contextlib.redirect_stderr(output),
        ):
            driver.main()

    def test_synthesis_recipe_matches_saved_scripts(self) -> None:
        fake_pdk(self.pdk.path, SYNTH_CORNERS)
        reports = self.tmp / "reports"
        stopped = subprocess.CompletedProcess([], returncode=1)
        with (
            mock.patch.object(synth, "REPORTS_DIR", reports),
            mock.patch.object(synth, "record_id", return_value=SYNTH_RECORD),
            mock.patch.object(synth, "run_yosys", return_value=stopped) as run_yosys,
        ):
            self.run_driver(synth, ["synth_tmds_encoder.py", "--no-record"])
        run_yosys.assert_called_once()

        saved = {
            ext: (synth.REPORTS_DIR / f"{SYNTH_RECORD}.synth.{ext}").read_text()
            for ext in ("ys", "constr")
        }
        saved_repo = re.search(r"^read_verilog (\S+)/rtl/", saved["ys"], re.M).group(1)
        saved_pdk = re.search(r"-liberty (\S+)/libs\.ref/", saved["ys"]).group(1)

        # The script handed to Yosys, not only the copy saved beside it.
        emitted = {"ys": run_yosys.call_args.args[0]}
        emitted["constr"] = (reports / f"{SYNTH_RECORD}.synth.constr").read_text()

        for ext, text in emitted.items():
            with self.subTest(script=ext):
                text = (
                    text.replace(str(reports), "<repo>/flow/tmds_encoder/reports")
                    .replace(str(REPO_ROOT), "<repo>")
                    .replace(str(self.pdk.path), "<pdk>")
                )
                expected = saved[ext].replace(saved_repo, "<repo>").replace(saved_pdk, "<pdk>")
                self.assertMultiLineEqual(text, expected)

    def test_serializer_recipe_matches_saved_scripts(self) -> None:
        fake_pdk(self.pdk.path, SYNTH_CORNERS)
        out = self.tmp / "serializer"
        reports = out / "reports"
        netlist = out / "netlist" / f"{serializer.TOP}.synth.v"
        stopped = subprocess.CompletedProcess([], returncode=1, stdout="", stderr="")
        with (
            mock.patch.object(serializer, "REPORTS_DIR", reports),
            mock.patch.object(serializer, "RECORDS_DIR", out / "records"),
            mock.patch.object(serializer, "NETLIST_PATH", netlist),
            mock.patch.object(serializer.enc, "record_id", return_value=SERIALIZER_RECORD),
            mock.patch.object(serializer.harness, "git_provenance", return_value={}),
            mock.patch.object(serializer.subprocess, "run", return_value=stopped) as run,
        ):
            self.run_driver(serializer, ["synth_tmds_serializer.py", "--no-record"])
        run.assert_called_once()

        committed = REPO_ROOT / "flow" / "tmds_serializer" / "reports"
        saved = {
            ext: (committed / f"{SERIALIZER_RECORD}.synth.{ext}").read_text()
            for ext in ("ys", "constr")
        }
        saved_repo = re.search(r"^read_verilog (\S+)/rtl/", saved["ys"], re.M).group(1)
        saved_pdk = re.search(r"-liberty (\S+)/libs\.ref/", saved["ys"]).group(1)

        # The script file handed to Yosys.
        emitted = {
            "ys": Path(run.call_args.args[0][-1]).read_text(),
            "constr": (reports / f"{SERIALIZER_RECORD}.synth.constr").read_text(),
        }

        for ext, text in emitted.items():
            with self.subTest(script=ext):
                text = (
                    text.replace(str(out), "<repo>/flow/tmds_serializer")
                    .replace(str(REPO_ROOT), "<repo>")
                    .replace(str(self.pdk.path), "<pdk>")
                )
                expected = saved[ext].replace(saved_repo, "<repo>").replace(saved_pdk, "<pdk>")
                self.assertMultiLineEqual(text, expected)

    def test_post_route_recipe(self) -> None:
        out = self.tmp / "tmds_encoder.pnr.v"
        scripts: list[str] = []

        def capture(argv, **_kwargs):
            scripts.append(Path(argv[-1]).read_text())
            return subprocess.CompletedProcess(argv, returncode=1, stdout="", stderr="")

        with mock.patch.object(gen_pnr.subprocess, "run", side_effect=capture):
            self.run_driver(gen_pnr, ["gen_pnr_netlist.py", "-o", str(out)])

        self.assertEqual(len(scripts), 1)
        text = (
            scripts[0]
            .replace(str(out), "<out>")
            .replace(str(REPO_ROOT), "<repo>")
            .replace(str(self.pdk.path), "<pdk>")
        )
        self.assertMultiLineEqual(text, PNR_RECIPE)


if __name__ == "__main__":
    unittest.main()
