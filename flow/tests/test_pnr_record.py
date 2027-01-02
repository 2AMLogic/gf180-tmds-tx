#!/usr/bin/env python3
"""Tests for flow/pnr_tmds_encoder.py's evidence record (issues #469, #946).

Stdlib ``unittest``, no PDK, no ``klt``, no ``openroad`` -- run by
``python3 -m unittest discover -s flow/tests`` locally and by CI's PDK-free
``test`` job. ``render_record`` is a pure string renderer and ``build_tcl`` a
pure template, so both are exercised directly with a stub PDK and sample
paths; every OpenROAD-touching helper is never called.

``SkipGdsRecordTest`` exercises flag handling and record writing in ``main()``.
The PDK lookup, netlist preprocessing, OpenROAD and GDS merge are stubbed,
and every output path -- ``synth.RECORDS_DIR`` included, so nothing lands in
the tracked, append-only ``flow/tmds_encoder/records/`` -- is pointed at a
temporary directory. The regression there is issue #946: ``--skip-gds`` used
to skip the merge and still mint the record, whose claim is "DEF + merged
GDS" and whose links include a merge log the run never wrote. The full run
also checks the recorded OpenROAD and KLayout versions against the stubs (#1956).

The other load-bearing regression is the record's timing description. The
driver saves the exact OpenROAD Tcl it ran (``flow/tmds_encoder/reports/<record
id>.pnr.tcl``), but the record used to carry a second, hand-maintained prose
copy of that recipe, which drifted from the Tcl: it omitted the setup-repair
pass, and asserted the hold pass "actively fixes" violations even when the
run metrics were empty. The record must name the three timing steps, cite its
own run's Tcl for the exact commands, defer the verdict to static timing
analysis, and restate none of the recipe -- while keeping the floorplan and
utilization summary (#84), the tool and PDK information, the run metrics and
the artifact links.
"""

from __future__ import annotations

import contextlib
import io
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _fixtures import PDK, RID, SHA, WHEN, tcl_path, touch  # noqa: E402
from flow import pnr_tmds_encoder as pnr  # noqa: E402
from flow import synth_tmds_encoder as synth  # noqa: E402

TCL_PATH = f"flow/tmds_encoder/reports/{RID}.pnr.tcl"
GDS_LOG = Path(f"flow/tmds_encoder/reports/{RID}.gds_merge.log")
OPENROAD_VERSION = "99Q1-42-g0123456789"
KLAYOUT_VERSION = "0.99.42"


def render(metrics=None) -> str:
    return pnr.render_record(
        RID, WHEN, PDK, {} if metrics is None else metrics, False, "0123456789", GDS_LOG,
        or_version=OPENROAD_VERSION, klayout_version=KLAYOUT_VERSION, def_sha256="0" * 64,
    )


def prose(text: str) -> str:
    """`text` with line breaks and indentation collapsed -- the template wraps
    sentences across lines, so a phrase assertion must not depend on where."""
    return " ".join(text.split())


def sample_tcl() -> str:
    """`build_tcl` over paths that are only ever interpolated, never opened."""
    d = Path("/nonexistent/pdk")
    return pnr.build_tcl(
        d / "tech.tlef", d / "sc.lef", d / "setup.lib", d / "nominal.lib", d / "in.v", d / "out.def"
    )


