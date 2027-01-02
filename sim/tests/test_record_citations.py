#!/usr/bin/env python3
"""Unit tests for the characterization-report coverage checker. No PDK required.

    python3 -m unittest discover -s sim/tests -v

Covers `sim/check_record_citations.py` (issue #142), the lint step that fails
the build when `measurements/characterization.md` -- this block's single
aggregated T1 characterization report -- does not cite a tracked evidence
record.

The load-bearing test here is `test_catches_the_real_142_omission`: it
reconstructs the exact stale prose the report actually carried for eleven
days (a Monte Carlo record that had landed, described by the report as not
existing) and asserts the checker rejects it. A guard that cannot fail on
the defect that motivated it is not a guard.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

SIM_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = SIM_DIR.parent
sys.path.insert(0, str(SIM_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import check_record_citations as crc  # noqa: E402
from _harness_fixtures import init_git_repo, run_cli  # noqa: E402

#: The record issue #142 found missing from the rollup.
MISMATCH_RECORD = "sim/cml-driver-mismatch/records/20260815-044555-9e8a33a.md"
EYE_RECORD = "sim/cml-driver-eye/records/20260810-041436-a2c358b.md"

#: Tracked Markdown that is not an evidence record: its `records/` directory
#: sits one level deeper under the bench than the documented layout.
DEEP_NOTE = "sim/cml-driver-eye/notes/records/reference-notes.md"

#: Tracked Markdown one level *under* a real `records/` directory.
NESTED_FILE = "sim/cml-driver-eye/records/archive/20260810-041436-a2c358b.md"

#: Verbatim from `measurements/characterization.md` §3 item 3 as it stood at
#: `88e758f` -- the text that denied the record above existed. Reproduced here
#: (rather than read out of git history) so the test does not depend on the
#: checkout depth CI happens to use.
STALE_ITEM_3 = """
3. **Monte Carlo evidence.** No record in `sim/` today carries a
   **Statistical convention** field with a seed, sample count, and a
   deterministic negative control -- every record in §1 is a corner-matrix
   claim (`Statistical convention: N/A`), not a distribution claim. This is
   tracked separately by **issue #23**, the sibling Monte Carlo issue in
   this same Epic #17 phase, and has not landed as of this document.
