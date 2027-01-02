"""Tests for sim/compare_records.py -- no PDK, no ngspice required.

    python3 -m unittest discover -s sim/tests -v

The comparison a post-layout record owes its schematic-level baseline
(`sim/README.md`'s **Supersedes** convention) is computed, not transcribed,
so the thing computing it needs its own tests: a delta table that silently
mis-parses a record, or reports a delta against the wrong corner, is worse
than no table at all.
"""

from __future__ import annotations

import builtins
import contextlib
import gc
import io
import math
import sys
import unittest
import weakref
from pathlib import Path
from unittest import mock

SIM_DIR = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
for _dir in (SIM_DIR, TESTS_DIR):
    if str(_dir) not in sys.path:
        sys.path.insert(0, str(_dir))

import compare_records as cmp_mod  # noqa: E402
from _harness_fixtures import make_temp_dir, run_cli  # noqa: E402

RECORD_TEMPLATE = """# Record {rid}

- **Record ID**: {rid}
- **Netlist provenance**: {provenance}
- **Result**:

  | corner-id | swing | vcm | pass/fail |
  |---|---|---|---|
{rows}

  Spread across the grid:

  | measurement | min | max | mean | spread % | limits |
  |---|---|---|---|---|---|
  | `swing` | 0.5 (`tt_27c_3.30v`) | 0.5 (`tt_27c_3.30v`) | 0.5 | 0 | — |
"""


def _record(rid: str, provenance: str, rows: list[tuple]) -> cmp_mod.Record:
    body = "\n".join(
        f"  | `{corner}` | {swing} | {vcm} | {verdict} |" for corner, swing, vcm, verdict in rows
    )
    return cmp_mod.Record(
        path=Path(f"{rid}.md"),
        text=RECORD_TEMPLATE.format(rid=rid, provenance=provenance, rows=body),
    )


def _result_record(*lines: str) -> cmp_mod.Record:
    """A record whose **Result** field holds ``lines``, indented under it the
    way the harness writes them; an empty string is a blank line."""
    body = "\n".join(f"  {line}" if line else "" for line in lines)
    return cmp_mod.Record(
        path=Path("result.md"), text=f"# Record\n\n- **Result**:\n\n{body}\n- **Links**: none\n"
    )


def _table_with_verdict_at(
    at: int, names: list[str], points: dict[str, tuple[list[str], str]]
) -> cmp_mod.Record:
    """A record whose per-corner table holds ``points`` -- ``{corner-id:
    (cells, verdict)}``, a cell per name in ``names`` -- with the
    ``pass/fail`` column the ``at``-th after the corner-id."""

    def line(first: str, cells: list[str], verdict: str) -> str:
        return "| " + " | ".join([first, *cells[:at], verdict, *cells[at:]]) + " |"

    return _result_record(
        line("corner-id", names, "pass/fail"),
        "|---|" + "---|" * (len(names) + 1),
        *(line(f"`{corner}`", cells, verdict) for corner, (cells, verdict) in points.items()),
    )


def _per_corner_table(text: str) -> tuple[list[str], int, list[list[str]]]:
    """A harness-written record's lines, the index of the one its per-corner
    table starts on, and that table's lines as cells: the header row's, the
    rule's and each corner's row's, the corner-id's cell first."""
    lines = text.splitlines(True)
    start = next(i for i, line in enumerate(lines) if line.startswith("  | corner-id |"))
    table = []
    for line in lines[start:]:
        if not line.startswith("  |"):
            break
        table.append(line.rstrip("\n").removeprefix("  |").removesuffix("|").split("|"))
    return lines, start, table


def _with_per_corner_table(lines: list[str], start: int, table: list[list[str]]) -> str:
    """The record ``_per_corner_table`` split, with ``table`` -- as many
    lines of cells as it returned -- in the per-corner table's place."""
    rows = ["  |" + "|".join(cells) + "|\n" for cells in table]
    return "".join(lines[:start] + rows + lines[start + len(table) :])


def _note_table(indent: str = "") -> str:
    """A table under the per-corner table's own heading, with one of
    ``RECORD_TEMPLATE``'s two measurements: a corner the records built here
    measure, at a reading and a verdict none of them holds, and a corner
    none of them measures."""
    rows = (
        "| corner-id | swing | pass/fail |",
        "|---|---|---|",
        "| `tt_27c_3.30v` | 0.9 | FAIL — quoted from the run before |",
        "| `sf_27c_3.30v` | 0.7 | PASS |",
    )
    return "\n" + "\n".join(indent + row for row in rows) + "\n"


#: A free-text note after a record (``sim/README.md`` allows one).
NOTE = "\n## Comparison to the previous run\n" + _note_table()


def _write_record(path: Path, rid: str, provenance: str, rows: list[tuple]) -> Path:
    path.write_text(_record(rid, provenance, rows).text)
    return path


def _pair(stem: str, table: list[tuple]) -> tuple[cmp_mod.Results, cmp_mod.Results]:
    baseline = [(corner, swing_a, vcm_a, "PASS") for corner, swing_a, _, vcm_a, _ in table]
    candidate = [(corner, swing_b, vcm_b, "PASS") for corner, _, swing_b, _, vcm_b in table]
    a = _record(f"20260105-000000-{stem}a1", "schematic", baseline)
    b = _record(f"20260106-000000-{stem}b2", "extracted", candidate)
    return cmp_mod.parse_results(a), cmp_mod.parse_results(b)


def _verdict_pair(table: list[tuple]) -> tuple[cmp_mod.Results, cmp_mod.Results]:
    """Two records with the same finite readings at every corner, whose verdict
    cells are ``table``'s ``(corner, baseline verdict, candidate verdict)``."""
    a = _record(
        "20260109-000000-abcdef9",
        "schematic",
        [(corner, "0.5", "3.05", verdict) for corner, verdict, _ in table],
    )
    b = _record(
        "20260110-000000-abcdefa",
        "extracted",
        [(corner, "0.5", "3.05", verdict) for corner, _, verdict in table],
    )
    return cmp_mod.parse_results(a), cmp_mod.parse_results(b)


def _row(rows: list[dict], measurement: str) -> dict:
    return {row["measurement"]: row for row in rows}[measurement]