class RecordTimingDescriptionTest(unittest.TestCase):
    def test_names_all_three_timing_steps(self):
        text = prose(render())
        for step in ("clock-tree synthesis", "setup repair", "hold repair"):
            self.assertIn(step, text)

    def test_cites_its_own_run_tcl_where_the_timing_steps_are_described(self):
        text = render()
        self.assertEqual(set(re.findall(r"flow/tmds_encoder/reports/\S+\.pnr\.tcl", text)), {TCL_PATH})
        # ... in the configuration description itself, not only in Links.
        config = text.split("**P&R configuration**:", 1)[1].split("**Result metrics**", 1)[0]
        self.assertIn(TCL_PATH, config)

    def test_restates_none_of_the_tcl_recipe(self):
        text = prose(render())
        self.assertNotRegex(text, r"(repair_timing|clock_tree_synthesis)\s+-")
        self.assertNotRegex(text, r"-(setup_margin|hold_margin|buf_list)\b")

    def test_makes_no_timing_closure_claim_and_defers_to_sta(self):
        text = prose(render())
        self.assertNotRegex(text, r"\bactively\s+fix(es|ed)?\b")
        self.assertNotRegex(text, r"(?i)\bfix(es|ed)?\s+any\s+(hold|setup)\b")
        self.assertRegex(
            text,
            r"[Nn]o (standalone )?timing-closure \*?verdict\*? is made here.*?`flow/sta_tmds_encoder\.py`",
        )

    def test_retains_the_floorplan_and_utilization_summary(self):
        text = prose(render())
        self.assertIn(
            f"initialize_floorplan -utilization {pnr.CORE_UTILIZATION} "
            f"-aspect_ratio 1 -core_space {pnr.CORE_SPACE_UM}",
            text,
        )

    def test_retains_tool_pdk_metrics_and_artifact_links(self):
        text = render()
        for needle in (
            "OpenROAD",
            PDK.variant,
            PDK.version,
            PDK.source,
            "**Result metrics** (from the captured OpenROAD log): {}",
            f"`{TCL_PATH}`",
            f"`flow/tmds_encoder/reports/{RID}.pnr.log`",
            f"`flow/tmds_encoder/reports/{GDS_LOG.name}`",
            "`flow/tmds_encoder/netlist/tmds_encoder.synth.v`",
            "`flow/tmds_encoder/pnr/tmds_encoder.def`",
            "`layout/gds/tmds_encoder.gds`",
        ):
            self.assertIn(needle, text)
        self.assertIn("'instance_count': '123'", render({"instance_count": "123"}))

    def test_record_cites_the_relocated_synthesis_output(self):
        netlist = Path("relocated/encoder.v")
        with mock.patch.object(synth, "NETLIST_PATH", REPO_ROOT / netlist):
            text = render()
        self.assertIn(f"produced (`{netlist.as_posix()}`, unmodified)", text)
        self.assertIn(f"the committed `{netlist.name}`", text)
        self.assertIn(f"Netlist (input, unmodified): `{netlist.as_posix()}`", text)


class SavedTclRecipeTest(unittest.TestCase):
    """The saved Tcl is the one recipe the record points at, so it must carry
    both repair passes in the order the record describes."""

    def test_tcl_runs_setup_then_hold_repair(self):
        tcl = sample_tcl()
        self.assertRegex(tcl, r"(?m)^repair_timing -setup -setup_margin ")
        self.assertRegex(tcl, r"(?m)^repair_timing -hold -hold_margin ")
        self.assertLess(tcl.index("repair_timing -setup"), tcl.index("repair_timing -hold"))


