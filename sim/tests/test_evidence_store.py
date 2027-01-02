#!/usr/bin/env python3
"""Unit tests for the stored-evidence writer and the manifest-backed lint form.

No PDK, ngspice, klt or broker required: a fake ``klt`` stands in for
``klt artifact put`` and appends manifest entries the way the real one does.
The manifest-backed lint cases write their manifests themselves and launch
nothing, so they also run where the temp directory cannot execute the stub.

    python3 -m unittest discover -s sim/tests -v
"""

from __future__ import annotations

import contextlib
import hashlib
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
    fake_klt_fault,
    init_git_repo,
    install_fake_klt,
    make_temp_dir,
)
from harness import artifact_manifest, evidence_lint, evidence_store, provenance  # noqa: E402
from harness import testbench as tb_mod  # noqa: E402
from test_evidence_lint import (  # noqa: E402
    OLDER_ID,
    RECORD_ID,
    count_manifest_reads,
    count_record_reads,
    valid_record,
    write_experiment,
)


def _name_twice(stray_first: bool):
    """Rewrite: the first entry also carries the second entry's ``name``,
    ahead of its own or after it."""

    def rewrite(doc: dict) -> str:
        own, stray = (json.dumps(entry["name"]) for entry in doc["entries"])
        first, last = (stray, own) if stray_first else (own, stray)
        return json.dumps(doc).replace(
            f'"name": {own}', f'"name": {first}, "name": {last}', 1
        )

    return rewrite


def _entries_twice(doc: dict) -> str:
    """Rewrite: a one-entry ``entries`` ahead of the manifest's own."""
    return json.dumps(doc).replace(
        '"entries": ', f'"entries": {json.dumps(doc["entries"][:1])}, "entries": ', 1
    )


def _producer_tool_twice(doc: dict) -> str:
    """Rewrite: another ``tool`` ahead of the first entry's own."""
    tool = f'"tool": {json.dumps(doc["entries"][0]["producer"]["tool"])}'
    return json.dumps(doc).replace(tool, f'"tool": "elsewhere", {tool}', 1)


#: Issue #2165: one object of a stored-evidence manifest writes a key twice.
#: ``(label, rewrite of the manifest's parsed JSON, the repeated key)``.
#: ``json.loads`` keeps the last member, so in every case but "after its
#: own" it reads the manifest ``klt`` meant. A reader that keeps the first
#: (SQLite's ``json_extract``) reads another manifest in the same bytes:
#: one log name or one entry fewer, or another producer.
REPEATED_KEYS = (
    ("a second name, ahead of its own", _name_twice(stray_first=True), "name"),
    ("a second name, after its own", _name_twice(stray_first=False), "name"),
    ("the root entries", _entries_twice, "entries"),
    ("a producer key", _producer_tool_twice, "tool"),
    (
        "an escaped spelling",
        lambda doc: _name_twice(stray_first=True)(doc).replace('"name"', '"n\\u0061me"', 1),
        "name",
    ),
)


class StoreCase(unittest.TestCase):
    needs_git = False

    def setUp(self):
        if self.needs_git:
            self.root, self.git = init_git_repo(self)
            (self.root / ".gitignore").write_text("sim/.work/\n")
        else:
            self.root = make_temp_dir(self)
        self.klt = fake_klt(self.root / "fake-klt")
        self.stage = self.root / "sim" / ".work" / ".stage" / "bench" / RECORD_ID
        self.stage.mkdir(parents=True)
        (self.stage / "tt_27c_3.30v.log").write_text("log one\n")
        (self.stage / "ss_-40c_2.97v.log").write_text("log two\n")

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

    @contextlib.contextmanager
    def manifest_rewritten(self, rewrite):
        """Each put inside the block runs for real and still exits 0; the
        manifest it wrote is then replaced by the text ``rewrite`` returns
        for its parsed JSON, or removed when that is ``None``."""
        real_run = subprocess.run

        def run(argv, *args, **kwargs):
            done = real_run(argv, *args, **kwargs)
            if list(argv[1:3]) == ["artifact", "put"] and "--manifest" in argv:
                manifest = Path(argv[argv.index("--manifest") + 1])
                text = rewrite(json.loads(manifest.read_text()))
                if text is None:
                    manifest.unlink()
                else:
                    manifest.write_text(text)
            return done

        with mock.patch.object(evidence_store.subprocess, "run", run):
            yield

    def assert_refused_with_nothing_published(self, pattern: str) -> str:
        """``store`` raises, naming ``pattern`` and the stage directory, and
        leaves both staged logs and no manifest tree. Returns the message."""
        with self.assertRaisesRegex(evidence_store.EvidenceStoreError, pattern) as raised:
            self.store()
        message = str(raised.exception)
        self.assertIn(str(self.stage), message)
        self.assertFalse((self.root / "manifests").exists())
        self.assertEqual(len(list(self.stage.glob("*.log"))), 2)
        return message


class ManifestLintMixin:
    """Lint the ``bench`` evidence a case wrote under ``self.root``."""

    def lint_experiment(self, paths: list[str]) -> list:
        """Use the fixture's paths so Git excludes cannot hide corner logs.

        The manifests on disk are listed with them, as the linter's own
        listing would: it opens a manifest only when the inventory names it.
        """
        manifests = self.root.glob(evidence_lint.MANIFEST_GLOB)
        listed = paths + [path.relative_to(self.root).as_posix() for path in manifests]
        experiments = evidence_lint.collect_experiments(listed)
        return evidence_lint.check_experiments(self.root, experiments)

    def lint(self, text=None, logs=()):
        paths = write_experiment(self.root, slug="bench", text=text, logs=logs)
        return self.lint_experiment(paths)

    def record_citing(self, rel: str, **overrides) -> str:
        return valid_record(Links=f"Stored evidence manifest: `{rel}`", **overrides)


