#!/usr/bin/env python3
"""Unit tests for the stored-evidence writer and the manifest-backed lint form.

No PDK, ngspice, klt or broker required: a fake ``klt`` stands in for
``klt artifact put`` and appends manifest entries the way the real one does.

    python3 -m unittest discover -s sim/tests -v
"""

from __future__ import annotations

import contextlib
import hashlib
import inspect
import json
import os
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

SIM_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SIM_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from _harness_fixtures import (  # noqa: E402
    FAKE_KLT,
    FixtureError,
    fake_klt,
    init_git_repo,
    install_fake_klt,
    load_run_mc,
    make_temp_dir,
    run_cli,
)
from harness import evidence_lint, evidence_store, pdk as pdk_mod, report as report_mod  # noqa: E402
from test_evidence_lint import (  # noqa: E402
    OLDER_ID,
    RECORD_ID,
    count_manifest_reads,
    count_record_reads,
    valid_record,
    write_experiment,
)


class StoreCase(unittest.TestCase):
    def setUp(self):
        self.root, self.git = init_git_repo(self)
        (self.root / ".gitignore").write_text("sim/.work/\n")
        self.klt = self.make_klt()
        self.stage = self.root / "sim" / ".work" / ".stage" / "bench" / RECORD_ID
        self.stage.mkdir(parents=True)
        (self.stage / "tt_27c_3.30v.log").write_text("log one\n")
        (self.stage / "ss_-40c_2.97v.log").write_text("log two\n")
        self.env_backup = dict(os.environ)
        self.addCleanup(self._restore_env)

    def make_klt(self):
        """The ``klt`` stub the case hands ``evidence_store`` by explicit path;
        a suite that resolves plain ``klt`` on ``PATH`` overrides this to
        install the one copy there instead."""
        return fake_klt(self.root / "fake-klt")

    def _restore_env(self):
        os.environ.clear()
        os.environ.update(self.env_backup)

    def store(self):
        return evidence_store.store_run(
            "bench", RECORD_ID, self.stage, self.root, klt=str(self.klt)
        )

    @contextlib.contextmanager
    def recorded_puts(self):
        """The argv of each ``klt artifact put`` launched inside the block
        (the ``--help`` probe included), in launch order."""
        puts = []
        real_run = subprocess.run

        def run(argv, *args, **kwargs):
            if list(argv[1:3]) == ["artifact", "put"]:
                puts.append([str(arg) for arg in argv])
            return real_run(argv, *args, **kwargs)

        with mock.patch.object(evidence_store.subprocess, "run", run):
            yield puts

    def lint_experiment(self, slug: str) -> list:
        """Stage the tree and lint ``sim/<slug>/`` through the manifest-backed form."""
        self.git("add", "-A")
        paths, _ = evidence_lint.list_evidence_paths(self.root)
        experiments = evidence_lint.collect_experiments(
            [p for p in paths if p.startswith(f"sim/{slug}/")]
        )
        return evidence_lint.check_experiments(self.root, experiments)


