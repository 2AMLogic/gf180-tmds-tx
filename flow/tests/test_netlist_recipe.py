#!/usr/bin/env python3
"""Guard: the recipes the netlist drivers emit vs the ones behind the netlists.

T1 item 1 does not pin the source hash of `flow/synth_tmds_encoder.py` or
`flow/gen_pnr_netlist.py` (issue #974): most driver edits do not touch the
recipe. These tests stub the tool subprocess and compare the script passed
to it with the expected one, ignoring the checkout and PDK path prefixes.
Both synthesis drivers must also save the failed process's output and report
its exit code.

A deliberate recipe change must regenerate both netlists and point
`SYNTH_RECORD` and `SERIALIZER_RECORD` at the new runs' records: both
synthesis drivers render the one recipe, `synth_tmds_encoder.build_yosys_script`.

Stdlib only; runs with no PDK, Yosys or OpenROAD. The PDK is a tree of empty
files and everything is written under a temporary directory.
"""

from __future__ import annotations

import contextlib
import io
import os
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from flow import gen_pnr_netlist as gen_pnr  # noqa: E402
from flow import synth_tmds_encoder as synth  # noqa: E402
from flow import synth_tmds_serializer as serializer  # noqa: E402

# A run whose saved scripts make the committed synthesized netlist.
SYNTH_RECORD = "20261225-195811-e08c592b"

# The same for the serializer netlist.
SERIALIZER_RECORD = "20261225-214606-0eea7190"

# The liberty corners the synthesis drivers look up.
SYNTH_CORNERS = ("tt_025C_3v30", "ss_125C_3v00")