class ParseTests(unittest.TestCase):
    def test_parses_measurements_corners_and_verdicts(self):
        record = _record(
            "20260101-000000-abcdef1",
            "schematic",
            [("tt_27c_3.30v", "0.5", "3.05", "PASS"), ("ss_125c_2.97v", "0.48", "3.06", "FAIL")],
        )
        names, values, verdicts = cmp_mod.parse_results(record)
        self.assertEqual(names, ["swing", "vcm"])
        self.assertEqual(sorted(values), ["ss_125c_2.97v", "tt_27c_3.30v"])
        self.assertAlmostEqual(values["tt_27c_3.30v"]["swing"], 0.5)
        self.assertEqual(verdicts["ss_125c_2.97v"], "FAIL")

    def test_spread_table_is_not_mistaken_for_results(self):
        record = _record(
            "20260101-000000-abcdef1",
            "schematic",
            [("tt_27c_3.30v", "0.5", "3.05", "PASS")],
        )
        _, values, _ = cmp_mod.parse_results(record)
        self.assertEqual(list(values), ["tt_27c_3.30v"])

    def test_table_outside_the_result_field_is_not_mistaken_for_results(self):
        """Only the **Result** field states a record's measurements. A table
        anywhere else reuses the ``corner-id`` heading and names a corner the
        record measured without replacing a reading, a column or a verdict,
        and without adding the corner the record did not measure."""
        record = _record(
            "20260101-000000-abcdef1",
            "schematic",
            [("tt_27c_3.30v", "0.5", "3.05", "PASS"), ("ss_125c_2.97v", "0.48", "3.06", "FAIL")],
        )
        expected = cmp_mod.parse_results(record)
        self.assertEqual(expected[0], ["swing", "vcm"])
        self.assertEqual(expected[1]["tt_27c_3.30v"], {"swing": 0.5, "vcm": 3.05})
        self.assertEqual(expected[2]["tt_27c_3.30v"], "PASS")

        title, _, fields = record.text.partition("\n")
        placements = {
            "in a note after the record": record.text + NOTE,
            "in a note before the fields": title + "\n" + NOTE + fields,
            "unindented, straight after the field": record.text + _note_table().lstrip("\n"),
            "under another field": record.text + "- **Links**:\n" + _note_table("  "),
            "in a repeated Result field": record.text + "- **Result**:\n" + _note_table("  "),
        }
        for where, text in placements.items():
            with self.subTest(where=where):
                self.assertIn("| corner-id | swing | pass/fail |", text)
                noted = cmp_mod.Record(path=record.path, text=text)
                self.assertEqual(cmp_mod.parse_results(noted), expected)

    def test_blank_line_ends_the_per_corner_table(self):
        """A blank line alone can separate the per-corner table from the
        table after it, so the field's blank lines are read, not dropped."""
        record = _result_record(
            "| corner-id | swing | pass/fail |",
            "|---|---|---|",
            "| `tt_27c_3.30v` | 0.5 | PASS |",
            "",
            "| `swing` | 0.5 (`tt_27c_3.30v`) | 0.5 |",
        )
        names, values, verdicts = cmp_mod.parse_results(record)
        self.assertEqual(names, ["swing"])
        self.assertEqual(values, {"tt_27c_3.30v": {"swing": 0.5}})
        self.assertEqual(verdicts, {"tt_27c_3.30v": "PASS"})

    def test_repeated_header_within_the_result_field_starts_another_table(self):
        """A second ``corner-id`` header inside **Result** is read too: its
        rows take its own column names, the rows above keep theirs, and the
        names returned are the last header's."""
        record = _result_record(
            "| corner-id | swing | vcm | pass/fail |",
            "|---|---|---|---|",
            "| `tt_27c_3.30v` | 0.5 | 3.05 | PASS |",
            "",
            "| corner-id | idd | pass/fail |",
            "|---|---|---|",
            "| `ss_125c_2.97v` | 0.01 | FAIL |",
        )
        names, values, verdicts = cmp_mod.parse_results(record)
        self.assertEqual(names, ["idd"])
        self.assertEqual(
            values,
            {"tt_27c_3.30v": {"swing": 0.5, "vcm": 3.05}, "ss_125c_2.97v": {"idd": 0.01}},
        )
        self.assertEqual(verdicts, {"tt_27c_3.30v": "PASS", "ss_125c_2.97v": "FAIL"})

    def test_row_shorter_than_the_header_is_skipped(self):
        """A row missing a measurement cell is not a point; one with every
        measurement and no verdict cell is, without a verdict."""
        record = _result_record(
            "| corner-id | swing | vcm | pass/fail |",
            "|---|---|---|---|",
            "| `ff_-40c_3.63v` | 0.52 |",
            "| `ss_125c_2.97v` | 0.48 | 3.06 |",
            "| `tt_27c_3.30v` | 0.5 | 3.05 | PASS |",
        )
        _, values, verdicts = cmp_mod.parse_results(record)
        self.assertEqual(list(values), ["ss_125c_2.97v", "tt_27c_3.30v"])
        self.assertEqual(verdicts, {"tt_27c_3.30v": "PASS"})

    def test_verdict_is_read_from_the_pass_fail_column_wherever_the_header_puts_it(self):
        """``pass/fail`` names the verdict column. With that column -- its
        label and every row's cell -- anywhere in the table, the readings
        and verdicts are the ones read with it last, where the harness
        writes it. Taken from a fixed last place, a verdict beside the
        corner-id was read as the first measurement, every reading after it
        went under its neighbour's name and the last one became the verdict."""
        names = ["swing", "vcm", "idd"]
        points = {
            "tt_27c_3.30v": (["0.5", "3.05", "0.0104578"], "PASS"),
            "ss_125c_2.97v": (["0.38", "3.06", "0.0103532"], "FAIL — swing min=0.4 (got 0.38)"),
        }
        expected = (
            names,
            {
                "tt_27c_3.30v": {"swing": 0.5, "vcm": 3.05, "idd": 0.0104578},
                "ss_125c_2.97v": {"swing": 0.38, "vcm": 3.06, "idd": 0.0103532},
            },
            {"tt_27c_3.30v": "PASS", "ss_125c_2.97v": "FAIL — swing min=0.4 (got 0.38)"},
        )
        for at in range(len(names) + 1):
            with self.subTest(verdict_column=at):
                record = _table_with_verdict_at(at, names, points)
                self.assertEqual(cmp_mod.parse_results(record), expected)

    def test_empty_last_measurement_keeps_the_corner_when_the_verdict_moves(self):
        """The last two pipes in a row can enclose an empty measurement."""
        baseline = _result_record(
            "|corner-id|swing|vcm|pass/fail|",
            "|---|---|---|---|",
            "|tt|0.5|3.05|PASS|",
            "|ss|0.41||PASS|",
            "||0.52|3.06|PASS|",  # no corner-id
        )
        moved = _result_record(
            "|corner-id|pass/fail|swing|vcm|",
            "|---|---|---|---|",
            "|tt|PASS|0.5|3.05|",
            "|ss|FAIL|0.38||",
            "|ff|PASS|0.52|",  # genuinely short
        )
        candidate = cmp_mod.parse_results(moved)
        _, values, _ = candidate
        self.assertEqual(set(values), {"tt", "ss"})
        self.assertTrue(math.isnan(values["ss"]["vcm"]))
        rows, unmatched, verdicts = cmp_mod.compare(cmp_mod.parse_results(baseline), candidate)
        self.assertEqual(unmatched, [])
        self.assertEqual(verdicts, ["ss: PASS -> FAIL"])
        self.assertEqual(
            [(row["measurement"], row["pairs"], row["shared"]) for row in rows],
            [("swing", 2, 2), ("vcm", 1, 2)],
        )
        self.assertAlmostEqual(_row(rows, "swing")["abs"]["delta"], -0.03)

    def test_row_missing_a_cell_is_skipped_wherever_the_verdict_column_is(self):
        """Only a verdict the header puts last can be left off a row. With
        ``pass/fail`` anywhere else, a row one cell short has lost a cell the
        header names, and nothing says which: it is not a point."""
        tables = {
            "| corner-id | pass/fail | swing | vcm |": (
                "| `ff_-40c_3.63v` | PASS | 0.52 |",
                "| `ss_125c_2.97v` | 0.48 | 3.06 |",
                "| `tt_27c_3.30v` | PASS | 0.5 | 3.05 |",
            ),
            "| corner-id | swing | pass/fail | vcm |": (
                "| `ff_-40c_3.63v` | 0.52 | PASS |",
                "| `ss_125c_2.97v` | 0.48 | 3.06 |",
                "| `tt_27c_3.30v` | 0.5 | PASS | 3.05 |",
            ),
        }
        for header, rows in tables.items():
            with self.subTest(header=header):
                record = _result_record(header, "|---|---|---|---|", *rows)
                names, values, verdicts = cmp_mod.parse_results(record)
                self.assertEqual(names, ["swing", "vcm"])
                self.assertEqual(values, {"tt_27c_3.30v": {"swing": 0.5, "vcm": 3.05}})
                self.assertEqual(verdicts, {"tt_27c_3.30v": "PASS"})

    def test_header_without_a_pass_fail_column_leaves_the_verdict_after_its_last_cell(self):
        """A header naming no verdict column names measurements only: a cell
        after the last of them is still the row's verdict, and a row with
        none is a point without one."""
        record = _result_record(
            "| corner-id | swing | vcm |",
            "|---|---|---|",
            "| `tt_27c_3.30v` | 0.5 | 3.05 | PASS |",
            "| `ss_125c_2.97v` | 0.48 | 3.06 |",
        )
        names, values, verdicts = cmp_mod.parse_results(record)
        self.assertEqual(names, ["swing", "vcm"])
        self.assertEqual(
            values,
            {
                "tt_27c_3.30v": {"swing": 0.5, "vcm": 3.05},
                "ss_125c_2.97v": {"swing": 0.48, "vcm": 3.06},
            },
        )
        self.assertEqual(verdicts, {"tt_27c_3.30v": "PASS"})

    def test_escaped_pipe_stays_in_its_cell_wherever_the_verdict_column_is(self):
        """``\\|`` is a pipe in a cell's text, not the end of the cell. Split
        there, a verdict ahead of a reading pushed every later reading under
        its neighbour's name, and one behind them lost its second half."""
        names = ["swing", "vcm"]
        verdict = r"FAIL — swing min=0.4 (got 0.38) \| vcm max=3.05 (got 3.06)"
        points = {"ss_125c_2.97v": (["0.38", "3.06"], verdict), "tt_27c_3.30v": (["0.5", ""], "PASS")}
        for at in range(len(names) + 1):
            with self.subTest(verdict_column=at):
                record = _table_with_verdict_at(at, names, points)
                parsed, values, verdicts = cmp_mod.parse_results(record)
                self.assertEqual(parsed, names)
                self.assertEqual(values["ss_125c_2.97v"], {"swing": 0.38, "vcm": 3.06})
                self.assertEqual(values["tt_27c_3.30v"]["swing"], 0.5)
                self.assertTrue(math.isnan(values["tt_27c_3.30v"]["vcm"]))
                self.assertEqual(verdicts, {"ss_125c_2.97v": verdict, "tt_27c_3.30v": "PASS"})

    def test_escaped_pipe_does_not_stand_in_for_a_missing_cell(self):
        """A row whose verdict holds an escaped pipe and which lacks a
        measurement cell is short, though it has as many pipes as a full one."""
        record = _result_record(
            "| corner-id | pass/fail | swing | vcm |",
            "|---|---|---|---|",
            r"| `ss_125c_2.97v` | FAIL — a \| b | 3.06 |",
            "| `tt_27c_3.30v` | PASS | 0.5 | 3.05 |",
        )
        _, values, verdicts = cmp_mod.parse_results(record)
        self.assertEqual(values, {"tt_27c_3.30v": {"swing": 0.5, "vcm": 3.05}})
        self.assertEqual(verdicts, {"tt_27c_3.30v": "PASS"})

    def test_row_with_more_cells_than_the_header_is_an_error(self):
        """A bare pipe inside a cell makes two cells of it, and nothing in the
        row says which: past it, no cell can be read by its column's label. A
        header without ``pass/fail`` still leaves room for one verdict."""
        tables = {
            "verdict last": (
                "| corner-id | swing | vcm | pass/fail |",
                "| `ss_125c_2.97v` | 0.38 | 3.06 | FAIL — a | b |",
            ),
            "verdict beside the corner-id": (
                "| corner-id | pass/fail | swing | vcm |",
                "| `ss_125c_2.97v` | FAIL — a | b | 0.38 | 3.06 |",
            ),
            "verdict not in the header": (
                "| corner-id | swing | vcm |",
                "| `ss_125c_2.97v` | 0.38 | 3.06 | FAIL — a | b |",
            ),
            "no closing border": (
                "| corner-id | swing | vcm | pass/fail",
                "| `ss_125c_2.97v` | 0.38 | 3.06 | FAIL — a | b",
            ),
        }
        for where, (header, row) in tables.items():
            with self.subTest(where=where):
                with self.assertRaises(cmp_mod.RecordError) as caught:
                    cmp_mod.parse_results(_result_record(header, "|---|---|---|---|", row))
                self.assertEqual(
                    str(caught.exception),
                    "result.md: the row for corner-id 'ss_125c_2.97v' has more cells than"
                    " the per-corner result table's header names"
                    r" (write a pipe inside a cell as \| or &#124;)",
                )

    def test_header_naming_a_column_twice_is_an_error_whichever_comes_first(self):
        """A label names one column of its table. Of two ``pass/fail``
        columns the first used to be the verdict, and of two columns for one
        measurement the last used to be the reading, so a column copied from
        another run could replace a FAIL with a PASS, or a failing reading
        with a passing one, by where it was put; now neither order is read."""
        tables = {
            "copied corner first": (
                "corner-id",
                "| corner-id | corner-id | swing | pass/fail |",
                "| `tt_27c_3.30v` | `ss_125c_2.97v` | 0.38 | FAIL |",
            ),
            "copied corner second": (
                "corner-id",
                "| corner-id | corner-id | swing | pass/fail |",
                "| `ss_125c_2.97v` | `tt_27c_3.30v` | 0.38 | FAIL |",
            ),
            "passing verdict first": (
                "pass/fail",
                "| corner-id | swing | pass/fail | pass/fail |",
                "| `ss_125c_2.97v` | 0.38 | PASS | FAIL — swing min=0.4 (got 0.38) |",
            ),
            "passing verdict last": (
                "pass/fail",
                "| corner-id | swing | pass/fail | pass/fail |",
                "| `ss_125c_2.97v` | 0.38 | FAIL — swing min=0.4 (got 0.38) | PASS |",
            ),
            "verdicts either side of the reading": (
                "pass/fail",
                "| corner-id | pass/fail | swing | pass/fail |",
                "| `ss_125c_2.97v` | PASS | 0.38 | FAIL — swing min=0.4 (got 0.38) |",
            ),
            "passing reading first": (
                "swing",
                "| corner-id | swing | swing | pass/fail |",
                "| `ss_125c_2.97v` | 0.41 | 0.38 | FAIL — swing min=0.4 (got 0.38) |",
            ),
            "passing reading last": (
                "swing",
                "| corner-id | swing | swing | pass/fail |",
                "| `ss_125c_2.97v` | 0.38 | 0.41 | FAIL — swing min=0.4 (got 0.38) |",
            ),
            "identical copy": (
                "swing",
                "| corner-id | swing | pass/fail | swing |",
                "| `ss_125c_2.97v` | 0.38 | FAIL — swing min=0.4 (got 0.38) | 0.38 |",
            ),
        }
        for where, (label, header, row) in tables.items():
            with self.subTest(where=where):
                record = _result_record(header, "|---|---|---|---|", row)
                with self.assertRaises(cmp_mod.RecordError) as caught:
                    cmp_mod.parse_results(record)
                self.assertEqual(
                    str(caught.exception),
                    f"result.md: column {label!r} is named more than once"
                    " in a per-corner result table header",
                )

    def test_label_repeated_across_tables_or_outside_the_field_is_not_a_repeat(self):
        """The one-column rule is per header. A second table under **Result**
        names its own columns, the first table's labels among them, and a
        table outside the field is not read, whatever its header repeats."""
        record = _result_record(
            "| corner-id | swing | pass/fail |",
            "|---|---|---|",
            "| `tt_27c_3.30v` | 0.5 | PASS |",
            "",
            "| corner-id | pass/fail | swing |",
            "|---|---|---|",
            "| `ss_125c_2.97v` | FAIL | 0.38 |",
        )
        expected = (
            ["swing"],
            {"tt_27c_3.30v": {"swing": 0.5}, "ss_125c_2.97v": {"swing": 0.38}},
            {"tt_27c_3.30v": "PASS", "ss_125c_2.97v": "FAIL"},
        )
        self.assertEqual(cmp_mod.parse_results(record), expected)
        note = (
            "\n## Comparison to the previous run\n\n"
            "| corner-id | swing | swing | pass/fail | pass/fail |\n"
            "|---|---|---|---|---|\n"
            "| `ff_-40c_3.63v` | 0.52 | 0.9 | PASS | FAIL |\n"
        )
        noted = cmp_mod.Record(path=record.path, text=record.text + note)
        self.assertEqual(cmp_mod.parse_results(noted), expected)

    def test_second_row_for_a_corner_is_an_error_wherever_it_sits(self):
        """A corner-id has one row. Whichever of two rows came last used to
        supply the readings and the verdict, so a copy of another run's row
        could replace a FAIL with a PASS; now neither order is read."""
        header = ("| corner-id | swing | vcm | pass/fail |", "|---|---|---|---|")
        other = "| `tt_27c_3.30v` | 0.5 | 3.05 | PASS |"
        failing = "| `ss_125c_2.97v` | 0.38 | 3.06 | FAIL — swing min=0.4 (got 0.38) |"
        passing = "| `ss_125c_2.97v` | 0.41 | 3.06 | PASS |"
        tables = {
            "passing copy first": (*header, passing, failing, other),
            "passing copy last": (*header, failing, other, passing),
            "identical copy": (*header, failing, failing),
            "copy without a verdict cell": (*header, failing, "| `ss_125c_2.97v` | 0.41 | 3.06 |"),
            "copy without the backquotes": (*header, failing, passing.replace("`", "")),
            "copy under a second header": (
                *header,
                failing,
                "",
                "| corner-id | idd | pass/fail |",
                "|---|---|---|",
                "| `ss_125c_2.97v` | 0.01 | PASS |",
            ),
        }
        for where, lines in tables.items():
            with self.subTest(where=where):
                record = _result_record(*lines)
                with self.assertRaises(cmp_mod.RecordError) as caught:
                    cmp_mod.parse_results(record)
                self.assertEqual(
                    str(caught.exception),
                    "result.md: corner-id 'ss_125c_2.97v' has more than one row"
                    " in the per-corner result table",
                )

    def test_short_row_repeating_a_corner_is_still_skipped(self):
        """A row missing a measurement cell is not a point, so it is not a
        second row for its corner either: before or after the full row it
        is skipped, and the full row's readings and verdict stand."""
        header = ("| corner-id | swing | vcm | pass/fail |", "|---|---|---|---|")
        full = "| `ss_125c_2.97v` | 0.38 | 3.06 | FAIL |"
        short = "| `ss_125c_2.97v` | 0.41 |"
        for where, rows in (("before", (short, full)), ("after", (full, short))):
            with self.subTest(short_row=where):
                names, values, verdicts = cmp_mod.parse_results(_result_record(*header, *rows))
                self.assertEqual(names, ["swing", "vcm"])
                self.assertEqual(values, {"ss_125c_2.97v": {"swing": 0.38, "vcm": 3.06}})
                self.assertEqual(verdicts, {"ss_125c_2.97v": "FAIL"})

    def test_header_on_the_result_line_itself_is_not_a_table_row(self):
        """A table row is a line of its own: text after ``- **Result**:`` is
        the field's inline value, so rows under it have no header."""
        record = cmp_mod.Record(
            path=Path("inline.md"),
            text="- **Result**: | corner-id | swing | pass/fail |\n"
            "  |---|---|---|\n"
            "  | `tt_27c_3.30v` | 0.5 | PASS |\n",
        )
        with self.assertRaises(cmp_mod.RecordError):
            cmp_mod.parse_results(record)

    def test_record_without_a_result_table_is_an_error(self):
        record = cmp_mod.Record(path=Path("records/empty.md"), text="# Record\n\nno tables here\n")
        with self.assertRaises(cmp_mod.RecordError) as caught:
            cmp_mod.parse_results(record)
        self.assertIn(str(record.path), str(caught.exception))

    def test_provenance_is_reported(self):
        record = _record(
            "20260101-000000-abcdef1",
            "extracted — DUT `layout/sim/x.spice`",
            [("tt_27c_3.30v", "0.5", "3.05", "PASS")],
        )
        self.assertEqual(cmp_mod.provenance(record), "extracted")

    def test_provenance_falls_back_when_unstated(self):
        record = cmp_mod.Record(
            path=Path("a.md"), text="# Record\n\n- **Record ID**: 20260101-000000-abcdef1\n"
        )
        self.assertEqual(cmp_mod.provenance(record), "(unstated)")

    def test_provenance_is_the_first_line_of_its_field(self):
        """The label is what the field states on its own line: a detail
        wrapped onto the next line is left out like one after the dash, and
        a field stating nothing on that line is unstated."""
        wrapped = cmp_mod.Record(
            path=Path("wrapped.md"),
            text="- **Netlist provenance**: extracted\n  — DUT `layout/sim/x.spice`\n",
        )
        self.assertEqual(cmp_mod.provenance(wrapped), "extracted")
        bare = cmp_mod.Record(
            path=Path("bare.md"), text="- **Netlist provenance**:\n  extracted\n"
        )
        self.assertEqual(cmp_mod.provenance(bare), "(unstated)")


