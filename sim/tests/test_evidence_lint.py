#!/usr/bin/env python3
"""Unit tests for the evidence-record format checker. No PDK required.

    python3 -m unittest discover -s sim/tests -v

Ported from `2AMLogic/gf180-bandgap`'s `sim/tests/test_evidence_lint.py`
(issue #8): this file exercises the checks that are unchanged from that
source harness (required fields, filename/Record-ID agreement, snapshot/
corner-log presence, Supersedes validation, orphan detection, the
partial-corner-set-vs-predecessor rule, and the append-only git check). The
rate-axis-specific checks this repo adds (`_check_operating_point`,
`_parse_corner_id`'s trailing `<rate>` field) are unit-tested separately in
`test_harness.py` by `OperatingPointCheckTests` and `EvidenceLintCornerIdTests`.
The `valid_record()` fixture here stays a DC/op-point record (no rate token
on its corner logs). The record-level cases that need a rate-bearing log (the
one parse of a log name behind both the grammar check and the rate
cross-check) pass rate-bearing overrides.
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import random
import shutil
import subprocess
import sys
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

SIM_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = SIM_DIR.parent
sys.path.insert(0, str(SIM_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from _harness_fixtures import init_git_repo, make_temp_dir, run_cli  # noqa: E402
from harness import evidence_lint  # noqa: E402

RECORD_ID = "20260731-112754-861c7a8"
OLDER_ID = "20260731-030932-8fb0ea6"

#: Every DC/op-point corner-id shape the grammar accepts -- unchanged from
#: gf180-bandgap (this repo's rate-bearing extension is tested separately).
CORPUS_CORNER_IDS = (
    "tt_27c_3.30v",              # sim/README.md's worked example
    "ss_-40c_2.97v",
    "ff_125c_3.63v",
    "fs_27c_2.97v",
    "sf_-40c_3.63v",
    "bjt_ff_-40c_2.97v",         # device-family prefix in the process field
    "res_ss_125c_3.63v",
    "typical_-40c_nosupply",     # device testbench: no supply rail to sweep
    "bjt_typical_125c_nosupply",
    "res_typical_27c_nosupply",
    "bjt_ff_-10c_nosupply",      # non-CLAUDE.md temperature point
    "bjt_typical_90c_nosupply",
    "res_typical_27c_nwell2p97v",  # node-qualified rail, 'p' decimal point
    "res_typical_27c_nwell3p63v",
)


def valid_record(record_id: str = RECORD_ID, **overrides: str) -> str:
    """A minimal DC/op-point record carrying all nine required fields."""
    fields = {
        "Record ID": record_id,
        "Claim": "`spec/tmds-tx.md#dr-0002` -- placeholder claim",
        "Netlist provenance": "schematic (`design/smoke-cml-pair.sch`)",
        "Corner matrix run": "tt/27C/3.30V only; see Statistical convention",
        "Statistical convention": "N/A (corner-matrix claim)",
        "Result": "**Overall: PASS** (placeholder)",
        "Links": "Raw logs: `sim/x/corners/%s/`" % record_id,
        "Timestamp / author": "2026-07-31T11:27:54Z, agent-builder",
        "Supersedes": "(none -- first record for this claim)",
    }
    fields.update(overrides)
    lines = [f"# Record {record_id}", ""]
    for name, value in fields.items():
        if value is None:
            continue
        lines.append(f"- **{name}**: {value}".rstrip())
    lines += ["", "## Environment", "", "- ngspice: ngspice-46", ""]
    return "\n".join(lines)


def write_experiment(
    root: Path,
    slug: str = "output-voltage-tc",
    record_id: str = RECORD_ID,
    text: str | None = None,
    logs: tuple = ("tt_27c_3.30v.log",),
    snapshot: bool = True,
) -> list:
    """Materialise one experiment on disk; return its repo-relative paths."""
    paths = []
    record = root / "sim" / slug / "records" / f"{record_id}.md"
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(text if text is not None else valid_record(record_id))
    paths.append(f"sim/{slug}/records/{record_id}.md")
    if snapshot:
        spice = root / "sim" / slug / "netlist-snapshots" / f"{record_id}.spice"
        spice.parent.mkdir(parents=True, exist_ok=True)
        spice.write_text("* netlist\n")
        paths.append(f"sim/{slug}/netlist-snapshots/{record_id}.spice")
    for name in logs:
        log = root / "sim" / slug / "corners" / record_id / name
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text("* log\n")
        paths.append(f"sim/{slug}/corners/{record_id}/{name}")
    return paths


def _record_id_of(rel: str) -> str | None:
    """The record id when ``rel`` is a ``records/<record-id>.md``, else ``None``."""
    match = evidence_lint.EVIDENCE_PATH_RE.match(rel)
    if match and match.group("kind") == evidence_lint.RECORDS_DIR:
        return match.group("rest")[: -len(evidence_lint.RECORD_SUFFIX)]
    return None


def _manifest_path_of(rel: str) -> str | None:
    """``rel`` when it is a stored-evidence manifest, else ``None``."""
    return rel if evidence_lint.MANIFEST_PATH_RE.match(rel) else None


@contextlib.contextmanager
def _count_reads(root: Path, key_of):
    """Tally ``Path.read_text`` calls under ``root`` by the key ``key_of``
    gives each path (``None``: not counted), whether or not the read succeeds."""
    root = root.absolute()
    counts: dict = {}
    read_text = Path.read_text

    def counting_read_text(self: Path, *args, **kwargs):
        try:
            # Count the path passed to read_text, even if it is a symlink
            # to a file whose name would not match the evidence layout.
            rel = self.absolute().relative_to(root).as_posix()
        except ValueError:
            pass
        else:
            key = key_of(rel)
            if key is not None:
                counts[key] = counts.get(key, 0) + 1
        return read_text(self, *args, **kwargs)

    with mock.patch.object(Path, "read_text", counting_read_text):
        yield counts


@contextlib.contextmanager
def count_record_reads(root: Path):
    """Tally how often the lint reads each ``records/<record-id>.md``.

    Wraps ``Path.read_text`` for the duration of the ``with`` block and
    yields a ``record-id -> read count`` mapping, complete once the block
    exits. Only files under ``root`` that the lint itself treats as a record
    are counted, whether or not the read succeeds.
    """
    with _count_reads(root, _record_id_of) as counts:
        yield counts


@contextlib.contextmanager
def count_manifest_reads(root: Path):
    """The same tally for each stored-evidence manifest the lint reads.

    Yields a ``manifests/artifacts/<name>.manifest.json -> read count``
    mapping. Nest it inside ``count_record_reads`` to watch both kinds at
    once.
    """
    with _count_reads(root, _manifest_path_of) as counts:
        yield counts


@contextlib.contextmanager
def outside_git():
    """Hold the lint to its filesystem walk wherever TMPDIR sits: git cannot
    start, and no directory above the fixture counts as a checkout."""
    with (
        mock.patch.object(subprocess, "Popen", side_effect=FileNotFoundError("git")),
        mock.patch.object(evidence_lint, "_in_git_checkout", return_value=False),
    ):
        yield


@contextlib.contextmanager
def count_record_id_scans():
    """Track Supersedes scans separately from filename checks."""
    with mock.patch.object(
        evidence_lint, "RECORD_ID_RE", wraps=evidence_lint.RECORD_ID_RE
    ) as record_id_re:
        yield record_id_re.findall


@contextlib.contextmanager
def count_rate_suffix_inspections():
    """Tally how often the lint weighs a corner id's last field as a ``<rate>``.

    Wraps ``evidence_lint._RATE_RE.fullmatch`` for the duration of the ``with``
    block and yields the wrapped ``fullmatch``: its ``call_count`` is complete
    once the block exits.
    """
    with mock.patch.object(
        evidence_lint, "_RATE_RE", wraps=evidence_lint._RATE_RE
    ) as rate_re:
        yield rate_re.fullmatch


@contextlib.contextmanager
def count_experiment_builds():
    """Tally how often the lint builds an ``Experiment`` bucket.

    Wraps ``evidence_lint.Experiment`` for the duration of the ``with``
    block and yields the wrapped class: its ``call_count`` is complete
    once the block exits.
    """
    with mock.patch.object(
        evidence_lint, "Experiment", wraps=evidence_lint.Experiment
    ) as experiment:
        yield experiment


@contextlib.contextmanager
def count_field_builds():
    """Tally how often the lint builds a ``RecordField``.

    Wraps ``evidence_lint.RecordField`` for the duration of the ``with``
    block and yields the wrapped class: its ``call_count`` is complete
    once the block exits.
    """
    with mock.patch.object(
        evidence_lint, "RecordField", wraps=evidence_lint.RecordField
    ) as record_field:
        yield record_field


@contextlib.contextmanager
def count_log_suffix_checks(experiment: evidence_lint.Experiment):
    """Tally how often the lint weighs a committed corner file's basename
    against the log suffix.

    Swaps every basename in ``experiment.corner_files`` -- the listing
    ``collect_experiments`` built, sidecars included -- for a stand-in whose
    ``endswith`` counts the call and answers like the real name, and yields
    a ``record-id -> [basename]`` mapping with one entry per check, complete
    once the block exits. The listing is restored on exit.
    """
    checks: dict = {}
    corner_files = experiment.corner_files
    listing = {record_id: list(names) for record_id, names in corner_files.items()}

    class Counting(str):
        def __new__(cls, name: str, record_id: str):
            self = super().__new__(cls, name)
            self.record_id = record_id
            return self

        def endswith(self, suffix, *args):
            checks.setdefault(self.record_id, []).append(str(self))
            return str.endswith(self, suffix, *args)

    for record_id, names in listing.items():
        corner_files[record_id] = [Counting(name, record_id) for name in names]
    try:
        yield checks
    finally:
        corner_files.clear()
        corner_files.update(listing)


@contextlib.contextmanager
def count_git_calls():
    """Tally every git invocation the lint makes.

    Wraps ``evidence_lint._git`` for the duration of the ``with`` block and
    yields the wrapped function: its ``call_args_list`` is complete once the
    block exits.
    """
    with mock.patch.object(evidence_lint, "_git", wraps=evidence_lint._git) as git:
        yield git


def git_argv(git) -> list:
    """The argv of each call the wrapped ``git`` recorded, without ``root``."""
    return [call.args[1:] for call in git.call_args_list]


class CornerIdGrammarTests(unittest.TestCase):
    def test_every_corner_id_in_the_committed_corpus_parses(self):
        for corner_id in CORPUS_CORNER_IDS:
            with self.subTest(corner_id=corner_id):
                self.assertIsNone(evidence_lint._parse_corner_id(corner_id)[0])

    def test_missing_fields_are_rejected(self):
        self.assertIsNotNone(evidence_lint._parse_corner_id("tt_27c")[0])
        self.assertIsNotNone(evidence_lint._parse_corner_id("tt")[0])

    def test_temperature_field_must_carry_its_c_suffix(self):
        self.assertIsNotNone(evidence_lint._parse_corner_id("tt_27_3.30v")[0])
        self.assertIsNotNone(evidence_lint._parse_corner_id("tt_hot_3.30v")[0])

    def test_supply_field_must_be_a_voltage_or_nosupply(self):
        self.assertIsNotNone(evidence_lint._parse_corner_id("tt_27c_3.30")[0])
        self.assertIsNotNone(evidence_lint._parse_corner_id("tt_27c_nominal")[0])
        self.assertIsNone(evidence_lint._parse_corner_id("tt_27c_3v")[0])

    def test_process_field_must_be_lowercase_tokens(self):
        self.assertIsNotNone(evidence_lint._parse_corner_id("TT_27c_3.30v")[0])
        self.assertIsNotNone(evidence_lint._parse_corner_id("bjt__ff_27c_3.30v")[0])


class RecordIdTests(unittest.TestCase):
    def test_the_ratified_shape_is_accepted(self):
        self.assertIsNone(evidence_lint.validate_record_id(RECORD_ID))

    def test_a_malformed_id_is_rejected(self):
        for bad in (
            "2026731-112754-861c7a8",
            "20260731-112754",
            "20260731-112754-ZZZ",
            RECORD_ID + ".md",
            RECORD_ID + "\n",
        ):
            with self.subTest(record_id=bad):
                self.assertIsNotNone(evidence_lint.validate_record_id(bad))

    def test_an_impossible_timestamp_is_rejected(self):
        self.assertIsNotNone(evidence_lint.validate_record_id("20261340-112754-861c7a8"))


class FieldParsingTests(unittest.TestCase):
    def test_indented_lines_continue_the_field_above(self):
        text = "\n".join([
            "- **Corner matrix run**:",
            "  - Process: tt, ss, ff",
            "  - Temperature: -40 C, 27 C, 125 C",
            "",
            "## Environment",
            "",
            "- ngspice: ngspice-46",
        ])
        fields, duplicates = evidence_lint.parse_fields(text)
        self.assertEqual(duplicates, [])
        self.assertIn("Process: tt, ss, ff", fields["Corner matrix run"].value)
        self.assertNotIn("ngspice", fields["Corner matrix run"].value)

    def test_a_field_with_only_a_colon_and_no_body_is_empty(self):
        fields, _ = evidence_lint.parse_fields("- **Claim**:\n\n## Environment\n")
        self.assertEqual(fields["Claim"].value, "")

    def test_nested_bold_bullets_are_not_top_level_fields(self):
        fields, _ = evidence_lint.parse_fields(
            "- **Result**: see table\n  - **Overall: PASS**\n"
        )
        self.assertEqual(list(fields), ["Result"])

    def test_a_field_value_is_its_stripped_lines_joined_without_blanks(self):
        """A field's value is its inline text and each indented continuation
        line, stripped and joined with newlines: a bare header's empty inline
        text and a blank line inside the block are both dropped, and a
        top-level line ends the block."""
        text = "\n".join([
            "- **Links**:  ",
            "  - Raw logs: `sim/x/corners/<id>/`  ",
            "",
            "    deeper",
            "## Environment",
        ])
        fields, _ = evidence_lint.parse_fields(text)
        links = fields["Links"]
        self.assertEqual(
            (links.name, links.line, links.value),
            ("Links", 1, "- Raw logs: `sim/x/corners/<id>/`\ndeeper"),
        )

    def test_a_field_block_keeps_its_header_line_and_its_blank_lines(self):
        """``field_blocks`` is the boundary scan under ``parse_fields``: a
        field's block is the line its header is on and its lines, stripped,
        the inline text first -- a blank or whitespace-only line kept as
        ``""`` where it fell -- up to the next top-level line. A line outside
        every field is in no block, however it is indented."""
        text = "\n".join([
            "# Record",
            "",
            "- **Record ID**: first  ",
            "- **Result**:",
            "",
            "  | corner-id | vout | pass/fail |",
            "  |---|---|---|",
            "   ",
            "  Spread across the grid:",
            "",
            "## A note",
            "",
            "  | corner-id | vout | pass/fail |",
            "- **Links**: see logs",
        ])
        blocks, duplicates = evidence_lint.field_blocks(text)
        self.assertEqual(duplicates, [])
        self.assertEqual(list(blocks), ["Record ID", "Result", "Links"])
        self.assertEqual(blocks["Record ID"], (3, ["first"]))
        self.assertEqual(
            blocks["Result"],
            (
                4,
                [
                    "",
                    "",
                    "| corner-id | vout | pass/fail |",
                    "|---|---|---|",
                    "",
                    "Spread across the grid:",
                    "",
                ],
            ),
        )
        self.assertEqual(blocks["Links"], (14, ["see logs"]))
        fields, _ = evidence_lint.parse_fields(text)
        self.assertEqual(
            (fields["Result"].line, fields["Result"].value),
            (4, "| corner-id | vout | pass/fail |\n|---|---|---|\nSpread across the grid:"),
        )

    def test_a_repeated_field_has_no_block_of_its_own(self):
        """Each repeat is reported, in order, and its lines join no block:
        the first occurrence keeps its header line and its own lines."""
        text = "\n".join([
            "- **Claim**: first claim",
            "  - first continuation",
            "- **Claim**: second claim",
            "  - second continuation",
            "- **Links**: see logs",
            "- **Claim**: third claim",
            "- **Links**: again",
            "  - third continuation",
        ])
        blocks, duplicates = evidence_lint.field_blocks(text)
        self.assertEqual(duplicates, ["Claim", "Claim", "Links"])
        self.assertEqual(
            blocks,
            {
                "Claim": (1, ["first claim", "- first continuation"]),
                "Links": (5, ["see logs"]),
            },
        )

    def test_a_field_carries_its_name_line_and_value_only(self):
        """The raw inline text and continuation lines stay in the parser: a
        returned field is its name, its header line and the value assembled
        from them, nothing else."""
        self.assertEqual(
            [f.name for f in dataclasses.fields(evidence_lint.RecordField)],
            ["name", "line", "value"],
        )

    def test_a_repeated_field_keeps_the_first_occurrence_value_and_line(self):
        """A repeat brings its own continuation lines, and none of them
        reach the first occurrence: it keeps its value and line, a field
        after the repeat is read on its own, and the repeat is reported."""
        text = "\n".join([
            "- **Record ID**: first",
            "- **Claim**: first claim",
            "  - first continuation",
            "- **Claim**: second claim",
            "  - second continuation",
            "## Result",
            "  - not a continuation",
            "- **Links**: see logs",
        ])
        fields, duplicates = evidence_lint.parse_fields(text)
        self.assertEqual(duplicates, ["Claim"])
        self.assertEqual(list(fields), ["Record ID", "Claim", "Links"])
        self.assertEqual(
            (fields["Claim"].name, fields["Claim"].line, fields["Claim"].value),
            ("Claim", 2, "first claim\n- first continuation"),
        )
        self.assertEqual((fields["Links"].line, fields["Links"].value), (8, "see logs"))


class RecordCheckTests(unittest.TestCase):
    def setUp(self):
        self.root = make_temp_dir(self)

    def check(self, paths, root: Path | None = None) -> list:
        experiments = evidence_lint.collect_experiments(paths)
        problems = evidence_lint.check_experiments(
            self.root if root is None else root, experiments
        )
        return [str(p) for p in problems]

    def test_a_well_formed_record_passes(self):
        paths = write_experiment(self.root)
        self.assertEqual(self.check(paths), [])

    def test_every_required_field_is_enforced(self):
        for name in evidence_lint.REQUIRED_FIELDS:
            with self.subTest(field=name):
                root = make_temp_dir(self)
                paths = write_experiment(root, text=valid_record(**{name: None}))
                problems = self.check(paths, root)
                self.assertTrue(
                    any(f"missing required field **{name}**" in p for p in problems),
                    problems,
                )

    def test_an_empty_field_is_as_bad_as_a_missing_one(self):
        paths = write_experiment(self.root, text=valid_record(Claim=""))
        self.assertTrue(
            any("**Claim** is empty" in p for p in self.check(paths)), self.check(paths)
        )

    def test_record_id_must_match_the_filename(self):
        paths = write_experiment(self.root, text=valid_record(**{"Record ID": OLDER_ID}))
        problems = self.check(paths)
        self.assertTrue(any("but the filename says" in p for p in problems), problems)

    def test_a_repeated_field_is_reported_and_lends_nothing_to_the_first(self):
        """A repeated field brings its own indented continuation, and none of
        it reaches the first occurrence: the checks read the first value --
        a repeat naming another record is not a Record-ID mismatch -- and the
        repeat is reported, once, as a duplicate."""
        paths = write_experiment(
            self.root,
            text=valid_record().replace(
                f"- **Record ID**: {RECORD_ID}\n",
                f"- **Record ID**: {RECORD_ID}\n"
                f"- **Record ID**: {OLDER_ID}\n"
                "  - the repeat's own continuation\n",
            ),
        )
        self.assertEqual(self.check(paths), [
            f"sim/output-voltage-tc/records/{RECORD_ID}.md: "
            "field **Record ID** appears more than once"
        ])

    def test_a_repeat_does_not_fill_an_empty_first_occurrence(self):
        """An empty first occurrence stays empty, and is reported at its own
        line, however much text a repeat of the field carries."""
        paths = write_experiment(
            self.root,
            text=valid_record(Claim="").replace(
                "- **Claim**:\n",
                "- **Claim**:\n- **Claim**: the repeat, not empty\n  - continuation\n",
            ),
        )
        self.assertEqual(self.check(paths), [
            f"sim/output-voltage-tc/records/{RECORD_ID}.md: "
            "field **Claim** appears more than once",
            f"sim/output-voltage-tc/records/{RECORD_ID}.md: "
            "required field **Claim** is empty (line 4)",
        ])

    def test_a_malformed_filename_is_reported(self):
        paths = write_experiment(self.root, record_id="not-a-record-id")
        problems = self.check(paths)
        self.assertTrue(any("record id" in p for p in problems), problems)

    def test_a_missing_netlist_snapshot_is_reported(self):
        paths = write_experiment(self.root, snapshot=False)
        problems = self.check(paths)
        self.assertTrue(any("no frozen netlist" in p for p in problems), problems)

    def test_a_missing_corners_directory_is_reported(self):
        paths = write_experiment(self.root, logs=())
        problems = self.check(paths)
        self.assertTrue(any("no raw per-corner logs" in p for p in problems), problems)

    def test_an_unparseable_corner_log_is_reported(self):
        paths = write_experiment(self.root, logs=("tt_27c_3.30v.log", "run2.log"))
        problems = self.check(paths)
        self.assertTrue(any("does not parse" in p for p in problems), problems)
        self.assertTrue(any("run2" in p for p in problems), problems)

    def test_a_malformed_rate_bearing_log_lends_no_rate(self):
        """A log name that fails the grammar is reported for that alone: its
        trailing rate is not collected, so a record holding that name and a
        DC log is not also held to declare an Operating point."""
        paths = write_experiment(
            self.root, logs=("tt_27c_nominal_742p5mbps.log", "tt_27c_3.30v.log")
        )
        problems = self.check(paths)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("tt_27c_nominal_742p5mbps.log", problems[0])
        self.assertIn("supply field 'nominal'", problems[0])

    def test_committed_log_rates_are_cross_checked_against_the_operating_point(self):
        paths = write_experiment(
            self.root,
            text=valid_record(
                **{
                    "Operating point": "742.5 Mbps/lane (target (720p60))",
                    "Transient settings": "tstep=2e-12s tstop=2e-08s",
                }
            ),
            logs=("tt_27c_3.30v_742p5mbps.log", "ss_-40c_2.97v_270mbps.log"),
        )
        problems = self.check(paths)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn(
            "declares [742.5] Mbps/lane but corner logs carry rate(s) [270.0, 742.5]",
            problems[0],
        )

    def test_untagged_committed_log_cannot_support_a_declared_rate(self):
        paths = write_experiment(
            self.root,
            text=valid_record(**{"Operating point": "742.5 Mbps/lane"}),
            logs=("tt_27c_3.30v.log",),
        )
        problems = self.check(paths)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn(
            "declares [742.5] Mbps/lane but corner logs carry rate(s) []", problems[0]
        )

    def test_untagged_log_with_only_a_solver_method_passes(self):
        paths = write_experiment(
            self.root,
            text=valid_record(**{"Transient settings": "method=gear"}),
            logs=("tt_27c_3.30v.log",),
        )
        self.assertEqual(self.check(paths), [])

    def test_transient_settings_naming_the_integration_method_pass(self):
        """Issue #796: a record whose **Transient settings** name the run's
        ``--solver-method`` (``method=gear``) is well-formed -- the field is
        free text the lint holds only to non-empty, so recording the method
        there needs no schema change and no existing record changes."""
        paths = write_experiment(
            self.root,
            text=valid_record(
                **{
                    "Operating point": "742.5 Mbps/lane (target (720p60))",
                    "Transient settings": (
                        "tstep=2e-12s tstop=2e-08s reltol=1e-06 method=gear"
                    ),
                }
            ),
            logs=("tt_27c_3.30v_742p5mbps.log",),
        )
        self.assertEqual(self.check(paths), [])

    def test_supersedes_must_name_an_existing_record(self):
        paths = write_experiment(self.root, text=valid_record(Supersedes=OLDER_ID))
        problems = self.check(paths)
        self.assertTrue(any("which has no record" in p for p in problems), problems)

    def test_supersedes_accepts_a_record_in_the_same_experiment(self):
        paths = write_experiment(self.root, record_id=OLDER_ID)
        for value in (
            OLDER_ID,
            f"Replaces _{OLDER_ID}_.",
            f"See [baseline](../records/{OLDER_ID}.md)",
        ):
            with self.subTest(value=value):
                head = write_experiment(self.root, text=valid_record(Supersedes=value))
                self.assertEqual(self.check(paths + head), [])

    def test_supersedes_none_forms_are_accepted_without_a_record_id_scan(self):
        for value in ("(none)", "(none -- first record for this claim)", "N/A", "none"):
            with self.subTest(value=value):
                root = make_temp_dir(self)
                paths = write_experiment(root, text=valid_record(Supersedes=value))
                with count_record_id_scans() as scans:
                    self.assertEqual(self.check(paths, root), [])
                scans.assert_not_called()

    def test_a_missing_or_blank_supersedes_is_the_required_field_checks_alone(self):
        """A record with no **Supersedes** field, or a blank one, gets the
        required-field diagnostic and nothing else: the value is not scanned
        for record ids and no second **Supersedes** problem is added."""
        record = f"sim/output-voltage-tc/records/{RECORD_ID}.md"
        for value, message in (
            (None, "missing required field **Supersedes** (see sim/README.md)"),
            ("", "required field **Supersedes** is empty (line 11)"),
        ):
            with self.subTest(value=value):
                root = make_temp_dir(self)
                paths = write_experiment(root, text=valid_record(Supersedes=value))
                with count_record_id_scans() as scans:
                    self.assertEqual(self.check(paths, root), [f"{record}: {message}"])
                scans.assert_not_called()

    def test_supersedes_prose_with_no_record_id_is_rejected(self):
        paths = write_experiment(self.root, text=valid_record(Supersedes="the earlier run"))
        problems = self.check(paths)
        self.assertTrue(any("names no <record-id>" in p for p in problems), problems)

    def test_an_orphaned_snapshot_has_no_record_to_cite(self):
        paths = write_experiment(self.root)
        paths.append(f"sim/output-voltage-tc/netlist-snapshots/{OLDER_ID}.spice")
        problems = self.check(paths)
        self.assertTrue(any("orphan" in p for p in problems), problems)

    def test_an_orphaned_corner_directory_is_reported(self):
        paths = write_experiment(self.root)
        paths.append(f"sim/output-voltage-tc/corners/{OLDER_ID}/tt_27c_3.30v.log")
        problems = self.check(paths)
        self.assertTrue(any("orphan" in p for p in problems), problems)

    def test_a_head_record_with_a_partial_corner_set_is_rejected(self):
        """A record whose `corners/<record-id>/` directory carries fewer logs
        than the predecessor it Supersedes must fail, not merely "directory
        is non-empty" -- see sim/README.md's append-only/current-head rule."""
        predecessor_logs = tuple(f"pt{i}_27c_3.30v.log" for i in range(12))
        partial_logs = predecessor_logs[:4]
        paths = write_experiment(self.root, record_id=OLDER_ID, logs=predecessor_logs)
        paths += write_experiment(
            self.root, text=valid_record(Supersedes=OLDER_ID), logs=partial_logs
        )
        problems = self.check(paths)
        self.assertTrue(
            any(
                "holds 4 log(s), fewer than its Supersedes predecessor" in p
                for p in problems
            ),
            problems,
        )

    def test_a_mistyped_supersedes_cannot_hide_a_partial_head(self):
        base_id = "20260730-000000-0000000"
        logs = tuple(f"pt{i}_27c_3.30v.log" for i in range(36))
        paths = write_experiment(self.root, record_id=base_id, logs=logs)
        paths += write_experiment(
            self.root,
            record_id=OLDER_ID,
            text=valid_record(OLDER_ID, Supersedes=base_id),
            logs=logs[:6],
        )

        def check_chain(reference: str) -> list[str]:
            head = write_experiment(
                self.root, text=valid_record(Supersedes=reference), logs=logs[:6]
            )
            return self.check(paths + head)

        for typo in (f"1{OLDER_ID}", f"{OLDER_ID}x"):
            with self.subTest(typo=typo):
                problems = check_chain(typo)
                self.assertEqual(len(problems), 2, problems)
                self.assertIn(
                    f"corners/{OLDER_ID}/ holds 6 log(s), fewer than its "
                    f"Supersedes predecessor {base_id} (36 log(s))",
                    problems[0],
                )
                self.assertIn("**Supersedes** names no <record-id>", problems[1])
        self.assertEqual(check_chain(OLDER_ID), [])

    def test_a_mixed_supersedes_list_is_scanned_once(self):
        """A head whose **Supersedes** names itself, a missing record and two
        real predecessors has that value scanned for record ids once per
        lint pass: the head scan, the reference checks and the log-count
        comparison share the one parse. Every reference still gets its
        diagnostic, and the head scan and the log count both act on the
        *first* valid predecessor."""
        base_id = "20260730-000000-0000000"
        missing_id = "20260730-120000-0000000"
        second_id = "20260801-120000-abc1234"

        def logs(count: int) -> tuple:
            return tuple(f"pt{i}_27c_3.30v.log" for i in range(count))

        paths = write_experiment(self.root, record_id=base_id, logs=logs(12))
        paths += write_experiment(
            self.root,
            record_id=OLDER_ID,
            text=valid_record(OLDER_ID, Supersedes=base_id),
            logs=logs(8),
        )
        paths += write_experiment(self.root, record_id=second_id, logs=logs(2))
        # A typo before the first complete predecessor must not displace it.
        supersedes = (
            f"{RECORD_ID} {missing_id} {second_id}x {OLDER_ID} {second_id} {missing_id}"
        )
        paths += write_experiment(
            self.root, text=valid_record(Supersedes=supersedes), logs=logs(4)
        )
        with count_record_id_scans() as scans:
            problems = self.check(paths)
        self.assertEqual(len(problems), 4, problems)
        self.assertIn("**Supersedes** points at this record itself", problems[0])
        self.assertIn(
            f"**Supersedes** names {missing_id}, which has no record", problems[1]
        )
        self.assertEqual(problems[2], problems[1])  # Repeated after the valid references.
        self.assertIn(
            f"holds 4 log(s), fewer than its Supersedes predecessor "
            f"{OLDER_ID} (8 log(s))",
            problems[3],
        )
        self.assertEqual(scans.call_args_list, [mock.call(base_id), mock.call(supersedes)])

    def test_a_head_record_with_at_least_as_many_logs_as_its_predecessor_passes(self):
        predecessor_logs = tuple(f"pt{i}_27c_3.30v.log" for i in range(12))
        paths = write_experiment(self.root, record_id=OLDER_ID, logs=predecessor_logs)
        paths += write_experiment(
            self.root, text=valid_record(Supersedes=OLDER_ID), logs=predecessor_logs
        )
        self.assertEqual(self.check(paths), [])

    def test_a_superseded_records_partial_corner_set_is_not_rechecked(self):
        """Once a later record supersedes a partial-corner-set record, that
        record is no longer the current head -- the full-corner-set head must
        still pass on its own (append-only: the shortfall is not fixed in
        place, it is superseded)."""
        newer_id = "20260801-120000-abc1234"
        oldest_logs = tuple(f"pt{i}_27c_3.30v.log" for i in range(12))
        partial_logs = oldest_logs[:4]
        paths = write_experiment(self.root, record_id="20260731-000000-0000000", logs=oldest_logs)
        paths += write_experiment(
            self.root,
            record_id=OLDER_ID,
            text=valid_record(OLDER_ID, Supersedes="20260731-000000-0000000"),
            logs=partial_logs,
        )
        paths += write_experiment(
            self.root,
            record_id=newer_id,
            text=valid_record(newer_id, Supersedes=OLDER_ID),
            logs=oldest_logs,
        )
        problems = self.check(paths)
        self.assertFalse(
            any("fewer than its Supersedes predecessor" in p for p in problems), problems
        )

    def test_each_records_markdown_is_read_once_per_lint_pass(self):
        """The supersession scan, the per-record checks and the predecessor
        log lookup share one parse: no record file is read twice."""
        oldest_id = "20260731-000000-0000000"
        newest_id = "20260801-120000-abc1234"
        logs = tuple(f"pt{i}_27c_3.30v.log" for i in range(12))
        paths = write_experiment(self.root, record_id=oldest_id, logs=logs)
        paths += write_experiment(
            self.root,
            record_id=OLDER_ID,
            text=valid_record(OLDER_ID, Supersedes=oldest_id),
            logs=logs,
        )
        paths += write_experiment(
            self.root,
            record_id=newest_id,
            text=valid_record(newest_id, Supersedes=OLDER_ID),
            logs=logs,
        )
        with count_record_reads(self.root) as reads:
            self.assertEqual(self.check(paths), [])
        self.assertEqual(reads, {oldest_id: 1, OLDER_ID: 1, newest_id: 1})

    def test_repeated_corner_ids_share_parses_across_records(self):
        bad_id = "TT_27c_3.30v_742p5mbps"
        reason = (
            f"{bad_id!r}: process field 'TT' is not one or more "
            "lowercase alphanumeric tokens (tt, ss, bjt_ff, res_typical, ...)"
        )
        logs = (
            "tt_27c_3.30v.log",
            "ss_-40c_2.97v.log",
            "tt_27c_3.30v_742p5mbps.log",
            "ss_-40c_2.97v_270mbps.log",
            f"{bad_id}.log",
        )
        fields = {
            "Operating point": "270 Mbps/lane, 742.5 Mbps/lane",
            "Transient settings": "tstep=2e-12s tstop=2e-08s",
        }
        paths = []
        for record_id in (RECORD_ID, OLDER_ID):
            paths += write_experiment(
                self.root,
                record_id=record_id,
                text=valid_record(record_id, **fields),
                logs=logs,
            )
        evidence_lint._parse_corner_id.cache_clear()
        with count_rate_suffix_inspections() as suffix_rule:
            problems = self.check(paths)
        self.assertEqual(problems, [
            f"sim/output-voltage-tc/corners/{record_id}/{bad_id}.log: {reason}"
            for record_id in (OLDER_ID, RECORD_ID)
        ])
        self.assertEqual(suffix_rule.call_count, 3)

    def test_each_experiment_is_built_once_per_lint_pass(self):
        """Every evidence path under one ``sim/<slug>/`` lands in the one
        ``Experiment`` built when that slug first appears: the bucket is
        not built and discarded again for each path that follows it."""
        logs = tuple(f"pt{i}_27c_3.30v.log" for i in range(12))
        paths = write_experiment(self.root, record_id=RECORD_ID, logs=logs)
        paths += write_experiment(self.root, record_id=OLDER_ID, logs=logs, slug="leakage")
        with count_experiment_builds() as build:
            self.assertEqual(self.check(paths), [])
        self.assertEqual(build.call_count, 2)

    def test_each_retained_field_is_built_once_per_lint_pass(self):
        """Every field a record keeps is built once, its value assembled with
        it: the required-field, Record ID, Supersedes and Links checks read
        that value without building it again, and a repeated field -- kept
        for its first occurrence only -- adds no build."""
        paths = write_experiment(self.root, record_id=OLDER_ID)
        paths += write_experiment(
            self.root,
            text=valid_record(Supersedes=OLDER_ID).replace(
                f"- **Record ID**: {RECORD_ID}\n",
                f"- **Record ID**: {RECORD_ID}\n- **Record ID**: {OLDER_ID}\n  - repeat\n",
            ),
        )
        with count_field_builds() as build:
            self.assertEqual(
                self.check(paths),
                [f"sim/output-voltage-tc/records/{RECORD_ID}.md: "
                 "field **Record ID** appears more than once"],
            )
        self.assertEqual(build.call_count, 2 * len(evidence_lint.REQUIRED_FIELDS))

    def test_each_committed_corner_file_is_classified_once_per_lint_pass(self):
        """A record's own corner-id and rate checks and the log-count
        comparison that reads it as a predecessor share one classification
        of its committed corner files: each basename is weighed against the
        log suffix once per lint pass, not once per consumer. The listing
        stays whole for the diagnostics that read it: a sidecar is left out
        of both log counts, and a directory holding nothing else is still
        reported."""
        sidecar = "summary.json"
        sidecar_id = "20260801-120000-abc1234"
        predecessor_logs = tuple(f"pt{i}_27c_3.30v.log" for i in range(12))
        paths = write_experiment(
            self.root, record_id=OLDER_ID, logs=predecessor_logs + (sidecar,)
        )
        paths += write_experiment(
            self.root,
            text=valid_record(Supersedes=OLDER_ID),
            logs=predecessor_logs[:4] + (sidecar,),
        )
        paths += write_experiment(self.root, record_id=sidecar_id, logs=(sidecar,))
        experiments = evidence_lint.collect_experiments(paths)
        with count_log_suffix_checks(experiments["output-voltage-tc"]) as checks:
            problems = [
                str(p) for p in evidence_lint.check_experiments(self.root, experiments)
            ]
        self.assertEqual(
            {record_id: Counter(names) for record_id, names in checks.items()},
            {
                OLDER_ID: Counter(predecessor_logs + (sidecar,)),
                RECORD_ID: Counter(predecessor_logs[:4] + (sidecar,)),
                sidecar_id: Counter([sidecar]),
            },
        )
        self.assertEqual(len(problems), 2, problems)
        self.assertIn(
            f"holds 4 log(s), fewer than its Supersedes predecessor {OLDER_ID} (12 log(s))",
            problems[0],
        )
        self.assertIn(f"corners/{sidecar_id}/ holds no <corner-id>.log file", problems[1])

    def test_diagnostic_order_does_not_depend_on_inventory_order(self):
        """``collect_experiments`` takes the inventory as given, so the
        checker alone fixes the order of what it reports: by experiment,
        then strays by path, records by id, and the two orphan groups."""
        newer_id = "20260801-120000-abc1234"
        paths = write_experiment(self.root, record_id=OLDER_ID, logs=("b.log", "a.log"))
        paths += write_experiment(self.root, record_id=newer_id, logs=("c.log",))
        paths += write_experiment(self.root, slug="leakage", logs=("d.log",))
        (self.root / "sim/output-voltage-tc/records" / f"{newer_id}.md").write_bytes(
            b"\xff\xfe not utf-8"
        )
        base = "sim/output-voltage-tc"
        strays = [
            f"{base}/corners/loose.log",
            f"{base}/netlist-snapshots/x/y.spice",
            f"{base}/records/x/y.md",
        ]
        paths += strays + strays[:1]
        for orphan in ("20260102-000000-0000000", "20260101-000000-0000000"):
            paths.append(f"{base}/netlist-snapshots/{orphan}.spice")
            paths.append(f"{base}/corners/{orphan}/tt_27c_3.30v.log")

        def report(inventory):
            experiments = evidence_lint.collect_experiments(inventory)
            return [
                str(p) for p in evidence_lint.check_experiments(self.root, experiments)
            ]

        expected = report(sorted(paths))
        self.assertEqual(
            [line.split(": ")[0] for line in expected],
            [
                f"sim/leakage/corners/{RECORD_ID}/d.log",
                strays[0],
                strays[0],
                strays[1],
                strays[2],
                f"{base}/corners/{OLDER_ID}/a.log",
                f"{base}/corners/{OLDER_ID}/b.log",
                f"{base}/records/{newer_id}.md",
                f"{base}/netlist-snapshots/20260101-000000-0000000.spice",
                f"{base}/netlist-snapshots/20260102-000000-0000000.spice",
                f"{base}/corners/20260101-000000-0000000/",
                f"{base}/corners/20260102-000000-0000000/",
            ],
        )
        self.assertEqual(report(paths[::-1]), expected)
        rng = random.Random(0)
        for _ in range(20):
            rng.shuffle(paths)
            self.assertEqual(report(paths), expected)

    def test_a_trailing_newline_does_not_alias_an_evidence_path(self):
        """``<name>\n`` is a different file from ``<name>``: it must not
        replace the record or snapshot, whichever order the two arrive in."""
        paths = write_experiment(self.root)
        base = "sim/output-voltage-tc"
        record = f"{base}/records/{RECORD_ID}.md"
        snapshot = f"{base}/netlist-snapshots/{RECORD_ID}.spice"
        (self.root / record).write_bytes(b"\xff\xfe not utf-8")
        paths += [record + "\n", snapshot + "\n"]

        for inventory in (paths, paths[::-1]):
            experiments = evidence_lint.collect_experiments(inventory)
            experiment = experiments["output-voltage-tc"]
            self.assertEqual(experiment.records, {RECORD_ID: record})
            self.assertEqual(experiment.snapshots, {RECORD_ID: snapshot})
            problems = evidence_lint.check_experiments(self.root, experiments)
            self.assertEqual([p.path for p in problems], [record], problems)
            self.assertIn("unreadable", problems[0].message)

    def test_an_unreadable_record_keeps_its_diagnostic_and_names_nothing(self):
        """A record that cannot be read is reported once, where the per-record
        checks emit it, and nothing else is learned from it: the record it
        would have superseded stays a head, and a head that supersedes it is
        held against no logs, as none are committed under it."""
        oldest_id = "20260731-000000-0000000"
        newest_id = "20260801-120000-abc1234"
        logs = tuple(f"pt{i}_27c_3.30v.log" for i in range(12))
        paths = write_experiment(self.root, record_id=oldest_id, logs=logs)
        paths += write_experiment(
            self.root,
            record_id=OLDER_ID,
            text=valid_record(OLDER_ID, Supersedes=oldest_id),
            logs=logs[:4],
        )
        paths += write_experiment(
            self.root, text=valid_record(RECORD_ID, Supersedes=OLDER_ID), logs=()
        )
        paths += write_experiment(
            self.root,
            record_id=newest_id,
            text=valid_record(newest_id, Supersedes=RECORD_ID),
            logs=logs[:2],
        )
        (self.root / "sim/output-voltage-tc/records" / f"{RECORD_ID}.md").write_bytes(
            b"\xff\xfe not utf-8"
        )
        with count_record_reads(self.root) as reads:
            problems = self.check(paths)
        self.assertEqual(len(problems), 2, problems)
        self.assertIn("holds 4 log(s), fewer than its Supersedes predecessor", problems[0])
        self.assertTrue(
            problems[1].startswith(f"sim/output-voltage-tc/records/{RECORD_ID}.md: unreadable: "),
            problems,
        )
        self.assertEqual(reads, {oldest_id: 1, OLDER_ID: 1, RECORD_ID: 1, newest_id: 1})

    def test_an_unreadable_predecessor_still_contributes_its_committed_logs(self):
        """A predecessor's committed logs are counted from its directory,
        whatever became of its Markdown: a head that supersedes a record
        whose Markdown does not read is held against the logs committed
        under it, and the unreadable record still reports nothing else."""
        logs = tuple(f"pt{i}_27c_3.30v.log" for i in range(12))
        paths = write_experiment(self.root, record_id=OLDER_ID, logs=logs)
        paths += write_experiment(
            self.root, text=valid_record(Supersedes=OLDER_ID), logs=logs[:4]
        )
        (self.root / "sim/output-voltage-tc/records" / f"{OLDER_ID}.md").write_bytes(
            b"\xff\xfe not utf-8"
        )
        problems = self.check(paths)
        self.assertEqual(len(problems), 2, problems)
        self.assertTrue(
            problems[0].startswith(
                f"sim/output-voltage-tc/records/{OLDER_ID}.md: unreadable: "
            ),
            problems,
        )
        self.assertIn(
            f"holds 4 log(s), fewer than its Supersedes predecessor {OLDER_ID} (12 log(s))",
            problems[1],
        )

    def test_non_evidence_paths_are_ignored(self):
        paths = write_experiment(self.root)
        paths += ["sim/harness/report.py", "sim/README.md", "README.md"]
        self.assertEqual(self.check(paths), [])


