#!/usr/bin/env python3
"""Compare two evidence records of the same experiment, corner by corner.

    python3 sim/compare_records.py <experiment> <baseline-id> <candidate-id>
    python3 sim/compare_records.py cml-driver-eye 20260810-041436-a2c358b \
        20260815-063054-997527e --measurements swing_c0,vcm_c0,dj_ui_c2

`sim/README.md` requires a post-layout (`Netlist provenance: extracted`)
re-run to report its delta against the schematic-level record it re-runs --
that is what the **Supersedes** field is for. Doing that by eye across a
90-point grid and ~46 measurements is exactly the kind of transcription a
reader cannot check, so the comparison is computed here instead: this reads
the per-corner table under the **Result** field of two records in the same
experiment directory and reports, per measurement, the worst absolute and
relative delta and the corner it occurs at -- together with how many of the
shared corners carried a finite number in both records, because a worst delta
taken over 25 of 45 corners is a weaker statement than one taken over all 45.

Records are append-only evidence -- this script only ever *reads* them, and
writes its table to stdout for a human-authored analysis document
(`measurements/characterization.md`) to cite. It intentionally has no
pass/fail opinion: it reports deltas, and a person explains them.

stdlib only (`sim/harness/README.md`: python3 >= 3.9, no venv, no packages).
"""

from __future__ import annotations

import argparse
import math
import re
import sys
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SIM_DIR = REPO_ROOT / "sim"
sys.path.insert(0, str(SIM_DIR))

from harness.evidence_lint import RECORD_ID_RE as _RECORD_ID_RE  # noqa: E402
from harness.evidence_lint import field_blocks  # noqa: E402
from harness.report import _fmt  # noqa: E402

Results = tuple[list[str], dict[str, dict[str, float]], dict[str, str]]

#: What separates two cells of a markdown table row: a pipe with no backslash
#: before it. ``\|`` is a pipe in the cell's own text.
_CELL_BREAK = re.compile(r"(?<!\\)\|")


class RecordError(RuntimeError):
    pass


@dataclass(frozen=True)
class Record:
    """One record file -- its path, for diagnostics, and its text, read once.

    ``fields`` is that text's top-level ``- **Name**:`` fields, found once
    with the evidence checker's own scanner: what this script reads out of a
    record is read from the field that states it, so nothing outside that
    field can stand in for it.
    """

    path: Path
    text: str

    @cached_property
    def fields(self) -> dict[str, list[str]]:
        """``{name: lines}`` -- each field's stripped lines, its header's
        inline text first and a blank line kept as ``""``."""
        blocks, _ = field_blocks(self.text)
        return {name: lines for name, (_, lines) in blocks.items()}


def load_record(path: Path) -> Record:
    return Record(path=path, text=path.read_text())