class CompareTests(unittest.TestCase):
    def setUp(self):
        a = _record(
            "20260101-000000-abcdef1",
            "schematic",
            [
                ("tt_27c_3.30v", "0.500", "3.05", "PASS"),
                ("ss_125c_2.97v", "0.400", "3.06", "PASS"),
            ],
        )
        b = _record(
            "20260102-000000-abcdef2",
            "extracted",
            [
                ("tt_27c_3.30v", "0.510", "3.05", "PASS"),
                ("ss_125c_2.97v", "0.380", "3.06", "FAIL"),
            ],
        )
        self.a = cmp_mod.parse_results(a)
        self.b = cmp_mod.parse_results(b)

    def test_worst_absolute_delta_and_its_corner(self):
        rows, unmatched, verdicts = cmp_mod.compare(self.a, self.b)
        by_name = {row["measurement"]: row for row in rows}
        swing = by_name["swing"]
        self.assertEqual(swing["abs"]["corner"], "ss_125c_2.97v")
        self.assertAlmostEqual(swing["abs"]["delta"], -0.02, places=9)
        self.assertAlmostEqual(swing["abs"]["rel"], -5.0, places=6)
        self.assertEqual(unmatched, [])
        self.assertEqual(verdicts, ["ss_125c_2.97v: PASS -> FAIL"])

    def test_worst_relative_delta_can_differ_from_worst_absolute(self):
        a, b = _pair(
            "split",
            [
                ("tt_27c_3.30v", "1.000", "1.030", "3.05", "3.05"),
                ("ss_125c_2.97v", "0.100", "0.120", "3.06", "3.06"),
            ],
        )
        rows, _, _ = cmp_mod.compare(a, b)
        swing = _row(rows, "swing")
        self.assertEqual(swing["abs"]["corner"], "tt_27c_3.30v")
        self.assertAlmostEqual(swing["abs"]["delta"], 0.030, places=9)
        self.assertAlmostEqual(swing["abs"]["rel"], 3.0, places=6)
        self.assertEqual(swing["rel"]["corner"], "ss_125c_2.97v")
        self.assertAlmostEqual(swing["rel"]["rel"], 20.0, places=6)

    def test_zero_baseline_counts_for_absolute_delta_only(self):
        a, b = _pair(
            "zero",
            [
                ("ff_-40c_3.63v", "0.000", "0.050", "3.05", "3.05"),
                ("ss_125c_2.97v", "0.400", "0.380", "3.06", "3.06"),
            ],
        )
        rows, _, _ = cmp_mod.compare(a, b)
        swing = _row(rows, "swing")
        self.assertEqual(swing["abs"]["corner"], "ff_-40c_3.63v")
        self.assertAlmostEqual(swing["abs"]["delta"], 0.050, places=9)
        self.assertTrue(math.isnan(swing["abs"]["rel"]))
        self.assertEqual(swing["rel"]["corner"], "ss_125c_2.97v")
        self.assertAlmostEqual(swing["rel"]["rel"], -5.0, places=6)

    def test_ties_go_to_the_first_sorted_corner(self):
        a, b = _pair(
            "tie",
            [
                ("ff_-40c_3.63v", "0.500", "0.750", "1.000", "1.500"),
                ("tt_27c_3.30v", "0.250", "0.500", "2.000", "3.000"),
            ],
        )
        rows, _, _ = cmp_mod.compare(a, b)
        swing = _row(rows, "swing")
        self.assertEqual(swing["abs"]["corner"], "ff_-40c_3.63v")
        self.assertEqual(swing["abs"]["delta"], 0.25)
        self.assertEqual(swing["rel"]["corner"], "tt_27c_3.30v")
        vcm = _row(rows, "vcm")
        self.assertEqual(vcm["abs"]["corner"], "tt_27c_3.30v")
        self.assertEqual(vcm["rel"]["corner"], "ff_-40c_3.63v")
        self.assertEqual(vcm["rel"]["rel"], 50.0)

    def test_invalid_pair_is_omitted_from_both_winners(self):
        a, b = _pair(
            "gap",
            [
                ("ff_-40c_3.63v", "0.500", "n/a", "n/a", "3.10"),
                ("ss_125c_2.97v", "0.400", "0.380", "3.06", "3.07"),
            ],
        )
        rows, _, _ = cmp_mod.compare(a, b)
        for name in ("swing", "vcm"):
            row = _row(rows, name)
            self.assertEqual(row["abs"]["corner"], "ss_125c_2.97v", name)
            self.assertEqual(row["rel"]["corner"], "ss_125c_2.97v", name)
        self.assertAlmostEqual(_row(rows, "swing")["abs"]["delta"], -0.020, places=9)
        self.assertAlmostEqual(_row(rows, "vcm")["abs"]["delta"], 0.010, places=9)

    def test_identical_records_report_zero_delta(self):
        rows, _, verdicts = cmp_mod.compare(self.a, self.a)
        self.assertEqual(verdicts, [])
        for row in rows:
            self.assertEqual(row["abs"]["delta"], 0.0)

    def test_measurement_filter_preserves_baseline_order_and_repeated_columns(self):
        baseline = (["vcm", "swing", "vcm"], *self.a[1:])
        for wanted, expected in [
            ([], ["vcm", "swing", "vcm"]),
            (["swing", "vcm", "swing"], ["vcm", "swing", "vcm"]),
            (["vcm"], ["vcm", "vcm"]),
        ]:
            with self.subTest(wanted=wanted):
                rows, _, _ = cmp_mod.compare(baseline, self.b, wanted)
                self.assertEqual([row["measurement"] for row in rows], expected)

    def test_measurement_filter_reports_each_missing_name_in_request_order(self):
        candidate = (["vcm", "gain"], *self.b[1:])
        with self.assertRaises(cmp_mod.RecordError) as caught:
            cmp_mod.compare(self.a, candidate, ["swing", "vcm", "gain", "swing"])
        self.assertEqual(
            str(caught.exception),
            "measurement(s) not in both records: ['swing', 'gain', 'swing']",
        )

    def test_corner_present_in_only_one_record_is_reported(self):
        c = _record(
            "20260103-000000-abcdef3",
            "extracted",
            [
                ("tt_27c_3.30v", "0.500", "3.05", "PASS"),
                ("ff_-40c_3.63v", "0.520", "3.04", "PASS"),
            ],
        )
        _, unmatched, _ = cmp_mod.compare(self.a, cmp_mod.parse_results(c))
        self.assertEqual(unmatched, ["ss_125c_2.97v", "ff_-40c_3.63v"])

    def test_disjoint_records_are_an_error(self):
        d = _record(
            "20260104-000000-abcdef4",
            "extracted",
            [("ff_-40c_3.63v", "0.52", "3.04", "PASS")],
        )
        with self.assertRaises(cmp_mod.RecordError):
            cmp_mod.compare(self.a, cmp_mod.parse_results(d))

    def test_complete_pair_counts_every_shared_corner(self):
        rows, unmatched, _ = cmp_mod.compare(self.a, self.b)
        self.assertEqual(unmatched, [])
        for name in ("swing", "vcm"):
            row = _row(rows, name)
            self.assertEqual((row["pairs"], row["shared"]), (2, 2), name)

    def test_pair_count_is_out_of_the_shared_corners_not_the_union(self):
        a = _record(
            "20260107-000000-abcdef7",
            "schematic",
            [
                ("ff_-40c_3.63v", "0.520", "3.04", "PASS"),
                ("ss_125c_2.97v", "0.400", "3.06", "PASS"),
                ("tt_27c_3.30v", "0.500", "3.05", "PASS"),
            ],
        )
        b = _record(
            "20260108-000000-abcdef8",
            "extracted",
            [
                ("sf_27c_3.30v", "0.490", "3.05", "PASS"),
                ("ss_125c_2.97v", "n/a", "3.07", "ERROR"),
                ("tt_27c_3.30v", "0.510", "3.05", "PASS"),
            ],
        )
        rows, unmatched, verdicts = cmp_mod.compare(
            cmp_mod.parse_results(a), cmp_mod.parse_results(b)
        )
        self.assertEqual(unmatched, ["ff_-40c_3.63v", "sf_27c_3.30v"])
        self.assertEqual(verdicts, ["ss_125c_2.97v: PASS -> ERROR"])
        swing = _row(rows, "swing")
        self.assertEqual((swing["pairs"], swing["shared"]), (1, 2))
        self.assertEqual(swing["abs"]["corner"], "tt_27c_3.30v")
        self.assertAlmostEqual(swing["abs"]["delta"], 0.010, places=9)
        vcm = _row(rows, "vcm")
        self.assertEqual((vcm["pairs"], vcm["shared"]), (2, 2))
        self.assertEqual(vcm["abs"]["corner"], "ss_125c_2.97v")

    def test_partial_record_against_itself_shows_its_gap_only_in_the_count(self):
        a, _ = _pair(
            "self",
            [
                ("ff_-40c_3.63v", "n/a", "n/a", "n/a", "n/a"),
                ("ss_125c_2.97v", "0.400", "0.400", "3.06", "3.06"),
                ("tt_27c_3.30v", "0.500", "0.500", "3.05", "3.05"),
            ],
        )
        rows, unmatched, verdicts = cmp_mod.compare(a, a)
        self.assertEqual(unmatched, [])
        self.assertEqual(verdicts, [])
        for name in ("swing", "vcm"):
            row = _row(rows, name)
            self.assertEqual((row["pairs"], row["shared"]), (2, 3), name)
            self.assertEqual(row["abs"]["delta"], 0.0, name)

    def test_measurement_without_a_usable_pair_keeps_its_row(self):
        a, b = _pair(
            "none",
            [
                ("ff_-40c_3.63v", "0.500", "0.510", "3.05", "n/a"),
                ("ss_125c_2.97v", "0.400", "0.380", "n/a", "3.07"),
            ],
        )
        rows, unmatched, verdicts = cmp_mod.compare(a, b)
        self.assertEqual([row["measurement"] for row in rows], ["swing", "vcm"])
        vcm = _row(rows, "vcm")
        self.assertEqual((vcm["pairs"], vcm["shared"]), (0, 2))
        self.assertIsNone(vcm["abs"])
        self.assertIsNone(vcm["rel"])
        swing = _row(rows, "swing")
        self.assertEqual((swing["pairs"], swing["shared"]), (2, 2))
        self.assertEqual(swing["abs"]["corner"], "ss_125c_2.97v")

        text = cmp_mod.render(
            rows, "demo", "a", "b", "schematic", "extracted", unmatched, verdicts
        )
        self.assertIn("| `vcm` | 0/2 | n/a | n/a | n/a | n/a | n/a | n/a |", text)
        self.assertIn(
            "| `swing` | 2/2 | 0.4 | 0.38 | -0.02 | -5 | `ss_125c_2.97v` | -5 @ `ss_125c_2.97v` |",
            text,
        )

    def test_non_finite_corner_is_not_a_pair_and_cannot_hide_a_finite_delta(self):
        a, b = _pair(
            "inf",
            [
                ("ff_-40c_3.63v", "inf", "inf", "3.05", "-inf"),
                ("tt_27c_3.30v", "1", "2", "3.00", "3.10"),
            ],
        )
        rows, unmatched, verdicts = cmp_mod.compare(a, b)
        for name in ("swing", "vcm"):
            row = _row(rows, name)
            self.assertEqual((row["pairs"], row["shared"]), (1, 2), name)
            self.assertEqual(row["abs"]["corner"], "tt_27c_3.30v", name)
            self.assertEqual(row["rel"]["corner"], "tt_27c_3.30v", name)
        text = cmp_mod.render(
            rows, "demo", "a", "b", "schematic", "extracted", unmatched, verdicts
        )
        self.assertIn(
            "| `swing` | 1/2 | 1 | 2 | 1 | 100 | `tt_27c_3.30v` | 100 @ `tt_27c_3.30v` |",
            text,
        )

    def test_measurement_without_a_finite_pair_reports_unavailable_extrema(self):
        a, b = _pair(
            "nofinite",
            [
                ("ff_-40c_3.63v", "-inf", "0.510", "3.05", "3.05"),
                ("ss_125c_2.97v", "1e999", "0.380", "3.06", "3.07"),
            ],
        )
        rows, unmatched, verdicts = cmp_mod.compare(a, b)
        swing = _row(rows, "swing")
        self.assertEqual((swing["pairs"], swing["shared"]), (0, 2))
        self.assertIsNone(swing["abs"])
        self.assertIsNone(swing["rel"])
        text = cmp_mod.render(
            rows, "demo", "a", "b", "schematic", "extracted", unmatched, verdicts
        )
        self.assertIn("| `swing` | 0/2 | n/a | n/a | n/a | n/a | n/a | n/a |", text)

    def test_all_zero_baseline_renders_an_unavailable_relative_delta(self):
        a, b = _pair("flat", [("tt_27c_3.30v", "0.000", "0.050", "3.05", "3.05")])
        rows, unmatched, verdicts = cmp_mod.compare(a, b)
        text = cmp_mod.render(
            rows, "demo", "a", "b", "schematic", "extracted", unmatched, verdicts
        )
        self.assertIn("| `swing` | 1/1 | 0 | 0.05 | 0.05 | n/a | `tt_27c_3.30v` | n/a |", text)

    def test_lookup_inputs_are_built_once_per_comparison(self):
        a, b = _pair(
            "once",
            [
                ("ff_-40c_3.63v", "0.000", "0.010", "3.05", "3.06"),
                ("ss_125c_2.97v", "0.400", "0.380", "3.06", "3.07"),
            ],
        )
        made_set = mock.Mock(side_effect=set)
        made_float = mock.Mock(side_effect=float)
        with mock.patch.object(builtins, "set", made_set), mock.patch.object(
            builtins, "float", made_float
        ):
            rows, unmatched, _ = cmp_mod.compare(a, b)
        self.assertEqual(made_set.call_count, 1)
        self.assertEqual(made_float.call_count, 1)
        self.assertEqual(unmatched, [])
        swing = _row(rows, "swing")
        self.assertEqual(swing["pairs"], 2)
        self.assertEqual(swing["abs"]["corner"], "ss_125c_2.97v")
        self.assertEqual(swing["rel"]["corner"], "ss_125c_2.97v")

    def test_render_emits_one_row_per_measurement(self):
        rows, unmatched, verdicts = cmp_mod.compare(self.a, self.b)
        text = cmp_mod.render(
            rows, "demo", "a", "b", "schematic", "extracted", unmatched, verdicts
        )
        self.assertIn("| `swing` | 2/2 |", text)
        self.assertIn("| `vcm` | 2/2 |", text)
        self.assertIn("| measurement | pairs | baseline @ worst |", text)
        table = [line for line in text.splitlines() if line.startswith("|")]
        self.assertEqual({line.count("|") for line in table}, {9})
        self.assertIn("ss_125c_2.97v: PASS -> FAIL", text)
        self.assertIn("- baseline  `a` — netlist provenance: schematic", text)
        self.assertIn("- candidate `b` — netlist provenance: extracted", text)