class StoreRunTests(StoreCase):
    def test_stores_each_log_and_writes_manifest(self):
        stored = self.store()
        self.assertEqual(
            stored["manifest"], f"manifests/artifacts/bench-{RECORD_ID}.manifest.json"
        )
        manifest = json.loads((self.root / stored["manifest"]).read_text())
        names = [e["name"] for e in manifest["entries"]]
        self.assertEqual(
            names,
            [
                f"sim/bench/corners/{RECORD_ID}/ss_-40c_2.97v.log",
                f"sim/bench/corners/{RECORD_ID}/tt_27c_3.30v.log",
            ],
        )
        self.assertTrue(all(e["uri"].startswith("artifact:") for e in manifest["entries"]))
        self.assertEqual(
            {e["media_type"] for e in manifest["entries"]}, {evidence_store.LOG_MEDIA_TYPE}
        )
        self.assertEqual(
            manifest["entries"][1]["sha256"], hashlib.sha256(b"log one\n").hexdigest()
        )

    def test_one_artifact_put_stores_every_staged_log(self):
        """The whole run goes to ``klt`` in one process (issue #908): a launch
        per log paid ``klt``'s start-up once per corner. ``klt`` names each
        entry from the shared prefix and the log's path under the stage
        directory, so no ``--name`` is passed."""
        with self.recorded_puts() as puts:
            self.store()
        self.assertEqual(len(puts), 1, puts)
        (argv,) = puts
        self.assertEqual(
            argv[argv.index("--name-prefix") + 1], f"sim/bench/corners/{RECORD_ID}/"
        )
        self.assertEqual(argv[argv.index("--name-root") + 1], str(self.stage))
        self.assertNotIn("--name", argv)
        self.assertEqual(
            argv[-2:],
            [str(self.stage / "ss_-40c_2.97v.log"), str(self.stage / "tt_27c_3.30v.log")],
        )

    def test_broker_failure_keeps_staged_bytes_and_writes_nothing(self):
        os.environ["FAKE_KLT_FAIL_ON"] = "tt_27c"
        with self.assertRaisesRegex(
            evidence_store.EvidenceStoreError, "broker unreachable"
        ) as raised:
            self.store()
        # The message carries klt's own stderr and where the bytes still are.
        self.assertIn(str(self.stage), str(raised.exception))
        self.assertFalse((self.root / "manifests").exists())
        self.assertEqual(len(list(self.stage.glob("*.log"))), 2)

    def test_a_leftover_pending_manifest_never_reaches_the_final_one(self):
        """An interrupted attempt can leave entries beside the stage; the next
        store starts from an empty pending manifest."""
        pending = self.stage.parent / f"bench-{RECORD_ID}.manifest.json.pending"
        stale = {"name": "sim/bench/corners/older/stale.log", "sha256": "0" * 64, "size": 1}
        pending.write_text(json.dumps({"schema_version": 1, "entries": [stale]}))
        stored = self.store()
        self.assertEqual(
            [e["name"] for e in stored["entries"]],
            [
                f"sim/bench/corners/{RECORD_ID}/ss_-40c_2.97v.log",
                f"sim/bench/corners/{RECORD_ID}/tt_27c_3.30v.log",
            ],
        )
        self.assertFalse(pending.exists())

    def test_a_log_klt_names_after_its_symlink_target_is_refused(self):
        """``klt`` names an entry by the file's real path under the stage
        directory, so a staged symlink is stored under its target's name.
        The manifest has one entry per staged log all the same; it must also
        name each log as the record and the linter will, so it is refused."""
        (self.stage / "tt_27c_3.30v.log").unlink()
        (self.stage / "kept").mkdir()
        (self.stage / "kept" / "elsewhere.log").write_text("log one\n")
        (self.stage / "tt_27c_3.30v.log").symlink_to(self.stage / "kept" / "elsewhere.log")
        with self.assertRaisesRegex(evidence_store.EvidenceStoreError, "kept/elsewhere.log"):
            self.store()
        self.assertFalse((self.root / "manifests").exists())
        self.assertEqual(len(list(self.stage.glob("*.log"))), 2)

    def test_empty_file_is_refused_before_any_upload(self):
        (self.stage / "ff_125c_3.63v.log").write_text("")
        with self.assertRaisesRegex(evidence_store.EvidenceStoreError, "empty"):
            self.store()
        self.assertFalse((self.root / "manifests").exists())

    def test_existing_manifest_is_never_overwritten(self):
        self.store()
        with self.assertRaisesRegex(evidence_store.EvidenceStoreError, "append-only"):
            self.store()


class SharedPathContractTests(StoreCase):
    def test_writer_and_linter_share_manifest_path_and_stored_log_prefix(self):
        expected_manifest = f"manifests/artifacts/bench-{RECORD_ID}.manifest.json"
        expected_prefix = f"sim/bench/corners/{RECORD_ID}/"
        self.assertIs(evidence_store.MANIFEST_DIR, evidence_lint.MANIFEST_DIR)
        self.assertIs(evidence_store.MANIFEST_SUFFIX, evidence_lint.MANIFEST_SUFFIX)
        self.assertEqual(evidence_lint.manifest_rel_path("bench", RECORD_ID), expected_manifest)
        self.assertEqual(evidence_store.manifest_rel_path("bench", RECORD_ID), expected_manifest)
        self.assertEqual(evidence_lint.stored_log_prefix("bench", RECORD_ID), expected_prefix)
        self.assertEqual(
            evidence_store.entry_name("bench", RECORD_ID, "tt_27c_3.30v.log"),
            f"{expected_prefix}tt_27c_3.30v.log",
        )

    def test_shared_paths_stay_in_sync_and_derive_pending_basename(self):
        with (
            mock.patch.object(evidence_lint, "MANIFEST_DIR", "custom/manifests"),
            mock.patch.object(evidence_lint, "MANIFEST_SUFFIX", ".custom.json"),
            mock.patch.object(evidence_lint, "CORNERS_DIR", "stored-corners"),
        ):
            expected_manifest = f"custom/manifests/bench-{RECORD_ID}.custom.json"
            expected_prefix = f"sim/bench/stored-corners/{RECORD_ID}/"
            self.assertEqual(evidence_store.manifest_rel_path("bench", RECORD_ID), expected_manifest)
            self.assertEqual(
                evidence_store.entry_name("bench", RECORD_ID, "tt_27c_3.30v.log"),
                f"{expected_prefix}tt_27c_3.30v.log",
            )

            os.environ["FAKE_KLT_FAIL_ON"] = "tt_27c"
            with self.recorded_puts() as puts:
                with self.assertRaisesRegex(
                    evidence_store.EvidenceStoreError, "broker unreachable"
                ):
                    self.store()
            pending = self.stage.parent / f"{Path(expected_manifest).name}.pending"
            (put,) = puts
            self.assertEqual(put[put.index("--manifest") + 1], str(pending))
            self.assertEqual(put[put.index("--name-prefix") + 1], expected_prefix)
            # klt writes the manifest once every log is stored, so a failed
            # put leaves no pending file behind.
            self.assertFalse(pending.exists(), list(self.stage.parent.iterdir()))

            del os.environ["FAKE_KLT_FAIL_ON"]
            stored = self.store()
            self.assertEqual(stored["manifest"], expected_manifest)
            self.assertFalse(pending.exists())
            logs, problems = evidence_lint._manifest_log_names(
                self.root, "bench", RECORD_ID, stored["manifest"]
            )
            self.assertEqual(problems, [])
            self.assertEqual(logs, ["ss_-40c_2.97v.log", "tt_27c_3.30v.log"])