class SkipGdsRecordTest(unittest.TestCase):
    """``main()`` under ``--skip-gds``, with OpenROAD and the GDS merge stubbed
    (issue #946): the run must leave no record, say so, and ``--help`` must
    say so too. A full run is the control.

    ``--help`` is captured in-process at a fixed 200-column terminal, wide
    enough that argparse does not wrap the flag's help mid-token: at the
    default 80 columns it splits ``--no-record`` after ``--no-``."""

    LOG_TEXT = f"OpenROAD {OPENROAD_VERSION}\nNumber of instances: 7\n"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.records = root / "records"
        self.final_def = root / "pnr" / "tmds_encoder.def"
        self.final_gds = root / "gds" / "tmds_encoder.gds"

        def merge(*args):
            touch(self.final_gds)
            return KLAYOUT_VERSION

        self.merge = mock.Mock(side_effect=merge)

        def route(script, log_path):
            tcl_path(script, "write_def").write_text("new routed DEF")
            return 0, self.LOG_TEXT

        self.launch = mock.Mock(side_effect=route)
        pdk = SimpleNamespace(**{**vars(PDK), "path": root / "pdk"})
        lib = pnr.STD_CELL_LIB
        base = pdk.path / "libs.ref" / lib
        self.cell_gds = base / "gds" / f"{lib}.gds"
        self.nominal_liberty = base / "lib" / f"{lib}__{pnr.STD_CELL_CORNER}.lib"
        self.setup_liberty = base / "lib" / f"{lib}__{pnr.SETUP_CORNER}.lib"
        for path in (
            base / "techlef" / f"{lib}__nom.tlef",
            base / "lef" / f"{lib}.lef",
            self.nominal_liberty,
            self.setup_liberty,
            self.cell_gds,
        ):
            touch(path)
        for patcher in (
            mock.patch.object(pnr, "BUILD_DIR", root / "build"),
            mock.patch.object(pnr, "REPORTS_DIR", root / "reports"),
            mock.patch.object(pnr, "FINAL_DEF", self.final_def),
            mock.patch.object(pnr, "FINAL_GDS", self.final_gds),
            mock.patch.object(pnr, "find_pdk", lambda: pdk),
            mock.patch.object(pnr, "preprocess_netlist_for_openroad", lambda src, dst: None),
            mock.patch.object(pnr, "run_openroad", self.launch),
            mock.patch.object(pnr, "merge_gds", self.merge),
            mock.patch.object(synth, "RECORDS_DIR", self.records),
            mock.patch.object(synth, "record_id", lambda when: RID),
            mock.patch.object(synth, "_git", lambda *args: SHA),
            mock.patch.object(synth, "working_tree_dirty", lambda: False),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def drive(self, *argv) -> tuple[int, str, str]:
        """``(exit code, stdout, stderr)`` of ``pnr.main()`` run with ``argv``."""
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(sys, "argv", ["pnr_tmds_encoder.py", *argv]),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = pnr.main()
        return code, out.getvalue(), err.getvalue()

    def records_written(self) -> list[Path]:
        return sorted(self.records.glob("*.md")) if self.records.is_dir() else []

    def assert_published_without_record(self, *argv):
        with mock.patch.object(synth, "sha256", wraps=synth.sha256) as digest:
            code, _out, err = self.drive(*argv)
        self.assertEqual((code, err), (0, ""))
        self.launch.assert_called_once()
        self.assertEqual(self.final_def.read_text(), "new routed DEF")
        digest.assert_not_called()
        self.assertEqual(self.records_written(), [])

    def test_no_record_alone_still_merges_the_gds(self):
        self.assert_published_without_record("--no-record")
        self.merge.assert_called_once()

    def test_skip_gds_alone_runs_pnr_and_leaves_no_record(self):
        self.assert_published_without_record("--skip-gds")
        self.merge.assert_not_called()

    def test_skip_gds_alone_says_that_no_record_was_written(self):
        _code, out, _err = self.drive("--skip-gds")
        self.assertIn("no evidence record written", out)

    def test_skip_gds_with_no_record_leaves_no_record(self):
        self.assert_published_without_record("--skip-gds", "--no-record")
        self.merge.assert_not_called()

    def test_full_run_merges_the_gds_and_mints_the_record_that_claims_it(self):
        sha256 = synth.sha256

        def hash_before_publication(path):
            self.assertFalse(self.final_def.exists())
            return sha256(path)

        with mock.patch.object(synth, "sha256", side_effect=hash_before_publication) as digest:
            code, _out, err = self.drive()
        self.assertEqual((code, err), (0, ""))
        self.launch.assert_called_once()
        run_def = tcl_path(self.launch.call_args.args[0], "write_def")
        self.assertNotEqual(run_def, self.final_def)
        digest.assert_called_once_with(run_def)
        self.assertEqual(self.final_def.read_text(), "new routed DEF")
        self.merge.assert_called_once()
        (record,) = self.records_written()
        self.assertEqual(record.name, f"{RID}.md")
        text = prose(record.read_text())
        self.assertIn("(DEF + merged GDS)", text)
        self.assertIn(f"flow/tmds_encoder/reports/{RID}.gds_merge.log", text)
        self.assertIn(f"OpenROAD: `{OPENROAD_VERSION}`", text)
        self.assertIn(f"`{KLAYOUT_VERSION}`", text)

    def assert_def_refused(self, *argv, write_def=None, reason="was not written"):
        def route(script, log_path):
            if write_def is not None:
                write_def(tcl_path(script, "write_def"))
            return 0, self.LOG_TEXT

        self.final_def.parent.mkdir()
        self.final_def.write_bytes(b"old routed DEF")
        previous = self.final_def.stat()
        self.launch.side_effect = route
        with mock.patch.object(synth, "sha256", wraps=synth.sha256) as digest:
            code, out, err = self.drive(*argv)
        self.launch.assert_called_once()
        self.assertEqual(code, 1)
        run_def = tcl_path(self.launch.call_args.args[0], "write_def")
        self.assertNotEqual(run_def, self.final_def)
        self.assertIn(f"{self.final_def} {reason}", err)
        self.assertNotIn("OK: routed DEF", out)
        digest.assert_not_called()
        self.assertTrue(os.path.samestat(previous, self.final_def.stat()))
        self.assertEqual(self.final_def.read_bytes(), b"old routed DEF")
        self.merge.assert_not_called()
        self.assertEqual(self.records_written(), [])

    def test_old_def_cannot_reach_gds_merge_when_openroad_writes_nothing(self):
        self.assert_def_refused()

    def test_skip_gds_still_requires_a_fresh_def(self):
        self.assert_def_refused("--skip-gds")

    def test_staged_symlink_to_the_previous_def_is_refused(self):
        self.assert_def_refused(
            write_def=lambda path: path.symlink_to(self.final_def),
            reason="was staged as a symlink",
        )

    def test_staged_hard_link_to_the_previous_def_is_refused(self):
        self.assert_def_refused(
            write_def=lambda path: os.link(self.final_def, path),
            reason="was staged as a hard link",
        )

    def test_empty_def_cannot_reach_gds_merge(self):
        self.assert_def_refused(write_def=Path.touch, reason="is empty")

    def test_skip_gds_still_refuses_an_empty_def(self):
        self.assert_def_refused("--skip-gds", write_def=Path.touch, reason="is empty")

    def test_failed_merge_with_an_old_gds_leaves_no_record(self):
        touch(self.final_gds)
        self.merge.side_effect = pnr.PnrError("could not write merged GDS")
        code, out, err = self.drive()
        self.merge.assert_called_once()
        self.assertEqual(code, 1)
        self.assertIn("GDS merge failed: could not write merged GDS", err)
        self.assertNotIn("OK: merged GDS", out)
        self.assertEqual(self.records_written(), [])

    def assert_refused_before_launch(self, missing: Path, *argv):
        missing.unlink()
        code, _out, err = self.drive(*argv)
        self.assertEqual(code, 1)
        self.assertIn(str(missing), err)
        self.launch.assert_not_called()
        self.assertEqual(self.records_written(), [])

    def test_full_run_refuses_a_missing_cell_gds_before_launch(self):
        self.assert_refused_before_launch(self.cell_gds)

    def test_skip_gds_runs_without_the_cell_gds(self):
        self.cell_gds.unlink()
        code, _out, err = self.drive("--skip-gds")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.launch.call_count, 1)

    def test_missing_nominal_liberty_is_refused_before_launch(self):
        self.assert_refused_before_launch(self.nominal_liberty, "--skip-gds")

    def test_missing_setup_liberty_is_refused_before_launch(self):
        self.assert_refused_before_launch(self.setup_liberty, "--skip-gds")

    def test_help_says_skip_gds_implies_no_record(self):
        out = io.StringIO()
        with (
            mock.patch.dict(os.environ, {"COLUMNS": "200"}),
            mock.patch.object(sys, "argv", ["pnr_tmds_encoder.py", "--help"]),
            contextlib.redirect_stdout(out),
            self.assertRaises(SystemExit) as stopped,
        ):
            pnr.main()
        self.assertEqual(stopped.exception.code, 0)
        self.assertRegex(prose(out.getvalue()), r"--skip-gds run P&R only.*?implies --no-record")


if __name__ == "__main__":
    unittest.main()