class StoreRunTests(ManifestLintMixin, StoreCase):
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
        # The linter takes the manifest as the writer left it: a record citing
        # it passes with no committed logs. ``ManifestBackedLintTests`` holds
        # the rules themselves, over manifests it writes without ``klt``.
        self.assertEqual(self.lint(self.record_citing(stored["manifest"])), [])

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
        fake_klt_fault(self.klt, "fail-on", "tt_27c")
        with self.assertRaisesRegex(
            evidence_store.EvidenceStoreError, "broker unreachable"
        ) as raised:
            self.store()
        # The message carries klt's own stderr and where the bytes still are.
        self.assertIn(str(self.stage), str(raised.exception))
        self.assertFalse((self.root / "manifests").exists())
        self.assertEqual(len(list(self.stage.glob("*.log"))), 2)

    def test_a_put_that_succeeds_with_a_malformed_entry_publishes_nothing(self):
        """Issue #2054: ``klt`` exits 0 and names both logs, but one entry is
        not one the committed-manifest check accepts. A mismatched URI used
        to be published under a PASS record CI then rejected; a missing size
        was published and only failed when the record was rendered."""
        for edit, problem in (
            (
                {"uri": "artifact:evidence/o__r/" + "0" * 64},
                r"entries\[0\]: uri key does not end in the entry's sha256",
            ),
            ({"size": None}, r"entries\[0\]: missing size"),
            ({"sha256": "0" * 63}, r"entries\[0\]: sha256 must be 64 lowercase hex digits"),
            ({"bucket": "b"}, r"entries\[0\]: unknown field\(s\) bucket"),
            ({"media_type": "arn:aws:s3:::bucket"}, "names a storage location"),
        ):
            with self.subTest(edit=edit):
                fake_klt_fault(self.klt, "bad-entry", json.dumps(edit))
                with self.recorded_puts() as puts:
                    self.assert_refused_with_nothing_published(problem)
                self.assertEqual(len(puts), 1, puts)
        # The refusals left the stage as it was: the same logs store once the
        # receipt is well formed.
        fake_klt_fault(self.klt, "bad-entry", None)
        self.assertEqual(len(self.store()["entries"]), 2)

    def test_trailing_newline_in_digest_is_refused_before_comparing_logs(self):
        def append_newline(doc):
            entry = doc["entries"][0]
            entry["sha256"] += "\n"
            entry["uri"] += "\n"
            return json.dumps(doc)

        with self.manifest_rewritten(append_newline):
            self.assert_refused_with_nothing_published(
                r"entries\[0\]: sha256 must be 64 lowercase hex digits"
            )
        self.assertEqual(len(self.store()["entries"]), 2)

    def test_a_receipt_cannot_swap_equal_size_logs(self):
        """Issue #2118: both logs are 8 bytes, so with only the names checked
        a receipt that cites each under the other's name published a PASS
        record pointing at the wrong corner's bytes."""
        def swap(doc):
            a, b = doc["entries"]
            a["name"], b["name"] = b["name"], a["name"]
            return json.dumps(doc)

        with self.manifest_rewritten(swap):
            message = self.assert_refused_with_nothing_published(
                r"ss_-40c_2\.97v\.log`? reports size 8 and sha256 "
                + hashlib.sha256(b"log one\n").hexdigest()[:12]
            )
        self.assertIn(f"but the staged log {self.stage / 'ss_-40c_2.97v.log'} has size 8", message)

    def test_an_entry_that_misreports_its_log_is_refused(self):
        """The size and the digest are each compared with the staged log the
        entry names; a well-formed entry (URI ends in its own sha256, #2054)
        still has to be about that log."""
        for edit in (
            {"size": 1},
            {"sha256": "0" * 64, "uri": "artifact:evidence/o__r/" + "0" * 64},
        ):
            with self.subTest(edit=edit):
                fake_klt_fault(self.klt, "bad-entry", json.dumps(edit))
                with self.recorded_puts() as puts:
                    self.assert_refused_with_nothing_published("but the staged log")
                self.assertEqual(len(puts), 1, puts)
        # The refusals left the stage as it was: the same logs store once the
        # receipt describes them.
        fake_klt_fault(self.klt, "bad-entry", None)
        self.assertEqual(len(self.store()["entries"]), 2)

    def test_intact_entries_may_be_reordered(self):
        """Entries are paired with the staged logs by name, not by position
        in the file klt wrote."""
        def reverse(doc):
            doc["entries"].reverse()
            return json.dumps(doc)

        with self.manifest_rewritten(reverse):
            stored = self.store()
        self.assertEqual(
            [entry["name"] for entry in stored["entries"]],
            [
                f"sim/bench/corners/{RECORD_ID}/ss_-40c_2.97v.log",
                f"sim/bench/corners/{RECORD_ID}/tt_27c_3.30v.log",
            ],
        )
        self.assertEqual(
            [entry["sha256"] for entry in stored["entries"]],
            [hashlib.sha256(b"log two\n").hexdigest(), hashlib.sha256(b"log one\n").hexdigest()],
        )

    def test_duplicate_extra_and_missing_entries_are_refused(self):
        prefix = f"sim/bench/corners/{RECORD_ID}/"

        def duplicate(doc):
            doc["entries"][1]["name"] = doc["entries"][0]["name"]
            return json.dumps(doc)

        def extra(doc):
            stray = {**doc["entries"][0], "name": prefix + "zz_27c_3.30v.log"}
            return json.dumps({**doc, "entries": [*doc["entries"], stray]})

        def missing(doc):
            return json.dumps({**doc, "entries": doc["entries"][:1]})

        for label, rewrite, problem in (
            ("duplicate", duplicate, "does not name each log as staged"),
            ("extra", extra, "3 entries for 2 staged logs"),
            ("missing", missing, "1 entry for 2 staged logs"),
        ):
            with self.subTest(label), self.manifest_rewritten(rewrite):
                self.assert_refused_with_nothing_published(problem)

    def test_an_unreadable_staged_log_is_refused(self):
        with mock.patch.object(
            evidence_store.artifact_manifest,
            "size_and_sha256",
            side_effect=OSError("staged log vanished"),
        ):
            self.assert_refused_with_nothing_published(
                rf"cannot read staged log {re.escape(str(self.stage))}/.*: staged log vanished"
            )

    def test_a_log_rewritten_as_it_is_read_cannot_match_a_mixed_receipt(self):
        """A run sharing the stage directory can rewrite a log while the
        receipt is checked. The entry here has the old bytes' size and the new
        bytes' digest, so it describes neither version: a size taken before
        the log is opened for hashing would accept it."""
        log = self.stage / "ss_-40c_2.97v.log"
        new = b"new log bytes\n"
        sha = hashlib.sha256(new).hexdigest()

        def mix(doc):
            (entry,) = [e for e in doc["entries"] if e["name"].endswith(log.name)]
            self.assertEqual(entry["size"], log.stat().st_size)
            entry.update(sha256=sha, uri=f"artifact:evidence/o__r/{sha}")
            return json.dumps(doc)

        path_open = Path.open

        def rewrite_then_open(path, mode="r", *args, **kwargs):
            if path == log and mode == "rb":
                log.write_bytes(new)
            return path_open(path, mode, *args, **kwargs)

        with self.manifest_rewritten(mix), mock.patch.object(
            Path, "open", rewrite_then_open
        ):
            message = self.assert_refused_with_nothing_published(
                f"reports size 8 and sha256 {sha[:12]}"
            )
        self.assertIn(
            f"but the staged log {log} has size {len(new)} and sha256 {sha[:12]}", message
        )

    def test_each_staged_log_is_hashed_once(self):
        """One local read per matching log is the whole cost of the check."""
        read = evidence_store.artifact_manifest.size_and_sha256
        with mock.patch.object(
            evidence_store.artifact_manifest, "size_and_sha256", wraps=read
        ) as reads:
            self.store()
        self.assertEqual(
            [call.args[0].name for call in reads.call_args_list],
            ["ss_-40c_2.97v.log", "tt_27c_3.30v.log"],
        )

    def test_two_logs_with_identical_bytes_store_under_their_own_names(self):
        """Equal size and digest are not a swap when each entry names its own
        staged log (klt 0.10.1 writes two entries for identical bytes)."""
        for name in ("ss_-40c_2.97v.log", "tt_27c_3.30v.log"):
            (self.stage / name).write_text("same log\n")
        stored = self.store()
        sha = hashlib.sha256(b"same log\n").hexdigest()
        self.assertEqual(
            [(entry["name"].rsplit("/", 1)[-1], entry["sha256"]) for entry in stored["entries"]],
            [("ss_-40c_2.97v.log", sha), ("tt_27c_3.30v.log", sha)],
        )

    def test_a_put_that_names_where_the_bytes_live_publishes_nothing(self):
        """Issue #2138: every entry is well formed and its ``uri`` ends in its
        own digest, but the key before the digest is a broker URL or a
        bucket. Only ``s3://`` and ``arn:aws:`` were refused, and only as
        the file spelled them: another letter case or a JSON escape passed."""
        broker = "artifact:https://broker.example.invalid/objects/"
        refused = r"names a storage location \(s3://, http\(s\):// or arn:aws:\)"
        written = []

        def escaped(doc):
            written.append(json.dumps(doc).replace("/", "\\/"))
            return written[-1]

        for prefix in (
            broker,
            "artifact:HTTP://broker.example.invalid:14351/objects/",
            "artifact:S3://bucket/evidence/",
        ):
            with self.subTest(prefix=prefix):
                fake_klt_fault(self.klt, "uri-prefix", prefix)
                self.assert_refused_with_nothing_published(refused)
        fake_klt_fault(self.klt, "uri-prefix", broker)
        with self.subTest("escaped slashes"), self.manifest_rewritten(escaped):
            self.assert_refused_with_nothing_published(refused)
        # The same logs store on a clean retry. Escapes alone are no reason
        # to refuse a logical key, and the check that decodes them to look
        # publishes the manifest as it was written.
        fake_klt_fault(self.klt, "uri-prefix", None)
        with self.manifest_rewritten(escaped):
            stored = self.store()
        self.assertEqual(written[-1].count("artifact:evidence\\/o__r\\/"), 2)
        self.assertEqual((self.root / stored["manifest"]).read_text(), written[-1])

    def test_a_put_that_succeeds_with_a_malformed_manifest_publishes_nothing(self):
        """The file itself, not one entry: unreadable, the wrong schema, or
        entries that are not objects (an uncaught ``AttributeError`` before
        issue #2054)."""
        for label, rewrite, problem in (
            ("removed", lambda doc: None, "unreadable manifest"),
            ("not JSON", lambda doc: "{", "unreadable manifest"),
            ("a list", lambda doc: json.dumps(doc["entries"]), r"not \{schema_version: 1"),
            (
                "schema 2",
                lambda doc: json.dumps({**doc, "schema_version": 2}),
                r"not \{schema_version: 1",
            ),
            (
                "no entries",
                lambda doc: json.dumps({**doc, "entries": []}),
                r"not \{schema_version: 1",
            ),
            (
                "entries are names",
                lambda doc: json.dumps({**doc, "entries": [e["name"] for e in doc["entries"]]}),
                r"entries\[0\]: entry is not an object; entries\[1\]: entry is not an object",
            ),
        ):
            with self.subTest(label), self.manifest_rewritten(rewrite):
                self.assert_refused_with_nothing_published(problem)

    def test_a_put_whose_manifest_repeats_a_key_publishes_nothing(self):
        """Issue #2165: ``klt`` exits 0 and every entry is well formed as
        ``json.loads`` reads it, but one object writes a key twice. With a
        second ``name`` ahead of its own, the run published a manifest in
        which Python read two log names and SQLite one."""
        for label, rewrite, key in REPEATED_KEYS:
            with self.subTest(label), self.manifest_rewritten(rewrite):
                self.assert_refused_with_nothing_published(
                    f"checks reject: object repeats key '{key}'; nothing published"
                )
        # The rule is per object. Both entries of an intact manifest carry
        # the same keys, and it is published as the bytes klt wrote.
        written = []

        def keep(doc):
            written.append(json.dumps(doc))
            return written[-1]

        with self.manifest_rewritten(keep):
            stored = self.store()
        first, second = stored["entries"]
        self.assertEqual(first.keys(), second.keys())
        self.assertEqual(first["producer"].keys(), second["producer"].keys())
        self.assertEqual((self.root / stored["manifest"]).read_text(), written[-1])

    def test_a_refusal_spells_out_the_first_problems_and_counts_the_rest(self):
        def rewrite(doc):
            for entry in doc["entries"]:
                del entry["size"], entry["kind"]
            return json.dumps(doc)

        with self.manifest_rewritten(rewrite):
            message = self.assert_refused_with_nothing_published("missing size, kind")
        self.assertEqual(message.count("entries["), evidence_store.MAX_REPORTED_PROBLEMS)
        self.assertIn("(and 3 more)", message)

    def test_the_published_manifest_is_the_bytes_klt_wrote(self):
        """Validation reads the private manifest; it never rewrites it."""
        written = []

        def keep(doc):
            written.append(json.dumps(doc, indent=1) + "\n")
            return written[-1]

        with self.manifest_rewritten(keep):
            stored = self.store()
        self.assertEqual((self.root / stored["manifest"]).read_text(), written[0])
        self.assertEqual(
            [entry["name"] for entry in stored["entries"]],
            sorted(entry["name"] for entry in json.loads(written[0])["entries"]),
        )

    def test_a_leftover_pending_manifest_never_reaches_the_final_one(self):
        """Remove scratch left beside the stage by older writers."""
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
        with self.recorded_puts() as puts:
            with self.assertRaisesRegex(evidence_store.EvidenceStoreError, "append-only"):
                self.store()
        self.assertEqual(puts, [])

    def test_manifest_published_during_put_is_never_replaced(self):
        """Both writers pass the initial check. The second finishes first."""
        other = shutil.copytree(self.stage, self.stage.with_name("other"))
        (other / "tt_27c_3.30v.log").write_text("different log\n")
        final = self.root / evidence_lint.manifest_rel_path("bench", RECORD_ID)
        real_run = subprocess.run
        pending = []
        winner = None

        def put(argv, **kwargs):
            nonlocal winner
            pending.append(Path(argv[argv.index("--manifest") + 1]))
            if len(pending) == 1:
                evidence_store.store_run("bench", RECORD_ID, other, self.root, klt=str(self.klt))
                winner = (final.read_bytes(), final.stat().st_ino)
            return real_run(argv, **kwargs)

        with mock.patch.object(evidence_store.subprocess, "run", put):
            with self.assertRaisesRegex(evidence_store.EvidenceStoreError, "append-only"):
                self.store()
        self.assertEqual((final.read_bytes(), final.stat().st_ino), winner)
        first, second = pending
        self.assertNotEqual(first.parent, second.parent)
        self.assertFalse(first.parent.exists())
        self.assertFalse(second.parent.exists())

    def test_hard_link_failure_leaves_logs_and_no_manifest(self):
        final = self.root / evidence_lint.manifest_rel_path("bench", RECORD_ID)
        with (
            mock.patch.object(os, "link", side_effect=OSError("hard links unsupported")),
            self.assertRaisesRegex(evidence_store.EvidenceStoreError, "hard links unsupported"),
        ):
            self.store()
        self.assertFalse(final.exists())
        self.assertEqual(len(list(self.stage.glob("*.log"))), 2)