class VerdictChangeTests(unittest.TestCase):
    """The verdict list reports a changed outcome. The message after ``ERROR``
    says why a point produced no result; a different reason is not a different
    outcome."""

    NO_REPORT = "ERROR — klt sim exit 1, no JSON report: }"
    REFUSED = "ERROR — klt sim exit 1, no JSON report: [batch_no_capacity] launch failed (exit 75)"
    LOW_SWING = "FAIL — swing min=0.4 (got 0.38)"
    HIGH_VCM = "FAIL — vcm max=3.3 (got 3.31)"

    def test_bare_and_annotated_errors_are_one_outcome(self):
        for cell in ("ERROR", "ERROR —", self.NO_REPORT, self.REFUSED):
            self.assertTrue(cmp_mod.is_error(cell), cell)
        for cell in (None, "", "PASS", "FAIL", self.LOW_SWING, "FAIL — ERROR_rate max=0 (got 1)"):
            self.assertFalse(cmp_mod.is_error(cell), cell)

    def test_point_that_errored_in_both_records_is_not_a_change(self):
        a, b = _verdict_pair(
            [
                ("ff_-40c_3.63v", "ERROR", self.NO_REPORT),
                ("ss_125c_2.97v", self.NO_REPORT, self.REFUSED),
                ("tt_27c_3.30v", self.REFUSED, "ERROR"),
            ]
        )
        for baseline, candidate in ((a, b), (b, a)):
            with self.subTest(baseline=baseline[2]["ss_125c_2.97v"]):
                rows, _, verdicts = cmp_mod.compare(baseline, candidate)
                self.assertEqual(verdicts, [])
                # The readings in those rows are still compared.
                for row in rows:
                    self.assertEqual((row["pairs"], row["shared"]), (3, 3), row["measurement"])
        # ...and each record still says which points errored, and why.
        self.assertEqual(a[2]["ss_125c_2.97v"], self.NO_REPORT)
        self.assertEqual(b[2]["ss_125c_2.97v"], self.REFUSED)

    def test_change_into_or_out_of_error_keeps_its_diagnostic_in_corner_order(self):
        a, b = _verdict_pair(
            [
                ("tt_27c_3.30v", self.LOW_SWING, "ERROR"),
                ("ss_125c_2.97v", "PASS", self.REFUSED),
                ("sf_27c_3.30v", self.REFUSED, self.NO_REPORT),
                ("ff_-40c_3.63v", self.NO_REPORT, "PASS"),
            ]
        )
        _, _, verdicts = cmp_mod.compare(a, b)
        self.assertEqual(
            verdicts,
            [
                f"ff_-40c_3.63v: {self.NO_REPORT} -> PASS",
                f"ss_125c_2.97v: PASS -> {self.REFUSED}",
                f"tt_27c_3.30v: {self.LOW_SWING} -> ERROR",
            ],
        )

    def test_different_failed_limits_are_a_change(self):
        a, b = _verdict_pair(
            [
                ("ss_125c_2.97v", self.LOW_SWING, self.HIGH_VCM),
                ("tt_27c_3.30v", self.LOW_SWING, self.LOW_SWING),
            ]
        )
        _, _, verdicts = cmp_mod.compare(a, b)
        self.assertEqual(verdicts, [f"ss_125c_2.97v: {self.LOW_SWING} -> {self.HIGH_VCM}"])

    def test_missing_verdict_is_reported_beside_an_error(self):
        a, b = _verdict_pair([("tt_27c_3.30v", self.NO_REPORT, self.REFUSED)])
        unstated = (*b[:2], {})
        _, _, verdicts = cmp_mod.compare(a, unstated)
        self.assertEqual(verdicts, [f"tt_27c_3.30v: {self.NO_REPORT} -> ?"])
        _, _, verdicts = cmp_mod.compare(unstated, a)
        self.assertEqual(verdicts, [f"tt_27c_3.30v: ? -> {self.NO_REPORT}"])
        _, _, verdicts = cmp_mod.compare(unstated, unstated)
        self.assertEqual(verdicts, [])