def parse_results(record: Record) -> Results:
    """Return (measurement names, {corner-id: {name: value}}, {corner-id: verdict}).

    The per-corner table is the one under the **Result** field whose header
    row starts with ``corner-id`` (``sim/harness/report.py``'s
    ``render_record``); every other table in the record is ignored. That
    includes any table outside the field: a free-text note may quote a few
    corners under the same heading, and those rows are the note's, not the
    record's measurements.

    After the leading ``corner-id``, ``pass/fail`` names the verdict column
    wherever it appears and the remaining labels name measurements. If the
    header omits ``pass/fail``, the cell after the last measurement holds
    the verdict. Repeating any label in a header raises ``RecordError``.
    A row missing a measurement cell is skipped. An empty cell counts as
    a measurement with value NaN, so the corner and verdict are retained.
    A pipe written ``\\|`` is part of its cell. A row with more cells than
    its header accounts for raises ``RecordError``: a bare pipe has split one
    of its cells, and every cell after that one is out of its column.

    A corner-id names one point, and its row states that point's readings
    and its verdict together. A second row for an id already read is refused
    with a ``RecordError`` -- an identical copy included -- because keeping
    either row would let the order the rows were written in decide which
    readings and which verdict are compared.
    """
    values: dict[str, dict[str, float]] = {}
    verdicts: dict[str, str] = {}
    # The table being read, as its own header row lays it out: each
    # measurement's place among the cells after the corner-id, the verdict's
    # place (None outside a table) and how many cells a row needs to hold
    # every measurement.
    columns: dict[str, int] = {}
    verdict_at: int | None = None
    width = 0

    # A table row is a line of its own, so the header's inline text is not one.
    for stripped in record.fields.get("Result", [])[1:]:
        if not stripped.startswith("|"):
            # A markdown table is contiguous: the first non-row line ends it.
            # Without this the record's *other* tables (the spread summary
            # that follows the per-corner one) would be parsed as corners.
            verdict_at = None
            continue
        # Drop only the table borders: the pipe the line starts with and, if
        # there is one, the pipe it ends with. Adjacent pipes delimit an empty
        # cell.
        first, *row = _CELL_BREAK.split(stripped)[1:]
        if row and not row[-1]:
            row.pop()
        first = first.strip()
        is_header = first == "corner-id"
        if not is_header and (verdict_at is None or set(first) <= {"-", ":"}):
            continue
        if is_header:
            columns = {}
            for index, cell in enumerate(row):
                label = cell.strip()
                if label == first or label in columns:
                    raise RecordError(
                        f"{record.path}: column {label!r} is named more than once"
                        " in a per-corner result table header"
                    )
                columns[label] = index
            # Every label but the verdict's is a measurement. A header that
            # names no verdict column leaves it the place after its last cell.
            verdict_at = columns.pop("pass/fail", len(row))
            width = max(columns.values(), default=-1) + 1
            continue
        corner = first.strip("`")
        # One cell per measurement and one verdict, named by the header or not.
        if len(row) > len(columns) + 1:
            raise RecordError(
                f"{record.path}: the row for corner-id {corner!r} has more cells than"
                " the per-corner result table's header names"
                r" (write a pipe inside a cell as \| or &#124;)"
            )
        if len(row) < width:
            continue
        if corner in values:
            raise RecordError(
                f"{record.path}: corner-id {corner!r} has more than one row"
                " in the per-corner result table"
            )
        point: dict[str, float] = {}
        for name, index in columns.items():
            try:
                point[name] = float(row[index].strip())
            except ValueError:
                point[name] = float("nan")
        values[corner] = point
        if len(row) > verdict_at:
            verdicts[corner] = row[verdict_at].strip()

    if not columns or not values:
        raise RecordError(f"{record.path}: no per-corner result table found")
    return list(columns), values, verdicts


def is_error(verdict: str | None) -> bool:
    """Whether a ``pass/fail`` cell says the point produced no result.

    ``sim/harness/report.py`` writes such a point as ``ERROR — <message>``; a
    bare ``ERROR`` is the same outcome without the diagnostic. A row with no
    verdict cell (``None``) is not an error.
    """
    return verdict is not None and verdict.partition(" ")[0] == "ERROR"


def record_path(experiment: str, record_id: str) -> Path:
    if not _RECORD_ID_RE.fullmatch(record_id):
        raise RecordError(f"{record_id!r} is not a <YYYYMMDD>-<HHMMSS>-<sha> record id")
    path = SIM_DIR / experiment / "records" / f"{record_id}.md"
    if not path.exists():
        raise RecordError(f"no such record: {path}")
    return path


def provenance(record: Record) -> str:
    """What the **Netlist provenance** field says on its own line, without
    the `` — <detail>`` the harness appends for an extracted DUT."""
    stated = record.fields.get("Netlist provenance", [""])[0]
    if not stated:
        return "(unstated)"
    return stated.split("—")[0].strip()


def compare(
    baseline: Results, candidate: Results, wanted: list[str] | None = None
) -> tuple[list[dict], list[str], list[str]]:
    names_a, values_a, verdicts_a = baseline
    names_b, values_b, verdicts_b = candidate

    corners_a = values_a.keys()
    corners_b = values_b.keys()
    common_corners = sorted(corners_a & corners_b)
    if not common_corners:
        raise RecordError("the two records share no corner-id")

    selected = set(names_b)
    if wanted:
        selected.intersection_update(names_a)
        missing = [n for n in wanted if n not in selected]
        if missing:
            raise RecordError(f"measurement(s) not in both records: {missing}")
        selected.intersection_update(wanted)
    names = [n for n in names_a if n in selected]

    corner_rows = [(corner, values_a[corner], values_b[corner]) for corner in common_corners]
    nan = float("nan")
    shared = len(common_corners)
    rows: list[dict] = []
    for name in names:
        worst_abs = None
        worst_rel = None
        pairs = 0
        for corner, row_a, row_b in corner_rows:
            a = row_a.get(name, nan)
            b = row_b.get(name, nan)
            if not (math.isfinite(a) and math.isfinite(b)):
                continue
            pairs += 1
            delta = b - a
            rel = (delta / a * 100.0) if a else nan
            if worst_abs is None or abs(delta) > abs(worst_abs["delta"]):
                worst_abs = {"corner": corner, "a": a, "b": b, "delta": delta, "rel": rel}
            if a and (worst_rel is None or abs(rel) > abs(worst_rel["rel"])):
                worst_rel = {"corner": corner, "rel": rel}
        # A measurement with no usable pair keeps its row (``abs`` is None):
        # dropping it would hide exactly the coverage gap the count reports.
        rows.append(
            {
                "measurement": name,
                "pairs": pairs,
                "shared": shared,
                "abs": worst_abs,
                "rel": worst_rel,
            }
        )

    only_a = sorted(corners_a - corners_b)
    only_b = sorted(corners_b - corners_a)

    verdict_diffs = []
    for corner in common_corners:
        a = verdicts_a.get(corner)
        b = verdicts_b.get(corner)
        # A point that errored in both records kept its outcome: only the
        # diagnostic differs, and each record still carries its own. Any other
        # difference is listed in full -- the text after ``FAIL`` names the
        # limits that failed, so two FAILs can disagree.
        if a == b or (is_error(a) and is_error(b)):
            continue
        verdict_diffs.append(
            f"{corner}: {'?' if a is None else a} -> {'?' if b is None else b}"
        )
    return rows, only_a + only_b, verdict_diffs