"""


class CitationParsingTests(unittest.TestCase):
    def test_recognises_every_citation_form_the_report_uses(self) -> None:
        text = (
            f"a markdown link [`{EYE_RECORD}`](../{EYE_RECORD}) and\n"
            f"an inline code span `{MISMATCH_RECORD}` and\n"
            f"bare prose {MISMATCH_RECORD} on its own.\n"
        )
        self.assertEqual(crc.cited_records(text), {EYE_RECORD, MISMATCH_RECORD})

    def test_link_punctuation_is_not_swallowed_into_the_path(self) -> None:
        cited = crc.cited_records(f"see [the record](../{EYE_RECORD}).")
        self.assertEqual(cited, {EYE_RECORD})

    def test_a_glob_in_prose_is_not_a_citation(self) -> None:
        """`sim/*/records/*.md` names the shape, not a file."""
        self.assertEqual(crc.cited_records("every `sim/*/records/*.md` is"), set())

    def test_a_deeper_path_is_not_a_record_citation(self) -> None:
        cited = crc.cited_records("sim/cml-driver-eye/corners/x/records/y.md")
        self.assertEqual(cited, set())

    def test_a_longer_path_does_not_cite_the_record(self) -> None:
        """The regression issue #2124 exists for.

        The match used to end at `.md` whatever came next, so a path that
        only starts with a record's was read as the record.
        """
        forms = ("[the record](../{})", "`{}`", "bare prose {} on its own")
        for suffix in (".bak", "x", "-old", "/notes", "~", ".md5", "_v2", "/", "%20"):
            for form in forms:
                text = form.format(EYE_RECORD + suffix)
                with self.subTest(text=text):
                    self.assertEqual(crc.cited_records(text), set())

    def test_what_follows_a_path_ends_the_citation(self) -> None:
        """Syntax and punctuation after `.md` are not part of the filename."""
        tails = (
            "",
            "\n",
            ".",
            "...",
            ". Next sentence.",
            ", which",
            "; see",
            ": 63 points",
            "!",
            "?",
            "…",
            "—the full grid",
            "–",
            "#results",
            "#L12-L20",
            "#appendix.md",
            "?plain=1",
            "?plain=1#L12",
            "?diff=notes.md",
            ":12",
            ":12:3",
            "|",
            " | pass |",
            "</code>",
            ">",
            "**",
            "'s",
            '"',
            ").",
            "].",
            ".)",
        )
        for tail in tails:
            with self.subTest(tail=tail):
                self.assertEqual(crc.cited_records(EYE_RECORD + tail), {EYE_RECORD})

    def test_adjacent_paths_are_told_apart(self) -> None:
        """A separator with no space around it still ends the path before it."""
        for separator in ("|", ",", ";", "—", "<br>"):
            with self.subTest(separator=separator):
                text = f"|{EYE_RECORD}{separator}{MISMATCH_RECORD}|"
                self.assertEqual(
                    crc.cited_records(text), {EYE_RECORD, MISMATCH_RECORD}
                )
                text = f"|{EYE_RECORD}{separator}notes.md|"
                self.assertEqual(crc.cited_records(text), {EYE_RECORD})

    def test_a_link_label_counts_independently_of_its_target(self) -> None:
        """Presence is judged per mention, not per link."""
        cited = crc.cited_records(f"[`{EYE_RECORD}`](../{EYE_RECORD}.bak)")
        self.assertEqual(cited, {EYE_RECORD})


class CoverageCheckTests(unittest.TestCase):
    def _seed_repo(self, records: list[str], report_body: str) -> Path:
        """A throwaway git repo with `records` committed and a report."""
        root, git = init_git_repo(self)
        for record in records:
            path = root / record
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"# Record for {record}\n", encoding="utf-8")

        report = root / crc.REPORT
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(report_body, encoding="utf-8")

        git("add", "-A")
        git("commit", "--quiet", "-m", "fixture")
        return root

    def test_passes_when_every_record_is_cited(self) -> None:
        body = f"cites [one](../{EYE_RECORD}) and [two](../{MISMATCH_RECORD}).\n"
        root = self._seed_repo([EYE_RECORD, MISMATCH_RECORD], body)
        records, uncited, dangling = crc.check(root)
        self.assertEqual(len(records), 2)
        self.assertEqual(uncited, [])
        self.assertEqual(dangling, [])

    def test_catches_the_real_142_omission(self) -> None:
        """The regression this checker exists for.

        A report that cites the eye record, omits the Monte Carlo record,
        and asserts in prose that no such record exists -- exactly the state
        `measurements/characterization.md` was in at `88e758f`.
        """
        body = f"§1 cites [the eye record](../{EYE_RECORD}).\n{STALE_ITEM_3}"
        root = self._seed_repo([EYE_RECORD, MISMATCH_RECORD], body)
        _, uncited, _ = crc.check(root)
        self.assertEqual(uncited, [MISMATCH_RECORD])

    def test_untracked_record_does_not_gate_the_build(self) -> None:
        """A record minted by a dirty-tree run is not yet evidence."""
        body = f"cites [one](../{EYE_RECORD}).\n"
        root = self._seed_repo([EYE_RECORD], body)
        scratch = root / MISMATCH_RECORD
        scratch.parent.mkdir(parents=True, exist_ok=True)
        scratch.write_text("# uncommitted scratch record\n", encoding="utf-8")
        records, uncited, dangling = crc.check(root)
        self.assertEqual(records, [EYE_RECORD])
        self.assertEqual(uncited, [])
        self.assertEqual(dangling, [])

    def test_cited_untracked_file_is_a_dangling_citation(self) -> None:
        """The regression issue #1983 exists for.

        A record on disk that Git does not track satisfies the link on this
        machine only: the commit carries the report and not the record. The
        link has to resolve in the inventory coverage is computed from.
        """
        body = f"cites [one](../{EYE_RECORD}) and [two](../{MISMATCH_RECORD}).\n"
        root = self._seed_repo([EYE_RECORD], body)
        scratch = root / MISMATCH_RECORD
        scratch.parent.mkdir(parents=True, exist_ok=True)
        scratch.write_text("# cited, never staged\n", encoding="utf-8")
        records, uncited, dangling = crc.check(root)
        self.assertEqual(records, [EYE_RECORD])
        self.assertEqual(uncited, [])
        self.assertEqual(dangling, [MISMATCH_RECORD])

    def test_cited_record_deleted_from_disk_is_a_dangling_citation(self) -> None:
        """Tracked is not enough either: a locally deleted file stays indexed."""
        body = f"cites [one](../{EYE_RECORD}) and [two](../{MISMATCH_RECORD}).\n"
        root = self._seed_repo([EYE_RECORD, MISMATCH_RECORD], body)
        (root / MISMATCH_RECORD).unlink()
        records, uncited, dangling = crc.check(root)
        self.assertEqual(records, [EYE_RECORD, MISMATCH_RECORD])
        self.assertEqual(uncited, [])
        self.assertEqual(dangling, [MISMATCH_RECORD])

    def test_empty_inventory_does_not_hide_dangling_citations(self) -> None:
        """Zero tracked records is a pass only when nothing is cited.

        With no records every citation dangles, and the CLI used to return
        success before it looked. The cited file is on disk here, so nothing
        but the inventory can reject it.
        """
        empty = "no tracked evidence records under sim/*/records/\n"
        cases = (
            ("nothing cited", "cites nothing.\n", 0),
            ("a cited scratch file", f"cites [one](../{EYE_RECORD}).\n", 1),
        )
        for label, body, expected in cases:
            root = self._seed_repo([], body)
            scratch = root / EYE_RECORD
            scratch.parent.mkdir(parents=True, exist_ok=True)
            scratch.write_text("# never staged\n", encoding="utf-8")
            for argv in ([], ["--list"]):
                with self.subTest(label, argv=argv), mock.patch.object(
                    crc, "REPO_ROOT", root
                ):
                    code, out = run_cli(crc.main, argv)
                    self.assertEqual(code, expected, out)
                    if expected == 0:
                        self.assertEqual(out, empty)
                        continue
                    self.assertIn(f"untracked or missing on disk: {EYE_RECORD}", out)
                    self.assertIn("1 dangling citation(s) across 0 tracked", out)
                    self.assertNotIn(empty, out)

    def test_note_in_a_deeper_records_dir_is_not_a_record(self) -> None:
        """The regression issue #879 exists for.

        Git's plain pathspec lets a ``*`` span a directory separator, so
        ``sim/*/records/*.md`` also selected a bench's reference note. The
        citation parser accepts only the flat shape, so even a report naming
        the note was told to cite it -- a failure no edit to the report could
        clear, and one the format lint never raised, its inventory holding
        only the real record.
        """
        body = f"cites [one](../{EYE_RECORD}) and [the note](../{DEEP_NOTE}).\n"
        root = self._seed_repo([EYE_RECORD, DEEP_NOTE], body)
        records, uncited, dangling = crc.check(root)
        self.assertEqual(records, [EYE_RECORD])
        self.assertEqual(uncited, [])
        self.assertEqual(dangling, [])

    def test_file_in_a_nested_records_subdir_is_not_a_record(self) -> None:
        """The trailing ``*`` spans separators too.

        A file under ``records/<dir>/`` breaks the flat layout the format
        lint reports; it is not a record this check demands a citation for.
        """
        body = f"cites [one](../{EYE_RECORD}).\n"
        root = self._seed_repo([EYE_RECORD, NESTED_FILE], body)
        records, uncited, _ = crc.check(root)
        self.assertEqual(records, [EYE_RECORD])
        self.assertEqual(uncited, [])

    def test_flags_a_citation_that_resolves_to_nothing(self) -> None:
        """A typo'd link renders fine; only a reader who clicks finds out."""
        typo = "sim/cml-driver-eye/records/20260810-041436-typo000.md"
        body = f"cites [one](../{EYE_RECORD}) and [a typo](../{typo}).\n"
        root = self._seed_repo([EYE_RECORD], body)
        _, uncited, dangling = crc.check(root)
        self.assertEqual(uncited, [])
        self.assertEqual(dangling, [typo])

    def test_link_to_a_backup_of_a_record_leaves_it_uncited(self) -> None:
        """Issue #2124 through the inventory, as lint step 7 runs it.

        The only mention of the Monte Carlo record points at a backup that
        does not exist. The lookup added for #1983 could not catch this: the
        matcher had already trimmed the path back to the record's own.
        """
        body = f"cites [one](../{EYE_RECORD}) and [two](../{MISMATCH_RECORD}.bak).\n"
        root = self._seed_repo([EYE_RECORD, MISMATCH_RECORD], body)
        records, uncited, dangling = crc.check(root)
        self.assertEqual(records, [EYE_RECORD, MISMATCH_RECORD])
        self.assertEqual(uncited, [MISMATCH_RECORD])
        self.assertEqual(dangling, [])
        for argv in ([], ["--list"]):
            with self.subTest(argv=argv), mock.patch.object(crc, "REPO_ROOT", root):
                code, out = run_cli(crc.main, argv)
                self.assertEqual(code, 1, out)
                self.assertIn(f"not cited by {crc.REPORT}: {MISMATCH_RECORD}", out)
                self.assertIn("1 uncited record(s), 0 dangling citation(s)", out)

    def test_missing_report_is_an_error_not_a_silent_pass(self) -> None:
        root = self._seed_repo([EYE_RECORD], "placeholder\n")
        (root / crc.REPORT).unlink()
        with self.assertRaises(FileNotFoundError):
            crc.check(root)


class ExitCodeTests(unittest.TestCase):
    def _run(self, argv: list[str]) -> tuple[int, str]:
        return run_cli(crc.main, argv)

    def test_this_repo_currently_passes(self) -> None:
        """The live invariant, against the real tree."""
        code, out = self._run([])
        self.assertEqual(code, 0, out)
        self.assertIn("PASS", out)

    def test_list_names_every_tracked_record(self) -> None:
        code, out = self._run(["--list"])
        self.assertEqual(code, 0, out)
        for record in crc.tracked_files(REPO_ROOT, crc.RECORD_GLOB):
            self.assertIn(record, out)


if __name__ == "__main__":
    unittest.main()