class SharedPathContractTests(StoreCase):
    def test_writer_and_linter_share_manifest_path_and_stored_log_prefix(self):
        expected_manifest = f"manifests/artifacts/bench-{RECORD_ID}.manifest.json"
        expected_prefix = f"sim/bench/corners/{RECORD_ID}/"
        self.assertEqual(evidence_lint.manifest_rel_path("bench", RECORD_ID), expected_manifest)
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
            self.assertEqual(
                evidence_store.entry_name("bench", RECORD_ID, "tt_27c_3.30v.log"),
                f"{expected_prefix}tt_27c_3.30v.log",
            )

            fake_klt_fault(self.klt, "fail-on", "tt_27c")
            with self.recorded_puts() as puts:
                with self.assertRaisesRegex(
                    evidence_store.EvidenceStoreError, "broker unreachable"
                ):
                    self.store()
            (put,) = puts
            pending = Path(put[put.index("--manifest") + 1])
            self.assertEqual(pending.name, f"{Path(expected_manifest).name}.pending")
            self.assertEqual(put[put.index("--name-prefix") + 1], expected_prefix)
            self.assertFalse(pending.parent.exists())

            fake_klt_fault(self.klt, "fail-on", None)
            with self.recorded_puts() as puts:
                stored = self.store()
            self.assertEqual(stored["manifest"], expected_manifest)
            (put,) = puts
            successful = Path(put[put.index("--manifest") + 1])
            self.assertEqual(successful.name, pending.name)
            self.assertFalse(successful.parent.exists())
            # The patched layout is outside what ``collect_experiments``
            # matches, so the inventory naming the manifest is given here.
            experiment = evidence_lint.Experiment("bench", manifests={stored["manifest"]})
            parsed = evidence_lint._read_manifest(
                self.root, experiment, RECORD_ID, stored["manifest"]
            )
            self.assertEqual(parsed.problems, [])
            self.assertEqual(parsed.logs, ["ss_-40c_2.97v.log", "tt_27c_3.30v.log"])