class MainTests(unittest.TestCase):
    A = "20260101-000000-abcdef1"
    B = "20260102-000000-abcdef2"

    def setUp(self):
        self.dir = make_temp_dir(self)
        records = self.dir / "demo" / "records"
        records.mkdir(parents=True)
        self.a = _write_record(
            records / f"{self.A}.md",
            self.A,
            "schematic",
            [("tt_27c_3.30v", "0.500", "3.05", "PASS")],
        )
        self.b = _write_record(
            records / f"{self.B}.md",
            self.B,
            "extracted",
            [("tt_27c_3.30v", "0.510", "3.05", "PASS")],
        )

    def _main(self, *argv: str) -> tuple[int, str, str]:
        err = io.StringIO()
        with mock.patch.object(cmp_mod, "SIM_DIR", self.dir), contextlib.redirect_stderr(err):
            code, out = run_cli(cmp_mod.main, argv)
        return code, out, err.getvalue()

    def test_each_record_is_read_once_per_comparison(self):
        with mock.patch.object(Path, "read_text", autospec=True, side_effect=Path.read_text) as read:
            code, out, _ = self._main("demo", self.A, self.B)
        self.assertEqual(code, 0)
        self.assertCountEqual(read.call_args_list, [mock.call(self.a), mock.call(self.b)])
        self.assertIn("| `swing` | 1/1 |", out)
        self.assertIn(f"- baseline  `{self.A}` — netlist provenance: schematic", out)
        self.assertIn(f"- candidate `{self.B}` — netlist provenance: extracted", out)

    def test_each_record_is_scanned_for_fields_once_per_comparison(self):
        """The result table and the provenance label come out of one scan of
        a record's text."""
        with mock.patch.object(cmp_mod, "field_blocks", wraps=cmp_mod.field_blocks) as scan:
            code, _, _ = self._main("demo", self.A, self.B)
        self.assertEqual(code, 0)
        self.assertEqual(
            scan.call_args_list, [mock.call(self.a.read_text()), mock.call(self.b.read_text())]
        )

    def test_record_compared_with_itself_is_read_and_parsed_once(self):
        """One id in both roles names one file: it is read, scanned and
        parsed once, and that one table and that one provenance label stand
        on both sides of the report."""
        reads = mock.patch.object(Path, "read_text", autospec=True, side_effect=Path.read_text)
        scans = mock.patch.object(cmp_mod, "field_blocks", wraps=cmp_mod.field_blocks)
        parses = mock.patch.object(cmp_mod, "parse_results", wraps=cmp_mod.parse_results)
        with reads as read, scans as scan, parses as parse:
            code, out, err = self._main("demo", self.A, self.A)
        self.assertEqual((code, err), (0, ""))
        read.assert_called_once_with(self.a)
        scan.assert_called_once_with(self.a.read_text())
        parse.assert_called_once()
        self.assertIn(f"- baseline  `{self.A}` — netlist provenance: schematic", out)
        self.assertIn(f"- candidate `{self.A}` — netlist provenance: schematic", out)
        self.assertIn("| `swing` | 1/1 | 0.5 | 0.5 | 0 | 0 | `tt_27c_3.30v` |", out)
        self.assertIn("Per-corner verdict changes: none", out)

    def test_record_compared_with_itself_is_still_compared(self):
        """Standing on both sides does not skip the comparison: the
        measurement filter still selects, and still refuses a name the
        record does not measure."""
        code, out, err = self._main("demo", self.A, self.A, "--measurements", "vcm")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(
            [line for line in out.splitlines() if line.startswith("| `")],
            ["| `vcm` | 1/1 | 3.05 | 3.05 | 0 | 0 | `tt_27c_3.30v` | 0 @ `tt_27c_3.30v` |"],
        )
        code, out, err = self._main("demo", self.A, self.A, "--measurements", "nope")
        self.assertEqual((code, out), (1, ""))
        self.assertEqual(err, "error: measurement(s) not in both records: ['nope']\n")

    def test_record_text_is_released_once_its_table_is_read(self):
        """A record's text and fields go as soon as its table and provenance
        label are out of them: the baseline's are gone before the candidate
        is read, and the comparison runs holding neither file."""
        records: list[weakref.ref] = []
        held: dict[str, list[int]] = {"read": [], "compare": []}
        load_record, compare = cmp_mod.load_record, cmp_mod.compare

        def alive() -> int:
            gc.collect()
            return sum(record() is not None for record in records)

        def loading(path: Path) -> cmp_mod.Record:
            held["read"].append(alive())
            record = load_record(path)
            records.append(weakref.ref(record))
            return record

        def comparing(*args):
            held["compare"].append(alive())
            return compare(*args)

        with mock.patch.object(cmp_mod, "load_record", loading), mock.patch.object(
            cmp_mod, "compare", comparing
        ):
            code, out, err = self._main("demo", self.A, self.B)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(held, {"read": [0, 0], "compare": [0]})
        self.assertIn("| `swing` | 1/1 | 0.5 | 0.51 |", out)
        self.assertIn(f"- baseline  `{self.A}` — netlist provenance: schematic", out)
        self.assertIn(f"- candidate `{self.B}` — netlist provenance: extracted", out)

    def test_note_quoting_a_corner_leaves_the_report_unchanged(self):
        """A note appended to either record file, quoting a corner under the
        per-corner table's own heading, changes nothing the comparison
        prints: both measurements stay, with the deltas the **Result**
        fields give, and no verdict moves."""
        expected = self._main("demo", self.A, self.B)
        self.assertEqual((expected[0], expected[2]), (0, ""))
        self.assertIn("| `swing` | 1/1 | 0.5 | 0.51 |", expected[1])
        self.assertIn("| `vcm` | 1/1 | 3.05 | 3.05 |", expected[1])
        self.assertIn("Per-corner verdict changes: none", expected[1])
        for noted in (self.a, self.b):
            original = noted.read_text()
            noted.write_text(original + NOTE)
            with self.subTest(noted=noted.name):
                self.assertEqual(self._main("demo", self.A, self.B), expected)
            noted.write_text(original)

    def test_table_found_only_in_a_note_is_still_a_missing_table(self):
        """A record whose **Result** field holds no per-corner table has
        none, whatever a note under it tabulates."""
        self.b.write_text(
            f"# Record {self.B}\n\n- **Record ID**: {self.B}\n"
            "- **Result**: see the note below\n" + NOTE
        )
        code, out, err = self._main("demo", self.A, self.B)
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertEqual(err, f"error: {self.b}: no per-corner result table found\n")

    def test_repeated_corner_in_either_record_exits_one_without_a_report(self):
        """A second row for a corner in the baseline or in the candidate is
        reported against that file and prints no table, whichever side of
        the row it repeats it sits on."""
        expected = self._main("demo", self.A, self.B)
        self.assertEqual((expected[0], expected[2]), (0, ""))
        repeat = "  | `tt_27c_3.30v` | 0.490 | 3.05 | FAIL |\n"
        for repeated in (self.a, self.b):
            original = repeated.read_text()
            row = next(
                line for line in original.splitlines(True) if line.startswith("  | `tt_27c_3.30v` |")
            )
            for where, rows in (("before", repeat + row), ("after", row + repeat)):
                repeated.write_text(original.replace(row, rows))
                with self.subTest(repeated=repeated.name, copy=where):
                    code, out, err = self._main("demo", self.A, self.B)
                    self.assertEqual(code, 1)
                    self.assertEqual(out, "")
                    self.assertEqual(
                        err,
                        f"error: {repeated}: corner-id 'tt_27c_3.30v' has more than one"
                        " row in the per-corner result table\n",
                    )
            repeated.write_text(original)
        self.assertEqual(self._main("demo", self.A, self.B), expected)

    def test_missing_baseline_table_is_reported_before_reading_candidate(self):
        self.a.write_text("# Record\n")
        self.b.write_bytes(b"\xff")

        with mock.patch.object(Path, "read_text", autospec=True, side_effect=Path.read_text) as read:
            code, out, err = self._main("demo", self.A, self.B)

        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertEqual(err, f"error: {self.a}: no per-corner result table found\n")
        read.assert_called_once_with(self.a)

    def test_unknown_measurement_exits_one_without_a_report(self):
        code, out, err = self._main("demo", self.A, self.B, "--measurements", "nope")
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("error: measurement(s) not in both records: ['nope']", err)

    def test_unknown_record_exits_one_without_a_report(self):
        with mock.patch.object(Path, "read_text", autospec=True, side_effect=Path.read_text) as read:
            code, out, err = self._main("demo", self.A, "20260103-000000-abcdef3")
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("error: no such record:", err)
        read.assert_not_called()