def render(
    rows: list[dict],
    experiment: str,
    baseline_id: str,
    candidate_id: str,
    baseline_provenance: str,
    candidate_provenance: str,
    unmatched: list[str],
    verdict_diffs: list[str],
) -> str:
    out = [
        f"# {experiment}: {baseline_id} -> {candidate_id}",
        "",
        f"- baseline  `{baseline_id}` — netlist provenance: {baseline_provenance}",
        f"- candidate `{candidate_id}` — netlist provenance: {candidate_provenance}",
        "",
        "Worst per-corner delta (candidate − baseline) over the corners both",
        "records share. `pairs` is how many of those shared corners hold a finite",
        "number for the measurement in both records, out of all shared corners;",
        "only those pairs enter the delta.",
        "",
        (
            "| measurement | pairs | baseline @ worst | candidate @ worst | Δ | Δ % "
            "| at corner | worst Δ % |"
        ),
        "|---|---|---|---|---|---|---|---|",
    ]
    for row in rows:
        # ``abs`` is None with no usable pair; ``rel`` is also None when every
        # usable baseline value is zero. Either renders as unavailable.
        worst = row["abs"] or {}
        rel = row["rel"]
        at_corner = f"`{worst['corner']}`" if worst else "n/a"
        worst_rel = f"{_fmt(rel['rel'])} @ `{rel['corner']}`" if rel else "n/a"
        out.append(
            f"| `{row['measurement']}` | {row['pairs']}/{row['shared']} | "
            f"{_fmt(worst.get('a'))} | {_fmt(worst.get('b'))} | "
            f"{_fmt(worst.get('delta'))} | {_fmt(worst.get('rel'))} | {at_corner} | "
            f"{worst_rel} |"
        )
    if unmatched:
        out += ["", "Corners present in only one record: " + ", ".join(unmatched)]
    out += [
        "",
        "Per-corner verdict changes: "
        + (", ".join(verdict_diffs) if verdict_diffs else "none"),
        "",
    ]
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("experiment", help="experiment slug under sim/")
    parser.add_argument("baseline", help="baseline <record-id>")
    parser.add_argument("candidate", help="candidate <record-id>")
    parser.add_argument(
        "--measurements",
        default="",
        help="comma-separated subset of measurements (default: all shared)",
    )
    args = parser.parse_args(argv)

    wanted = [m.strip() for m in args.measurements.split(",") if m.strip()]

    def read(path: Path) -> tuple[Results, str]:
        """One record's per-corner table and its provenance label, out of
        one read and one field scan. Only those two are kept: the record's
        text and its fields go when this returns, so the comparison never
        holds a whole file, let alone both."""
        record = load_record(path)
        return parse_results(record), provenance(record)

    try:
        baseline_path = record_path(args.experiment, args.baseline)
        candidate_path = record_path(args.experiment, args.candidate)
        baseline_results, baseline_provenance = read(baseline_path)
        if candidate_path == baseline_path:
            # A record compared with itself is one file, so it is one read:
            # a second could see other contents and report the difference as
            # a delta between the record and itself. It is still compared
            # (``compare`` only reads its inputs), so the measurement filter
            # and the pair counts are what any other comparison would give.
            candidate_results, candidate_provenance = baseline_results, baseline_provenance
        else:
            candidate_results, candidate_provenance = read(candidate_path)
        rows, unmatched, verdict_diffs = compare(baseline_results, candidate_results, wanted or None)
    except RecordError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print(
        render(
            rows,
            args.experiment,
            args.baseline,
            args.candidate,
            baseline_provenance,
            candidate_provenance,
            unmatched,
            verdict_diffs,
        )
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