class SharedDecoderTests(unittest.TestCase):
    """One decoder behind every reader of a JSON file whose members are
    evidence (issue #2165): ``provenance.decode_json``."""

    def test_the_manifest_readers_and_the_testbench_loader_share_it(self):
        for reader in (artifact_manifest, evidence_lint, tb_mod):
            with self.subTest(reader=reader.__name__):
                self.assertIs(reader.decode_json, provenance.decode_json)

    def test_it_decodes_as_json_does_and_refuses_a_repeat_within_one_object(self):
        text = '{"b": 1, "a": {"b": 2}, "c": [{"b": 3}, {"b": 4}]}'
        self.assertEqual(provenance.decode_json(text), json.loads(text))
        self.assertEqual(list(provenance.decode_json(text)), ["b", "a", "c"])
        for repeated in ('{"b": 1, "b": 1}', '[{"a": {"b": 1, "\\u0062": 2}}]'):
            with self.subTest(repeated), self.assertRaisesRegex(
                provenance.RepeatedKeyError, "^object repeats key 'b'$"
            ):
                provenance.decode_json(repeated)
        # Each reader's ``except ValueError`` already reports it.
        self.assertTrue(issubclass(provenance.RepeatedKeyError, ValueError))


class PreflightTests(StoreCase):
    """One call covers the artifact prerequisites and the ignored stage root."""

    needs_git = True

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
        fake_klt_fault(self.klt, "no-put")
        with self.assertRaisesRegex(evidence_store.EvidenceStoreError, "artifact put"):
            evidence_store.preflight(self.root, str(self.klt), env=self.broker_env)

    def test_klt_older_than_the_name_prefix_options_fails_closed(self):
        """``store_run`` names every entry with ``--name-prefix`` and
        ``--name-root`` (klayout-tools 0.10.1 on). A ``klt`` whose help lacks
        them -- the 0.10.0 grading pin is one -- is refused here, before a
        grid is simulated, not at the store after it."""
        fake_klt_fault(self.klt, "no-prefix")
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