class CommittedRecordTests(unittest.TestCase):
    """The incomplete clamp C-V record against the complete one it re-runs.

    Records are append-only evidence, so this pair is stable: the candidate
    states "45 point full-factorial grid ... 25 completed", and the count
    printed beside the delta has to say the same thing.
    """

    BASELINE = "20260819-053140-72b44e8"
    CANDIDATE = "20261221-071332-d655221"
    #: The 45-point grid run that superseded ``CANDIDATE``, and the points the
    #: batch fleet refused in it that ``CANDIDATE`` had not completed either.
    GRID = "20261221-183056-1363542"
    ERRORED_IN_BOTH = ["fs_27c_2.97v", "fs_27c_3.63v", "ss_27c_2.97v"]

    def test_partial_clamp_cv_record_reports_25_of_45_pairs(self):
        code, out = run_cli(
            cmp_mod.main,
            ("esd-diode-clamp-cv", self.BASELINE, self.CANDIDATE, "--measurements", "cap_base_opv"),
        )
        self.assertEqual(code, 0)
        self.assertIn(
            "| `cap_base_opv` | 25/45 | 3.223359e-14 | 3.223359e-14 | 0 | 0 | "
            "`ff_-40c_2.97v` | 0 @ `ff_-40c_2.97v` |",
            out,
        )

    def test_partial_clamp_cv_record_against_itself_still_reports_25_of_45(self):
        code, out = run_cli(cmp_mod.main, ("esd-diode-clamp-cv", self.CANDIDATE, self.CANDIDATE))
        self.assertEqual(code, 0)
        rows = [line for line in out.splitlines() if line.startswith("| `")]
        self.assertEqual(len(rows), 8)
        for line in rows:
            self.assertIn(" | 25/45 | ", line)
        self.assertIn("Per-corner verdict changes: none", out)

    def test_clamp_cv_points_that_errored_in_both_runs_are_not_verdict_changes(self):
        """26 verdict cells differ between the 25/45 record and the grid run,
        but at three of those points neither run produced a result: only the
        diagnostic differs, so 23 outcomes changed."""
        baseline, candidate = (
            cmp_mod.parse_results(
                cmp_mod.load_record(cmp_mod.record_path("esd-diode-clamp-cv", record_id))
            )
            for record_id in (self.CANDIDATE, self.GRID)
        )
        before, after = baseline[2], candidate[2]
        differing = sorted(corner for corner in before if before[corner] != after[corner])
        self.assertEqual(len(differing), 26)

        rows, unmatched, verdicts = cmp_mod.compare(baseline, candidate)
        self.assertEqual(unmatched, [])
        self.assertEqual(
            [(row["pairs"], row["shared"], row["abs"]["delta"]) for row in rows],
            [(19, 45, 0.0)] * 8,
        )
        self.assertEqual(
            [entry.partition(": ")[0] for entry in verdicts],
            [corner for corner in differing if corner not in self.ERRORED_IN_BOTH],
        )
        self.assertEqual(len(verdicts), 23)
        completed = [entry for entry in verdicts if entry.endswith(" -> PASS")]
        refused = [entry for entry in verdicts if ": PASS -> ERROR — " in entry]
        self.assertEqual((len(completed), len(refused)), (17, 6))
        for entry in completed:
            self.assertIn(": ERROR — klt sim exit 1, no JSON report: } -> PASS", entry)
        for entry in refused:
            self.assertIn("[batch_no_capacity]", entry)
        # Both records still identify the three points as errored, each with
        # its own diagnostic.
        for corner in self.ERRORED_IN_BOTH:
            with self.subTest(corner=corner):
                self.assertEqual(before[corner], "ERROR — klt sim exit 1, no JSON report: }")
                self.assertTrue(cmp_mod.is_error(after[corner]))
                self.assertIn("[batch_no_capacity]", after[corner])