class PreflightTests(StoreCase):
    """One call covers the artifact prerequisites and the ignored stage root."""

    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(
            evidence_store, "STAGE_ROOT", self.root / "sim" / ".work" / ".stage"
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.broker_env = {evidence_store.ENV_BROKER: "http://x"}

    def test_unset_broker_fails_closed(self):
        with self.assertRaisesRegex(evidence_store.EvidenceStoreError, "KLT_ARTIFACT_BROKER"):
            evidence_store.preflight(self.root, str(self.klt), env={})

    def test_missing_klt_fails_closed(self):
        with self.assertRaisesRegex(evidence_store.EvidenceStoreError, "not found"):
            evidence_store.preflight(self.root, "no-such-klt", env=self.broker_env)

    def test_klt_without_artifact_put_fails_closed(self):
        os.environ["FAKE_KLT_HELP_RC"] = "2"
        with self.assertRaisesRegex(evidence_store.EvidenceStoreError, "artifact put"):
            evidence_store.preflight(self.root, str(self.klt), env=self.broker_env)

    def test_klt_older_than_the_name_prefix_options_fails_closed(self):
        """``store_run`` names every entry with ``--name-prefix`` and
        ``--name-root`` (klayout-tools 0.10.1 on). A ``klt`` whose help lacks
        them -- the 0.10.0 grading pin is one -- is refused here, before a
        grid is simulated, not at the store after it."""
        os.environ["FAKE_KLT_NO_NAME_PREFIX"] = "1"
        with self.assertRaisesRegex(
            evidence_store.EvidenceStoreError, r"--name-prefix, --name-root.*0\.10\.1"
        ):
            evidence_store.preflight(self.root, str(self.klt), env=self.broker_env)

    def test_configured_host_with_ignored_stage_passes(self):
        evidence_store.preflight(self.root, str(self.klt), env=self.broker_env)

    def test_configured_host_with_trackable_stage_is_refused(self):
        with mock.patch.object(evidence_store, "STAGE_ROOT", self.root / "sim" / "bench"):
            with self.assertRaisesRegex(evidence_store.EvidenceStoreError, "not git-ignored"):
                evidence_store.preflight(self.root, str(self.klt), env=self.broker_env)

    def test_trackable_stage_is_reported_after_the_artifact_checks(self):
        with mock.patch.object(evidence_store, "STAGE_ROOT", self.root / "sim" / "bench"):
            with self.assertRaisesRegex(evidence_store.EvidenceStoreError, "KLT_ARTIFACT_BROKER"):
                evidence_store.preflight(self.root, str(self.klt), env={})


class ManifestBackedLintTests(StoreCase):
    """A record citing a manifest lints without committed logs."""

    def lint(self, text=None, logs=()):
        write_experiment(self.root, slug="bench", text=text, logs=logs)
        return self.lint_experiment("bench")

    def record_citing(self, rel: str, **overrides) -> str:
        return valid_record(Links=f"Stored evidence manifest: `{rel}`", **overrides)

    def successor_chain(self, head_logs: tuple, predecessor_logs: tuple = ()) -> None:
        """A manifest-cited ``RECORD_ID`` and a head ``OLDER_ID`` superseding it.

        ``RECORD_ID`` cites the stored manifest (and optionally carries
        ``predecessor_logs`` committed alongside it, itself an error);
        ``OLDER_ID`` commits ``head_logs`` and supersedes it.
        """
        rel = self.store()["manifest"]
        write_experiment(
            self.root, slug="bench", text=self.record_citing(rel), logs=predecessor_logs
        )
        write_experiment(
            self.root,
            slug="bench",
            record_id=OLDER_ID,
            text=valid_record(OLDER_ID, Supersedes=RECORD_ID),
            logs=head_logs,
        )

    def test_manifest_backed_record_passes_without_logs(self):
        rel = self.store()["manifest"]
        self.assertEqual(self.lint(self.record_citing(rel)), [])

    def test_an_undersized_successor_of_a_manifest_backed_predecessor_is_rejected(self):
        """The chain-head rule counts a predecessor's stored logs: a head
        with fewer committed logs than the manifest its **Supersedes**
        predecessor cites fails, and each file of the predecessor's that the
        pass needs -- its Markdown and its manifest -- is read once."""
        self.successor_chain(head_logs=("tt_27c_3.30v.log",))
        manifest = evidence_lint.manifest_rel_path("bench", RECORD_ID)
        with (
            count_record_reads(self.root) as reads,
            count_manifest_reads(self.root) as manifest_reads,
        ):
            problems = [str(p) for p in self.lint_experiment("bench")]
        self.assertTrue(
            any("holds 1 log(s), fewer than its Supersedes predecessor" in p for p in problems),
            problems,
        )
        self.assertEqual(reads, {RECORD_ID: 1, OLDER_ID: 1})
        self.assertEqual(manifest_reads, {manifest: 1})

    def test_a_predecessors_manifest_diagnostics_are_reported_once_at_its_own_check(self):
        """The head sorts before its predecessor, so the count runs on a
        manifest result the predecessor's own check has not reported yet:
        that result's diagnostics still surface exactly once, under the
        record citing the manifest, and the head is held against no logs."""
        self.successor_chain(head_logs=("ss_-40c_2.97v.log", "tt_27c_3.30v.log"))
        manifest = evidence_lint.manifest_rel_path("bench", RECORD_ID)
        (self.root / manifest).write_text("{}")
        with count_manifest_reads(self.root) as manifest_reads:
            problems = self.lint_experiment("bench")
        self.assertEqual(manifest_reads, {manifest: 1})
        self.assertEqual([p.path for p in problems], [manifest], [str(p) for p in problems])
        self.assertIn("unreadable stored-evidence manifest", str(problems[0]))

    def test_a_successor_with_as_many_logs_as_a_manifest_backed_predecessor_passes(self):
        self.successor_chain(head_logs=("ss_-40c_2.97v.log", "tt_27c_3.30v.log"))
        self.assertEqual(self.lint_experiment("bench"), [])

    def test_committed_predecessor_logs_outrank_its_manifest_in_the_head_count(self):
        """A predecessor with committed logs *and* a manifest is reported
        itself, but its head is held against the committed logs."""
        committed = ("ff_125c_3.63v.log", "ss_-40c_2.97v.log", "tt_27c_3.30v.log")
        self.successor_chain(head_logs=committed[:2], predecessor_logs=committed)
        problems = [str(p) for p in self.lint_experiment("bench")]
        self.assertTrue(any("must not be committed" in p for p in problems), problems)
        self.assertTrue(
            any("holds 2 log(s), fewer than its Supersedes predecessor" in p for p in problems),
            problems,
        )

    def test_bad_corner_id_in_manifest_names_is_rejected(self):
        rel = self.store()["manifest"]
        path = self.root / rel
        doc = json.loads(path.read_text())
        doc["entries"][0]["name"] = f"sim/bench/corners/{RECORD_ID}/bogus.log"
        path.write_text(json.dumps(doc))
        problems = [str(p) for p in self.lint(self.record_citing(rel))]
        self.assertTrue(any("bogus" in p for p in problems), problems)

    def test_operating_point_cross_check_runs_over_manifest_names(self):
        (self.stage / "tt_27c_3.30v.log").unlink()
        (self.stage / "ss_-40c_2.97v.log").unlink()
        (self.stage / "tt_27c_3.30v_742p5mbps.log").write_text("eye\n")
        rel = self.store()["manifest"]
        text = self.record_citing(
            rel, **{"Operating point": "270 Mbps/lane", "Transient settings": "tstep 1p"}
        )
        problems = [str(p) for p in self.lint(text)]
        self.assertTrue(any("Operating point" in p and "742.5" in p for p in problems), problems)

    def test_a_malformed_rate_bearing_manifest_name_lends_no_rate(self):
        """The committed-log rule holds for manifest entry names: a name that
        fails the grammar is reported once, under the manifest, for that
        alone -- its trailing rate is not collected, so the record is not
        also held to declare an Operating point."""
        (self.stage / "tt_27c_3.30v.log").unlink()
        (self.stage / "ss_-40c_2.97v.log").unlink()
        (self.stage / "tt_27c_nominal_742p5mbps.log").write_text("eye\n")
        rel = self.store()["manifest"]
        problems = self.lint(self.record_citing(rel))
        self.assertEqual(len(problems), 1, [str(p) for p in problems])
        self.assertEqual(problems[0].path, rel)
        self.assertIn("supply field 'nominal'", str(problems[0]))

    def test_committed_logs_alongside_manifest_are_rejected(self):
        rel = self.store()["manifest"]
        problems = [
            str(p) for p in self.lint(self.record_citing(rel), logs=("tt_27c_3.30v.log",))
        ]
        self.assertTrue(any("must not be committed" in p for p in problems), problems)

    def test_wrong_manifest_name_or_missing_manifest_is_rejected(self):
        problems = [str(p) for p in self.lint(self.record_citing("manifests/artifacts/nope.manifest.json"))]
        self.assertTrue(any("must cite" in p for p in problems), problems)
        self.assertTrue(any("unreadable" in p for p in problems), problems)

    def test_legacy_record_without_logs_still_fails(self):
        problems = [str(p) for p in self.lint(None)]
        self.assertTrue(any("no raw per-corner logs" in p for p in problems), problems)


class RunMcEvidencePathTests(StoreCase):
    """Issue #345: ``run_mc.py``'s raw logs are manifest-forward like every
    harness bench. The sweep is stubbed out -- only the evidence path is
    under test: staged flat into ``evidence_store.stage_dir`` through the
    shared #317-filtered writer, stored with ``store_run`` before anything
    is committed, cited from the record's **Links** field, nothing written
    under ``--no-write`` and no git provenance asked for there (#623; a
    written record reads one pre-run snapshot), preflight aborting before
    the sweep, and a broker failure leaving no record, no manifest and no
    snapshot. The overall verdict of the record-writing path is one flag
    (#583) behind the record, the stdout line and the exit status."""

    BENCH = "cml-driver-mismatch"
    FAKE_STAGED = None  # worker-reported models_staged the fake fleet returns
    FAKE_LOG = (
        "Circuit: * cml_driver_mismatch @ tt_27c_3.30v"
        " -- generated by sim/harness, do not edit\n"
        " Reference value :  4.83720e+00\n"
        "m_swing_dc = 5.0449668753e-01\n"
        "No. of Data Rows : 999\n"
    )

    def setUp(self):
        super().setUp()
        # git_provenance() needs a HEAD to mint a conforming record id.
        self.git("commit", "--allow-empty", "-m", "init")
        self.run_mc = load_run_mc("cml_driver_mismatch_run_mc")
        # Re-point the bench at the throwaway repo root: repo root, records,
        # snapshots and stage root all live in the fake tree, so the real
        # evidence tree is never touched and nothing real is committed.
        self._swap(
            self.run_mc,
            REPO_ROOT=self.root,
            SIM_DIR=self.root / "sim",
            RECORDS_DIR=self.root / "sim" / self.BENCH / "records",
            SNAPSHOT_DIR=self.root / "sim" / self.BENCH / "netlist-snapshots",
        )
        self._swap(evidence_store, STAGE_ROOT=self.root / "sim" / ".work" / ".stage")
        self._swap(
            self.run_mc,
            find_pdk=lambda: pdk_mod.Pdk(
                path=self.root / "fake-pdk", variant="gf180mcuD", source="test fixture"
            ),
        )
        self.sweep_calls = 0
        self.format_logs_requested = []
        self._swap(self.run_mc, run_all=self._fake_run_all)
        os.environ[evidence_store.ENV_BROKER] = "http://broker.invalid"

    # -- stubs and helpers -------------------------------------------

    def test_the_only_stub_is_the_one_on_path(self):
        self.assertEqual(self.klt, self.root / "bin" / "klt")
        self.assertEqual(Path(shutil.which("klt")), self.klt)
        self.assertFalse((self.root / "fake-klt").exists())

    def make_klt(self):
        # run_mc resolves plain `klt` on PATH: the one stub lives at bin/klt.
        return install_fake_klt(self, self.root / "bin")

    def _swap(self, obj, **attrs):
        saved = {name: getattr(obj, name) for name in attrs}
        self.addCleanup(lambda: [setattr(obj, k, v) for k, v in saved.items()])
        for name, value in attrs.items():
            setattr(obj, name, value)

    def _fake_run_all(
        self, pdk, workdir, n_samples, base_seed, stage_model_inputs=False, *, format_logs=True
    ):
        """Stand-in for ``run_mc.run_all`` (the `klt sim` submit): the same
        Sample set it returns -- N Monte Carlo samples per process corner, one
        nominal per corner, one negative control -- with canned values, and
        the same logs: every successful sample's when ``format_logs`` is
        asked for, none otherwise (issue #598). Each call's ``format_logs``
        is recorded in ``format_logs_requested``."""
        self.sweep_calls += 1
        self.format_logs_requested.append(format_logs)
        rc = self.run_mc
        tt = rc.CORNERS["tt"]

        def sample(corner, label, sw, par_tail, swing, vcm):
            return rc.Sample(
                corner_id=f"{corner.name}_{label}_{rc.TEMP_C:g}c_{rc.VDD_V:.2f}v",
                corner=corner, label=label, seed=base_seed, sw_stat_mismatch=sw,
                par_pair=rc.PAR_PAIR_NOMINAL, par_tail=par_tail,
                par_mirror=rc.PAR_MIRROR_NOMINAL, status="ok",
                swing_dc=swing, vcm_dc=vcm, log=self.FAKE_LOG if format_logs else "",
            )

        samples = []
        for name in rc.CORNER_SETS["mos"]:
            corner = rc.CORNERS[name]
            samples += [
                sample(corner, f"mc{i:03d}", 1, rc.PAR_TAIL_NOMINAL, 0.5, 3.0)
                for i in range(1, n_samples + 1)
            ]
            samples.append(sample(corner, "nominal", 0, rc.PAR_TAIL_NOMINAL, 0.5, 3.0))
        # outside DR-0002: the negative control must fail
        samples.append(sample(tt, "mcneg", 1, rc.NEG_CTRL_PAR_TAIL, 0.1, 2.0))
        # run_all is a 3-tuple: the engine string now comes from the reports'
        # environment.engine_version (it was the removed ngspice_version swap)
        staging = [("mc_tt", "job-test-1", self.FAKE_STAGED), ("nominal", "job-test-2", self.FAKE_STAGED)]
        return samples, ["job-test-1", "job-test-2"], "ngspice-47-test", staging

    def _record_id(self) -> str:
        records = sorted((self.root / "sim" / self.BENCH / "records").glob("*.md"))
        self.assertEqual(len(records), 1, records)
        return records[0].stem

    def _stage(self, record_id: str) -> Path:
        return evidence_store.stage_dir(self.BENCH, record_id)

    def _assert_nothing_written(self, *, expect_staged: bool = False):
        self.assertFalse((self.root / "manifests").exists())
        for kind in ("records", "corners", "netlist-snapshots"):
            self.assertFalse(
                (self.root / "sim" / self.BENCH / kind).exists(), kind
            )
        if not expect_staged:
            # Nothing staged for this bench either (StoreCase's own fixture
            # stage for a different bench pre-exists by design).
            self.assertFalse(
                (self.root / "sim" / ".work" / ".stage" / self.BENCH).exists()
            )

    # -- the evidence path --------------------------------------------

    def test_record_carries_the_worker_reported_staging_state(self):
        for staged, note in (
            (True, "staged from this client"),
            (False, "fleet image models"),
            (None, "unknown (the receipt omits"),
        ):
            with self.subTest(staged=staged):
                type(self).FAKE_STAGED = staged
                self.addCleanup(setattr, type(self), "FAKE_STAGED", None)
                rc = self.run_mc.main(["--n-samples", "2", "--stage-models"])
                self.assertEqual(rc, 0)
                body = sorted(
                    (self.root / "sim" / self.BENCH / "records").glob("*.md")
                )[-1].read_text()
                self.assertIn("Model inputs (worker-reported, fleet requests only", body)
                self.assertIn(note, body)
                self.assertIn("request `mc_tt`, job `job-test-1`", body)
                # the local negative control is not a fleet job
                self.assertNotIn("request `mcneg`", body)

    def test_run_stages_flat_stores_and_cites_the_manifest(self):
        # A volare-style install: Pdk.provenance() reads SOURCES for the
        # open_pdks version.
        fake_pdk = self.root / "fake-pdk"
        fake_pdk.mkdir()
        (fake_pdk / "SOURCES").write_text("open_pdks 0f1e2d3c\n")
        with mock.patch.object(
            pdk_mod.Pdk, "provenance", autospec=True, side_effect=pdk_mod.Pdk.provenance
        ) as provenance, mock.patch.object(
            report_mod.getpass, "getuser", return_value="mc-author"
        ):
            rc = self.run_mc.main(["--n-samples", "2"])
        self.assertEqual(rc, 0)
        record_id = self._record_id()
        rel = f"manifests/artifacts/{self.BENCH}-{record_id}.manifest.json"

        # Nothing under the bench's tracked corners/ tree; staged logs are
        # flat in the git-ignored stage dir.
        self.assertFalse((self.root / "sim" / self.BENCH / "corners").exists())
        stage = self._stage(record_id)
        logs = sorted(stage.glob("*.log"))
        self.assertEqual(len(logs), 16, [p.name for p in logs])
        self.assertTrue(all(p.parent == stage for p in logs))

        # The shared #317 filter applied at the shared write site: header
        # kept, progress trace dropped, measurement lines byte-identical.
        written = (stage / "tt_mc001_27c_3.30v.log").read_text(encoding="utf-8")
        self.assertIn(f"* record-id : {record_id}\n", written)
        self.assertNotIn(" Reference value : ", written)
        self.assertIn("m_swing_dc = 5.0449668753e-01\n", written)

        # The manifest lists every log under the store's entry grammar.
        manifest = json.loads((self.root / rel).read_text())
        names = [e["name"] for e in manifest["entries"]]
        self.assertIn(f"sim/{self.BENCH}/corners/{record_id}/tt_mc001_27c_3.30v.log", names)

        # The record cites the manifest in Links and lints clean with no
        # committed corner files.
        text = (self.root / "sim" / self.BENCH / "records" / f"{record_id}.md").read_text(
            encoding="utf-8"
        )
        fields, _ = evidence_lint.parse_fields(text)
        self.assertEqual(evidence_lint._cited_manifest(fields), rel)
        self.assertIn("## Stored evidence", text)
        self.assertEqual(self.lint_experiment(self.BENCH), [])

        # One runtime environment per record: the author field and the
        # Environment section share one PDK provenance lookup, and the
        # published record still carries both.
        self.assertEqual(provenance.call_count, 1)
        self.assertTrue(
            fields["Timestamp / author"].value.endswith(", mc-author"),
            fields["Timestamp / author"].value,
        )
        self.assertIn(
            f"- PDK: gf180mcuD @ open_pdks `0f1e2d3c` ({fake_pdk}, via test fixture)\n",
            text,
        )

    def test_no_write_runs_the_sweep_and_writes_nothing(self):
        """``--no-write`` produces neither a record id nor a record body, the
        two readers of the git provenance lookup, so a debug run asks git
        for nothing (issue #623)."""
        with mock.patch.object(
            self.run_mc, "git_provenance", wraps=self.run_mc.git_provenance
        ) as lookup:
            rc = self.run_mc.main(["--n-samples", "2", "--no-write"])
        self.assertEqual(rc, 0)
        self.assertGreater(self.sweep_calls, 0)
        self._assert_nothing_written()
        self.assertEqual(lookup.call_count, 0, "a --no-write run looked up git provenance")

    def test_a_written_record_reads_one_git_snapshot_taken_before_the_sweep(self):
        """The record path keeps its pre-run snapshot: one lookup, taken
        before the sweep starts, read by the record id and the record body."""
        snapshot = {"commit": "c" * 40, "short": "abc1234", "branch": "test", "dirty": False}
        lookups_at_sweep = []
        fake_run_all = self.run_mc.run_all

        def run_all(*args, **kwargs):
            lookups_at_sweep.append(lookup.call_count)
            return fake_run_all(*args, **kwargs)

        self._swap(self.run_mc, run_all=run_all)
        with mock.patch.object(self.run_mc, "git_provenance", return_value=snapshot) as lookup:
            rc, _ = run_cli(self.run_mc.main, ["--n-samples", "2"])
        self.assertEqual(rc, 0)
        self.assertEqual(lookups_at_sweep, [1])
        self.assertEqual(lookup.call_count, 1)
        record_id = self._record_id()
        self.assertTrue(record_id.endswith("-abc1234"), record_id)
        text = (self.root / "sim" / self.BENCH / "records" / f"{record_id}.md").read_text(
            encoding="utf-8"
        )
        self.assertIn(f"- git: `{'c' * 40}` on `test` (clean)\n", text)

    def test_the_cli_asks_run_all_for_logs_only_when_it_writes_evidence(self):
        """Issue #598: ``--no-write`` reads a failed sample's entry and
        nothing else, so it asks ``run_all`` for no successful sample's log;
        the record path stores every sample's log, so it asks for all of
        them."""
        rc = self.run_mc.main(["--n-samples", "2", "--no-write"])
        self.assertEqual(rc, 0)
        rc = self.run_mc.main(["--n-samples", "2"])
        self.assertEqual(rc, 0)
        self.assertEqual(self.format_logs_requested, [False, True])

    def test_unset_broker_aborts_before_the_sweep(self):
        del os.environ[evidence_store.ENV_BROKER]
        rc = self.run_mc.main(["--n-samples", "2"])
        self.assertEqual(rc, 3)
        self.assertEqual(self.sweep_calls, 0)
        self._assert_nothing_written()

    def test_a_klt_without_the_name_prefix_options_aborts_before_the_sweep(self):
        os.environ["FAKE_KLT_NO_NAME_PREFIX"] = "1"
        rc = self.run_mc.main(["--n-samples", "2"])
        self.assertEqual(rc, 3)
        self.assertEqual(self.sweep_calls, 0)
        self._assert_nothing_written()

    def test_broker_failure_leaves_no_record_manifest_or_snapshot(self):
        os.environ["FAKE_KLT_FAIL_ON"] = "tt_mc001"
        rc = self.run_mc.main(["--n-samples", "2"])
        self.assertEqual(rc, 3)
        self.assertGreater(self.sweep_calls, 0)  # the sweep ran; the store failed
        self._assert_nothing_written(expect_staged=True)
        # Staged bytes survive for diagnosis; nothing was committed.
        bench_stage = self.root / "sim" / ".work" / ".stage" / self.BENCH
        record_ids = [p.name for p in bench_stage.iterdir() if p.is_dir()]
        self.assertEqual(len(record_ids), 1, record_ids)
        stage = self._stage(record_ids[0])
        self.assertEqual(len(list(stage.glob("*.log"))), 16)

    # -- the overall verdict --------------------------------------------

    def _sweep_with_one_sample_out_of_window(self, metric, value):
        """A ``run_all`` stand-in for the canned sweep with its first
        real-design sample (``tt_mc001``) forced out of the DR-0002 window on
        ``metric`` alone; the negative control keeps its canned failing
        point."""

        def fake(*args, **kwargs):
            samples, job_ids, engine, staging = self._fake_run_all(*args, **kwargs)
            setattr(samples[0], metric, value)
            return samples, job_ids, engine, staging

        return fake

    def _records(self) -> list[Path]:
        return sorted((self.root / "sim" / self.BENCH / "records").glob("*.md"))

    def test_record_and_exit_status_follow_one_overall_flag(self):
        """Issue #583: ``main`` computes the overall verdict once, after the
        ``--no-write`` return, and hands it to ``render_record`` as a
        required keyword: the record's Markdown verdict, the stdout line and
        the exit status are that one flag. One real-design sample is out of
        window per failing case: swing alone, then common mode alone."""
        parameter = inspect.signature(self.run_mc.render_record).parameters["overall_pass"]
        self.assertEqual(parameter.kind, inspect.Parameter.KEYWORD_ONLY)
        self.assertIs(parameter.default, inspect.Parameter.empty)

        for metric, value, code, verdict in (
            (None, None, 0, "PASS"),
            ("swing_dc", 0.3, 1, "FAIL"),
            ("vcm_dc", 3.4, 1, "FAIL"),
        ):
            with self.subTest(metric=metric, verdict=verdict):
                fake = self._fake_run_all
                if metric is not None:
                    fake = self._sweep_with_one_sample_out_of_window(metric, value)
                self._swap(self.run_mc, run_all=fake)
                with mock.patch.object(
                    self.run_mc, "render_record", wraps=self.run_mc.render_record
                ) as render:
                    rc, out = run_cli(self.run_mc.main, ["--n-samples", "2"])
                self.assertEqual(rc, code, out)
                self.assertEqual(render.call_count, 1)
                self.assertIs(render.call_args.kwargs["overall_pass"], verdict == "PASS")
                body = self._records()[-1].read_text(encoding="utf-8")
                self.assertEqual(
                    re.findall(r"\*\*Overall \(real-design samples only\): (\w+)\*\*", body),
                    [verdict],
                )
                self.assertIn(f"Overall (real-design samples): {verdict}\n", out)

    def test_a_passing_negative_control_is_rejected_before_the_record(self):
        """The renderer's own negative-control assertion stays independent of
        the overall flag: a control point inside the window aborts the run
        instead of writing a record around a vacuous check."""

        def fake(*args, **kwargs):
            samples, job_ids, engine, staging = self._fake_run_all(*args, **kwargs)
            samples[-1].swing_dc, samples[-1].vcm_dc = 0.5, 3.0
            return samples, job_ids, engine, staging

        self._swap(self.run_mc, run_all=fake)
        with self.assertRaisesRegex(AssertionError, "negative control did not fail"):
            run_cli(self.run_mc.main, ["--n-samples", "2"])
        self.assertEqual(self._records(), [])

    def test_no_write_keeps_its_output_and_zero_exit_on_a_failed_verdict(self):
        """``--no-write`` prints the per-corner grades and exits 0 whatever
        they say: the overall flag is computed on the record-writing path
        only."""
        self._swap(
            self.run_mc,
            run_all=self._sweep_with_one_sample_out_of_window("swing_dc", 0.3),
        )
        rc, out = run_cli(self.run_mc.main, ["--n-samples", "2", "--no-write"])
        self.assertEqual(rc, 0)
        self.assertIn(
            "tt: swing 0.3000-0.5000 V (FAIL), vcm 3.0000-3.0000 V (PASS)\n", out
        )
        self.assertNotIn("Overall", out)
        self._assert_nothing_written()


class AppendOnlyManifestTests(StoreCase):
    def test_manifest_edit_is_flagged(self):
        rel = self.store()["manifest"]
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", "base")
        self.assertEqual(evidence_lint.check_append_only(self.root, "HEAD"), ([], None))
        (self.root / rel).write_text("{}")
        problems, skip = evidence_lint.check_append_only(self.root, "HEAD")
        self.assertIsNone(skip)
        self.assertEqual([p.path for p in problems], [rel])


class RenderTests(unittest.TestCase):
    def test_stored_evidence_lines_list_name_size_sha(self):
        lines = evidence_store.stored_evidence_lines(
            {"manifest": "manifests/artifacts/b-r.manifest.json",
             "entries": [{"name": "sim/b/corners/r/x.log", "size": 7, "sha256": "ab" * 32}]}
        )
        text = "\n".join(lines)
        self.assertIn("| `sim/b/corners/r/x.log` | 7 | `" + "ab" * 32 + "` |", text)


class FakeKltFixtureTests(unittest.TestCase):
    """The shared ``klt`` artifact stub (``_harness_fixtures``) on PATH.

    ``run_mc.py`` and the Spot campaign resolve a plain ``klt``. On a host
    whose temp directory is mounted ``noexec`` the stub keeps its execute
    bit but ``shutil.which`` skips it, so a PATH-based fixture used to hand
    the tests the installed ``klt`` instead (issue #750). The fixture must
    be the ``klt`` every lookup resolves to, or refuse before anything runs.
    """

    def test_installed_stub_is_the_klt_every_path_lookup_resolves_to(self):
        probe = unittest.TestCase()
        self.addCleanup(probe.doCleanups)
        path_before = os.environ["PATH"]
        stub = install_fake_klt(probe, make_temp_dir(probe))
        self.assertEqual(Path(shutil.which("klt")), stub)
        self.assertEqual(os.environ["PATH"].split(os.pathsep)[0], str(stub.parent))
        self.assertEqual(stub.read_text(), FAKE_KLT)
        probe.doCleanups()
        self.assertEqual(os.environ["PATH"], path_before)
        self.assertFalse(stub.exists())

    def test_a_lookup_that_falls_through_to_another_klt_fails_the_fixture(self):
        """What a ``noexec`` temp directory looks like from the fixture: the
        lookup skips the stub and offers the next ``klt`` on PATH. Nothing
        may run that one -- the sentinel records a start."""
        marker = make_temp_dir(self) / "sentinel-started"
        sentinel = make_temp_dir(self) / "klt"
        sentinel.write_text(f'#!/bin/sh\ntouch "{marker}"\n')
        sentinel.chmod(0o755)
        probe = unittest.TestCase()
        self.addCleanup(probe.doCleanups)
        which = mock.Mock(return_value=str(sentinel))
        with mock.patch.object(shutil, "which", which):
            with self.assertRaisesRegex(FixtureError, "TMPDIR"):
                install_fake_klt(probe, make_temp_dir(probe))
        which.assert_called_once_with("klt")
        self.assertFalse(marker.exists())

    def test_a_direct_path_stub_the_directory_cannot_execute_fails_the_fixture(self):
        """The explicit-path stub (``StoreCase``) fails the same way: the
        execute bit is set, ``os.access`` says no."""
        stub = make_temp_dir(self) / "fake-klt"
        access = mock.Mock(return_value=False)
        with mock.patch.object(os, "access", access):
            with self.assertRaisesRegex(FixtureError, "TMPDIR"):
                fake_klt(stub)
        access.assert_called_once_with(stub, os.X_OK)


if __name__ == "__main__":
    unittest.main()