class _SeededRepo(unittest.TestCase):
    def setUp(self):
        self.root, self.git = init_git_repo(self)
        write_experiment(self.root)
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", "seed evidence")
        self.base = self.git("rev-parse", "HEAD").stdout.strip()


@unittest.skipUnless(shutil.which("git"), "git is not installed")
class AppendOnlyTests(_SeededRepo):
    """The half of the checker that git, not the filesystem, can answer."""

    def check(self):
        problems, skipped = evidence_lint.check_append_only(self.root, self.base)
        self.assertIsNone(skipped)
        return [str(p) for p in problems]

    def test_an_unchanged_tree_passes(self):
        self.assertEqual(self.check(), [])

    def test_adding_a_new_record_is_allowed(self):
        write_experiment(self.root, record_id=OLDER_ID)
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", "add a second record")
        self.assertEqual(self.check(), [])

    def test_editing_a_committed_record_is_rejected(self):
        record = self.root / "sim/output-voltage-tc/records" / f"{RECORD_ID}.md"
        record.write_text(record.read_text() + "\n- **Note**: typo fix\n")
        problems = self.check()
        self.assertTrue(any("modified since" in p for p in problems), problems)

    def test_deleting_a_corner_log_is_rejected(self):
        log = self.root / "sim/output-voltage-tc/corners" / RECORD_ID / "tt_27c_3.30v.log"
        log.unlink()
        problems = self.check()
        self.assertTrue(any("deleted since" in p for p in problems), problems)

    def test_replacing_a_corner_log_with_a_symlink_is_rejected(self):
        """A committed log swapped for a symlink to a sibling is a type change
        (git's ``T``), neither an ``M`` nor a ``D``: the log's path then reads
        back another log's contents. The new sibling itself is an addition."""
        corners = self.root / "sim/output-voltage-tc/corners" / RECORD_ID
        log = corners / "tt_27c_3.30v.log"
        sibling = corners / "ss_27c_3.30v.log"
        sibling.write_text("* another corner's log\n")
        self.git("add", "-A")
        log.unlink()
        log.symlink_to(sibling.name)
        self.assertEqual(log.read_text(), "* another corner's log\n")
        problems, skipped = evidence_lint.check_append_only(self.root, self.base)
        self.assertIsNone(skipped)
        self.assertEqual(
            [(p.path, p.message.split(" since ", 1)[0]) for p in problems],
            [(f"sim/output-voltage-tc/corners/{RECORD_ID}/tt_27c_3.30v.log", "modified")],
        )

    def test_append_only_reports_literal_git_paths(self):
        record = f"sim/café/records/{RECORD_ID}.md"
        manifest = f"manifests/artifacts/café-{RECORD_ID}.manifest.json"
        corners = f"sim/output-voltage-tc/corners/{RECORD_ID}"
        tabbed = f"{corners}/run\tnotes"
        spaced = f"{corners}/notes "
        # Not evidence, and committed with it: edited after the base it is an
        # M entry the path filter must drop. Added after the base it would be
        # an A entry, which --diff-filter=a drops before the filter sees it.
        harness = "sim/harness/report.py"
        for path in (record, manifest, tabbed, spaced, harness):
            file = self.root / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("original\n")
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", "add evidence with literal paths")

        for path in (record, manifest, harness):
            (self.root / path).write_text("changed\n")
        for path in (tabbed, spaced):
            (self.root / path).unlink()
        problems, skipped = evidence_lint.check_append_only(self.root, "HEAD")
        self.assertIsNone(skipped)
        self.assertCountEqual(
            [(p.path, p.message.split(" since ", 1)[0]) for p in problems],
            [
                (record, "modified"),
                (manifest, "modified"),
                (tabbed, "deleted"),
                (spaced, "deleted"),
            ],
        )

    def test_deleting_a_netlist_snapshot_is_rejected(self):
        snapshot = self.root / "sim/output-voltage-tc/netlist-snapshots" / f"{RECORD_ID}.spice"
        snapshot.unlink()
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", "drop a snapshot")
        problems = self.check()
        self.assertTrue(any("deleted since" in p for p in problems), problems)

    def test_renaming_a_record_is_rejected(self):
        records = self.root / "sim/output-voltage-tc/records"
        (records / f"{RECORD_ID}.md").rename(records / f"{OLDER_ID}.md")
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", "rename a record")
        problems = self.check()
        self.assertTrue(any("deleted since" in p for p in problems), problems)

    def test_a_comparable_checkout_runs_only_merge_base_and_diff(self):
        with count_git_calls() as git:
            self.assertEqual(self.check(), [])
        self.assertEqual(
            git_argv(git),
            [
                ("merge-base", "--", f"{self.base}^{{commit}}", "HEAD^{commit}"),
                (
                    "diff",
                    "--name-status",
                    "-z",
                    "--no-renames",
                    "--diff-filter=a",
                    self.base,
                    "--",
                    "sim",
                    evidence_lint.MANIFEST_DIR,
                ),
            ],
        )

    def test_the_diff_compares_the_merge_base_to_the_working_tree(self):
        branch = self.git("symbolic-ref", "--short", "HEAD").stdout.strip()
        self.git("checkout", "--quiet", "-b", "ahead")
        record = self.root / "sim/output-voltage-tc/records" / f"{RECORD_ID}.md"
        record.write_text(record.read_text() + "\n- **Note**: landed on the base\n")
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", "edit a record on the base")
        tip = self.git("rev-parse", "HEAD").stdout.strip()
        self.git("checkout", "--quiet", branch)
        with count_git_calls() as git:
            problems, skipped = evidence_lint.check_append_only(self.root, "ahead")
        self.assertEqual((problems, skipped), ([], None))
        self.assertIn(self.base, git_argv(git)[1])
        self.assertNotIn(tip, git_argv(git)[1])

    def test_a_missing_git_skips_before_any_probe_runs(self):
        with mock.patch.object(evidence_lint, "_git", return_value=None) as git:
            problems, skipped = evidence_lint.check_append_only(self.root, self.base)
        self.assertEqual((problems, skipped), ([], "git is not available"))
        self.assertEqual(git.call_count, 1)

    def test_an_unborn_head_is_reported_before_the_base_ref_is_probed(self):
        self.git("checkout", "--quiet", "--orphan", "unborn")
        with count_git_calls() as git:
            problems, skipped = evidence_lint.check_append_only(
                self.root, "origin/nope"
            )
        self.assertEqual(
            (problems, skipped), ([], "no commits to compare (unborn HEAD)")
        )
        self.assertEqual(
            git_argv(git),
            [
                ("merge-base", "--", "origin/nope^{commit}", "HEAD^{commit}"),
                ("rev-parse", "--is-inside-work-tree"),
                ("rev-parse", "--verify", "--quiet", "HEAD^{commit}"),
            ],
        )

    def test_a_non_commit_base_ref_skips_rather_than_failing(self):
        tree = f"{self.base}^{{tree}}"
        with count_git_calls() as git:
            problems, skipped = evidence_lint.check_append_only(self.root, tree)
        self.assertEqual(problems, [])
        self.assertIn(f"{tree} does not resolve here", skipped)
        self.assertEqual(
            git_argv(git),
            [
                ("merge-base", "--", f"{tree}^{{commit}}", "HEAD^{commit}"),
                ("rev-parse", "--is-inside-work-tree"),
                ("rev-parse", "--verify", "--quiet", "HEAD^{commit}"),
                ("rev-parse", "--verify", "--quiet", f"{tree}^{{commit}}"),
            ],
        )

    def test_unrelated_histories_skip_after_every_probe_passes(self):
        orphan = self.git(
            "commit-tree", "-m", "unrelated", "HEAD^{tree}"
        ).stdout.strip()
        self.git("update-ref", "refs/heads/unrelated", orphan)
        with count_git_calls() as git:
            problems, skipped = evidence_lint.check_append_only(self.root, "unrelated")
        self.assertEqual(
            (problems, skipped), ([], "no merge base between HEAD and unrelated")
        )
        self.assertEqual(
            git_argv(git),
            [
                ("merge-base", "--", "unrelated^{commit}", "HEAD^{commit}"),
                ("rev-parse", "--is-inside-work-tree"),
                ("rev-parse", "--verify", "--quiet", "HEAD^{commit}"),
                ("rev-parse", "--verify", "--quiet", "unrelated^{commit}"),
            ],
        )

    def test_an_unresolvable_base_ref_skips_rather_than_failing(self):
        with count_git_calls() as git:
            problems, skipped = evidence_lint.check_append_only(
                self.root, "origin/nope"
            )
        self.assertEqual(problems, [])
        self.assertIn("origin/nope does not resolve here", skipped)
        self.assertEqual(
            git_argv(git),
            [
                ("merge-base", "--", "origin/nope^{commit}", "HEAD^{commit}"),
                ("rev-parse", "--is-inside-work-tree"),
                ("rev-parse", "--verify", "--quiet", "HEAD^{commit}"),
                ("rev-parse", "--verify", "--quiet", "origin/nope^{commit}"),
            ],
        )

    def test_a_directory_outside_git_skips(self):
        outside = make_temp_dir(self)
        with (
            mock.patch.dict(os.environ, GIT_CEILING_DIRECTORIES=str(outside.parent)),
            count_git_calls() as git,
        ):
            problems, skipped = evidence_lint.check_append_only(outside, "origin/main")
        self.assertEqual(problems, [])
        self.assertIn("not a git checkout", skipped)
        self.assertEqual(
            git_argv(git),
            [
                ("merge-base", "--", "origin/main^{commit}", "HEAD^{commit}"),
                ("rev-parse", "--is-inside-work-tree"),
            ],
        )