class NotedDriverEyeRecordTests(unittest.TestCase):
    """The extracted driver-eye record against the schematic one it re-runs,
    the pair ``measurements/characterization.md`` cites for its
    46-measurement delta table, with a note on a copy of the extracted one.

    The archive is append-only and is only read here: the note is appended
    to a copy in a temporary directory.
    """

    EXPERIMENT = "cml-driver-eye"
    BASELINE = "20260810-041436-a2c358b"
    CANDIDATE = "20260815-072956-34e5253"
    #: One corner and one measurement, quoting the *baseline's* reading: read
    #: as the candidate's, it zeroes the worst ``swing_c0`` delta.
    NOTE = (
        "\n## Comparison to the previous run\n\n"
        "| corner-id | swing_c0 | pass/fail |\n"
        "|---|---|---|\n"
        "| `ss_-40c_3.63v_742p5mbps` | 0.507237 | PASS |\n"
    )

    def test_note_on_a_copy_of_the_extracted_record_keeps_all_46_measurements(self):
        argv = (self.EXPERIMENT, self.BASELINE, self.CANDIDATE)
        code, committed = run_cli(cmp_mod.main, argv)
        self.assertEqual(code, 0)
        self.assertEqual(len([line for line in committed.splitlines() if line.startswith("| `")]), 46)
        self.assertIn(
            "| `swing_c0` | 90/90 | 0.507237 | 0.507287 | 5.000000e-05 | 0.00985733 | "
            "`ss_-40c_3.63v_742p5mbps` | 0.00985733 @ `ss_-40c_3.63v_742p5mbps` |",
            committed,
        )

        copies = make_temp_dir(self)
        records = copies / self.EXPERIMENT / "records"
        records.mkdir(parents=True)
        for record_id in (self.BASELINE, self.CANDIDATE):
            source = cmp_mod.record_path(self.EXPERIMENT, record_id)
            note = self.NOTE if record_id == self.CANDIDATE else ""
            (records / source.name).write_text(source.read_text() + note)
        with mock.patch.object(cmp_mod, "SIM_DIR", copies):
            code, noted = run_cli(cmp_mod.main, argv)
        self.assertEqual((code, noted), (0, committed))


class RepeatedMuxCornerTests(unittest.TestCase):
    """The extracted real-mux driver-eye record against the schematic one it
    supersedes: the pair ``measurements/characterization.md`` cites for the
    one graded verdict that changed, ``trise_ui_c2`` at the slow 2.97 V
    point. The schematic record's row for that corner, copied into a copy of
    the extracted record, used to decide by its position whether the change
    was reported.

    The archive is append-only and is only read here: the row is added to a
    copy in a temporary directory.
    """

    EXPERIMENT = "cml-driver-eye-realmux"
    BASELINE = "20261222-220307-f5b0f4f"
    CANDIDATE = "20261222-220344-f5b0f4f"
    CORNER = "ss_125c_2.97v_742p5mbps"

    def _corner_row(self, record_id: str) -> tuple[str, str]:
        """A committed record's text, and its one row for ``CORNER``."""
        text = cmp_mod.record_path(self.EXPERIMENT, record_id).read_text()
        rows = [line for line in text.splitlines(True) if line.startswith(f"  | `{self.CORNER}` |")]
        self.assertEqual(len(rows), 1, record_id)
        return text, rows[0]

    def test_schematic_row_copied_into_the_extracted_record_is_refused(self):
        argv = (self.EXPERIMENT, self.BASELINE, self.CANDIDATE)
        code, committed = run_cli(cmp_mod.main, argv)
        self.assertEqual(code, 0)
        rows = [line for line in committed.splitlines() if line.startswith("| `")]
        self.assertEqual(len(rows), 105)
        for line in rows:
            self.assertIn(" | 6/6 | ", line)
        self.assertIn(
            f"| `trise_ui_c2` | 6/6 | 0.197366 | 0.20341 | 0.006044 | 3.06233 | `{self.CORNER}` |",
            committed,
        )
        self.assertIn(
            f"Per-corner verdict changes: {self.CORNER}: PASS -> FAIL — "
            "trise_ui_c2 max=0.2 (got 0.20341); tfall_ui_c2 max=0.2 (got 0.20341)\n",
            committed,
        )

        baseline, schematic_row = self._corner_row(self.BASELINE)
        candidate, extracted_row = self._corner_row(self.CANDIDATE)
        self.assertTrue(schematic_row.endswith("| PASS |\n"))
        copies = make_temp_dir(self)
        records = copies / self.EXPERIMENT / "records"
        records.mkdir(parents=True)
        (records / f"{self.BASELINE}.md").write_text(baseline)
        edited = records / f"{self.CANDIDATE}.md"
        placements = {
            "first": schematic_row + extracted_row,
            "last": extracted_row + schematic_row,
            "last, without its verdict": (
                extracted_row + schematic_row.removesuffix(" PASS |\n") + "\n"
            ),
        }
        for where, rows in placements.items():
            edited.write_text(candidate.replace(extracted_row, rows))
            err = io.StringIO()
            with self.subTest(schematic_copy=where), mock.patch.object(
                cmp_mod, "SIM_DIR", copies
            ), contextlib.redirect_stderr(err):
                self.assertEqual(run_cli(cmp_mod.main, argv), (1, ""))
                self.assertEqual(
                    err.getvalue(),
                    f"error: {edited}: corner-id {self.CORNER!r} has more than one row"
                    " in the per-corner result table\n",
                )

    def test_schematic_record_against_itself_is_one_version_of_the_file(self):
        """The schematic record compared with itself is read once. Read
        twice, a file that changed in between -- here it turns into the
        extracted record -- reported one id as both ``schematic`` and
        ``extracted``, 0.006044 UI apart, with the graded verdict at the slow
        2.97 V point changing."""
        schematic, _ = self._corner_row(self.BASELINE)
        extracted, _ = self._corner_row(self.CANDIDATE)
        argv = (self.EXPERIMENT, self.BASELINE, self.BASELINE, "--measurements", "trise_ui_c2")
        with mock.patch.object(Path, "read_text", side_effect=[schematic, extracted]) as read:
            code, out = run_cli(cmp_mod.main, argv)
        self.assertEqual(code, 0)
        read.assert_called_once()
        self.assertIn(f"- baseline  `{self.BASELINE}` — netlist provenance: schematic", out)
        self.assertIn(f"- candidate `{self.BASELINE}` — netlist provenance: schematic", out)
        rows = [line for line in out.splitlines() if line.startswith("| `")]
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0].startswith("| `trise_ui_c2` | 6/6 | "), rows[0])
        self.assertIn(" | 0 | 0 | `", rows[0])
        self.assertNotIn("0.006044", out)
        self.assertIn("Per-corner verdict changes: none", out)


