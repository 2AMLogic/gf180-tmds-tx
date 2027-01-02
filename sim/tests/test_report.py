"""Tests for matrix coverage, provenance, evidence writers and result summaries."""

from __future__ import annotations

import contextlib
import hashlib
import io
import os
import re
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

SIM_DIR = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
for _dir in (SIM_DIR, TESTS_DIR):
    if str(_dir) not in sys.path:
        sys.path.insert(0, str(_dir))

from _harness_fixtures import (  # noqa: E402
    FROZEN_UTC,
    RecordIdAllocationMixin,
    _write_manifest,
    dc_testbench,
    fake_ngspice,
    fake_pdk,
    frozen_clock,
    init_git_repo,
    load_testbench,
    make_point,
    make_temp_dir,
    replaced_after_first_read,
    transient_testbench,
)
from harness import cli as cli_mod  # noqa: E402
from harness import corners as corners_mod  # noqa: E402
from harness import evidence_store as evidence_store_mod  # noqa: E402
from harness import report as report_mod  # noqa: E402
from harness import runner as runner_mod  # noqa: E402
from harness import testbench as tb_mod  # noqa: E402


class MatrixConformanceRateAxisTests(unittest.TestCase):
    def _tb(self, rates_mbps=()):
        manifest = {"netlist": "frag.spice", "measure": {"x": "v(x)"}}
        if rates_mbps:
            manifest["rates_mbps"] = list(rates_mbps)
            manifest["transient"] = {"tstep_s": 2e-12, "tstop_s": 20e-9}
            manifest["analyses"] = ["tran 2e-12 20e-9"]
        return load_testbench(self, manifest)

    def test_full_dc_matrix_has_no_missing_axes(self):
        tb = self._tb()
        corners = corners_mod.resolve_corners(["mos"])
        points = corners_mod.build_grid(
            corners, list(corners_mod.DEFAULT_TEMPERATURES_C), corners_mod.supply_points()
        )
        conformance = report_mod.matrix_conformance(tb, points)
        self.assertTrue(conformance["full"], conformance["missing"])

    def test_rate_bearing_matrix_missing_a_rate_is_flagged(self):
        tb = self._tb(rates_mbps=(742.5, 270.0))
        corners = corners_mod.resolve_corners(["mos"])
        # Only the target rate was actually run -- 270 Mbps/lane is missing.
        points = corners_mod.build_grid(
            corners,
            list(corners_mod.DEFAULT_TEMPERATURES_C),
            corners_mod.supply_points(),
            [742.5],
        )
        conformance = report_mod.matrix_conformance(tb, points)
        self.assertFalse(conformance["full"])
        self.assertTrue(any("rate" in m for m in conformance["missing"]))

    def test_partial_matrix_reports_all_four_axes_in_order(self):
        tb = self._tb(rates_mbps=(742.5, 540.0, 270.0))
        points = [make_point(rate_mbps=540.0)]
        self.assertEqual(
            report_mod.matrix_conformance(tb, points),
            {
                "full": False,
                "missing": [
                    "temperature: missing -40 C, 125 C",
                    "supply: missing 2.97 V, 3.63 V",
                    "process: missing MOS corners ff, ss, fs, sf",
                    "rate: missing 270 Mbps/lane, 742.5 Mbps/lane",
                ],
            },
        )

    def test_rate_bearing_matrix_with_both_rates_is_full(self):
        tb = self._tb(rates_mbps=(742.5, 270.0))
        corners = corners_mod.resolve_corners(["mos"])
        points = corners_mod.build_grid(
            corners,
            list(corners_mod.DEFAULT_TEMPERATURES_C),
            corners_mod.supply_points(),
            [742.5, 270.0],
        )
        conformance = report_mod.matrix_conformance(tb, points)
        self.assertTrue(conformance["full"], conformance["missing"])

    def test_loaded_fixture_files_stay_readable_until_cleanup(self):
        # Issue #394: the fixture helper must not return from inside a
        # TemporaryDirectory context manager -- the loaded Testbench's
        # netlist file and both content hashes must stay readable through
        # the assertions that use the fixture.
        tb = self._tb(rates_mbps=(742.5,))
        self.assertTrue(tb.netlist.exists())
        self.assertTrue(tb.netlist_sha256)
        self.assertTrue(tb.manifest_sha256)


class MatrixConformanceSupplyRailTests(unittest.TestCase):
    def _tb(self, supply_tolerance: float) -> tb_mod.Testbench:
        return load_testbench(
            self,
            {
                "netlist": "frag.spice",
                "measure": {"x": "v(x)"},
                "nominal_supply_v": 3.3,
                "supply_tolerance": supply_tolerance,
            },
        )

    def test_narrower_requested_tolerance_leaves_the_ratified_rails_missing(self):
        tb = self._tb(supply_tolerance=0.05)
        grid = corners_mod.resolve_grid(tb)
        self.assertEqual(grid.supplies, (3.135, 3.3, 3.465))
        conformance = report_mod.matrix_conformance(tb, list(grid.points))
        self.assertFalse(conformance["full"])
        self.assertEqual(conformance["missing"], ["supply: missing 2.97 V, 3.63 V"])

    def test_ratified_tolerance_grid_for_the_same_bench_is_full(self):
        tb = self._tb(supply_tolerance=0.05)
        grid = corners_mod.resolve_grid(tb, supply_tolerance=0.10)
        self.assertEqual(grid.supplies, (2.97, 3.3, 3.63))
        conformance = report_mod.matrix_conformance(tb, list(grid.points))
        self.assertTrue(conformance["full"], conformance["missing"])


class MatrixConformanceProcessCornerTests(unittest.TestCase):
    """Issue #832: the process axis is full only when the selection holds
    every corner of the ``mos`` set, the minimum DR-0013 ratifies for a
    recorded result. Which corners ran decides it, not how many: three
    distinct names used to read as the full matrix."""

    FS_SF = "process: missing MOS corners fs, sf"
    ALL_BUT_TT = "process: missing MOS corners ff, ss, fs, sf"

    def _conformance(self, tb: tb_mod.Testbench, corners: list[str]) -> dict:
        grid = corners_mod.resolve_grid(tb, corners=corners)
        return report_mod.matrix_conformance(tb, list(grid.points))

    def _tb(self) -> tb_mod.Testbench:
        return load_testbench(self, {"netlist": "frag.spice", "measure": {"x": "v(x)"}})

    def test_the_required_corners_are_the_ratified_mos_set(self):
        self.assertEqual(report_mod.REQUIRED_PROCESS_CORNERS, corners_mod.CORNER_SETS["mos"])
        # spec/decisions/0013-operating-conditions.md, "The PVT matrix".
        self.assertEqual(report_mod.REQUIRED_PROCESS_CORNERS, ("tt", "ff", "ss", "fs", "sf"))

    def test_the_mos_set_and_its_supersets_with_passive_skews_are_full(self):
        tb = self._tb()
        for corners in (
            ["mos"],
            ["full"],
            ["mos", "res_ff", "res_ss"],
            ["sf", "fs", "ss", "ff", "tt"],
        ):
            with self.subTest(corners=corners):
                self.assertEqual(self._conformance(tb, corners), {"full": True, "missing": []})

    def test_a_selection_short_of_the_mos_set_names_each_missing_corner(self):
        tb = self._tb()
        for corners, gap in (
            (["tt", "ff", "ss"], self.FS_SF),
            (["tt", "res_ff", "res_ss"], self.ALL_BUT_TT),
            (["tt", "ff", "ss", "fs"], "process: missing MOS corner sf"),
            (["tt"], self.ALL_BUT_TT),
            (
                ["ff", "res_ff", "res_ss", "bjt_ff", "bjt_ss"],
                "process: missing MOS corners tt, ss, fs, sf",
            ),
        ):
            with self.subTest(corners=corners):
                self.assertEqual(self._conformance(tb, corners), {"full": False, "missing": [gap]})

    def test_a_missing_corner_is_reported_beside_the_other_axes_gaps(self):
        tb = self._tb()
        grid = corners_mod.resolve_grid(tb, corners=["tt", "ff", "ss"], temperatures_c=[27.0])
        conformance = report_mod.matrix_conformance(tb, list(grid.points))
        self.assertEqual(conformance["missing"], ["temperature: missing -40 C, 125 C", self.FS_SF])

    def test_the_checked_in_clamp_and_eye_benches_classify_by_corner_names(self):
        """The two grids #222 re-runs, every other axis as the bench declares
        it: 45 clamp C-V points and 90 eye points over the ``mos`` set."""
        for slug, per_corner in (("esd-diode-clamp-cv", 9), ("cml-driver-eye", 18)):
            tb = tb_mod.load(SIM_DIR / slug / "testbench")
            for corners, missing in (
                (["tt", "ff", "ss", "fs", "sf"], []),
                (["tt", "ff", "ss"], [self.FS_SF]),
                (["tt", "res_ff", "res_ss"], [self.ALL_BUT_TT]),
            ):
                with self.subTest(experiment=slug, corners=corners):
                    grid = corners_mod.resolve_grid(tb, corners=corners)
                    self.assertEqual(len(grid.points), per_corner * len(corners))
                    self.assertEqual(
                        report_mod.matrix_conformance(tb, list(grid.points)),
                        {"full": not missing, "missing": missing},
                    )