class ManifestBackedLintTests(ManifestLintMixin, unittest.TestCase):
    """A record citing a manifest lints without committed logs.

    No case here stores anything: each writes the manifest its record cites
    (``write_manifest``) and the linter reads it from disk, so the class
    needs no ``klt`` stub and runs on a ``noexec`` temp directory (issue
    #1915). ``StoreRunTests`` lints a manifest ``store_run`` itself wrote.
    """

    def setUp(self):
        self.root = make_temp_dir(self)

    def write_manifest(
        self,
        logs: tuple = ("ss_-40c_2.97v.log", "tt_27c_3.30v.log"),
        record_id: str = RECORD_ID,
    ) -> str:
        """Write the manifest ``bench``'s ``record_id`` cites; return its repo path.

        It carries what the linter reads of a manifest and no more: one
        ``entries[].name`` per log, in the order given, under the prefix the
        writer stores logs with. The default is the pair ``StoreCase``
        stages, named and ordered as ``store_run`` leaves them.
        """
        rel = evidence_lint.manifest_rel_path("bench", record_id)
        prefix = evidence_lint.stored_log_prefix("bench", record_id)
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"entries": [{"name": prefix + log} for log in logs]}))
        return rel

    def repeat_manifest_name(self, rel: str) -> str:
        """Give two different stored objects the same log path."""
        path = self.root / rel
        doc = json.loads(path.read_text())
        first, second = doc["entries"]
        second["name"] = first["name"]
        path.write_text(json.dumps(doc))
        return first["name"]

    def successor_chain(self, head_logs: tuple, predecessor_logs: tuple = ()) -> list[str]:
        """Return paths for a manifest-cited ``RECORD_ID`` and its head ``OLDER_ID``.

        ``RECORD_ID`` cites the stored manifest (and optionally carries
        ``predecessor_logs`` committed alongside it, itself an error);
        ``OLDER_ID`` commits ``head_logs`` and supersedes it.
        """
        rel = self.write_manifest()
        paths = write_experiment(
            self.root, slug="bench", text=self.record_citing(rel), logs=predecessor_logs
        )
        paths += write_experiment(
            self.root,
            slug="bench",
            record_id=OLDER_ID,
            text=valid_record(OLDER_ID, Supersedes=RECORD_ID),
            logs=head_logs,
        )
        return paths

    def test_manifest_backed_record_passes_without_logs(self):
        rel = self.write_manifest()
        self.assertEqual(self.lint(self.record_citing(rel)), [])

    def test_an_undersized_successor_of_a_manifest_backed_predecessor_is_rejected(self):
        """The chain-head rule counts a predecessor's stored logs: a head
        with fewer committed logs than the manifest its **Supersedes**
        predecessor cites fails, and each file of the predecessor's that the
        pass needs -- its Markdown and its manifest -- is read once."""
        paths = self.successor_chain(head_logs=("tt_27c_3.30v.log",))
        manifest = evidence_lint.manifest_rel_path("bench", RECORD_ID)
        with (
            count_record_reads(self.root) as reads,
            count_manifest_reads(self.root) as manifest_reads,
        ):
            problems = [str(p) for p in self.lint_experiment(paths)]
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
        paths = self.successor_chain(head_logs=("ss_-40c_2.97v.log", "tt_27c_3.30v.log"))
        manifest = evidence_lint.manifest_rel_path("bench", RECORD_ID)
        (self.root / manifest).write_text("{}")
        with count_manifest_reads(self.root) as manifest_reads:
            problems = self.lint_experiment(paths)
        self.assertEqual(manifest_reads, {manifest: 1})
        self.assertEqual([p.path for p in problems], [manifest], [str(p) for p in problems])
        self.assertIn("unreadable stored-evidence manifest", str(problems[0]))

    def test_a_successor_with_as_many_logs_as_a_manifest_backed_predecessor_passes(self):
        paths = self.successor_chain(head_logs=("ss_-40c_2.97v.log", "tt_27c_3.30v.log"))
        self.assertEqual(self.lint_experiment(paths), [])

    def test_duplicate_manifest_path_cannot_hide_a_head_log_deficit(self):
        rel = self.write_manifest()
        repeated = self.repeat_manifest_name(rel)
        paths = write_experiment(
            self.root,
            slug="bench",
            record_id=OLDER_ID,
            logs=("ss_-40c_2.97v.log", "tt_27c_3.30v.log"),
        )
        paths += write_experiment(
            self.root,
            slug="bench",
            text=self.record_citing(rel, Supersedes=OLDER_ID),
            logs=(),
        )
        problems = self.lint_experiment(paths)
        self.assertEqual(
            [p.path for p in problems], [rel, f"sim/bench/records/{RECORD_ID}.md"]
        )
        self.assertIn(f"duplicate entry name {repeated!r}", problems[0].message)
        self.assertIn(
            f"holds 1 log(s), fewer than its Supersedes predecessor {OLDER_ID} (2 log(s))",
            problems[1].message,
        )

    def test_duplicate_manifest_path_cannot_inflate_the_predecessor_count(self):
        paths = self.successor_chain(head_logs=("ss_-40c_2.97v.log",))
        rel = evidence_lint.manifest_rel_path("bench", RECORD_ID)
        repeated = self.repeat_manifest_name(rel)
        problems = self.lint_experiment(paths)
        self.assertEqual([p.path for p in problems], [rel])
        self.assertIn(f"duplicate entry name {repeated!r}", problems[0].message)

    def test_a_manifest_that_repeats_a_key_in_one_object_is_unreadable(self):
        """Issue #2165: the record lint read the last ``name`` of an entry
        that wrote two, so a second name ahead of the entry's own passed
        with two logs counted where a first-member reader counts one. The
        order no longer matters, nor which object repeats."""
        rel = self.write_manifest()
        path = self.root / rel
        doc = json.loads(path.read_text())
        for entry in doc["entries"]:
            entry["producer"] = {"tool": "klt"}
        for label, rewrite, key in REPEATED_KEYS:
            with self.subTest(label):
                path.write_text(rewrite(doc))
                problems = self.lint(self.record_citing(rel))
                self.assertEqual([p.path for p in problems], [rel], problems)
                self.assertEqual(
                    problems[0].message,
                    f"unreadable stored-evidence manifest: object repeats key {key!r}",
                )
        # The same keys in two entries are two objects' members.
        path.write_text(json.dumps(doc))
        self.assertEqual(self.lint(self.record_citing(rel)), [])

    def test_committed_predecessor_logs_outrank_its_manifest_in_the_head_count(self):
        """A predecessor with committed logs *and* a manifest is reported
        itself, but its head is held against the committed logs."""
        committed = ("ff_125c_3.63v.log", "ss_-40c_2.97v.log", "tt_27c_3.30v.log")
        paths = self.successor_chain(head_logs=committed[:2], predecessor_logs=committed)
        problems = [str(p) for p in self.lint_experiment(paths)]
        self.assertTrue(any("must not be committed" in p for p in problems), problems)
        self.assertTrue(
            any("holds 2 log(s), fewer than its Supersedes predecessor" in p for p in problems),
            problems,
        )

    def test_a_manifest_backed_head_is_counted_by_its_stored_logs_though_it_commits_more(self):
        """The two counts behind the chain-head rule differ. A head citing a
        manifest is held to the manifest's entry count for its own sake --
        one here -- although three more logs sit committed beside it, which
        is the mixed-storage error; the predecessor is counted by its two
        committed logs. So the head reports the mixed storage, then a
        one-versus-two deficit, although it commits more logs than the
        predecessor has."""
        rel = self.write_manifest(("tt_27c_3.30v.log",), record_id=OLDER_ID)
        paths = write_experiment(
            self.root, slug="bench", logs=("ff_125c_3.63v.log", "ss_-40c_2.97v.log")
        )
        paths += write_experiment(
            self.root,
            slug="bench",
            record_id=OLDER_ID,
            text=self.record_citing(rel, record_id=OLDER_ID, Supersedes=RECORD_ID),
            logs=("ff_125c_3.63v.log", "ss_-40c_2.97v.log", "tt_27c_3.30v.log"),
        )
        problems = [str(p) for p in self.lint_experiment(paths)]
        self.assertEqual(len(problems), 2, problems)
        self.assertIn("must not be committed", problems[0])
        self.assertIn(
            f"corners/{OLDER_ID}/ holds 1 log(s), fewer than its Supersedes "
            f"predecessor {RECORD_ID} (2 log(s))",
            problems[1],
        )

    def test_bad_corner_id_in_manifest_names_is_rejected(self):
        rel = self.write_manifest(("bogus.log", "tt_27c_3.30v.log"))
        problems = [str(p) for p in self.lint(self.record_citing(rel))]
        self.assertTrue(any("bogus" in p for p in problems), problems)

    def test_operating_point_cross_check_runs_over_manifest_names(self):
        rel = self.write_manifest(("tt_27c_3.30v_742p5mbps.log",))
        text = self.record_citing(
            rel, **{"Operating point": "270 Mbps/lane", "Transient settings": "tstep 1p"}
        )
        problems = [str(p) for p in self.lint(text)]
        self.assertTrue(any("Operating point" in p and "742.5" in p for p in problems), problems)

    def test_untagged_manifest_entry_cannot_support_a_declared_rate(self):
        rel = self.write_manifest(("res_ff_125c_3.63v.log",))
        text = self.record_citing(
            rel, **{"Operating point": "742.5 Mbps/lane", "Transient settings": "tstep 1p"}
        )
        problems = self.lint(text)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn(
            "declares [742.5] Mbps/lane but corner logs carry rate(s) []", problems[0].message
        )

    def test_a_malformed_rate_bearing_manifest_name_lends_no_rate(self):
        """The committed-log rule holds for manifest entry names: a name that
        fails the grammar is reported once, under the manifest, for that
        alone -- its trailing rate is not collected, so the record is not
        also held to declare an Operating point."""
        rel = self.write_manifest(("tt_27c_nominal_742p5mbps.log",))
        problems = self.lint(self.record_citing(rel))
        self.assertEqual(len(problems), 1, [str(p) for p in problems])
        self.assertEqual(problems[0].path, rel)
        self.assertIn("supply field 'nominal'", str(problems[0]))

    def test_committed_logs_alongside_manifest_are_rejected(self):
        rel = self.write_manifest()
        problems = [
            str(p) for p in self.lint(self.record_citing(rel), logs=("tt_27c_3.30v.log",))
        ]
        self.assertTrue(any("must not be committed" in p for p in problems), problems)

    def test_wrong_manifest_name_or_missing_manifest_is_rejected(self):
        cited = "manifests/artifacts/nope.manifest.json"
        wrong_path, read_error = self.lint(self.record_citing(cited))
        self.assertIn("must cite", str(wrong_path))
        self.assertIn("unreadable stored-evidence manifest", str(read_error))

    def test_a_manifest_the_inventory_does_not_list_is_never_opened(self):
        """A manifest on disk that the inventory does not name -- an
        untracked file, in a checkout -- is reported under its own path and
        left unopened, so it lends the record no logs: the head citing it is
        held to none against its predecessor's two. Listed, the same file
        passes, wherever in the inventory its path falls."""
        rel = self.write_manifest()
        record = f"sim/bench/records/{RECORD_ID}.md"
        paths = write_experiment(
            self.root,
            slug="bench",
            record_id=OLDER_ID,
            logs=("ss_-40c_2.97v.log", "tt_27c_3.30v.log"),
        )
        paths += write_experiment(
            self.root,
            slug="bench",
            text=self.record_citing(rel, Supersedes=OLDER_ID),
            logs=(),
        )

        def check(inventory: list[str]) -> tuple[list, dict]:
            experiments = evidence_lint.collect_experiments(inventory)
            with count_manifest_reads(self.root) as reads:
                return evidence_lint.check_experiments(self.root, experiments), reads

        problems, reads = check(paths)
        self.assertEqual(reads, {})
        self.assertEqual([p.path for p in problems], [rel, record])
        self.assertIn(
            "not a listed evidence file -- stage a nonempty regular file", problems[0].message
        )
        self.assertIn(
            f"holds 0 log(s), fewer than its Supersedes predecessor {OLDER_ID} (2 log(s))",
            problems[1].message,
        )
        for inventory in ([rel] + paths, paths + [rel]):
            self.assertEqual(check(inventory), ([], {rel: 1}))

    def test_legacy_record_without_logs_still_fails(self):
        problems = [str(p) for p in self.lint(None)]
        self.assertTrue(any("no raw per-corner logs" in p for p in problems), problems)