class RearrangedMuxColumnTests(unittest.TestCase):
    """The real-mux pair of ``RepeatedMuxCornerTests``, with a column of the
    per-corner table moved or copied instead of a row.

    Both records' ``pass/fail`` column moved beside the corner-id used to be
    read as the first of the 105 measurements, and each measurement as the
    column before it: ``trise_ui_c2``, in UI, took ``tfall_fix_c2``'s
    seconds, and the verdicts compared were the two records' ``icell_dc``
    readings, which agree -- so the worst rise-time delta moved to another
    corner and the one changed verdict was not reported, still with 6/6
    pairs throughout.

    The archive is append-only and is only read here: each rearranged table
    is written to a copy in a temporary directory.
    """

    EXPERIMENT = RepeatedMuxCornerTests.EXPERIMENT
    BASELINE = RepeatedMuxCornerTests.BASELINE
    CANDIDATE = RepeatedMuxCornerTests.CANDIDATE
    CORNER = RepeatedMuxCornerTests.CORNER
    FAIL = "FAIL — trise_ui_c2 max=0.2 (got 0.20341); tfall_ui_c2 max=0.2 (got 0.20341)"

    def _records(self) -> Path:
        """An empty ``records`` directory for copies of the pair, under a
        temporary stand-in for ``sim/``."""
        records = make_temp_dir(self) / self.EXPERIMENT / "records"
        records.mkdir(parents=True)
        return records

    def test_verdict_column_moved_beside_the_corner_id_compares_the_same(self):
        records = self._records()
        for record_id, verdict in ((self.BASELINE, "PASS"), (self.CANDIDATE, self.FAIL)):
            source = cmp_mod.record_path(self.EXPERIMENT, record_id)
            lines, start, table = _per_corner_table(source.read_text())
            self.assertEqual(len(table), 8, record_id)  # header, rule, six corners
            for cells in table:
                self.assertEqual(len(cells), 107, record_id)  # no cell was split
                cells.insert(1, cells.pop())
            moved = _with_per_corner_table(lines, start, table)
            self.assertIn("\n  | corner-id | pass/fail | ", moved)
            self.assertIn(f"\n  | `{self.CORNER}` | {verdict} | ", moved)
            # Nothing but the header row and the six corners' rows differs:
            # the rule's cells are all alike, and no other table is touched.
            changed = [a for a, b in zip(lines, moved.splitlines(True)) if a != b]
            self.assertEqual(changed, lines[start : start + 1] + lines[start + 2 : start + 8])
            (records / source.name).write_text(moved)

        for measurements in ((), ("--measurements", "trise_ui_c2")):
            argv = (self.EXPERIMENT, self.BASELINE, self.CANDIDATE, *measurements)
            with self.subTest(argv=argv):
                code, committed = run_cli(cmp_mod.main, argv)
                self.assertEqual(code, 0)
                self.assertIn(
                    "| `trise_ui_c2` | 6/6 | 0.197366 | 0.20341 | 0.006044 | 3.06233 | "
                    f"`{self.CORNER}` |",
                    committed,
                )
                self.assertIn(
                    f"Per-corner verdict changes: {self.CORNER}: PASS -> {self.FAIL}\n", committed
                )
                with mock.patch.object(cmp_mod, "SIM_DIR", records.parents[1]):
                    self.assertEqual(run_cli(cmp_mod.main, argv), (0, committed))

    def test_pipe_in_the_failing_verdict_never_shifts_a_reading(self):
        """The extracted record's one ``FAIL`` names two limits. With a pipe
        between them and the verdict column beside the corner-id,
        ``trise_ui_c2`` used to be read from ``tfall_fix_c2``'s cell, with
        6/6 pairs and exit 0. Escaped, the pipe is the verdict's own text
        and the report is the committed one in either position; bare, it
        splits the row, which is refused in either position."""
        argv = (self.EXPERIMENT, self.BASELINE, self.CANDIDATE, "--measurements", "trise_ui_c2")
        code, committed = run_cli(cmp_mod.main, argv)
        self.assertEqual(code, 0)
        self.assertEqual(committed.count(self.FAIL), 1)
        records = self._records()
        edited = records / f"{self.CANDIDATE}.md"
        refusal = (
            f"error: {edited}: the row for corner-id {self.CORNER!r} has more cells than"
            " the per-corner result table's header names"
            r" (write a pipe inside a cell as \| or &#124;)" "\n"
        )
        escaped = self.FAIL.replace(";", r" \|")
        bare = self.FAIL.replace(";", " |")
        outcomes = {
            escaped: (0, committed.replace(self.FAIL, escaped), ""),
            bare: (1, "", refusal),
        }
        for verdict, expected in outcomes.items():
            for beside_the_id in (False, True):
                for record_id in (self.BASELINE, self.CANDIDATE):
                    source = cmp_mod.record_path(self.EXPERIMENT, record_id)
                    lines, start, table = _per_corner_table(source.read_text())
                    for cells in table:
                        cells[-1] = cells[-1].replace(self.FAIL, verdict)
                        if beside_the_id:
                            cells.insert(1, cells.pop())
                    (records / source.name).write_text(_with_per_corner_table(lines, start, table))
                self.assertEqual(edited.read_text().count(verdict), 1)
                err = io.StringIO()
                with self.subTest(verdict=verdict, beside_the_id=beside_the_id), mock.patch.object(
                    cmp_mod, "SIM_DIR", records.parents[1]
                ), contextlib.redirect_stderr(err):
                    self.assertEqual((*run_cli(cmp_mod.main, argv), err.getvalue()), expected)

    def test_schematic_column_copied_into_the_extracted_record_is_refused(self):
        """Beside the extracted record's own column, the schematic record's
        ``pass/fail`` column used to hide the changed verdict when it came
        first, and its ``trise_ui_c2`` column to zero the worst delta when
        it came last. Both tables list the six corners in the same order, so
        a column is copied cell for cell."""
        argv = (self.EXPERIMENT, self.BASELINE, self.CANDIDATE)
        baseline = cmp_mod.record_path(self.EXPERIMENT, self.BASELINE).read_text()
        candidate = cmp_mod.record_path(self.EXPERIMENT, self.CANDIDATE).read_text()
        _, _, schematic = _per_corner_table(baseline)
        lines, start, extracted = _per_corner_table(candidate)
        self.assertEqual([cells[0] for cells in schematic], [cells[0] for cells in extracted])
        self.assertEqual(schematic[0], extracted[0])
        labels = [cell.strip() for cell in extracted[0]]
        corner = [cells[0].strip() for cells in extracted].index(f"`{self.CORNER}`")

        records = self._records()
        (records / f"{self.BASELINE}.md").write_text(baseline)
        edited = records / f"{self.CANDIDATE}.md"
        # What the two records hold under each label at the corner whose
        # verdict changed: the copy and the column it is put beside disagree.
        differing = {"pass/fail": ("PASS", self.FAIL), "trise_ui_c2": ("0.197366", "0.20341")}
        for label, cells_at_corner in differing.items():
            at = labels.index(label)
            self.assertEqual(
                (schematic[corner][at].strip(), extracted[corner][at].strip()), cells_at_corner
            )
            for where, beside in (("first", at), ("last", at + 1)):
                table = [
                    [*own[:beside], copied[at], *own[beside:]]
                    for own, copied in zip(extracted, schematic)
                ]
                edited.write_text(_with_per_corner_table(lines, start, table))
                err = io.StringIO()
                with self.subTest(label=label, schematic_copy=where), mock.patch.object(
                    cmp_mod, "SIM_DIR", records.parents[1]
                ), contextlib.redirect_stderr(err):
                    self.assertEqual(run_cli(cmp_mod.main, argv), (1, ""))
                    self.assertEqual(
                        err.getvalue(),
                        f"error: {edited}: column {label!r} is named more than once"
                        " in a per-corner result table header\n",
                    )


class RecordPathTests(unittest.TestCase):
    def test_malformed_record_id_is_rejected(self):
        record_id = "20260101-000000-abcdef1"
        for bad in ("not-a-record-id", record_id + ".md", record_id + "\n"):
            with self.subTest(record_id=bad):
                with self.assertRaisesRegex(cmp_mod.RecordError, "is not a .* record id"):
                    cmp_mod.record_path("cml-driver-eye", bad)

    def test_missing_record_is_reported(self):
        with self.assertRaises(cmp_mod.RecordError):
            cmp_mod.record_path("cml-driver-eye", "19700101-000000-0000000")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