class GitProvenanceTests(unittest.TestCase):
    """Smoke coverage for ``report.git_provenance``/``git_identity``/
    ``working_tree_dirty``.

    These wrap ``evidence_lint._git`` (issue #55's dedup target) and had no
    dedicated tests before that refactor; this locks in the pre-refactor
    behavior on a real git checkout plus the non-git-directory fallback.
    """

    def setUp(self):
        self.root, self.git = init_git_repo(self)
        self.git("config", "--local", "status.showUntrackedFiles", "normal")
        (self.root / "README.md").write_text("seed\n")
        # Pre-track the evidence directory itself (empty via .gitkeep) so a
        # later *new file inside it* is reported by git as an individual
        # untracked path, not folded into a single "new directory" line --
        # matching how sim/README.md's evidence tree is actually populated
        # incrementally by successive runs.
        evidence_dir = self.root / "sim" / "output-voltage-tc" / "records"
        evidence_dir.mkdir(parents=True)
        (evidence_dir / ".gitkeep").write_text("")
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", "seed")

    def test_git_provenance_reports_clean_tree_at_head(self):
        expected_commit = self.git("rev-parse", "HEAD").stdout.strip()
        expected_branch = self.git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
        with mock.patch.object(report_mod, "_git", wraps=report_mod._git) as git:
            prov = report_mod.git_provenance(self.root)
        self.assertEqual(prov["commit"], expected_commit)
        self.assertEqual(prov["short"], expected_commit[:7])
        self.assertFalse(prov["dirty"])
        self.assertEqual(prov["branch"], expected_branch)
        self.assertEqual(
            git.call_args_list,
            [
                mock.call(self.root, "rev-parse", "HEAD", "--abbrev-ref", "HEAD"),
                mock.call(self.root, "status", "--porcelain=v1", "-z", text=False),
            ],
        )

    def test_working_tree_dirty_true_for_a_tracked_edit(self):
        (self.root / "README.md").write_text("changed\n")
        self.assertTrue(report_mod.working_tree_dirty(self.root))

    def test_working_tree_dirty_false_when_only_evidence_paths_changed(self):
        evidence_dir = self.root / "sim" / "output-voltage-tc" / "records"
        (evidence_dir / "new-record.md").write_text("# new record\n")
        self.assertFalse(report_mod.working_tree_dirty(self.root))

    def test_working_tree_dirty_false_for_collapsed_untracked_output_directories(self):
        # Git lists an entirely untracked directory once, as its bare path
        # with a trailing slash and no filename. Provenance must ignore the
        # whole directory in that form too, not only files named below it.
        # Git collapses an untracked tree to its topmost untracked directory;
        # track manifests/ first so the artifact directory is the unit it
        # names (sim/ already has tracked content from setUp).
        manifests = self.root / "manifests"
        manifests.mkdir()
        (manifests / "README.md").write_text("manifests\n")
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", "add the manifests directory")

        experiment = self.root / "sim" / "output-voltage-tc"
        record_id = "20260731-112754-861c7a8"
        log = experiment / "corners" / record_id / "tt_27c_3.30v.log"
        log.parent.mkdir(parents=True)
        log.write_text("* log\n")
        snapshot = experiment / "netlist-snapshots" / f"{record_id}.spice"
        snapshot.parent.mkdir()
        snapshot.write_text("* netlist\n")
        manifest = manifests / "artifacts" / f"output-voltage-tc-{record_id}.manifest.json"
        manifest.parent.mkdir()
        manifest.write_text("{}\n")
        self.assertEqual(
            self.git("status", "--porcelain").stdout.splitlines(),
            [
                "?? manifests/artifacts/",
                "?? sim/output-voltage-tc/corners/",
                "?? sim/output-voltage-tc/netlist-snapshots/",
            ],
        )
        self.assertFalse(report_mod.working_tree_dirty(self.root))

        # Control: a sibling directory sharing only a name prefix is output
        # this pattern does not own, so it still counts as a dirty input.
        archive = experiment / "records-archive"
        archive.mkdir()
        (archive / f"{record_id}.md").write_text("# archived\n")
        status = self.git("status", "--porcelain").stdout
        self.assertIn("?? sim/output-voltage-tc/records-archive/", status)
        self.assertTrue(report_mod.working_tree_dirty(self.root))

    def test_working_tree_dirty_ignores_a_non_manifest_artifact_path(self):
        # Provenance ignores the artifact directory whole, so a changed
        # non-manifest file under it is not a modified input either (the
        # linter's manifest rule protects only *.manifest.json -- a different
        # scope, deliberately).
        artifacts = self.root / "manifests" / "artifacts"
        artifacts.mkdir(parents=True)
        (artifacts / "README.md").write_text("v1\n")
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", "add the artifact directory")
        (artifacts / "README.md").write_text("v2\n")
        (artifacts / "output-voltage-tc-20260731-112754-861c7a8.manifest.json").write_text("{}\n")
        self.assertEqual(
            self.git("status", "--porcelain").stdout.splitlines(),
            [
                " M manifests/artifacts/README.md",
                "?? manifests/artifacts/output-voltage-tc-20260731-112754-861c7a8.manifest.json",
            ],
        )
        self.assertFalse(report_mod.working_tree_dirty(self.root))

        # Control: a sibling of the artifact directory is not covered.
        sibling = self.root / "manifests" / "artifacts-extra"
        sibling.mkdir()
        (sibling / "thing.bin").write_text("bytes\n")
        status = self.git("status", "--porcelain").stdout
        self.assertIn("?? manifests/artifacts-extra/", status)
        self.assertTrue(report_mod.working_tree_dirty(self.root))

    def test_working_tree_dirty_ignore_matches_leading_space_first_line(self):
        # Issue #100: an unstaged ` M` entry sorting first must keep its
        # leading space, or `line[3:]` is off by one and the ignore misses.
        out = self.root / "flow" / "out"
        out.mkdir(parents=True)
        (out / "a.v").write_text("v1\n")
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", "add flow output")
        (out / "a.v").write_text("v2\n")
        ignore = re.compile(r"^flow/out/")
        self.assertFalse(report_mod.working_tree_dirty(self.root, ignore=ignore))
        (self.root / "README.md").write_text("changed\n")
        self.assertTrue(report_mod.working_tree_dirty(self.root, ignore=ignore))

    def test_working_tree_dirty_reads_a_literal_arrow_as_part_of_the_name(self):
        # Splitting on " -> " would take the suffix of these names for a
        # rename destination, inverting both answers.
        ignore = re.compile(r"^flow/out/")
        out = self.root / "flow" / "out"
        out.mkdir(parents=True)
        (out / "seed").write_text("seed\n")
        source = self.root / "x -> flow" / "out" / "a.v"
        source.parent.mkdir(parents=True)
        source.write_text("v1\n")
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", "add inputs")

        evidence = out / "draft -> final.md"
        evidence.write_text("draft\n")
        self.assertFalse(report_mod.working_tree_dirty(self.root, ignore=ignore))
        source.write_text("v2\n")
        self.assertTrue(report_mod.working_tree_dirty(self.root, ignore=ignore))

        # Control: a real rename is still classified by its destination.
        self.git("checkout", "--quiet", "--", ".")
        self.git("mv", "README.md", "flow/out/README.md")
        self.assertFalse(report_mod.working_tree_dirty(self.root, ignore=ignore))

    def test_working_tree_dirty_does_not_read_a_copy_source_as_an_entry(self):
        # A copy entry carries its source as a second field, like a rename.
        self.git("config", "--local", "status.renames", "copies")
        source = self.root / "README.md"
        source.write_text("".join(f"line {n}\n" for n in range(20)))
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", "lengthen the input")
        records = self.root / "sim" / "output-voltage-tc" / "records"
        (records / "copy.md").write_text(source.read_text())
        # Git only finds a copy from a source changed in the same index.
        with source.open("a") as handle:
            handle.write("more\n")
        self.git("add", "-A")
        status = self.git("status", "--porcelain").stdout
        self.assertIn("C  README.md -> sim/output-voltage-tc/records/copy.md", status)
        # Ignore both entries: only a misread source field could be left over.
        ignore = re.compile(r"^(?:sim/|README\.md$)")
        self.assertFalse(report_mod.working_tree_dirty(self.root, ignore=ignore))

    def test_working_tree_dirty_handles_unquoted_rename_destinations(self):
        records = self.root / "sim" / "output-voltage-tc" / "records"
        for name in (b"line\nbreak.md", b"non-utf8-\xff.md"):
            with self.subTest(name=name):
                destination = records / os.fsdecode(name)
                self.git("mv", "README.md", str(destination))
                self.assertFalse(report_mod.working_tree_dirty(self.root))
                self.git("mv", str(destination), "README.md")

    def test_git_provenance_falls_back_to_unknown_outside_a_git_checkout(self):
        outside = make_temp_dir(self)
        prov = report_mod.git_provenance(outside)
        self.assertEqual(prov["commit"], "unknown")
        self.assertEqual(prov["short"], "unknown")
        self.assertEqual(prov["branch"], "unknown")
        self.assertFalse(prov["dirty"])

    def test_git_identity_is_the_provenance_without_the_working_tree_scan(self):
        expected_commit = self.git("rev-parse", "HEAD").stdout.strip()
        (self.root / "README.md").write_text("changed\n")
        with mock.patch.object(report_mod, "working_tree_dirty") as scan:
            identity = report_mod.git_identity(self.root)
        scan.assert_not_called()
        prov = report_mod.git_provenance(self.root)
        self.assertEqual(identity, {key: prov[key] for key in ("commit", "short", "branch")})
        self.assertEqual(identity["commit"], expected_commit)
        self.assertTrue(prov["dirty"])

    def test_git_identity_falls_back_to_unknown_outside_a_git_checkout(self):
        outside = make_temp_dir(self)
        self.assertEqual(
            report_mod.git_identity(outside),
            {"commit": "unknown", "short": "unknown", "branch": "unknown"},
        )

    def test_git_identity_keeps_the_commit_when_the_branch_is_ambiguous(self):
        commit = self.git("rev-parse", "HEAD").stdout.strip()
        # Stubbed: what Git answers for an ambiguous HEAD is the commit alone,
        # and newer releases refuse to create the ref that provokes it.
        answer = subprocess.CompletedProcess([], 0, stdout=f"{commit}\n", stderr="")
        with mock.patch.object(report_mod, "_git", return_value=answer) as git:
            identity = report_mod.git_identity(self.root)
        self.assertEqual(identity, {"commit": commit, "short": commit[:7], "branch": "unknown"})
        git.assert_called_once()

    def test_git_identity_retries_separately_for_unborn_head_with_a_file_named_head(self):
        root, _ = init_git_repo(self)
        (root / "HEAD").touch()
        with mock.patch.object(report_mod, "_git", wraps=report_mod._git) as git:
            identity = report_mod.git_identity(root)
        self.assertEqual(identity, {"commit": "HEAD", "short": "HEAD", "branch": "HEAD"})
        self.assertEqual(
            git.call_args_list,
            [
                mock.call(root, "rev-parse", "HEAD", "--abbrev-ref", "HEAD"),
                mock.call(root, "rev-parse", "HEAD"),
                mock.call(root, "rev-parse", "--abbrev-ref", "HEAD"),
            ],
        )