class AppendOnlyManifestTests(StoreCase):
    needs_git = True

    def test_manifest_edit_is_flagged(self):
        rel = self.store()["manifest"]
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", "base")
        self.assertEqual(evidence_lint.check_append_only(self.root, "HEAD"), ([], None))
        (self.root / rel).write_text("{}")
        problems, skip = evidence_lint.check_append_only(self.root, "HEAD")
        self.assertIsNone(skip)
        self.assertEqual([p.path for p in problems], [rel])


class RepeatedKeyCommandTests(ManifestLintMixin, StoreCase):
    """Issue #2165 at the two commands lint runs over committed evidence.

    ``sim/check_records.py`` and ``scripts/check_artifact_manifests.py`` each
    decode a cited manifest themselves. Both exited 0 on a manifest whose
    entry wrote a second ``name`` ahead of its own.
    """

    needs_git = True

    #: Command -> its argv after the interpreter, ``--root`` excepted.
    COMMANDS = {
        "check_records": [
            str(SIM_DIR / "check_records.py"), "--base-ref", "HEAD", "--require-append-only",
        ],
        "check_artifact_manifests": [
            str(SIM_DIR.parent / "scripts" / "check_artifact_manifests.py"),
        ],
    }

    def run_commands(self) -> dict[str, tuple[int, list[str]]]:
        """Each command's exit status and the problem lines it printed for
        ``manifests/``, over the fixture as staged. The lines tell a
        reported problem from a crash, which also exits 1."""
        self.git("add", "-A")
        results = {}
        for name, argv in self.COMMANDS.items():
            done = subprocess.run(
                [sys.executable, *argv, "--root", str(self.root)],
                capture_output=True,
                text=True,
                check=False,
            )
            reported = [ln for ln in done.stdout.splitlines() if ln.startswith("manifests/")]
            results[name] = (done.returncode, reported)
        return results

    def test_both_commands_fail_a_manifest_that_repeats_a_key(self):
        self.git("commit", "--quiet", "--allow-empty", "-m", "base")
        rel = self.store()["manifest"]
        write_experiment(self.root, slug="bench", text=self.record_citing(rel), logs=())
        path = self.root / rel
        written = path.read_text()
        passing = {"check_records": (0, []), "check_artifact_manifests": (0, [])}
        self.assertEqual(self.run_commands(), passing)
        for label, rewrite, key in REPEATED_KEYS:
            with self.subTest(label):
                path.write_text(rewrite(json.loads(written)))
                repeat = f"object repeats key {key!r}"
                self.assertEqual(
                    self.run_commands(),
                    {
                        "check_records": (
                            1, [f"{rel}: unreadable stored-evidence manifest: {repeat}"]
                        ),
                        "check_artifact_manifests": (1, [f"{rel}: {repeat}"]),
                    },
                )
        # The manifest klt wrote passes both again once it is put back.
        path.write_text(written)
        self.assertEqual(self.run_commands(), passing)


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

    The Spot campaign resolves a plain ``klt``. On a host whose temp
    directory is mounted ``noexec`` the stub keeps its execute bit but
    ``shutil.which`` skips it, so a PATH-based fixture used to hand the
    tests the installed ``klt`` instead (issue #750). The fixture must be
    the ``klt`` every lookup resolves to, or refuse before anything runs.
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


class FakeKltFaultTests(unittest.TestCase):
    """A simulated failure belongs to one stub (issue #1876).

    The stub used to read its failures from the environment, so a setting
    inherited from the parent process, or still set by a case whose cleanup
    had not run, failed every other stub as well.
    """

    def put(self, stub, *args):
        return subprocess.run(
            [str(stub), "artifact", "put", *args], capture_output=True, text=True
        )

    def test_overlapping_cases_keep_their_simulated_failures_apart(self):
        failing = StoreRunTests("test_broker_failure_keeps_staged_bytes_and_writes_nothing")
        storing = StoreRunTests("test_stores_each_log_and_writes_manifest")
        for case in (failing, storing):
            self.addCleanup(case.doCleanups)
            case.setUp()
        failing.test_broker_failure_keeps_staged_bytes_and_writes_nothing()
        storing.test_stores_each_log_and_writes_manifest()

    def test_a_stub_takes_no_failure_from_the_environment_it_inherits(self):
        directory = make_temp_dir(self)
        stub = fake_klt(directory / "fake-klt")
        log = directory / "tt_27c_3.30v.log"
        log.write_text("log one\n")
        manifest = directory / "manifest.json"
        inherited = {
            "FAKE_KLT_FAIL_ON": "tt_27c",
            "FAKE_KLT_HELP_RC": "2",
            "FAKE_KLT_NO_NAME_PREFIX": "1",
        }
        with mock.patch.dict(os.environ, inherited):
            probed = self.put(stub, "--help")
            stored = self.put(
                stub,
                "--manifest", str(manifest),
                "--name-prefix", "sim/bench/",
                "--name-root", str(directory),
                "--media-type", evidence_store.LOG_MEDIA_TYPE,
                str(log),
            )
        self.assertEqual((probed.returncode, probed.stderr), (0, ""))
        for option in evidence_store.REQUIRED_PUT_OPTIONS:
            self.assertIn(option, probed.stdout)
        self.assertEqual((stored.returncode, stored.stderr), (0, ""))
        (entry,) = json.loads(manifest.read_text())["entries"]
        self.assertEqual(entry["name"], "sim/bench/tt_27c_3.30v.log")

    def test_two_stubs_in_one_directory_are_switched_separately(self):
        """One launched by path, one resolved from PATH -- the two ways the
        suites reach the stub."""
        probe = unittest.TestCase()
        self.addCleanup(probe.doCleanups)
        directory = make_temp_dir(probe)
        direct = fake_klt(directory / "fake-klt")
        on_path = install_fake_klt(probe, directory)
        fake_klt_fault(direct, "no-put")
        self.assertEqual(self.put(direct, "--help").returncode, 2)
        self.assertEqual(self.put(on_path.name, "--help").returncode, 0)
        fake_klt_fault(direct, "no-put", None)
        fake_klt_fault(on_path, "no-put")
        self.assertEqual(self.put(direct, "--help").returncode, 0)
        self.assertEqual(self.put(on_path.name, "--help").returncode, 2)

    def test_an_unknown_fault_is_refused(self):
        stub = make_temp_dir(self) / "fake-klt"
        with self.assertRaisesRegex(ValueError, "no_put"):
            fake_klt_fault(stub, "no_put")
        self.assertEqual(list(stub.parent.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