# gen_pnr_netlist.py saves no script with its output, so its recipe is here.
PNR_RECIPE = """\
read_lef {pdk}/libs.ref/gf180mcu_fd_sc_mcu9t5v0/techlef/gf180mcu_fd_sc_mcu9t5v0__nom.tlef
read_lef {pdk}/libs.ref/gf180mcu_fd_sc_mcu9t5v0/lef/gf180mcu_fd_sc_mcu9t5v0.lef
read_def {routed_def}
write_verilog {out}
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
    return SimpleNamespace(path=root, variant="stub", version="test", source="the stub PDK")


class NetlistRecipeTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.pdk = fake_pdk(self.tmp / "pdk")

    def run_driver(self, driver, argv: list[str]) -> tuple[int, str]:
        stderr = io.StringIO()
        with (
            mock.patch.object(driver, "find_pdk", return_value=self.pdk),
            mock.patch.object(sys, "argv", argv),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(stderr),
        ):
            status = driver.main()
        return status, stderr.getvalue()

    def run_failing_yosys(self, driver, rid: str) -> list[str]:
        stopped = subprocess.CompletedProcess([], returncode=17, stdout="stdout\n", stderr="stderr\n")
        with mock.patch.object(subprocess, "run", return_value=stopped) as run:
            status, err = self.run_driver(driver, [f"synth_{driver.TOP}.py", "--no-record"])
        run.assert_called_once()
        log = driver.REPORTS_DIR / f"{rid}.synth.log"
        self.assertTrue(driver.NETLIST_PATH.parent.is_dir())
        self.assertEqual(log.read_text(), "stdout\nstderr\n")
        self.assertEqual((status, err), (1, f"ERROR: yosys exited 17 -- see {log}\n"))
        return run.call_args.args[0]

    def test_synthesis_refuses_an_old_netlist_when_yosys_writes_nothing(self) -> None:
        fake_pdk(self.pdk.path, SYNTH_CORNERS)
        for driver in (synth, serializer):
            with self.subTest(top=driver.TOP):
                netlist = self.tmp / driver.NETLIST_PATH.name
                netlist.write_bytes(driver.NETLIST_PATH.read_bytes())
                records = self.tmp / driver.TOP / "records"
                # Even a plausible area report must not let the serializer pass.
                log = f"Chip area for module '\\{driver.TOP}': 12.34\n"
                with (
                    mock.patch.multiple(
                        driver,
                        NETLIST_PATH=netlist,
                        REPORTS_DIR=self.tmp / driver.TOP / "reports",
                        RECORDS_DIR=records,
                    ),
                    mock.patch.object(synth, "run_yosys", return_value=(0, log)) as launch,
                    mock.patch.object(synth, "yosys_version", return_value="stub"),
                ):
                    status, err = self.run_driver(driver, [f"synth_{driver.TOP}.py"])
                launch.assert_called_once()
                self.assertEqual(status, 1)
                self.assertIn(f"{netlist} was not written", err)
                self.assertFalse(netlist.exists())
                self.assertEqual(list(records.glob("*.md")), [])

    def test_post_route_refuses_an_old_netlist_when_openroad_writes_nothing(self) -> None:
        out = self.tmp / "custom.v"
        out.write_bytes(gen_pnr.DEFAULT_OUT.read_bytes())
        success = subprocess.CompletedProcess([], returncode=0, stdout="", stderr="")
        with mock.patch.object(gen_pnr.pnr, "run_openroad_script", return_value=success) as launch:
            status, err = self.run_driver(gen_pnr, ["gen_pnr_netlist.py", "-o", str(out)])
        launch.assert_called_once()
        self.assertEqual(status, 1)
        self.assertIn(f"{out} was not written", err)
        self.assertFalse(out.exists())

    def test_post_route_refuses_a_special_file_before_launch(self) -> None:
        fifo = self.tmp / "pipe.v"
        os.mkfifo(fifo)
        directory = self.tmp / "dir.v"
        directory.mkdir()
        for out, is_type in ((fifo, stat.S_ISFIFO), (directory, stat.S_ISDIR)):
            with self.subTest(out=out.name):
                before = out.lstat()
                with mock.patch.object(gen_pnr.pnr, "run_openroad_script") as launch:
                    status, err = self.run_driver(gen_pnr, ["gen_pnr_netlist.py", "-o", str(out)])
                launch.assert_not_called()
                self.assertEqual(
                    (status, err), (1, f"ERROR: {out} exists and is not a regular file\n")
                )
                after = out.lstat()
                self.assertTrue(is_type(after.st_mode))
                self.assertEqual(after.st_ino, before.st_ino)

    def test_post_route_replaces_an_output_symlink_and_keeps_its_target(self) -> None:
        target = self.tmp / "target.v"
        target.write_text("old netlist")
        out = self.tmp / "link.v"
        out.symlink_to(target)

        def write_netlist(script: Path) -> subprocess.CompletedProcess:
            self.assertIn(f"write_verilog {out}\n", script.read_text())
            self.assertFalse(out.is_symlink())
            out.write_text("module tmds_encoder;\nendmodule\n")
            return subprocess.CompletedProcess([], returncode=0, stdout="", stderr="")

        with mock.patch.object(gen_pnr.pnr, "run_openroad_script", side_effect=write_netlist):
            status, err = self.run_driver(gen_pnr, ["gen_pnr_netlist.py", "-o", str(out)])
        self.assertEqual((status, err), (0, ""))
        self.assertFalse(out.is_symlink())
        self.assertEqual(target.read_text(), "old netlist")

    def test_synthesis_recipe_matches_saved_scripts(self) -> None:
        fake_pdk(self.pdk.path, SYNTH_CORNERS)
        out = self.tmp / "encoder"
        reports = out / "reports"
        with (
            mock.patch.object(synth, "REPORTS_DIR", reports),
            mock.patch.object(synth, "NETLIST_PATH", out / "netlist" / synth.NETLIST_PATH.name),
            mock.patch.object(synth, "record_id", return_value=SYNTH_RECORD),
        ):
            argv = self.run_failing_yosys(synth, SYNTH_RECORD)
        script = (reports / f"{SYNTH_RECORD}.synth.ys").read_text()
        self.assertEqual(argv, ["yosys", "-p", script])

        saved = {
            ext: (synth.REPORTS_DIR / f"{SYNTH_RECORD}.synth.{ext}").read_text()
            for ext in ("ys", "constr")
        }
        saved_repo = re.search(r"^read_verilog (\S+)/rtl/", saved["ys"], re.M).group(1)
        saved_pdk = re.search(r"-liberty (\S+)/libs\.ref/", saved["ys"]).group(1)

        emitted = {
            "ys": script,
            "constr": (reports / f"{SYNTH_RECORD}.synth.constr").read_text(),
        }

        for ext, text in emitted.items():
            with self.subTest(script=ext):
                text = (
                    text.replace(str(out), "<repo>/flow/tmds_encoder")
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
        with (
            mock.patch.object(serializer, "REPORTS_DIR", reports),
            mock.patch.object(serializer, "RECORDS_DIR", out / "records"),
            mock.patch.object(serializer, "NETLIST_PATH", netlist),
            mock.patch.object(serializer.enc, "record_id", return_value=SERIALIZER_RECORD),
            mock.patch.object(serializer, "record_provenance") as provenance,
        ):
            argv = self.run_failing_yosys(serializer, SERIALIZER_RECORD)
        provenance.assert_not_called()
        script_path = reports / f"{SERIALIZER_RECORD}.synth.ys"
        self.assertEqual(argv, ["yosys", "-s", str(script_path)])

        committed = REPO_ROOT / "flow" / "tmds_serializer" / "reports"
        saved = {
            ext: (committed / f"{SERIALIZER_RECORD}.synth.{ext}").read_text()
            for ext in ("ys", "constr")
        }
        saved_repo = re.search(r"^read_verilog (\S+)/rtl/", saved["ys"], re.M).group(1)
        saved_pdk = re.search(r"-liberty (\S+)/libs\.ref/", saved["ys"]).group(1)

        # The script file handed to Yosys.
        emitted = {
            "ys": script_path.read_text(),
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
        self.check_post_route_recipe(REPO_ROOT / "flow/tmds_encoder/pnr/tmds_encoder.def")

    def test_post_route_recipe_follows_producer(self) -> None:
        moved_def = self.tmp / "moved.def"
        moved_def.touch()
        with mock.patch.object(gen_pnr.pnr, "FINAL_DEF", moved_def):
            self.check_post_route_recipe(moved_def)

    def check_post_route_recipe(self, routed_def: Path) -> None:
        out = self.tmp / "tmds_encoder.pnr.v"
        scripts: list[str] = []

        def capture(argv, **_kwargs):
            scripts.append(Path(argv[-1]).read_text())
            return subprocess.CompletedProcess(
                argv, returncode=17, stdout="stdout\n", stderr="stderr\n"
            )

        with mock.patch.object(subprocess, "run", side_effect=capture) as run:
            status, err = self.run_driver(gen_pnr, ["gen_pnr_netlist.py", "-o", str(out)])

        script_path = Path(run.call_args.args[0][-1])
        run.assert_called_once_with(
            ["openroad", "-no_init", "-exit", str(script_path)],
            cwd=None,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(script_path.parent.parent, out.parent)
        self.assertFalse(script_path.exists())
        self.assertEqual((status, err), (17, "stdout\nstderr\nERROR: openroad exited 17\n"))
        expected = PNR_RECIPE.format(pdk=self.pdk.path, routed_def=routed_def, out=out)
        self.assertMultiLineEqual(scripts[0], expected)


if __name__ == "__main__":
    unittest.main()