class AllocateRecordIdTests(RecordIdAllocationMixin, unittest.TestCase):
    """``report.allocate_record_id`` is the one record-id loop every
    writer shares (issue #779): the clock advances a second per occupied
    id, the caller's occupancy rule decides what "occupied" means, and an
    allocation that only mints an id never pays for the working-tree scan
    -- ``git status`` had nothing to feed, since the id carries the sha
    alone and the dirty flag lives in the record body a *recording* caller
    serializes.
    """

    def setUp(self):
        super().setUp()
        self.records = self.root / "sim" / "x" / "records"
        self.records.mkdir(parents=True)

    def test_default_allocation_skips_the_working_tree_scan(self):
        # Control: the tree *is* dirty, so a scan would have had an answer.
        (self.root / "README.md").write_text("changed\n")
        self.assertTrue(report_mod.working_tree_dirty(self.root))
        with (
            frozen_clock(),
            mock.patch.object(report_mod, "_git", wraps=report_mod._git) as git,
            mock.patch.object(report_mod, "working_tree_dirty") as scan,
        ):
            record_id = report_mod.allocate_record_id(self.root, self.records)
        self.assertEqual(record_id, self.id_at(0))
        scan.assert_not_called()
        # The commit lookup alone: no branch lookup, no ``status``.
        self.assertEqual([call.args[1:] for call in git.call_args_list], [("rev-parse", "HEAD")])

    def test_default_allocation_advances_past_occupied_markdown_records(self):
        for seconds in (0, 1):
            (self.records / f"{self.id_at(seconds)}.md").write_text("# taken\n")
        with frozen_clock():
            record_id = report_mod.allocate_record_id(self.root, self.records)
        self.assertEqual(record_id, self.id_at(2))

    def test_default_rule_ignores_artifacts_that_are_not_markdown_records(self):
        # A ``klt`` envelope (``<id>.*`` files) or yield campaign (``<id>/``)
        # of the same id is not a Markdown record: the harness's default
        # rule leaves that id to whichever writer owns those files.
        (self.records / f"{self.id_at(0)}.request.json").write_text("{}\n")
        (self.records / self.id_at(0)).mkdir()
        with frozen_clock():
            record_id = report_mod.allocate_record_id(self.root, self.records)
        self.assertEqual(record_id, self.id_at(0))

    def test_the_callers_occupied_rule_decides_the_collision(self):
        (self.records / self.id_at(0)).mkdir()
        (self.records / f"{self.id_at(1)}.md").write_text("# taken\n")

        def campaign_exists(directory, record_id):
            return (directory / record_id).exists()

        with frozen_clock():
            own_rule = report_mod.allocate_record_id(self.root, self.records, occupied=campaign_exists)
            default_rule = report_mod.allocate_record_id(self.root, self.records)
        # The directory at +0s is occupied for the caller's rule alone; the
        # Markdown record at +1s for the default rule alone.
        self.assertEqual(own_rule, self.id_at(1))
        self.assertEqual(default_rule, self.id_at(0))

    def test_explicit_inputs_allocate_without_touching_git_or_the_clock(self):
        with (
            mock.patch.object(report_mod, "_git") as git_calls,
            mock.patch.object(report_mod._dt, "datetime") as clock,
        ):
            record_id = report_mod.allocate_record_id(
                self.root, self.records, when=FROZEN_UTC, short_sha="abc1234"
            )
        git_calls.assert_not_called()
        clock.now.assert_not_called()
        self.assertEqual(record_id, "20261221-060000-abc1234")

    def test_allocation_falls_back_to_unknown_outside_a_git_checkout(self):
        outside = make_temp_dir(self)
        with frozen_clock():
            record_id = report_mod.allocate_record_id(outside, outside)
        self.assertEqual(record_id, "20261221-060000-unknown")


