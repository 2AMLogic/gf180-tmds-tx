#!/usr/bin/env python3
"""Unit tests for scripts/check_artifact_manifests.py. Offline; temp git repos."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import check_artifact_manifests as checker  # noqa: E402
import git_tracked  # noqa: E402

PAYLOAD = b"* ngspice log\n"
SHA = hashlib.sha256(PAYLOAD).hexdigest()
NAME = "sim/bench/corners/20260101-000000-abcdef0/tt_27c_3.30v.log"
NEAR_MISS = b"* ngspice log."
ABSENT_SHA = hashlib.sha256(b"stored only").hexdigest()
UNTRACKED_NAME = "sim/bench/corners/20260101-000000-abcdef0/ss_125c_3.30v.log"
ELSEWHERE_MATCH = f"stored object (sha256 {SHA[:12]}...) is also committed at elsewhere/copy.log"
LOCATION_NAMED = "names a storage location (s3://, http(s):// or arn:aws:)"


def entry(**overrides) -> dict:
    value = {
        "sha256": SHA,
        "size": len(PAYLOAD),
        "kind": "evidence",
        "producer": {"tool": "klt", "version": "0.7.1", "loom.repo": "o/r", "commit": None},
        "uri": f"artifact:evidence/o__r/{SHA}",
        "name": NAME,
    }
    value.update(overrides)
    return value


class CheckerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)

    def stage(self, files: dict) -> None:
        for rel, data in files.items():
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data if isinstance(data, bytes) else data.encode())
        # Stage exactly the declared fixtures, even when Git ignores *.log.
        subprocess.run(["git", "update-index", "--add", "--", *files], cwd=self.root, check=True)

    def commit(self, files: dict) -> checker.CheckResult:
        self.stage(files)
        return checker.check(self.root)

    def cli(self) -> tuple[list[str], int, int]:
        """The CLI's output lines, exit status and number of ``git ls-files`` runs."""
        out = io.StringIO()
        with (
            mock.patch.object(git_tracked.subprocess, "run", wraps=subprocess.run) as run,
            contextlib.redirect_stdout(out),
        ):
            status = checker.main(["--root", str(self.root)])
        listings = sum(1 for call in run.call_args_list if call.args[0][:2] == ["git", "ls-files"])
        return out.getvalue().splitlines(), status, listings

    def manifest(self, *entries, **top) -> str:
        body = {"schema_version": 1, "entries": list(entries)}
        body.update(top)
        return json.dumps(body)

    def test_valid_manifest_passes(self):
        result = self.commit(
            {"manifests/artifacts/bench-run.manifest.json": self.manifest(entry())}
        )
        self.assertEqual(result.problems, [])
        self.assertEqual(result.manifests_checked, 1)

    def test_bad_schema_is_rejected(self):
        problems = self.commit(
            {
                "manifests/artifacts/a.manifest.json": self.manifest(entry(), schema_version=2),
                "manifests/artifacts/b.manifest.json": self.manifest(entry(size=0, kind="x")),
                "manifests/artifacts/c.manifest.json": self.manifest({"sha256": SHA}),
            }
        ).problems
        text = "\n".join(problems)
        self.assertIn("a.manifest.json: not {schema_version", text)
        self.assertIn("b.manifest.json: entries[0]: size must be a positive integer", text)
        self.assertIn("kind must be one of", text)
        self.assertIn("c.manifest.json: entries[0]: missing", text)

    def test_non_artifact_uri_is_rejected(self):
        for uri in (f"https://example.test/{SHA}", f"s3://bucket/{SHA}"):
            with self.subTest(uri=uri):
                problems = self.commit(
                    {"manifests/artifacts/x.manifest.json": self.manifest(entry(uri=uri))}
                ).problems
                self.assertTrue(any("logical artifact:" in p for p in problems), problems)

    def test_storage_location_text_is_rejected(self):
        problems = self.commit(
            {
                "manifests/artifacts/x.manifest.json": self.manifest(
                    entry(media_type="arn:aws:s3:::bucket")
                )
            }
        ).problems
        self.assertTrue(any("storage location" in p for p in problems), problems)

    def test_unescaped_manifest_needs_only_one_decode(self):
        path = self.root / "x.manifest.json"
        path.write_text(self.manifest(entry()), encoding="utf-8")
        with mock.patch.object(json, "loads", wraps=json.loads) as loads:
            read = checker.read_manifest(path)
        self.assertEqual(read.problems, [])
        loads.assert_called_once()

    def test_storage_scan_respects_json_string_boundaries(self):
        rel = "manifests/artifacts/x.manifest.json"
        # The escaped quote precedes the encoded URL in the same key.
        key = 'see "https://broker.example.invalid"'
        text = self.manifest(entry(), **{key: None}).replace("https:", r"\u0068ttps:")
        self.assertEqual(self.commit({rel: text}).problems, [f"{rel}: {LOCATION_NAMED}"])

        for label, note in (
            ("literal backslash", r"\u00733://bucket"),
            ("split prefix", ["https:", "//broker.example.invalid"]),
        ):
            with self.subTest(label):
                self.assertEqual(self.commit({rel: self.manifest(entry(), note=note)}).problems, [])

    def test_a_storage_location_inside_the_artifact_key_is_rejected(self):
        """Issue #2138: a ``uri`` that starts ``artifact:`` and ends in the
        entry's own sha256 satisfies the entry check whatever lies between.
        A broker URL there passed the whole manifest, and so did a bucket
        or ARN in another letter case or spelled with JSON escapes."""
        rel = "manifests/artifacts/x.manifest.json"

        def keyed(location: str) -> str:
            return self.manifest(entry(uri=f"artifact:{location}/{SHA}"))

        https, bucket = keyed("https://broker.example.invalid/objects"), keyed("s3://bucket/o")
        shadowed = self.manifest(entry(), note="NOTE").replace(
            '"note": "NOTE"', '"note": "s3:\\/\\/bucket", "note": "kept"'
        )
        self.assertEqual(json.loads(shadowed)["note"], "kept")
        for label, text in (
            ("https", https),
            ("http", keyed("http://broker.example.invalid:14351/objects")),
            ("mixed-case https", keyed("HTTPS://broker.example.invalid/objects")),
            ("mixed-case s3", keyed("S3://bucket/o")),
            ("mixed-case arn", keyed("Arn:AWS:s3:::bucket/o")),
            ("escaped slashes, https", https.replace("/", "\\/")),
            ("escaped slashes, s3", bucket.replace("/", "\\/")),
            ("escaped letter", bucket.replace("s3:", "\\u00733:")),
        ):
            with self.subTest(label):
                self.assertEqual(self.commit({rel: text}).problems, [f"{rel}: {LOCATION_NAMED}"])
                self.assertEqual(self.cli()[1], 1)
        # The location is named although ``json`` reads the later member, and
        # so is the repeat that hid it there (issue #2165).
        with self.subTest("a key that a later duplicate shadows"):
            self.assertEqual(
                self.commit({rel: shadowed}).problems,
                [f"{rel}: {LOCATION_NAMED}", f"{rel}: object repeats key 'note'"],
            )
            self.assertEqual(self.cli()[1], 1)
        # A logical key stays one however its slashes are written, and a
        # scheme's name alone is not a location.
        for label, text in (
            ("escaped slashes", self.manifest(entry()).replace("/", "\\/")),
            ("no scheme", self.manifest(entry(media_type="text/x-https+s3; arn=aws"))),
        ):
            with self.subTest(label):
                self.assertEqual(self.commit({rel: text}).problems, [])
                self.assertEqual(self.cli()[1], 0)

    def test_a_key_repeated_within_one_object_is_rejected(self):
        """Issue #2165: ``json.loads`` kept the last of two ``name`` members
        and every check read that one, so a manifest passed in which a
        reader that keeps the first finds another log name. Whichever member
        comes last, and whichever object repeats, the file is rejected."""
        rel = "manifests/artifacts/x.manifest.json"
        stored_only = entry(
            sha256=ABSENT_SHA, uri=f"artifact:evidence/o__r/{ABSENT_SHA}", name=UNTRACKED_NAME
        )
        intact = self.manifest(entry(), stored_only)
        own, stray = (f'"name": {json.dumps(name)}' for name in (NAME, UNTRACKED_NAME))
        escaped = stray.replace("name", "n\\u0061me", 1)
        self.assertEqual(json.loads("{%s, %s}" % (escaped, own)), {"name": NAME})
        for label, text, key in (
            ("a second name ahead of its own", intact.replace(own, f"{stray}, {own}", 1), "name"),
            ("a second name after its own", intact.replace(own, f"{own}, {stray}", 1), "name"),
            ("an escaped spelling", intact.replace(own, f"{escaped}, {own}", 1), "name"),
            (
                "the root entries",
                intact.replace('"entries": ', '"entries": [], "entries": ', 1),
                "entries",
            ),
            (
                "a producer key",
                intact.replace('"tool": ', '"tool": "elsewhere", "tool": ', 1),
                "tool",
            ),
        ):
            with self.subTest(label):
                self.assertNotEqual(text, intact)
                self.assertEqual(
                    self.commit({rel: text}).problems, [f"{rel}: object repeats key {key!r}"]
                )
                self.assertEqual(self.cli()[1], 1)
        # The decode stops at the repeat; text after it that is not JSON is
        # reported as that, not scanned for locations.
        broken = intact.replace(own, f"{stray}, {own}", 1)[:-1] + ', "note": "\\q"}'
        with self.subTest("a repeat ahead of text that is not JSON"):
            (problem,) = self.commit({rel: broken}).problems
            self.assertRegex(problem, f"^{rel}: unreadable manifest: Invalid \\\\escape")
        # The rule is per object: two entries carry the same keys.
        with self.subTest("the same keys in two entries"):
            self.assertEqual(self.commit({rel: intact}).problems, [])
            self.assertEqual(self.cli()[1], 0)

    def test_uri_key_must_end_in_sha(self):
        problems = self.commit(
            {
                "manifests/artifacts/x.manifest.json": self.manifest(
                    entry(uri="artifact:evidence/o__r/" + "0" * 64)
                )
            }
        ).problems
        self.assertTrue(any("does not end in" in p for p in problems), problems)

    def test_problems_keep_file_then_entry_order_with_git_copies_in_place(self):
        """The shared reader supplies the file and entry problems; the copy
        checks stay here and are reported where their entry is."""
        manifest = "manifests/artifacts/x.manifest.json"
        stored_only = entry(
            sha256=ABSENT_SHA, uri=f"artifact:evidence/o__r/{ABSENT_SHA}", name=UNTRACKED_NAME
        )
        problems = self.commit(
            {
                manifest: self.manifest(
                    entry(),
                    entry(size=0, uri=f"s3://bucket/{SHA}"),
                    "not an object",
                    stored_only,
                    entry(name=UNTRACKED_NAME),
                ),
                NAME: NEAR_MISS,
                "elsewhere/copy.log": PAYLOAD,
            }
        ).problems
        self.assertEqual(
            problems,
            [
                f"{manifest}: {LOCATION_NAMED}",
                f"{manifest}: entries[0]: bytes are committed at {NAME} as well as stored",
                f"{manifest}: entries[0]: {ELSEWHERE_MATCH}",
                f"{manifest}: entries[1]: size must be a positive integer",
                f"{manifest}: entries[1]: uri must be a logical artifact:<key> "
                f"(got 's3://bucket/{SHA}')",
                f"{manifest}: entries[2]: entry is not an object",
                f"{manifest}: entries[4]: {ELSEWHERE_MATCH}",
            ],
        )

    def test_unreadable_and_wrong_schema_manifests_report_one_problem_each(self):
        problems = self.commit(
            {
                "manifests/artifacts/a.manifest.json": "{",
                "manifests/artifacts/b.manifest.json": b"\xff",
                "manifests/artifacts/c.manifest.json": json.dumps([entry()]),
                "manifests/artifacts/d.manifest.json": self.manifest(),
                "manifests/artifacts/e.manifest.json": self.manifest(
                    entry(size=0), schema_version=2, note="s3://bucket"
                ),
            }
        ).problems
        schema = "not {schema_version: 1, entries: [<one or more>]}"
        self.assertEqual(
            [problem.split(": ", 2)[:2] for problem in problems[:2]],
            [
                ["manifests/artifacts/a.manifest.json", "unreadable manifest"],
                ["manifests/artifacts/b.manifest.json", "unreadable manifest"],
            ],
        )
        self.assertEqual(
            problems[2:],
            [
                f"manifests/artifacts/c.manifest.json: {schema}",
                f"manifests/artifacts/d.manifest.json: {schema}",
                f"manifests/artifacts/e.manifest.json: {LOCATION_NAMED}",
                f"manifests/artifacts/e.manifest.json: {schema}",
            ],
        )

    def test_the_writer_refuses_a_manifest_this_check_rejects(self):
        """One reader (issue #2054): ``klt artifact put`` exits 0 and leaves
        a manifest whose URI names another digest. The writer refuses it with
        the problem reported here and publishes nothing."""
        from harness import artifact_manifest, evidence_store

        self.assertIs(checker.entry_problems, artifact_manifest.entry_problems)
        self.assertIs(checker.read_manifest, artifact_manifest.read_manifest)
        self.assertIs(checker.sha256_of, artifact_manifest.sha256_of)
        rel = "manifests/artifacts/x.manifest.json"
        reported = self.commit(
            {rel: self.manifest(entry(uri="artifact:evidence/o__r/" + "0" * 64))}
        ).problems
        self.assertEqual(
            reported, [f"{rel}: entries[0]: uri key does not end in the entry's sha256"]
        )

        stage, checkout = self.root / "stage", self.root / "checkout"
        stage.mkdir()
        (stage / Path(NAME).name).write_bytes(PAYLOAD)

        def put(argv, **kwargs):
            shutil.copyfile(self.root / rel, argv[argv.index("--manifest") + 1])
            return subprocess.CompletedProcess(argv, 0, "", "")

        with (
            mock.patch.object(evidence_store.subprocess, "run", put),
            self.assertRaises(evidence_store.EvidenceStoreError) as refused,
        ):
            evidence_store.store_run("bench", Path(NAME).parent.name, stage, checkout)
        self.assertIn(reported[0].removeprefix(f"{rel}: "), str(refused.exception))
        self.assertFalse(checkout.exists())

    def test_bytes_committed_at_entry_name_are_rejected(self):
        problems = self.commit(
            {
                "manifests/artifacts/x.manifest.json": self.manifest(entry()),
                NAME: b"different bytes",
            }
        ).problems
        self.assertTrue(any("committed at" in p for p in problems), problems)

    def test_bytes_committed_anywhere_by_sha_are_rejected(self):
        problems = self.commit(
            {
                "manifests/artifacts/x.manifest.json": self.manifest(entry()),
                "elsewhere/copy.log": PAYLOAD,
            }
        ).problems
        self.assertTrue(any("also committed at elsewhere/copy.log" in p for p in problems), problems)

    def test_trailing_newline_in_digest_cannot_hide_a_committed_copy(self):
        """The URI still matches the digest, but the extra newline would
        make the lookup miss the tracked log's computed digest (#2202)."""
        rel = "manifests/artifacts/x.manifest.json"
        receipt = entry(sha256=SHA + "\n", uri=entry()["uri"] + "\n")
        self.stage({rel: self.manifest(receipt), "elsewhere/copy.log": PAYLOAD})
        lines, status, _ = self.cli()
        self.assertIn(f"{rel}: entries[0]: sha256 must be 64 lowercase hex digits", lines)
        self.assertEqual(status, 1)

    def assert_copies_in_git_order(self, *paths: str) -> None:
        manifest = "manifests/artifacts/x.manifest.json"
        copies = dict.fromkeys(reversed(paths), PAYLOAD)
        problems = self.commit({manifest: self.manifest(entry()), **copies}).problems
        prefix = f"{manifest}: entries[0]: stored object (sha256 {SHA[:12]}...) is also committed at"
        self.assertEqual(problems, [f"{prefix} {path}" for path in paths])

    def test_every_committed_copy_is_reported_in_git_order(self):
        self.assert_copies_in_git_order("a/copy.log", "z/copy.log")

    @unittest.skipUnless(os.name == "posix", "requires literal newlines in filenames")
    def test_copies_with_distinct_line_endings(self):
        self.assert_copies_in_git_order("elsewhere/copy\r.log")
        self.assert_copies_in_git_order(
            "elsewhere/copy\n.log", "elsewhere/copy\r\n.log", "elsewhere/copy\r.log"
        )

    @unittest.skipUnless(os.name == "posix", "requires byte filenames")
    def test_copy_with_non_utf8_name(self):
        self.assert_copies_in_git_order(os.fsdecode(b"elsewhere/copy\xff.log"))

    def test_empty_index_has_no_paths(self):
        self.assertEqual(git_tracked.tracked_files(self.root), [])

    def test_git_error_is_reported_as_text(self):
        error = subprocess.CalledProcessError(128, ["git", "ls-files"], stderr=b"fatal: failed\n")
        with mock.patch.object(checker, "tracked_files", side_effect=error):
            with self.assertRaises(SystemExit) as failed:
                checker.check(self.root)
        self.assertEqual(
            str(failed.exception), f"error: git ls-files failed in {self.root}: fatal: failed"
        )

    def test_empty_size_index_is_built_once(self):
        self.stage(
            {
                "manifests/artifacts/x.manifest.json": self.manifest(entry(), entry()),
                "candidate.log": PAYLOAD,
            }
        )
        with mock.patch.object(Path, "stat", autospec=True, side_effect=OSError) as stat:
            result = checker.check(self.root)
        stat.assert_called_once_with(self.root / "candidate.log")
        self.assertEqual(result.problems, [])

    def test_invalid_entries_skip_size_index(self):
        manifest = "manifests/artifacts/x.manifest.json"
        self.stage({manifest: self.manifest(entry(size=0)), "candidate.log": PAYLOAD})
        with mock.patch.object(Path, "stat", autospec=True) as stat:
            result = checker.check(self.root)
        stat.assert_not_called()
        self.assertEqual(
            result.problems, [f"{manifest}: entries[0]: size must be a positive integer"]
        )

    def test_same_size_candidates_are_hashed_once_across_manifests(self):
        with mock.patch.object(checker, "sha256_of", wraps=checker.sha256_of) as hashed:
            problems = self.commit(
                {
                    "manifests/artifacts/a.manifest.json": self.manifest(
                        entry(),
                        entry(
                            sha256=ABSENT_SHA,
                            uri=f"artifact:evidence/o__r/{ABSENT_SHA}",
                            name=UNTRACKED_NAME,
                        ),
                    ),
                    "manifests/artifacts/b.manifest.json": self.manifest(
                        entry(name=UNTRACKED_NAME)
                    ),
                    NAME: NEAR_MISS,
                    "elsewhere/copy.log": PAYLOAD,
                }
            ).problems
        hashed_paths = [call.args[0] for call in hashed.call_args_list]
        self.assertEqual(
            sorted(p.relative_to(self.root).as_posix() for p in hashed_paths),
            ["elsewhere/copy.log", NAME],
        )
        self.assertEqual(
            problems,
            [
                f"manifests/artifacts/a.manifest.json: entries[0]: bytes are committed at {NAME} "
                "as well as stored",
                f"manifests/artifacts/a.manifest.json: entries[0]: {ELSEWHERE_MATCH}",
                f"manifests/artifacts/b.manifest.json: entries[0]: {ELSEWHERE_MATCH}",
            ],
        )

    def test_each_check_rereads_candidates(self):
        self.assertEqual(
            self.commit(
                {
                    "manifests/artifacts/x.manifest.json": self.manifest(entry()),
                    "elsewhere/copy.log": PAYLOAD,
                }
            ).problems,
            ["manifests/artifacts/x.manifest.json: entries[0]: " + ELSEWHERE_MATCH],
        )
        (self.root / "elsewhere/copy.log").write_bytes(NEAR_MISS)
        self.assertEqual(checker.check(self.root).problems, [])

    def test_no_manifests_is_clean(self):
        result = self.commit({"README.md": "x"})
        self.assertEqual(result.problems, [])
        self.assertEqual(result.manifests_checked, 0)

    def test_cli_lists_index_once_and_counts_failing_manifests(self):
        self.stage({"README.md": "x"})
        self.assertEqual(self.cli(), (["0 stored-evidence manifest(s) checked"], 0, 1))
        self.stage({"manifests/artifacts/good.manifest.json": self.manifest(entry())})
        self.assertEqual(self.cli(), (["1 stored-evidence manifest(s) checked"], 0, 1))
        bad = "manifests/artifacts/bad.manifest.json"
        self.stage({bad: self.manifest(entry(size=0))})
        self.assertEqual(
            self.cli(),
            (
                [
                    "2 stored-evidence manifest(s) checked",
                    f"{bad}: entries[0]: size must be a positive integer",
                ],
                1,
                1,
            ),
        )


if __name__ == "__main__":
    unittest.main()
