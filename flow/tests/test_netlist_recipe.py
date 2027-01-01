#!/usr/bin/env python3
"""Guard: the recipes the netlist drivers emit vs the ones behind the netlists.

T1 item 1 does not pin the source hash of `flow/synth_tmds_encoder.py` or
`flow/gen_pnr_netlist.py` (issue #974): most driver edits do not touch the
recipe. These tests stub the tool subprocess and compare the script passed
to it with the expected one, ignoring the checkout and PDK path prefixes
and the private directory used to stage a netlist.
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
import hashlib
import io
import os
import re
import shutil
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

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _fixtures import RID, WHEN, not_root, overlap_replacement, tcl_path  # noqa: E402
from flow import gen_pnr_netlist as gen_pnr  # noqa: E402
from flow import synth_tmds_encoder as synth  # noqa: E402
from flow import synth_tmds_serializer as serializer  # noqa: E402

# A run whose saved scripts make the committed synthesized netlist, apart
# from its first line: that names the Yosys build, and this run's was 0.67.
SYNTH_RECORD = "20270101-204215-57f799c2"

# A run whose saved scripts make the committed serializer netlist.
SERIALIZER_RECORD = "20270101-204304-aaa144ce"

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


def yosys_output(args: list[str]) -> Path:
    """The netlist requested by the inline (-p) or saved (-s) script."""
    script = args[1] if args[0] == "-p" else Path(args[1]).read_text()
    return tcl_path(script, "write_verilog -noattr")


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

    @contextlib.contextmanager
    def synthesis(self, driver):
        """Run either synthesis driver with a known ID and disposable outputs."""
        fake_pdk(self.pdk.path, SYNTH_CORNERS)
        root = self.tmp / driver.TOP
        saved = driver.NETLIST_PATH.read_bytes()
        with (
            mock.patch.multiple(
                driver,
                NETLIST_PATH=root / driver.NETLIST_PATH.name,
                REPORTS_DIR=root / "reports",
                RECORDS_DIR=root / "records",
            ),
            mock.patch.object(synth, "new_record_id", return_value=(WHEN, RID)),
            mock.patch.object(synth, "yosys_version", return_value="stub"),
        ):
            # Even a plausible area report must not let a missing netlist pass.
            yield saved, f"Chip area for module '\\{driver.TOP}': 12.34\n"

    def test_synthesis_refuses_an_old_netlist_when_yosys_writes_nothing(self) -> None:
        for driver in (synth, serializer):
            with self.subTest(top=driver.TOP), self.synthesis(driver) as (saved, log):
                netlist = driver.NETLIST_PATH
                netlist.parent.mkdir()
                netlist.write_bytes(saved)
                with mock.patch.object(synth, "run_yosys", return_value=(0, log)) as launch:
                    status, err = self.run_driver(driver, [f"synth_{driver.TOP}.py"])
                launch.assert_called_once()
                self.assertEqual(status, 1)
                self.assertIn(f"{netlist.name} was not written", err)
                self.assertEqual(netlist.read_bytes(), saved)
                self.assertEqual(list(driver.RECORDS_DIR.glob("*.md")), [])

    def test_synthesis_refuses_a_symlink_at_the_staged_netlist(self) -> None:
        def yosys(args, log_path):
            output = yosys_output(args)
            # The link resolves during validation but breaks if moved out of staging.
            generated = output.with_name("generated.v")
            generated.write_bytes(b"// fresh synthesis\n" + saved)
            output.symlink_to(generated.name)
            return 0, log

        for driver in (synth, serializer):
            with (
                self.subTest(top=driver.TOP),
                self.synthesis(driver) as (saved, log),
                mock.patch.object(synth, "run_yosys", yosys),
            ):
                netlist = driver.NETLIST_PATH
                netlist.parent.mkdir()
                netlist.write_bytes(saved)
                status, err = self.run_driver(driver, [f"synth_{driver.TOP}.py"])
                self.assertEqual(status, 1)
                self.assertIn("symlink", err)
                self.assertFalse(netlist.is_symlink())
                self.assertEqual(netlist.read_bytes(), saved)
                self.assertEqual(list(driver.RECORDS_DIR.glob("*.md")), [])

    def test_synthesis_refuses_a_hard_link_at_the_staged_netlist(self) -> None:
        def yosys(args, log_path):
            os.link(linked, yosys_output(args))
            return 0, log

        for driver in (synth, serializer):
            with self.synthesis(driver) as (saved, log), mock.patch.object(synth, "run_yosys", yosys):
                netlist = driver.NETLIST_PATH
                netlist.parent.mkdir()
                netlist.write_bytes(saved)
                netlist.chmod(0o600)
                cached = netlist.with_name("cached.v")
                cached.write_bytes(saved)
                cached.chmod(0o644)
                for linked in (netlist, cached):
                    with self.subTest(top=driver.TOP, linked=linked.name):
                        before = netlist.stat().st_ino
                        shutil.rmtree(driver.REPORTS_DIR, ignore_errors=True)
                        status, err = self.run_driver(driver, [f"synth_{driver.TOP}.py"])
                        self.assertEqual(status, 1)
                        self.assertIn("was staged as a hard link", err)
                        self.assertEqual(netlist.stat().st_ino, before)
                        for path, mode in ((netlist, 0o600), (cached, 0o644)):
                            self.assertEqual(path.read_bytes(), saved)
                            self.assertEqual(stat.S_IMODE(path.stat().st_mode), mode)
                        self.assertEqual(list(driver.RECORDS_DIR.glob("*.md")), [])

    def test_overlapping_synthesis_does_not_widen_netlist_permissions(self) -> None:
        def yosys(args, log_path):
            yosys_output(args).write_bytes(saved)
            return 0, log

        for driver in (synth, serializer):
            argv = [f"synth_{driver.TOP}.py", "--no-record"]

            def first():
                self.assertEqual(self.run_driver(driver, argv), (0, ""))

            def second():
                other = (WHEN, "20990101-000001-0a1b2c3")
                with mock.patch.object(synth, "new_record_id", return_value=other):
                    first()

            with (
                self.subTest(top=driver.TOP),
                self.synthesis(driver) as (saved, log),
                mock.patch.object(synth, "run_yosys", yosys),
            ):
                netlist = driver.NETLIST_PATH
                result = overlap_replacement(first, second, netlist)
                self.assertEqual(stat.S_IMODE(netlist.stat().st_mode), 0o600)
                self.assertEqual(result, (["blocked"], 0))
                self.assertEqual(netlist.read_bytes(), saved)

    def test_synthesis_replaces_a_destination_symlink_and_keeps_its_target(self) -> None:
        def yosys(args, log_path):
            yosys_output(args).write_bytes(saved)
            return 0, log

        for driver in (synth, serializer):
            with (
                self.subTest(top=driver.TOP),
                self.synthesis(driver) as (saved, log),
                mock.patch.object(synth, "run_yosys", yosys),
            ):
                netlist = driver.NETLIST_PATH
                netlist.parent.mkdir()
                target = netlist.with_name("old.v")
                target.write_bytes(b"old netlist")
                netlist.symlink_to(target.name)
                result = self.run_driver(driver, [f"synth_{driver.TOP}.py", "--no-record"])
                self.assertEqual(result, (0, ""))
                self.assertFalse(netlist.is_symlink())
                self.assertEqual(netlist.read_bytes(), saved)
                self.assertEqual(target.read_bytes(), b"old netlist")

    def test_synthesis_keeps_the_previous_netlist_if_log_checks_fail(self) -> None:
        def yosys(args, log_path):
            yosys_output(args).write_text(f"  {synth.CELL_PREFIX}inv_1 u1 (\n  );\n")
            return 0, log

        for driver, log, reason in (
            (synth, "Warning: unexpected\n", "unexplained synthesis warning"),
            (serializer, "", "no chip area"),
        ):
            with (
                self.subTest(top=driver.TOP),
                self.synthesis(driver) as (saved, _log),
                mock.patch.object(synth, "run_yosys", yosys),
            ):
                driver.NETLIST_PATH.parent.mkdir()
                driver.NETLIST_PATH.write_bytes(saved)
                status, err = self.run_driver(driver, [f"synth_{driver.TOP}.py"])
                self.assertEqual(status, 1)
                self.assertIn(reason, err)
                self.assertEqual(driver.NETLIST_PATH.read_bytes(), saved)
                self.assertEqual(list(driver.RECORDS_DIR.glob("*.md")), [])

    def test_synthesis_does_not_widen_netlist_permissions(self) -> None:
        def yosys(args, log_path):
            yosys_output(args).write_bytes(saved)
            yosys_output(args).chmod(tool_mode)
            return 0, log

        for driver in (synth, serializer):
            with self.synthesis(driver) as (saved, log), mock.patch.object(synth, "run_yosys", yosys):
                netlist = driver.NETLIST_PATH
                netlist.parent.mkdir()
                for old_mode, tool_mode in ((0o600, 0o644), (0o644, 0o600)):
                    with self.subTest(top=driver.TOP, old=oct(old_mode), tool=oct(tool_mode)):
                        netlist.write_text("old netlist")
                        netlist.chmod(old_mode)
                        shutil.rmtree(driver.REPORTS_DIR, ignore_errors=True)
                        result = self.run_driver(driver, [f"synth_{driver.TOP}.py", "--no-record"])
                        self.assertEqual(result, (0, ""))
                        self.assertEqual(stat.S_IMODE(netlist.stat().st_mode), 0o600)
                        self.assertEqual(netlist.read_bytes(), saved)

    @not_root
    def test_synthesis_keeps_a_read_only_netlist(self) -> None:
        def yosys(args, log_path):
            launches.append(args)
            yosys_output(args).write_bytes(saved)
            netlist.chmod(0o444)
            return 0, log

        for driver in (synth, serializer):
            with self.synthesis(driver) as (saved, log), mock.patch.object(synth, "run_yosys", yosys):
                netlist = driver.NETLIST_PATH
                netlist.parent.mkdir()
                netlist.write_text("old netlist")
                # Writable until Yosys runs, then already read-only at the start.
                for launched in (1, 0):
                    with self.subTest(top=driver.TOP, launched=launched):
                        launches = []
                        status, err = self.run_driver(driver, [f"synth_{driver.TOP}.py"])
                        self.assertEqual((status, len(launches)), (1, launched))
                        self.assertIn(f"{netlist} is not writable", err)
                        self.assertEqual(netlist.read_text(), "old netlist")
                        self.assertEqual(stat.S_IMODE(netlist.stat().st_mode), 0o444)
                        self.assertEqual(list(driver.RECORDS_DIR.glob("*.md")), [])

    def test_encoder_cannot_use_a_concurrent_netlist(self) -> None:
        self.assert_concurrent_netlist_refused(synth)

    def test_serializer_cannot_use_a_concurrent_netlist(self) -> None:
        self.assert_concurrent_netlist_refused(serializer)

    def assert_concurrent_netlist_refused(self, driver) -> None:
        argv = [f"synth_{driver.TOP}.py"]
        other_id = "20990101-000001-0a1b2c3"

        def yosys(args, log_path):
            if log_path.name == f"{RID}.synth.log":
                # A writes nothing. B starts and finishes while A is in Yosys.
                with mock.patch.object(synth, "new_record_id", return_value=(WHEN, other_id)):
                    self.assertEqual(self.run_driver(driver, [*argv, "--no-record"]), (0, ""))
            else:
                yosys_output(args).write_bytes(saved)
            return 0, log

        with self.synthesis(driver) as (saved, log), mock.patch.object(synth, "run_yosys", yosys):
            status, err = self.run_driver(driver, argv)
            self.assertEqual(status, 1)
            self.assertIn("was not written", err)
            self.assertEqual(list(driver.RECORDS_DIR.glob("*.md")), [])
            self.assertEqual(driver.NETLIST_PATH.read_bytes(), saved)

    def test_same_id_cannot_replace_the_encoder_script(self) -> None:
        self.assert_script_claimed(synth)

    def test_same_id_cannot_replace_the_serializer_script(self) -> None:
        self.assert_script_claimed(serializer)

    def assert_script_claimed(self, driver) -> None:
        argv = [f"synth_{driver.TOP}.py"]

        def yosys(args, log_path):
            script = log_path.with_suffix(".ys")
            first = script.read_text()
            with mock.patch.object(synth, "run_yosys", return_value=(0, log)) as second:
                status, err = self.run_driver(driver, [*argv, "--no-record"])
            second.assert_not_called()
            self.assertEqual(status, 1)
            self.assertIn(f"{script} already exists", err)
            self.assertEqual(script.read_text(), first)
            yosys_output(args).write_bytes(saved)
            return 0, log

        with self.synthesis(driver) as (saved, log), mock.patch.object(synth, "run_yosys", yosys):
            self.assertEqual(self.run_driver(driver, argv), (0, ""))
            self.assertEqual(driver.NETLIST_PATH.read_bytes(), saved)

    def test_serializer_hash_survives_replacement_after_publication(self) -> None:
        def yosys(args, log_path):
            yosys_output(args).write_bytes(saved)
            return 0, log

        replace = Path.replace

        def publish(path, dest):
            result = replace(path, dest)
            if dest == serializer.NETLIST_PATH:
                dest.write_bytes(b"another run")
            return result

        with (
            self.synthesis(serializer) as (saved, log),
            mock.patch.object(synth, "run_yosys", yosys),
            mock.patch.object(Path, "replace", publish),
        ):
            self.assertEqual(self.run_driver(serializer, ["synth_tmds_serializer.py"]), (0, ""))
            self.assertEqual(serializer.NETLIST_PATH.read_bytes(), b"another run")
            record = (serializer.RECORDS_DIR / f"{RID}.md").read_text()
            self.assertIn(f"netlist written: `{hashlib.sha256(saved).hexdigest()}`", record)

    def test_post_route_refuses_an_old_netlist_when_openroad_writes_nothing(self) -> None:
        out = self.tmp / "custom.v"
        out.write_bytes(gen_pnr.DEFAULT_OUT.read_bytes())
        success = subprocess.CompletedProcess([], returncode=0, stdout="", stderr="")
        with mock.patch.object(gen_pnr.pnr, "run_openroad_script", return_value=success) as launch:
            status, err = self.run_driver(gen_pnr, ["gen_pnr_netlist.py", "-o", str(out)])
        launch.assert_called_once()
        self.assertEqual(status, 1)
        self.assertIn(f"{out} was not written", err)
        self.assertEqual(out.read_bytes(), gen_pnr.DEFAULT_OUT.read_bytes())

    def test_post_route_cannot_use_a_concurrent_export(self) -> None:
        out = self.tmp / "custom.v"
        argv = ["gen_pnr_netlist.py", "-o", str(out)]
        saved = gen_pnr.DEFAULT_OUT.read_bytes()
        success = subprocess.CompletedProcess([], returncode=0, stdout="", stderr="")

        def write_netlist(script):
            tcl_path(script.read_text(), "write_verilog").write_bytes(saved)
            return success

        def overlap(script):
            with mock.patch.object(gen_pnr.pnr, "run_openroad_script", write_netlist):
                self.assertEqual(self.run_driver(gen_pnr, argv), (0, ""))
            return success

        with mock.patch.object(gen_pnr.pnr, "run_openroad_script", overlap):
            status, err = self.run_driver(gen_pnr, argv)
        self.assertEqual(status, 1)
        self.assertIn(f"{out} was not written", err)
        self.assertEqual(out.read_bytes(), saved)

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

    def test_post_route_does_not_widen_output_permissions(self) -> None:
        out = self.tmp / "private.v"
        out.write_text("old netlist")

        def write_netlist(script):
            staged = tcl_path(script.read_text(), "write_verilog")
            staged.write_text("new netlist")
            staged.chmod(tool_mode)
            return subprocess.CompletedProcess([], 0)

        for old_mode, tool_mode in ((0o600, 0o644), (0o644, 0o600)):
            with (
                self.subTest(old=oct(old_mode), tool=oct(tool_mode)),
                mock.patch.object(gen_pnr.pnr, "run_openroad_script", write_netlist),
            ):
                out.chmod(old_mode)
                status, err = self.run_driver(gen_pnr, ["gen_pnr_netlist.py", "-o", str(out)])
                self.assertEqual((status, err), (0, ""))
                self.assertEqual(stat.S_IMODE(out.stat().st_mode), 0o600)
                self.assertEqual(out.read_text(), "new netlist")

    @not_root
    def test_post_route_keeps_a_read_only_output(self) -> None:
        out = self.tmp / "read_only.v"
        out.write_text("old netlist")

        def write_netlist(script):
            tcl_path(script.read_text(), "write_verilog").write_text("new netlist")
            out.chmod(0o444)
            return subprocess.CompletedProcess([], 0)

        # Writable until OpenROAD runs, then already read-only at the start.
        for launched in (1, 0):
            with (
                self.subTest(launched=launched),
                mock.patch.object(
                    gen_pnr.pnr, "run_openroad_script", side_effect=write_netlist
                ) as launch,
            ):
                status, err = self.run_driver(gen_pnr, ["gen_pnr_netlist.py", "-o", str(out)])
                self.assertEqual((status, launch.call_count), (1, launched))
                self.assertIn(f"{out} is not writable", err)
                self.assertEqual(out.read_text(), "old netlist")
                self.assertEqual(stat.S_IMODE(out.stat().st_mode), 0o444)

    def test_post_route_refuses_an_empty_netlist(self) -> None:
        out = self.tmp / "custom.v"
        out.write_text("old netlist")

        def write_empty(script):
            tcl_path(script.read_text(), "write_verilog").touch()
            return subprocess.CompletedProcess([], 0)

        stdout = io.StringIO()
        with (
            mock.patch.object(gen_pnr.pnr, "run_openroad_script", write_empty),
            mock.patch.object(gen_pnr, "find_pdk", return_value=self.pdk),
            mock.patch.object(sys, "argv", ["gen_pnr_netlist.py", "-o", str(out)]),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(io.StringIO()) as stderr,
        ):
            status = gen_pnr.main()
        self.assertEqual((status, stdout.getvalue()), (1, ""))
        self.assertIn(f"{out} is empty", stderr.getvalue())
        self.assertEqual(out.read_text(), "old netlist")

    def test_post_route_refuses_a_staged_hard_link(self) -> None:
        out = self.tmp / "custom.v"
        cached = self.tmp / "cached.v"
        for path, mode in ((out, 0o600), (cached, 0o644)):
            path.write_text(f"old {path.name}")
            path.chmod(mode)
        before = out.stat().st_ino

        def link_netlist(script):
            os.link(linked, tcl_path(script.read_text(), "write_verilog"))
            return subprocess.CompletedProcess([], 0)

        for linked in (out, cached):
            with (
                self.subTest(linked=linked.name),
                mock.patch.object(gen_pnr.pnr, "run_openroad_script", link_netlist),
            ):
                status, err = self.run_driver(gen_pnr, ["gen_pnr_netlist.py", "-o", str(out)])
                self.assertEqual(status, 1)
                self.assertIn(f"{out} was staged as a hard link", err)
                self.assertEqual(out.stat().st_ino, before)
                for path, mode in ((out, 0o600), (cached, 0o644)):
                    self.assertEqual(path.read_text(), f"old {path.name}")
                    self.assertEqual(stat.S_IMODE(path.stat().st_mode), mode)

    def test_overlapping_post_route_exports_do_not_widen_permissions(self) -> None:
        out = self.tmp / "custom.v"

        def write_netlist(script):
            tcl_path(script.read_text(), "write_verilog").write_text("new netlist")
            return subprocess.CompletedProcess([], 0)

        def export():
            argv = ["gen_pnr_netlist.py", "-o", str(out)]
            self.assertEqual(self.run_driver(gen_pnr, argv), (0, ""))

        with mock.patch.object(gen_pnr.pnr, "run_openroad_script", write_netlist):
            result = overlap_replacement(export, export, out)
        self.assertEqual(stat.S_IMODE(out.stat().st_mode), 0o600)
        self.assertEqual(result, (["blocked"], 0))
        self.assertEqual(out.read_text(), "new netlist")

    def test_post_route_refuses_a_fifo_created_during_export(self) -> None:
        out = self.tmp / "late.v"
        before = None

        def write_netlist(script):
            nonlocal before
            tcl_path(script.read_text(), "write_verilog").write_text("new netlist")
            os.mkfifo(out)
            before = out.lstat()
            return subprocess.CompletedProcess([], 0)

        with mock.patch.object(gen_pnr.pnr, "run_openroad_script", write_netlist):
            status, err = self.run_driver(gen_pnr, ["gen_pnr_netlist.py", "-o", str(out)])
        self.assertEqual((status, err), (1, f"ERROR: {out} exists and is not a regular file\n"))
        self.assertTrue(out.is_fifo())
        self.assertTrue(os.path.samestat(before, out.lstat()))

    def test_post_route_replaces_an_output_symlink_and_keeps_its_target(self) -> None:
        target = self.tmp / "target.v"
        target.write_text("old netlist")
        out = self.tmp / "link.v"
        out.symlink_to(target)

        def write_netlist(script: Path) -> subprocess.CompletedProcess:
            output = tcl_path(script.read_text(), "write_verilog")
            self.assertTrue(out.is_symlink())
            output.write_text("module tmds_encoder;\nendmodule\n")
            return subprocess.CompletedProcess([], returncode=0, stdout="", stderr="")

        with mock.patch.object(gen_pnr.pnr, "run_openroad_script", side_effect=write_netlist):
            status, err = self.run_driver(gen_pnr, ["gen_pnr_netlist.py", "-o", str(out)])
        self.assertEqual((status, err), (0, ""))
        self.assertFalse(out.is_symlink())
        self.assertEqual(out.read_text(), "module tmds_encoder;\nendmodule\n")
        self.assertEqual(target.read_text(), "old netlist")

    def normalize_netlist_path(self, script: str, destination: Path) -> str:
        """Only the run-specific directory differs from the archived output path."""
        output = tcl_path(script, "write_verilog -noattr")
        self.assertEqual(output.parent.parent, destination.parent)
        self.assertEqual(output.name, destination.name)
        return script.replace(str(output), str(destination))

    def test_synthesis_recipe_matches_saved_scripts(self) -> None:
        fake_pdk(self.pdk.path, SYNTH_CORNERS)
        out = self.tmp / "encoder"
        reports = out / "reports"
        netlist = out / "netlist" / synth.NETLIST_PATH.name
        with (
            mock.patch.object(synth, "REPORTS_DIR", reports),
            mock.patch.object(synth, "NETLIST_PATH", netlist),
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
            "ys": self.normalize_netlist_path(script, netlist),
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
            "ys": self.normalize_netlist_path(script_path.read_text(), netlist),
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
        expected = PNR_RECIPE.format(
            pdk=self.pdk.path, routed_def=routed_def, out=script_path.parent / "netlist.v"
        )
        self.assertMultiLineEqual(scripts[0], expected)


if __name__ == "__main__":
    unittest.main()