@unittest.skipUnless(shutil.which("git"), "git is not installed")
class MergeGroupBaseTests(_SeededRepo):
    """The merge-queue (merge_group) base contract, issue #355.

    On a merge_group event ``GITHUB_BASE_REF`` is empty, and ``origin/main``
    at checkout is not the base the queue merges onto. The base must come
    from the event payload, plumbed in by ci.yml as ``$MERGE_GROUP_BASE_SHA``
    (``github.event.merge_group.base_sha``), and a missing or unresolvable
    base there FAILS rather than silently falling back to ``origin/main``.
    """

    @staticmethod
    def merge_group_env(base_sha: str) -> dict:
        """The runner environment on a merge_group event (no GITHUB_BASE_REF)."""
        return {
            "GITHUB_EVENT_NAME": "merge_group",
            "GITHUB_BASE_REF": "",
            "MERGE_GROUP_BASE_SHA": base_sha,
        }

    def run_cli(self, environ: dict, *argv: str) -> tuple:
        return run_cli(evidence_lint.main, argv, environ)

    def test_default_base_ref_returns_the_plumbed_sha(self):
        with mock.patch.dict(os.environ, self.merge_group_env("abc123")):
            self.assertEqual(evidence_lint.default_base_ref(), "abc123")

    def test_default_base_ref_fails_without_a_base(self):
        with mock.patch.dict(os.environ, self.merge_group_env("")):
            with self.assertRaises(evidence_lint.MergeGroupBaseError):
                evidence_lint.default_base_ref()

    def test_the_plumbed_base_resolves_and_gates_the_diff(self):
        argv = ("--root", str(self.root), "--quiet")
        code, out = self.run_cli(self.merge_group_env(self.base), *argv)
        self.assertEqual(code, 0, out)
        self.assertIn(f"clean against the merge base with {self.base}", out)
        record = self.root / "sim/output-voltage-tc/records" / f"{RECORD_ID}.md"
        record.write_text(record.read_text() + "\n- **Note**: typo fix\n")
        code, out = self.run_cli(self.merge_group_env(self.base), *argv)
        self.assertEqual(code, 1)
        self.assertIn("modified since", out)

    def test_a_missing_base_fails_rather_than_falling_back(self):
        code, out = self.run_cli(
            self.merge_group_env(""), "--root", str(self.root), "--quiet"
        )
        self.assertEqual(code, 1)
        self.assertIn("MERGE_GROUP_BASE_SHA", out)
        self.assertIn("merge_group", out)
        self.assertNotIn("SKIP: append-only check", out)

    def test_an_unresolvable_base_fails_without_the_require_flag(self):
        unavailable = "deadbeef" + "0" * 32  # well-formed 40-hex, absent here
        self.assertEqual(len(unavailable), 40)
        code, out = self.run_cli(
            self.merge_group_env(unavailable), "--root", str(self.root), "--quiet"
        )
        self.assertEqual(code, 1)
        self.assertIn("could not run", out)

    def test_non_merge_group_events_ignore_the_merge_group_env(self):
        # pull_request semantics are untouched: the base is still
        # origin/$GITHUB_BASE_REF (here unresolvable -> SKIP, exit 0), and an
        # ambient MERGE_GROUP_BASE_SHA is inert.
        env = {
            "GITHUB_EVENT_NAME": "pull_request",
            "GITHUB_BASE_REF": "nope",
            "MERGE_GROUP_BASE_SHA": self.base,
        }
        code, out = self.run_cli(env, "--root", str(self.root), "--quiet")
        self.assertEqual(code, 0, out)
        self.assertIn("SKIP: append-only check", out)
        self.assertIn("origin/nope", out)
        self.assertNotIn(self.base, out)