class ExclusiveCreateEvidenceWriterTests(unittest.TestCase):
    """Issue #575: the record and snapshot writers claim their destination by
    creating it exclusively, so one operation both makes the file and enforces
    the append-only collision rule.

    A check-then-write writer can pass its own existence check twice: two
    same-ID writers then both report success and the file holds bytes from
    both inputs. Here two writers race for one destination and exactly one
    must win, whichever reaches it first.
    """

    RECORD_ID = "20260101-000000-abc1234"
    TAGS = ("a", "b")

    def setUp(self):
        self.tmp = make_temp_dir(self)

    def _text_bytes(self, text: str) -> bytes:
        """The bytes ``Path.write_text`` produces for ``text``: what the text
        writers wrote before they claimed their destination exclusively."""
        reference = self.tmp / "reference"
        reference.write_text(text)
        data = reference.read_bytes()
        reference.unlink()
        return data

    def _race(self, dest: Path, write) -> dict[str, tuple[object, BaseException | None]]:
        """Run ``write(tag)`` for both tags at once against ``dest``.

        The two writers are released together, and a writer that has just
        looked ``dest`` up is held at one barrier until the other has too, so
        a check-then-write implementation is forced into the race instead of
        winning or losing it by scheduling luck. An exclusive create never
        looks the name up, so the barrier is inert for it.

        Returns ``{tag: (returned path, exception)}``.
        """
        looked = threading.Barrier(len(self.TAGS))
        released = threading.Barrier(len(self.TAGS))
        real_exists = Path.exists

        def exists_then_hold(path: Path, **kwargs) -> bool:
            there = real_exists(path, **kwargs)
            if path == dest:
                try:
                    looked.wait(timeout=10)
                except threading.BrokenBarrierError:
                    pass
            return there

        outcomes: dict[str, tuple[object, BaseException | None]] = {}

        def run(tag: str) -> None:
            try:
                released.wait(timeout=10)
                outcomes[tag] = (write(tag), None)
            except BaseException as exc:
                outcomes[tag] = (None, exc)

        threads = [threading.Thread(target=run, args=(tag,)) for tag in self.TAGS]
        with mock.patch.object(Path, "exists", exists_then_hold):
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=30)
        self.assertFalse(any(thread.is_alive() for thread in threads), "a writer hung")
        self.assertEqual(len(outcomes), len(self.TAGS), "a writer finished without an outcome")
        return outcomes

    def _assert_one_winner(self, dest: Path, write, expected: dict[str, bytes]) -> None:
        """Both writers aim at ``dest``; ``expected`` maps each tag to the
        bytes its input alone leaves there."""
        outcomes = self._race(dest, write)
        winners = {tag: path for tag, (path, exc) in outcomes.items() if exc is None}
        losers = {tag: exc for tag, (path, exc) in outcomes.items() if exc is not None}
        self.assertEqual(
            len(winners),
            1,
            f"exactly one writer may claim {dest.name}; "
            f"returned: {sorted(winners)}; raised: {losers!r}",
        )
        [(winner, path)] = winners.items()
        self.assertEqual(path, dest)
        [exc] = losers.values()
        self.assertIsInstance(exc, report_mod.RecordExists)
        self.assertEqual(dest.read_bytes(), expected[winner])

    def _record(self, tb: tb_mod.Testbench, vout: float) -> dict:
        """A complete PVT record of one ``tt`` sweep measuring ``vout``."""
        results = [
            runner_mod.PointResult(
                point=make_point("tt", temp_c, 3.3),
                status="ok",
                measurements={"vout": vout},
                message="",
            )
            for temp_c in (-40.0, 27.0, 125.0)
        ]
        record = report_mod.build_record(
            tb=tb,
            points=[r.point for r in results],
            results=results,
            env=report_mod.environment(
                fake_pdk(),
                "ngspice-47",
                self.tmp,
                {"commit": "x", "short": "x", "branch": "main", "dirty": False},
            ),
            record_id=self.RECORD_ID,
            started_utc="2026-01-01T00:00:00Z",
            wall_seconds=1.0,
        )
        record["stored_evidence"] = {"manifest": "m", "entries": []}
        return record

    def _pvt_testbench(self, slug: str, body: str, dut: Path | None = None) -> tb_mod.Testbench:
        """An op-point testbench loaded from ``<tmp>/sim/<slug>/testbench`` --
        the repo's own layout, so a snapshot's ``source`` line is
        ``sim/<slug>/testbench/frag.spice`` as it is for a real record. A
        ``dut`` is named by the manifest as the testbench's second input."""
        directory = self.tmp / "sim" / slug / "testbench"
        directory.mkdir(parents=True)
        manifest = {"netlist": "frag.spice", "analyses": ["op"], "measure": {"vout": "v(out)"}}
        if dut is not None:
            manifest["dut"] = str(dut)
        _write_manifest(directory, manifest, body)
        return tb_mod.load(directory)

    def test_pvt_snapshot_same_id_race_has_one_winner(self):
        experiment = self.tmp / "exp"
        benches = {}
        for tag in self.TAGS:
            benches[tag] = self._pvt_testbench(f"exp-{tag}", f"* fragment {tag}\n")
        alone = {}
        for tag, tb in benches.items():
            alone[tag] = report_mod.write_netlist_snapshot(
                tb, self.tmp / f"alone-{tag}", self.RECORD_ID
            ).read_bytes()
        self._assert_one_winner(
            experiment / report_mod.SNAPSHOT_DIR / f"{self.RECORD_ID}.spice",
            lambda tag: report_mod.write_netlist_snapshot(
                benches[tag], experiment, self.RECORD_ID
            ),
            alone,
        )

    def test_pvt_record_same_id_race_has_one_winner(self):
        """The Markdown names its experiment directory, so each reference is
        written alone under a directory also called ``exp``."""
        experiment = self.tmp / "exp"
        records = {}
        for i, tag in enumerate(self.TAGS):
            tb = self._pvt_testbench(f"exp-{tag}", f"* fragment {tag}\n")
            records[tag] = self._record(tb, 1.0 + i)
        alone = {}
        for tag, record in records.items():
            alone[tag] = report_mod.write_record(
                record, self.tmp / f"alone-{tag}" / "exp"
            ).read_bytes()
        self.assertNotEqual(alone["a"], alone["b"])
        self._assert_one_winner(
            experiment / report_mod.RECORDS_DIR / f"{self.RECORD_ID}.md",
            lambda tag: report_mod.write_record(records[tag], experiment),
            alone,
        )

    def test_pvt_snapshot_bytes_are_the_composed_netlist(self):
        """The header, the verbatim testbench fragment and -- when the DUT is
        a separate file -- the DUT folded in after it, in ``write_text``'s
        bytes, at the path the caller is handed back."""
        dut = self.tmp / "dut.spice"
        dut.write_text(".subckt dut\n.ends\n")
        for name, with_dut in (("plain", False), ("with-dut", True)):
            with self.subTest(with_dut=with_dut):
                tb = self._pvt_testbench(name, "* fragment\nV1 in 0 DC 1\n")
                tb.dut = dut if with_dut else None
                path = report_mod.write_netlist_snapshot(tb, self.tmp / name, self.RECORD_ID)
                self.assertEqual(
                    path, self.tmp / name / "netlist-snapshots" / f"{self.RECORD_ID}.spice"
                )
                expected = (
                    f"* Frozen netlist snapshot for record {self.RECORD_ID}\n"
                    f"* source     : sim/{name}/testbench/frag.spice\n"
                    f"* sha256     : {tb.netlist_sha256}\n"
                    "* This is a verbatim copy taken at record time. Do not edit.\n"
                    "* fragment\nV1 in 0 DC 1\n"
                )
                if with_dut:
                    expected += (
                        "\n"
                        "* ---------------------------------------------------------------\n"
                        f"* DUT netlist included by this testbench ({tb.dut_provenance_class})\n"
                        f"* source     : {tb.dut_path}\n"
                        f"* sha256     : {tb.dut_sha256}\n"
                        "* ---------------------------------------------------------------\n"
                        "\n"
                        ".subckt dut\n.ends\n"
                    )
                self.assertEqual(path.read_bytes(), self._text_bytes(expected))

    def _write_snapshot_replacing_sources(
        self, tb: tb_mod.Testbench, replacements: dict[Path, bytes]
    ) -> tuple[Path, list[Path]]:
        """Write ``tb``'s snapshot while each path in ``replacements`` is
        overwritten on disk the moment the writer first reads it, so every
        later read of that path sees the replacement, as it would after an
        edit landing mid-write.

        Returns the snapshot path and the paths replaced before the writer
        returned -- a missing path means the writer never read it through
        ``Path``, and the caller's snapshot proves nothing.
        """
        with replaced_after_first_read(replacements) as replaced:
            snapshot = report_mod.write_netlist_snapshot(tb, self.tmp / "exp", self.RECORD_ID)
        return snapshot, replaced

    def _read_text(self, data: bytes) -> str:
        """What ``Path.read_text`` makes of ``data``: the default encoding,
        and ``\\r\\n`` / ``\\r`` as ``\\n``."""
        reference = self.tmp / "reference"
        reference.write_bytes(data)
        return reference.read_text()

    def _snapshot_digests(self, snapshot: Path) -> list[str]:
        """The ``* sha256`` headers of a snapshot, in the order written."""
        return re.findall(r"^\* sha256     : ([0-9a-f]{64})$", snapshot.read_text(), re.MULTILINE)

    def test_pvt_snapshot_digests_describe_the_text_under_them_when_a_source_changes(self):
        """Issue #639: each source is read once. A file replaced on disk the
        moment the writer has read it leaves the snapshot holding what that
        read returned -- every digest header describes the text under it,
        never a later file the writer never hashed."""
        dut = self.tmp / "dut.spice"
        tb = self._pvt_testbench("exp", "")
        tb.dut = dut
        as_read = {
            tb.netlist: b"* fragment as read\r\nV1 in 0 DC 1\r",
            dut: b".subckt dut\n* as read\n.ends\n",
        }
        for path, data in as_read.items():
            path.write_bytes(data)
        snapshot, replaced = self._write_snapshot_replacing_sources(
            tb, {path: data.replace(b"as read", b"REPLACED") for path, data in as_read.items()}
        )
        self.assertCountEqual(replaced, as_read, "a source was never replaced during the write")
        for path in as_read:
            self.assertIn(b"REPLACED", path.read_bytes())
        self.assertNotIn("REPLACED", snapshot.read_text())
        self.assertEqual(
            self._snapshot_digests(snapshot),
            [hashlib.sha256(data).hexdigest() for data in as_read.values()],
        )
        self.assertEqual(
            snapshot.read_text(),
            f"* Frozen netlist snapshot for record {self.RECORD_ID}\n"
            f"* source     : sim/exp/testbench/frag.spice\n"
            f"* sha256     : {hashlib.sha256(as_read[tb.netlist]).hexdigest()}\n"
            "* This is a verbatim copy taken at record time. Do not edit.\n"
            "* fragment as read\nV1 in 0 DC 1\n"
            "\n"
            "* ---------------------------------------------------------------\n"
            f"* DUT netlist included by this testbench ({tb.dut_provenance_class})\n"
            f"* source     : {tb.dut_path}\n"
            f"* sha256     : {hashlib.sha256(as_read[dut]).hexdigest()}\n"
            "* ---------------------------------------------------------------\n"
            "\n"
            ".subckt dut\n* as read\n.ends\n",
        )

    def test_pvt_snapshot_text_is_what_read_text_makes_of_the_hashed_bytes(self):
        """The text under each digest is ``read_text``'s decoding of the
        hashed bytes -- the default encoding, CRLF and CR read as LF -- while
        the digest covers the bytes as stored."""
        dut = self.tmp / "dut.spice"
        dut_deck = b".subckt dut\r\n.ends\r\n"
        tb = self._pvt_testbench("mixed", "")
        tb.dut = dut
        dut.write_bytes(dut_deck)

        for name, fragment in (
            ("ascii", b"* fragment\r\n* C\rV1 in 0 DC 1\n"),
            ("non-ascii", "* fragment\r\n* °C\rV1 in 0 DC 1\n".encode("utf-8")),
        ):
            with self.subTest(fixture=name):
                tb.netlist.write_bytes(fragment)
                experiment = self.tmp / name
                dest = experiment / report_mod.SNAPSHOT_DIR / f"{self.RECORD_ID}.spice"
                try:
                    fragment_text = self._read_text(fragment)
                except UnicodeDecodeError as reference_error:
                    with self.assertRaises(UnicodeDecodeError) as error:
                        report_mod.write_netlist_snapshot(tb, experiment, self.RECORD_ID)
                    self.assertEqual(error.exception.args, reference_error.args)
                    self.assertFalse(dest.exists())
                    continue

                snapshot = report_mod.write_netlist_snapshot(tb, experiment, self.RECORD_ID)
                expected = (
                    f"* Frozen netlist snapshot for record {self.RECORD_ID}\n"
                    f"* source     : sim/mixed/testbench/frag.spice\n"
                    f"* sha256     : {hashlib.sha256(fragment).hexdigest()}\n"
                    "* This is a verbatim copy taken at record time. Do not edit.\n"
                    f"{fragment_text}\n"
                    "* ---------------------------------------------------------------\n"
                    f"* DUT netlist included by this testbench ({tb.dut_provenance_class})\n"
                    f"* source     : {tb.dut_path}\n"
                    f"* sha256     : {hashlib.sha256(dut_deck).hexdigest()}\n"
                    "* ---------------------------------------------------------------\n"
                    f"\n{self._read_text(dut_deck)}"
                )
                self.assertEqual(snapshot.read_bytes(), self._text_bytes(expected))

    def test_corner_cli_record_and_snapshot_cite_one_capture_of_each_source(self):
        """Issue #654: the corner CLI captures the fragment and the DUT once,
        where it collects the record's provenance; the Markdown cites that
        capture's digests and the snapshot freezes its text. A source an edit
        replaces while the logs are stored -- after the record is built --
        reaches neither output."""
        dut = self.tmp / "dut.spice"
        dut.write_text(".subckt dut\n* as captured\n.ends\n")
        tb = self._pvt_testbench("exp", "* fragment as captured\nV1 in 0 DC 1\n", dut=dut)
        sources = {tb.netlist: tb.netlist.read_bytes(), dut: dut.read_bytes()}

        def ok_grid(tb_, pdk_, points_, workdir_, **kwargs):
            # Stamped with the DUT digest the real grid's decks would cite
            # (issue #710), so publication sees the run as consistent.
            return [
                runner_mod.PointResult(
                    point=p, status="ok", measurements={"vout": 1.0}, dut_sha256=tb_.dut_sha256
                )
                for p in points_
            ]

        def store_replacing(bench, record_id, stage, repo_root, *, points):
            for path, data in sources.items():
                path.write_bytes(data.replace(b"as captured", b"REPLACED"))
            return {"manifest": "manifests/artifacts/none.manifest.json", "entries": []}

        git = {"commit": "c" * 40, "short": "abc1234", "branch": "main", "dirty": False}
        with (
            mock.patch.object(cli_mod, "find_pdk", return_value=fake_pdk()),
            mock.patch.object(cli_mod, "REPO_ROOT", self.tmp),
            mock.patch.object(cli_mod, "SIM_DIR", self.tmp / "sim"),
            mock.patch.object(cli_mod, "WORK_DIR", self.tmp / "sim" / ".work"),
            mock.patch.object(
                evidence_store_mod, "STAGE_ROOT", self.tmp / "sim" / ".work" / ".stage"
            ),
            mock.patch.object(evidence_store_mod, "preflight"),
            mock.patch.object(evidence_store_mod, "store_run", side_effect=store_replacing),
            mock.patch.object(report_mod, "git_provenance", return_value=git),
            mock.patch.object(runner_mod, "find_ngspice", return_value=fake_ngspice()),
            mock.patch.object(runner_mod, "run_grid", side_effect=ok_grid),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            code = cli_mod.main(
                [
                    str(tb.directory),
                    "--corners",
                    "tt",
                    "--temps",
                    "27",
                    "--supply-tol",
                    "0",
                    "--subset-reason",
                    "one point exercises the publication path",
                ]
            )
        self.assertEqual(code, cli_mod.EXIT_OK)

        [record_path] = (self.tmp / "sim" / "exp" / report_mod.RECORDS_DIR).glob("*.md")
        snapshot = self.tmp / "sim" / "exp" / report_mod.SNAPSHOT_DIR / f"{record_path.stem}.spice"
        captured = {path: hashlib.sha256(data).hexdigest() for path, data in sources.items()}
        replaced = [
            hashlib.sha256(data.replace(b"as captured", b"REPLACED")).hexdigest()
            for data in sources.values()
        ]
        for path in sources:
            self.assertIn(b"REPLACED", path.read_bytes(), "the edit never landed")
        text = record_path.read_text()
        self.assertIn(f"- Testbench netlist sha256: `{captured[tb.netlist]}`", text)
        self.assertIn(f"- DUT netlist: `{tb.dut_path}` sha256 `{captured[dut]}`", text)
        self.assertNotIn("REPLACED", text)
        frozen = snapshot.read_text()
        self.assertEqual(self._snapshot_digests(snapshot), [captured[tb.netlist], captured[dut]])
        for data in sources.values():
            self.assertIn(data.decode(), frozen)
        for digest in replaced:
            self.assertNotIn(digest, text + frozen)

    def test_pvt_record_bytes_are_the_rendered_markdown(self):
        record = self._record(self._pvt_testbench("exp", "* fragment\n"), 1.0)
        path = report_mod.write_record(record, self.tmp / "exp")
        self.assertEqual(path, self.tmp / "exp" / "records" / f"{self.RECORD_ID}.md")
        self.assertEqual(
            path.read_bytes(), self._text_bytes(report_mod.render_record(record, "exp"))
        )

    def test_missing_stored_evidence_leaves_no_record(self):
        record = self._record(self._pvt_testbench("exp", "* fragment\n"), 1.0)
        del record["stored_evidence"]
        with self.assertRaisesRegex(KeyError, "stored_evidence"):
            report_mod.write_record(record, self.tmp / "exp")
        self.assertFalse((self.tmp / "exp" / "records" / f"{self.RECORD_ID}.md").exists())

    def test_an_input_failure_claims_no_destination(self):
        """The inputs are read or rendered before the destination is claimed,
        so a failure before the payload exists raises and leaves no empty
        evidence file behind."""
        tb = self._pvt_testbench("exp", "* fragment\n")
        tb.netlist.unlink()
        for name, write, dest, error in (
            (
                "record that does not render",
                lambda: report_mod.write_record({"record_id": self.RECORD_ID}, self.tmp / "exp"),
                self.tmp / "exp" / "records" / f"{self.RECORD_ID}.md",
                KeyError,
            ),
            (
                "testbench netlist that cannot be read",
                lambda: report_mod.write_netlist_snapshot(tb, self.tmp / "exp", self.RECORD_ID),
                self.tmp / "exp" / "netlist-snapshots" / f"{self.RECORD_ID}.spice",
                FileNotFoundError,
            ),
        ):
            with self.subTest(name):
                with self.assertRaises(error):
                    write()
                self.assertFalse(dest.exists(), f"{dest} was claimed before the payload existed")


class ConsoleGridLinesTests(unittest.TestCase):
    def test_axes_keep_their_resolved_order_and_a_zero_tolerance_lists_one_rail(self):
        grid = corners_mod.resolve_grid(
            transient_testbench(self),
            corners=["ff", "tt"],
            temperatures_c=[125.0, -40.0],
            nominal_supply_v=3.2,
            supply_tolerance=0.0,
            rates_mbps=[270.0, 742.5],
        )
        self.assertEqual(
            report_mod.console_grid_lines(grid, 3),
            [
                "corners   : ff, tt",
                "temps (C) : 125, -40",
                "supply (V): 3.2 (nominal 3.2 +/-0%)",
                "rate (Mbps/lane): 270, 742.5",
                "points    : 8  (jobs=3)",
            ],
        )

    def test_manifest_defaults_list_every_rail_and_no_rate_row_for_a_dc_bench(self):
        grid = corners_mod.resolve_grid(dc_testbench(self))
        self.assertEqual(
            report_mod.console_grid_lines(grid, 8),
            [
                "corners   : tt, ff, ss, fs, sf",
                "temps (C) : -40, 27, 125",
                "supply (V): 2.97, 3.3, 3.63 (nominal 3.3 +/-10%)",
                "points    : 45  (jobs=8)",
            ],
        )

    def test_sorted_corners_and_supplies_alphabetizes_corners_and_lists_rails_once(self):
        grid = corners_mod.resolve_grid(
            dc_testbench(self), corners=["tt", "ff", "ss", "fs", "sf"], supply_tolerance=1e-9
        )
        self.assertEqual(
            report_mod.console_grid_lines(grid, 8),
            [
                "corners   : tt, ff, ss, fs, sf",
                "temps (C) : -40, 27, 125",
                "supply (V): 3.3, 3.3, 3.3 (nominal 3.3 +/-1e-07%)",
                "points    : 45  (jobs=8)",
            ],
        )
        self.assertEqual(
            report_mod.console_grid_lines(grid, 8, sort_corners_and_supplies=True),
            [
                "corners   : ff, fs, sf, ss, tt",
                "temps (C) : -40, 27, 125",
                "supply (V): 3.3 (nominal 3.3 +/-1e-07%)",
                "points    : 45  (jobs=8)",
            ],
        )

    def test_sorted_corners_and_supplies_leaves_temperatures_and_rates_in_resolved_order(self):
        grid = corners_mod.resolve_grid(
            transient_testbench(self),
            corners=["ss", "tt", "ff"],
            temperatures_c=[27.0, -40.0, 125.0],
            rates_mbps=[742.5, 270.0, 742.5],
        )
        self.assertEqual(
            report_mod.console_grid_lines(grid, 4, sort_corners_and_supplies=True),
            [
                "corners   : ff, ss, tt",
                "temps (C) : 27, -40, 125",
                "supply (V): 2.97, 3.3, 3.63 (nominal 3.3 +/-10%)",
                "rate (Mbps/lane): 742.5, 270, 742.5",
                "points    : 81  (jobs=4)",
            ],
        )


class SupersedesLineTests(unittest.TestCase):
    """Issue #2177: the record writer and the Spot retry check share this
    line, so its bytes are the committed records' bytes."""

    def test_the_line_holds_the_text_as_supplied_or_none(self):
        record_id = "20260101-000000-abc1234"
        for supplied, line in (
            ("", "- **Supersedes**: (none)"),
            (record_id, f"- **Supersedes**: {record_id}"),
            (f"  {record_id}", f"- **Supersedes**:   {record_id}"),
        ):
            with self.subTest(supplied=supplied):
                self.assertEqual(report_mod.supersedes_line(supplied), line)


class OperatingPointLinesTests(unittest.TestCase):
    """Issue #1984: a rate-bearing record renders the timing its bench
    declared. One with no such settings is an error, never a record that
    prints ``tstep=n/as tstop=n/as`` beside an operating point."""

    TIMING = {"tstep_s": 2e-12, "tstop_s": 20e-9}

    @staticmethod
    def _lines(testbench: dict, rates=(742.5, 270.0)) -> list[str]:
        return report_mod._operating_point_lines(
            {"grid": {"rates_mbps": list(rates)}, "testbench": testbench}
        )

    def test_a_rate_bearing_record_without_its_timing_is_refused(self):
        for testbench, missing in (
            ({}, "transient"),
            ({"transient": {}}, "tstep_s"),
            ({"transient": {"tstop_s": 20e-9, "tmax_s": 2e-12}}, "tstep_s"),
            ({"transient": {"tstep_s": 2e-12}}, "tstop_s"),
        ):
            with self.subTest(testbench=testbench):
                with self.assertRaises(KeyError) as error:
                    self._lines(testbench)
                self.assertEqual(error.exception.args, (missing,))

    def test_per_rate_windows_do_not_replace_the_required_default_stop(self):
        transient = {
            "tstep_s": 2e-12,
            "tmax_s": 20e-12,
            "tstop_s_by_rate": {"742.5": 5e-9, "270": 20e-9},
        }
        with self.assertRaisesRegex(KeyError, "tstop_s"):
            self._lines({"transient": transient})

    def test_the_optional_settings_stay_optional(self):
        self.assertEqual(
            self._lines({"transient": self.TIMING}),
            [
                "- **Operating point**: 742.5 Mbps/lane (target (720p60)), "
                "270 Mbps/lane (fallback (480p))",
                "- **Transient settings**: tstep=2.000000e-12s tstop=2.000000e-08s "
                "tmax=n/as reltol=n/a abstol=n/a vntol=n/a",
            ],
        )

    def test_a_rateless_record_needs_no_transient_settings(self):
        self.assertEqual(self._lines({}, rates=()), [])
        self.assertEqual(
            self._lines({"solver_method": "gear"}, rates=()),
            ["- **Transient settings**: method=gear"],
        )


class SummarizeTests(unittest.TestCase):
    """The summary of the ``evaluate_results`` verdict: the one PVT summary
    behind the console lines, the record's spread table and the grid-level
    spread checks. The evaluator selects the grid's ``ok`` results once for
    the summary, the limits and the count (issue #666), so each case here
    reads the summary through it. Issue #606: a corner id is formatted for
    the two extrema of each measurement alone, so these pin what that
    summary must keep -- the first sample on a tie, the status and
    missing-measurement filters, the undefined spread at a zero mean, and
    the field set a record publishes.
    """

    @staticmethod
    def _ok(point, measurements):
        return runner_mod.PointResult(point=point, status="ok", measurements=measurements)

    def _verdict(self, results, *names, checks=None) -> dict:
        """The evaluator's verdict on a bench that measures each of
        ``names`` from its own node and holds them to ``checks``."""
        tb = load_testbench(
            self,
            {
                "netlist": "frag.spice",
                "analyses": ["op"],
                "measure": {name: f"v({name})" for name in names},
                "checks": checks or {},
            },
        )
        return report_mod.evaluate_results(tb, results, expected_points=len(results))

    def test_repeated_extrema_report_the_first_sample_at_each_tie(self):
        results = [
            self._ok(make_point("ff", 125.0, 3.63), {"vout": 2.0}),
            self._ok(make_point("ss", -40.0, 2.97), {"vout": 0.5}),
            self._ok(make_point("sf", 27.0, 3.3), {"vout": 0.5}),
            self._ok(make_point("tt", 27.0, 3.3), {"vout": 2.0}),
        ]
        self.assertEqual(
            self._verdict(results, "vout")["summary"]["vout"],
            {
                "n": 4,
                "min": 0.5,
                "min_at": "ss_-40c_2.97v",
                "max": 2.0,
                "max_at": "ff_125c_3.63v",
                "mean": 1.25,
                "spread_pct": 120.0,
            },
        )

    def test_an_unsuccessful_point_supplies_neither_an_extreme_nor_a_limit_reading(self):
        """A failed and an errored point carry out-of-limit readings; only
        the two ``ok`` points reach the summary, the limits and the count,
        which agree on two."""
        results = [
            self._ok(make_point("tt", 27.0, 3.3), {"vout": 1.0}),
            runner_mod.PointResult(
                point=make_point("ss", -40.0, 2.97),
                status="failed",
                measurements={"vout": -9.0},
                message="Error: missing vdiff",
            ),
            runner_mod.PointResult(
                point=make_point("ff", 125.0, 3.63),
                status="error",
                measurements={"vout": 9.0},
                message="ngspice exited 1",
            ),
            self._ok(make_point("sf", 27.0, 3.3), {"vout": 3.0}),
        ]
        verdict = self._verdict(results, "vout", checks={"vout": {"min": 0.0, "max": 5.0}})
        self.assertEqual(
            verdict["summary"],
            {
                "vout": {
                    "n": 2,
                    "min": 1.0,
                    "min_at": "tt_27c_3.30v",
                    "max": 3.0,
                    "max_at": "sf_27c_3.30v",
                    "mean": 2.0,
                    "spread_pct": 100.0,
                },
            },
        )
        self.assertEqual(
            (verdict["n_ok"], verdict["failures"], verdict["status"]), (2, [], "error")
        )

    def test_a_point_without_the_measurement_is_left_out_of_it_alone(self):
        results = [
            self._ok(make_point("ss", -40.0, 3.3), {"vout": 1.0, "ileak": 0.5}),
            self._ok(make_point("tt", 27.0, 3.3), {"ileak": 1.5}),
            self._ok(make_point("ff", 125.0, 3.3), {"vout": 3.0}),
        ]
        self.assertEqual(
            self._verdict(results, "vout", "ileak", "vdiff")["summary"],
            {
                "vout": {
                    "n": 2,
                    "min": 1.0,
                    "min_at": "ss_-40c_3.30v",
                    "max": 3.0,
                    "max_at": "ff_125c_3.30v",
                    "mean": 2.0,
                    "spread_pct": 100.0,
                },
                "ileak": {
                    "n": 2,
                    "min": 0.5,
                    "min_at": "ss_-40c_3.30v",
                    "max": 1.5,
                    "max_at": "tt_27c_3.30v",
                    "mean": 1.0,
                    "spread_pct": 100.0,
                },
                "vdiff": {"n": 0},
            },
        )

    def test_a_zero_mean_leaves_the_spread_undefined(self):
        results = [
            self._ok(make_point("ss", -40.0, 3.3), {"vdiff": -1.0}),
            self._ok(make_point("ff", 125.0, 3.3), {"vdiff": 1.0}),
        ]
        self.assertEqual(
            self._verdict(results, "vdiff")["summary"]["vdiff"],
            {
                "n": 2,
                "min": -1.0,
                "min_at": "ss_-40c_3.30v",
                "max": 1.0,
                "max_at": "ff_125c_3.30v",
                "mean": 0.0,
                "spread_pct": None,
            },
        )

    def test_check_only_readings_are_graded_without_a_summary(self):
        point = make_point("tt", 27.0, 3.3)
        results = [
            self._ok(point, {"vout": 3.0, "aux": -1.0}),
            self._ok(make_point("ss", -40.0, 2.97), {}),
            runner_mod.PointResult(
                point=make_point("ff", 125.0, 3.63),
                status="failed",
                measurements={"aux": -9.0},
            ),
        ]
        verdict = self._verdict(
            results, "ileak", "vout",
            checks={"aux": {"min": 0.0, "max_spread_pct": 10.0}, "vout": {"max": 2.0}},
        )
        self.assertEqual((verdict["n_ok"], verdict["status"]), (2, "error"))
        self.assertEqual(list(verdict["summary"]), ["ileak", "vout"])
        self.assertEqual(verdict["summary"]["ileak"], {"n": 0})
        self.assertEqual(verdict["summary"]["vout"]["n"], 1)
        self.assertEqual(
            [(f["measurement"], f["kind"], f["value"], f["at"]) for f in verdict["failures"]],
            [
                ("aux", "min", -1.0, point.corner_id),
                ("aux", "max_spread_pct", None, "grid"),
                ("vout", "max", 3.0, point.corner_id),
            ],
        )

    def test_only_the_extrema_corner_ids_are_formatted(self):
        points = [
            make_point(corner, temp, vdd)
            for corner in ("tt", "ss")
            for temp in (-40.0, 125.0)
            for vdd in (3.3, 3.63)
        ]
        results = [
            self._ok(point, {"vout": float(i), "ileak": float(7 - i)})
            for i, point in enumerate(points)
        ]
        names = ["vout", "ileak", "absent"]
        formatted = []
        corner_id = corners_mod.PvtPoint.corner_id

        class CountingCornerId:
            """A data descriptor, so it outranks the id a point caches in its
            instance ``__dict__`` and every read of it is recorded."""

            def __get__(self, point, owner=None):
                formatted.append(point)
                return corner_id.__get__(point, owner)

            def __set__(self, point, value):
                raise AttributeError("corner_id is read-only")

        with mock.patch.object(corners_mod.PvtPoint, "corner_id", CountingCornerId()):
            summary = self._verdict(results, *names)["summary"]

        self.assertEqual(summary, self._verdict(results, *names)["summary"])
        self.assertEqual(
            [point.corner_id for point in formatted],
            ["tt_-40c_3.30v", "ss_125c_3.63v", "ss_125c_3.63v", "tt_-40c_3.30v"],
        )


class ConsoleSummaryLinesTests(unittest.TestCase):
    HEADER = f"  {'measurement':<16}{'min':>16}{'max':>16}{'mean':>16}{'spread %':>12}"

    def test_formats_numeric_missing_undefined_spread_and_ordered_failures(self):
        p_lo = make_point("ss", -40.0, 2.97)
        p_hi = make_point("ff", 125.0, 3.63)
        results = [
            runner_mod.PointResult(
                point=p_lo,
                status="ok",
                measurements={"vout": 0.5, "vdiff": -1.0, "ileak": 1.25e-6},
            ),
            runner_mod.PointResult(
                point=p_hi,
                status="ok",
                measurements={"vout": 2.5, "vdiff": 1.0, "ileak": 2.5e-6},
            ),
        ]
        tb = load_testbench(
            self,
            {
                "netlist": "frag.spice",
                "analyses": ["op"],
                "measure": {
                    "vout": "v(out)",
                    "vdiff": "v(diff)",
                    "missing_meas": "v(missing)",
                    "ileak": "v(ileak)",
                },
                "checks": {
                    "vout": {"min": 1.0, "max": 2.0, "max_spread_pct": 50.0},
                    "vdiff": {"min_spread_pct": 5.0},
                    "missing_meas": {"max_spread_pct": 10.0},
                },
            },
        )
        verdict = report_mod.evaluate_results(tb, results, expected_points=len(results))
        summary, failures = verdict["summary"], verdict["failures"]

        expected_body = [
            f"  {'vout':<16}{'0.5':>16}{'2.5':>16}{'1.5':>16}{'133.333':>12}",
            f"  {'vdiff':<16}{'-1':>16}{'1':>16}{'0':>16}{'n/a':>12}",
            f"  {'missing_meas':<16}{'no data':>16}",
            f"  {'ileak':<16}{'1.250000e-06':>16}{'2.500000e-06':>16}{'1.875000e-06':>16}{'66.6667':>12}",
            "  CHECK FAIL vout min=1 got 0.5 at ss_-40c_2.97v",
            "  CHECK FAIL vout max=2 got 2.5 at ff_125c_3.63v",
            "  CHECK FAIL vout max_spread_pct=50 got 133.333 at grid",
            "  CHECK FAIL vdiff min_spread_pct=5 got n/a at grid",
            "  CHECK FAIL missing_meas max_spread_pct=10 got n/a at grid",
        ]

        self.assertEqual(
            report_mod.console_summary_lines(summary, failures),
            [self.HEADER, *expected_body],
        )
        self.assertEqual(
            report_mod.console_summary_lines(summary, failures, include_header=True),
            [self.HEADER, *expected_body],
        )
        self.assertEqual(
            report_mod.console_summary_lines(summary, failures, include_header=False),
            expected_body,
        )

    def test_empty_summary_and_failures_with_and_without_header(self):
        self.assertEqual(report_mod.console_summary_lines({}, []), [self.HEADER])
        self.assertEqual(
            report_mod.console_summary_lines({}, [], include_header=False), []
        )


class ConsoleProgressRowTests(unittest.TestCase):
    MEASURES = ["vout", "vdiff", "ileak"]

    def test_ok_row_follows_manifest_order_and_skips_omitted_and_unrequested_readings(self):
        result = runner_mod.PointResult(
            point=make_point("ss", -40.0, 2.97),
            status="ok",
            measurements={"ileak": 1.25e-6, "spurious": 9.0, "vout": 0.5},
        )
        self.assertEqual(
            report_mod.console_progress_row(result, 1, 27, self.MEASURES),
            "[  1/27] ok   ss_-40c_2.97v" + " " * 20 + "vout=0.5  ileak=1.250000e-06",
        )

    def test_ok_row_without_readings_keeps_the_separator_after_the_point_id(self):
        result = runner_mod.PointResult(point=make_point(), status="ok", measurements={})
        self.assertEqual(
            report_mod.console_progress_row(result, 2, 27, self.MEASURES),
            "[  2/27] ok   tt_27c_3.30v" + " " * 21,
        )

    def test_failed_row_carries_the_point_message(self):
        result = runner_mod.PointResult(
            point=make_point("ff", 125.0, 3.63),
            status="failed",
            message="Error: fixture failure",
        )
        self.assertEqual(
            report_mod.console_progress_row(result, 3, 27, self.MEASURES),
            "[  3/27] FAIL ff_125c_3.63v" + " " * 20 + "Error: fixture failure",
        )

    def test_error_row_keeps_a_long_point_id_intact(self):
        corner = corners_mod.Corner(name="x" * 24, sections=("typical",))
        point = corners_mod.PvtPoint(corner=corner, temp_c=125.0, vdd=3.63)
        self.assertGreater(len(point.corner_id), 32)
        result = runner_mod.PointResult(
            point=point, status="error", message="ngspice exited 1"
        )
        self.assertEqual(
            report_mod.console_progress_row(result, 4, 27, self.MEASURES),
            f"[  4/27] ERR  {point.corner_id} ngspice exited 1",
        )

    def test_completed_count_is_at_least_three_digits_wide(self):
        result = runner_mod.PointResult(point=make_point(), status="ok", measurements={})
        self.assertEqual(
            report_mod.console_progress_row(result, 1000, 1000, self.MEASURES),
            "[1000/1000] ok   tt_27c_3.30v" + " " * 21,
        )

    def test_each_progress_callback_keeps_its_own_count(self):
        result = runner_mod.PointResult(point=make_point(), status="ok", measurements={})
        first_rows, second_rows = [], []
        first = report_mod.progress_callback(2, self.MEASURES, emit=first_rows.append)
        second = report_mod.progress_callback(5, self.MEASURES, emit=second_rows.append)
        first(result)
        first(result)
        second(result)
        self.assertEqual(
            [row.split("]")[0] for row in first_rows], ["[  1/2", "[  2/2"]
        )
        self.assertEqual([row.split("]")[0] for row in second_rows], ["[  1/5"])


class EvaluateResultsTests(unittest.TestCase):
    """``evaluate_results``: the one PVT verdict behind the record status and
    the runner exit codes (issue #553)."""

    def _tb(self) -> tb_mod.Testbench:
        return load_testbench(
            self,
            {
                "netlist": "frag.spice",
                "analyses": ["op"],
                "measure": {"vout": "v(out)"},
                "checks": {"vout": {"min": 0, "max": 2, "max_spread_pct": 10.0}},
            },
        )

    @staticmethod
    def _results(*values) -> list[runner_mod.PointResult]:
        """One ``tt`` point per value, in order; ``None`` did not complete."""
        temps = (-40.0, 27.0, 125.0)
        return [
            runner_mod.PointResult(
                point=make_point("tt", temps[i], 3.3),
                status="ok" if value is not None else "failed",
                measurements={} if value is None else {"vout": value},
                message="" if value is not None else "Error: fixture failure",
            )
            for i, value in enumerate(values)
        ]

    def test_a_complete_grid_within_spec_passes(self):
        tb = self._tb()
        results = self._results(1.0, 1.0, 1.0)
        verdict = report_mod.evaluate_results(tb, results, expected_points=len(results))
        self.assertEqual(verdict["status"], "pass")
        self.assertEqual(verdict["n_ok"], 3)
        self.assertEqual(verdict["failures"], [])
        self.assertEqual(
            verdict["summary"],
            {
                "vout": {
                    "n": 3,
                    "min": 1.0,
                    "min_at": "tt_-40c_3.30v",
                    "max": 1.0,
                    "max_at": "tt_-40c_3.30v",
                    "mean": 1.0,
                    "spread_pct": 0.0,
                },
            },
        )

    def test_a_violated_check_fails_a_complete_grid(self):
        tb = self._tb()
        results = self._results(3.0, 1.0, 1.0)
        verdict = report_mod.evaluate_results(tb, results, expected_points=len(results))
        self.assertEqual(verdict["status"], "fail")
        self.assertEqual(verdict["n_ok"], 3)
        self.assertEqual(
            verdict["failures"],
            [
                {
                    "measurement": "vout",
                    "kind": "max",
                    "limit": 2,
                    "value": 3.0,
                    "at": "tt_-40c_3.30v",
                },
                {
                    "measurement": "vout",
                    "kind": "max_spread_pct",
                    "limit": 10.0,
                    "value": 120.0,
                    "at": "grid",
                },
            ],
        )

    def test_point_failures_keep_grid_order_min_before_max_then_spread(self):
        # Inverted bounds are the only way one reading can violate both.
        tb = self._tb()
        tb.checks = {"vout": {"min": 2, "max": 0, "max_spread_pct": 10.0}}
        verdict = report_mod.evaluate_results(
            tb, self._results(1.0, 1.5), expected_points=2
        )
        self.assertEqual(
            [(f["kind"], f["limit"], f["value"], f["at"]) for f in verdict["failures"]],
            [
                ("min", 2, 1.0, "tt_-40c_3.30v"),
                ("max", 0, 1.0, "tt_-40c_3.30v"),
                ("min", 2, 1.5, "tt_27c_3.30v"),
                ("max", 0, 1.5, "tt_27c_3.30v"),
                ("max_spread_pct", 10.0, 40.0, "grid"),
            ],
        )

    def test_a_value_equal_to_a_bound_passes(self):
        tb = self._tb()
        tb.checks = {"vout": {"min": 0, "max": 2}}
        verdict = report_mod.evaluate_results(
            tb, self._results(0.0, 2.0), expected_points=2
        )
        self.assertEqual(verdict["failures"], [])

    def test_spread_only_checks_do_not_traverse_the_samples(self):
        class Unreadable(list):
            def __iter__(self):
                raise AssertionError("samples traversed without a point limit")

        for spec in ({}, {"min": None, "max": None}):
            with self.subTest(spec=spec):
                failures = report_mod._evaluate_checks(
                    {"vout": {**spec, "max_spread_pct": 10.0}},
                    {"vout": Unreadable()},
                    {"vout": {"spread_pct": 40.0}},
                )
                self.assertEqual([f["kind"] for f in failures], ["max_spread_pct"])

    def test_a_zero_limit_grades_and_a_null_limit_does_not(self):
        """Zero is a limit like any other -- only ``null`` leaves one unset --
        for a point bound and a spread bound alike (issue #2038)."""
        tb = self._tb()
        results = self._results(-1.0, 1.0, 3.0)
        tb.checks = {"vout": {"min": 0, "max": 0.0, "max_spread_pct": 0, "min_spread_pct": 0.0}}
        verdict = report_mod.evaluate_results(tb, results, expected_points=3)
        self.assertEqual(
            [(f["kind"], f["limit"], f["value"], f["at"]) for f in verdict["failures"]],
            [
                ("min", 0, -1.0, "tt_-40c_3.30v"),
                ("max", 0.0, 1.0, "tt_27c_3.30v"),
                ("max", 0.0, 3.0, "tt_125c_3.30v"),
                ("max_spread_pct", 0, 400.0, "grid"),
            ],
        )
        # The limit is reported as the manifest wrote it, an integer included.
        self.assertEqual([type(f["limit"]) for f in verdict["failures"]], [int, float, float, int])
        tb.checks = {
            "vout": {"min": None, "max": None, "max_spread_pct": None, "min_spread_pct": None}
        }
        verdict = report_mod.evaluate_results(tb, results, expected_points=3)
        self.assertEqual((verdict["status"], verdict["failures"]), ("pass", []))

    def test_a_flat_sweep_fails_its_minimum_spread(self):
        """The reading behind issue #2038: a spread of exactly 0 % against a
        50 % minimum. It fails -- and so does a zero minimum's near neighbour,
        the smallest limit a manifest can write."""
        tb = self._tb()
        for limit in (50.0, 5e-324):
            with self.subTest(limit=limit):
                tb.checks = {"vout": {"min_spread_pct": limit}}
                verdict = report_mod.evaluate_results(
                    tb, self._results(1.0, 1.0, 1.0), expected_points=3
                )
                self.assertEqual(verdict["status"], "fail")
                self.assertEqual(
                    verdict["failures"],
                    [
                        {
                            "measurement": "vout",
                            "kind": "min_spread_pct",
                            "limit": limit,
                            "value": 0.0,
                            "at": "grid",
                        }
                    ],
                )

    def test_both_kinds_of_limit_come_from_the_selection_the_loader_validated(self):
        """One filter, not one per reader: the grader asks
        ``configured_limits`` for the point limits and for the spread limits
        of each check, and compares nothing it did not return."""
        spec = {"min": 0, "max": None, "max_spread_pct": 10.0, "description": "d"}
        with mock.patch.object(
            report_mod, "configured_limits", wraps=tb_mod.configured_limits
        ) as selected:
            failures = report_mod._evaluate_checks(
                {"vout": spec}, {"vout": []}, {"vout": {"spread_pct": 40.0}}
            )
        self.assertEqual(
            selected.call_args_list,
            [mock.call(spec, tb_mod.POINT_CHECKS), mock.call(spec, tb_mod.SPREAD_CHECKS)],
        )
        self.assertEqual([f["kind"] for f in failures], ["max_spread_pct"])
        # A limit the selection withholds is not compared, whatever the check holds.
        with mock.patch.object(report_mod, "configured_limits", return_value={}):
            self.assertEqual(
                report_mod._evaluate_checks(
                    {"vout": spec}, {"vout": []}, {"vout": {"spread_pct": 40.0}}
                ),
                [],
            )

    def test_undefined_spread_fails_a_configured_spread_check(self):
        tb = self._tb()
        tb.checks = {"vout": {"min": 0, "max_spread_pct": 10.0, "min_spread_pct": 1.0}}
        for values in ((), (-1.0, 1.0)):  # no readings; zero mean
            with self.subTest(values=values):
                verdict = report_mod.evaluate_results(
                    tb, self._results(*values), expected_points=len(values)
                )
                self.assertEqual(
                    [(f["kind"], f["value"]) for f in verdict["failures"]],
                    [("min", v) for v in values if v < 0]
                    + [("max_spread_pct", None), ("min_spread_pct", None)],
                )

    def test_an_incomplete_grid_is_an_error_even_when_a_check_fails(self):
        tb = self._tb()
        results = self._results(None, 1.0, 3.0)
        verdict = report_mod.evaluate_results(tb, results, expected_points=3)
        self.assertEqual(verdict["status"], "error")
        self.assertEqual(verdict["n_ok"], 2)
        self.assertTrue(verdict["failures"])

    def test_the_expected_point_count_decides_whether_a_grid_is_complete(self):
        tb = self._tb()
        results = self._results(1.0, 1.0, 1.0)
        complete = report_mod.evaluate_results(tb, results, expected_points=len(results))
        short = report_mod.evaluate_results(tb, results, expected_points=len(results) + 1)
        self.assertEqual(report_mod.evaluate_results(tb, results), complete)
        self.assertEqual(complete["status"], "pass")
        self.assertEqual(short["status"], "error")
        self.assertEqual(short["n_ok"], len(results))
        self.assertEqual(short["failures"], [])
        zero_expected = report_mod.evaluate_results(tb, results, expected_points=0)
        self.assertEqual(zero_expected["status"], "error")

    def test_build_record_publishes_the_verdict_of_the_results_it_is_supplied(self):
        """The record's status, points ok, summary and checks are the
        evaluator's. ``points`` holds one point more than ``results``: record
        construction classifies the results it is supplied, where the Spot
        runner is judged against the grid it requested."""
        tb = self._tb()
        for values, status in (
            ((1.0, 1.0, 1.0), "pass"),
            ((3.0, 1.0, 1.0), "fail"),
            ((None, 1.0, 3.0), "error"),
        ):
            with self.subTest(status=status):
                results = self._results(*values)
                record = report_mod.build_record(
                    tb=tb,
                    points=[r.point for r in results] + [make_point("ff", 125.0, 3.63)],
                    results=results,
                    env=report_mod.environment(
                        fake_pdk(),
                        "ngspice-47",
                        make_temp_dir(self),
                        {"commit": "x", "branch": "main", "dirty": False},
                    ),
                    record_id="r",
                    started_utc="t",
                    wall_seconds=1.0,
                )
                verdict = report_mod.evaluate_results(
                    tb, results, expected_points=len(results)
                )
                self.assertEqual(record["status"], status)
                self.assertEqual(record["status"], verdict["status"])
                self.assertEqual(record["grid"]["points"], 4)
                self.assertEqual(record["grid"]["points_ok"], verdict["n_ok"])
                self.assertEqual(record["summary"], verdict["summary"])
                self.assertEqual(record["checks"]["passed"], not verdict["failures"])
                self.assertEqual(record["checks"]["failures"], verdict["failures"])

    def test_build_record_publishes_the_environment_it_is_supplied(self):
        """``env`` is used as given -- the caller sampled it where the run
        happened -- and record construction probes no host of its own. A
        batch run's backend and staging summary land in the record's copy,
        not in the caller's dict."""
        tb = self._tb()
        results = self._results(1.0, 1.0, 1.0)
        env = {
            **report_mod.runtime_metadata(),
            "ngspice": "ngspice-47",
            "pdk": fake_pdk().provenance(),
            "git": {"commit": "x", "short": "x", "branch": "main", "dirty": False},
        }
        supplied = dict(env)

        def refused(name):
            return mock.patch.object(
                report_mod, name, side_effect=AssertionError(f"{name}() probed the host")
            )

        with refused("environment"), refused("runtime_metadata"), refused("git_provenance"):
            common = dict(
                tb=tb, points=[r.point for r in results], results=results, env=env,
                record_id="r", started_utc="t", wall_seconds=1.0,
            )
            local = report_mod.build_record(**common)
            batch = report_mod.build_record(**common, backend="batch")
        self.assertEqual(local["environment"], supplied)
        self.assertEqual(
            {key: value for key, value in batch["environment"].items() if key not in supplied},
            {"backend": "batch", "models_staged": None},
        )
        self.assertEqual(env, supplied)

    def test_build_record_publishes_the_conformance_it_is_supplied(self):
        """``conformance`` is the caller's own matrix check -- the corner CLI
        passes the one that admitted the run -- published as the record's
        ``matrix`` field without a second check over the same points."""
        tb = self._tb()
        results = self._results(1.0, 1.0, 1.0)
        conformance = {"full": False, "missing": ["supply: missing 2.97 V, 3.63 V"]}
        with mock.patch.object(
            report_mod,
            "matrix_conformance",
            side_effect=AssertionError("a supplied result was checked again"),
        ):
            record = report_mod.build_record(
                tb=tb,
                points=[r.point for r in results],
                results=results,
                env={},
                record_id="r",
                started_utc="t",
                wall_seconds=1.0,
                conformance=conformance,
            )
        self.assertIs(record["matrix"], conformance)

    def test_build_record_calculates_the_conformance_for_a_caller_that_has_none(self):
        """Without a supplied result the record checks its own points: the
        Spot ``record`` command assembles a record in a process that never
        saw the run's check."""
        tb = self._tb()
        for corners, full in ((["tt"], False), (["tt", "ff", "ss"], False), (["mos"], True)):
            with self.subTest(corners=corners):
                grid = corners_mod.resolve_grid(tb, corners=corners)
                results = [
                    runner_mod.PointResult(point=p, status="ok", measurements={"vout": 1.0})
                    for p in grid.points
                ]
                record = report_mod.build_record(
                    tb=tb,
                    points=list(grid.points),
                    results=results,
                    env={},
                    record_id="r",
                    started_utc="t",
                    wall_seconds=1.0,
                )
                self.assertEqual(
                    record["matrix"], report_mod.matrix_conformance(tb, list(grid.points))
                )
                self.assertEqual(record["matrix"]["full"], full)

    def test_build_record_publishes_the_testbench_provenance_it_is_supplied(self):
        """``testbench_provenance`` is used as given -- the Spot ``record``
        command passes the dict it compared with the receipt -- and record
        construction then collects none of its own. Omitted, the record
        collects the testbench's, as the corner CLI's does."""
        tb = self._tb()
        results = self._results(1.0, 1.0, 1.0)
        collected = tb.provenance()
        supplied = {**collected, "netlist_sha256": "0" * 64}
        common = dict(
            tb=tb, points=[r.point for r in results], results=results,
            env=report_mod.environment(
                fake_pdk(), "ngspice-47", make_temp_dir(self),
                {"commit": "x", "branch": "main", "dirty": False},
            ),
            record_id="r", started_utc="t", wall_seconds=1.0,
        )
        with mock.patch.object(
            tb_mod.Testbench,
            "provenance",
            side_effect=AssertionError("Testbench.provenance() collected a second time"),
        ):
            record = report_mod.build_record(**common, testbench_provenance=supplied)
        self.assertEqual(record["testbench"], supplied)
        self.assertEqual(report_mod.build_record(**common)["testbench"], collected)


if __name__ == "__main__":
    unittest.main()