class CliTests(unittest.TestCase):
    def run_cli(self, *argv: str) -> tuple:
        # Hermetic against the ambient CI event context: on a merge_group
        # runner GITHUB_EVENT_NAME is set repo-wide, and this suite tests the
        # non-merge-group behaviour of main() (SKIP semantics, the committed
        # corpus). The merge-group contract itself is MergeGroupBaseTests'
        # subject, with the environment it needs supplied explicitly.
        neutral = {"GITHUB_EVENT_NAME": "", "MERGE_GROUP_BASE_SHA": ""}
        return run_cli(evidence_lint.main, argv, neutral)

    def test_the_committed_corpus_passes_end_to_end(self):
        """The acceptance bar from issue #8: zero failures on the real tree."""
        self.assertTrue(
            any(SIM_DIR.glob("*/corners/*/*.log")), "no corner logs found on disk"
        )
        code, out = self.run_cli("--root", str(REPO_ROOT))
        self.assertEqual(code, 0, out)
        self.assertIn("sim/smoke-cml-pair/records/", out)

    @outside_git()
    def test_a_broken_tree_exits_non_zero(self):
        root = make_temp_dir(self)
        write_experiment(root, text=valid_record(Result=""), logs=("oops.log",))
        code, out = self.run_cli("--root", str(root), "--quiet")
        self.assertEqual(code, 1)
        self.assertIn("**Result** is empty", out)
        self.assertIn("does not parse", out)

    def write_manifest_backed_head(self, root: Path) -> tuple:
        """A ``bench`` head citing a two-log manifest, superseding a record
        that commits two logs. Returns ``(manifest path, deficit message)``:
        the manifest is written but is no part of what the caller tracks,
        and the message is the head's when its manifest lends it no logs."""
        logs = ("ss_-40c_2.97v.log", "tt_27c_3.30v.log")
        manifest = evidence_lint.manifest_rel_path("bench", RECORD_ID)
        prefix = evidence_lint.stored_log_prefix("bench", RECORD_ID)
        write_experiment(root, slug="bench", record_id=OLDER_ID, logs=logs)
        write_experiment(
            root,
            slug="bench",
            text=valid_record(
                Links=f"Stored evidence manifest: `{manifest}`", Supersedes=OLDER_ID
            ),
            logs=(),
        )
        (root / manifest).parent.mkdir(parents=True)
        (root / manifest).write_text(
            json.dumps({"entries": [{"name": prefix + log} for log in logs]})
        )
        deficit = (
            f"holds 0 log(s), fewer than its Supersedes predecessor {OLDER_ID} (2 log(s))"
        )
        return manifest, deficit

    def lint_counting_manifest_reads(self, root: Path, *argv: str) -> tuple:
        with count_manifest_reads(root) as reads:
            code, out = self.run_cli("--root", str(root), "--quiet", *argv)
        return code, out, reads

    @unittest.skipUnless(shutil.which("git"), "git is not installed")
    def test_an_untracked_manifest_cannot_stand_behind_a_record(self):
        """Issue #1990: neither an untracked file nor an intent-to-add
        placeholder puts a manifest in the tree Git would commit. Staged,
        the same tree passes on one read. A manifest the index names but
        the checkout has lost fails again, this time at the read."""
        root, git = init_git_repo(self)
        manifest, deficit = self.write_manifest_backed_head(root)
        git("add", "--", "sim")

        for state in ("untracked", "intent-to-add"):
            with self.subTest(state=state):
                if state == "intent-to-add":
                    git("add", "-N", "--", manifest)
                code, out, reads = self.lint_counting_manifest_reads(root)
                self.assertEqual((code, reads), (1, {}), out)
                self.assertIn("[tracked files]", out)
                self.assertIn(
                    f"{manifest}: unreadable stored-evidence manifest: "
                    "not a listed evidence file",
                    out,
                )
                self.assertIn(deficit, out)

        git("add", "--", manifest)
        code, out, reads = self.lint_counting_manifest_reads(root)
        self.assertEqual((code, reads), (0, {manifest: 1}), out)

        (root / manifest).unlink()
        code, out, reads = self.lint_counting_manifest_reads(root)
        self.assertEqual((code, reads), (1, {manifest: 1}), out)
        self.assertIn(f"{manifest}: unreadable stored-evidence manifest: ", out)
        self.assertNotIn("not a listed evidence file", out)
        self.assertIn(deficit, out)

    @unittest.skipUnless(shutil.which("git"), "git is not installed")
    def test_a_symlink_cannot_supply_a_manifest(self):
        """Check both the index entry and the path opened in the checkout."""
        root, git = init_git_repo(self)
        manifest, deficit = self.write_manifest_backed_head(root)
        path = root / manifest
        local = root / "sim/.work/local.json"
        git("add", "--", "sim")
        local.parent.mkdir()
        path.rename(local)
        path.symlink_to(os.path.relpath(local, path.parent))
        git("add", "--", manifest)

        def assert_rejected():
            code, out, reads = self.lint_counting_manifest_reads(root)
            self.assertEqual((code, reads), (1, {}), out)
            self.assertIn(f"{manifest}: unreadable stored-evidence manifest:", out)
            self.assertIn(deficit, out)

        assert_rejected()
        path.unlink()
        local.rename(path)
        assert_rejected()  # The index would still commit the link.
        git("add", "--", manifest)
        code, out, reads = self.lint_counting_manifest_reads(root)
        self.assertEqual((code, reads), (0, {manifest: 1}), out)

        # A regular index entry can still be reached through a local link.
        for component in (path, path.parent, path.parent.parent):
            with self.subTest(component=component):
                component.rename(local)
                component.symlink_to(local)
                assert_rejected()
                component.unlink()
                local.rename(component)

    @unittest.skipUnless(shutil.which("git"), "git is not installed")
    def test_a_failed_listing_in_a_checkout_is_an_error_not_a_walk(self):
        """The walk would list the untracked manifest and pass the head that
        cites it, so a checkout git cannot list is reported and nothing in it
        is read: with the listing alone failing (every other git call works,
        and the append-only check would be clean), with no git to run, and
        with an index git cannot parse. An explicit GIT_DIR also identifies
        a checkout. Only an export passes through the walk on one read."""
        root, git = init_git_repo(self)
        (root / "README.md").write_text("seed\n")
        git("add", "--", "README.md")
        git("commit", "--quiet", "-m", "seed")
        manifest, _ = self.write_manifest_backed_head(root)
        git("add", "--", "sim")
        append_only = ("--require-append-only", "--base-ref", "HEAD")

        def assert_listing_error(detail: str, args=append_only):
            with count_record_reads(root) as records:
                code, out, reads = self.lint_counting_manifest_reads(root, *args)
            self.assertEqual((code, reads, records), (1, {}, {}), out)
            self.assertIn(f"error: cannot list tracked files under {root}: ", out)
            self.assertIn(detail, out)
            self.assertNotIn("filesystem walk", out)

        failure = subprocess.CalledProcessError(
            128, ["git", "ls-files"], stderr=b"fatal: listing failed\n"
        )
        with mock.patch.object(evidence_lint, "tracked_files", side_effect=failure):
            assert_listing_error("fatal: listing failed")
        # The manifest listing can fail after the sim/ listing succeeded.
        sim_paths = evidence_lint.tracked_files(root, "sim")
        with mock.patch.object(
            evidence_lint, "tracked_files", side_effect=[sim_paths, failure]
        ):
            assert_listing_error("fatal: listing failed")
        with mock.patch.object(subprocess, "Popen", side_effect=FileNotFoundError("no git")):
            assert_listing_error("no git")

        external = make_temp_dir(self) / "external.git"
        (root / ".git").rename(external)
        with mock.patch.dict(os.environ, GIT_DIR=str(external), GIT_WORK_TREE=str(root)):
            self.assertEqual(git("rev-parse", "--is-inside-work-tree").stdout.strip(), "true")
            with mock.patch.object(evidence_lint, "tracked_files", side_effect=failure):
                assert_listing_error("fatal: listing failed")
            (external / "index").write_bytes(b"not an index")
            assert_listing_error("index", args=())
        external.rename(root / ".git")
        assert_listing_error("index")

        shutil.rmtree(root / ".git")
        with outside_git():
            code, out, reads = self.lint_counting_manifest_reads(root)
        self.assertEqual((code, reads), (0, {manifest: 1}), out)
        self.assertIn("[filesystem walk (not a git checkout)]", out)

    def test_a_checkout_is_found_from_its_root_or_below_in_either_git_form(self):
        """``.git`` is a directory in a clone and a file in a linked
        worktree, and ``--root`` may name a directory below either."""
        for form in ("directory", "file"):
            with self.subTest(form=form):
                root = make_temp_dir(self)
                below = root / "a" / "b"
                below.mkdir(parents=True)
                if form == "directory":
                    (root / ".git").mkdir()
                else:
                    (root / ".git").write_text("gitdir: elsewhere\n")
                self.assertTrue(evidence_lint._in_git_checkout(root))
                self.assertTrue(evidence_lint._in_git_checkout(below))

    def test_the_filesystem_walk_lists_the_manifests_on_disk(self):
        """Outside a git checkout there is no index to ask, so the walk
        lists the flat ``manifests/artifacts/`` files beside ``sim/`` and a
        manifest-backed head passes on one read of its manifest. Only that
        flat directory counts: moved one level down, the file is not a
        manifest and is not opened."""
        root = make_temp_dir(self)
        manifest, deficit = self.write_manifest_backed_head(root)

        def lint() -> tuple:
            with outside_git():
                return self.lint_counting_manifest_reads(root)

        code, out, reads = lint()
        self.assertEqual((code, reads), (0, {manifest: 1}), out)
        self.assertIn("[filesystem walk (not a git checkout)]", out)

        nested = root / evidence_lint.MANIFEST_DIR / "nested" / Path(manifest).name
        nested.parent.mkdir()
        (root / manifest).rename(nested)
        code, out, reads = lint()
        self.assertEqual((code, reads), (1, {}), out)
        self.assertIn(f"{manifest}: unreadable stored-evidence manifest: not a listed", out)
        self.assertIn(deficit, out)

    def test_the_filesystem_walk_is_unsorted_and_the_report_does_not_depend_on_it(self):
        """Outside a git checkout the inventory is the directory walk's own:
        files only, repo-relative, in the order the walk yields them. The
        record listing and the diagnostics are ordered where they are
        printed, so every walk order produces the same report.

        ``outside_git`` holds throughout, so the CLI takes the fallback
        wherever TMPDIR sits, and the inventory it hands to
        ``collect_experiments`` is read from that one call rather than from a
        second, differently shuffled walk."""
        root = make_temp_dir(self)
        newer_id = "20260801-120000-abc1234"
        base = "sim/output-voltage-tc"
        files = write_experiment(root, record_id=newer_id)
        files += write_experiment(root, record_id=OLDER_ID, logs=("b.log", "a.log"))
        files += write_experiment(root, slug="leakage", text=valid_record(Result=""))
        unrecorded = [
            f"{base}/corners/loose.log",
            f"{base}/netlist-snapshots/20260101-000000-0000000.spice",
            f"{base}/corners/20260102-000000-0000000/tt_27c_3.30v.log",
        ]
        for rel in unrecorded:
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text("* unrecorded\n")
        files += unrecorded

        inventory = sorted((root / "sim").rglob("*"))
        rng = random.Random(0)
        reorders = [sorted, lambda walk: sorted(walk, reverse=True)]
        reorders += [lambda walk: rng.sample(walk, len(walk))] * 20
        reports = []
        for reorder in reorders:
            order = reorder(inventory)
            walks: list = []

            def rglob(walked, pattern):
                walks.append((walked, pattern))
                return iter(order)

            with (
                mock.patch.object(Path, "rglob", rglob),
                outside_git(),
                mock.patch.object(
                    evidence_lint,
                    "collect_experiments",
                    wraps=evidence_lint.collect_experiments,
                ) as collect,
            ):
                reports.append(self.run_cli("--root", str(root)))
            paths = collect.call_args.args[0]
            self.assertEqual(walks, [(root / "sim", "*")])
            self.assertIsInstance(paths, list)
            self.assertEqual(
                paths, [p.relative_to(root).as_posix() for p in order if p.is_file()]
            )
            self.assertEqual(Counter(paths), Counter(files))

        code, out = reports[0]
        self.assertEqual(code, 1, out)
        self.assertEqual(
            out.splitlines()[:4],
            [
                "3 record(s) across 2 experiment(s) [filesystem walk (not a git checkout)]",
                f"  sim/leakage/records/{RECORD_ID}.md",
                f"  {base}/records/{OLDER_ID}.md",
                f"  {base}/records/{newer_id}.md",
            ],
        )
        for needle in (
            "**Result** is empty",
            f"{base}/corners/{OLDER_ID}/a.log: ",
            f"{base}/corners/{OLDER_ID}/b.log: ",
            f"{unrecorded[0]}: ",
            f"{unrecorded[1]}: orphan",
            f"{base}/corners/20260102-000000-0000000/: orphan",
        ):
            self.assertIn(needle, out)
        self.assertEqual(reports[1:], reports[:1] * (len(reports) - 1))

    @outside_git()
    def test_a_newline_after_any_corner_token_reports_the_malformed_log(self):
        record = valid_record(**{
            "Operating point": "270 Mbps/lane",
            "Transient settings": "tstep=2e-12s tstop=2e-08s",
        })
        for corner_id in (
            "tt\n_27c_3.30v",
            "tt_27c\n_3.30v",
            "tt_27c_3.30v\n",
            "tt_27c_3.30v_270mbps\n",
        ):
            with self.subTest(corner_id=corner_id):
                root = make_temp_dir(self)
                write_experiment(root, text=record, logs=(f"{corner_id}.log",))
                code, out = self.run_cli("--root", str(root), "--quiet")
                self.assertEqual(code, 1, out)
                self.assertIn(f"{corner_id!r}:", out)

    @outside_git()
    def test_require_append_only_turns_a_skip_into_a_failure(self):
        root = make_temp_dir(self)
        write_experiment(root)
        code, out = self.run_cli("--root", str(root), "--quiet")
        self.assertEqual(code, 0, out)
        self.assertIn("SKIP: append-only check", out)
        code, out = self.run_cli("--root", str(root), "--quiet", "--require-append-only")
        self.assertEqual(code, 1)
        self.assertIn("could not run", out)


if __name__ == "__main__":
    unittest.main()
