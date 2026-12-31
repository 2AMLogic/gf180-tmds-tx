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
import io
import math
import sys
import unittest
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


def _write_record(path: Path, rid: str, provenance: str, rows: list[tuple]) -> Path:
    body = "\n".join(
        f"  | `{corner}` | {swing} | {vcm} | {verdict} |" for corner, swing, vcm, verdict in rows
    )
    path.write_text(RECORD_TEMPLATE.format(rid=rid, provenance=provenance, rows=body))
    return path


def _record(path: Path, rid: str, provenance: str, rows: list[tuple]) -> cmp_mod.Record:
    return cmp_mod.load_record(_write_record(path, rid, provenance, rows))


def _pair(dir: Path, stem: str, table: list[tuple]) -> tuple[cmp_mod.Results, cmp_mod.Results]:
    baseline = [(corner, swing_a, vcm_a, "PASS") for corner, swing_a, _, vcm_a, _ in table]
    candidate = [(corner, swing_b, vcm_b, "PASS") for corner, _, swing_b, _, vcm_b in table]
    a = _record(dir / f"{stem}_a.md", f"20260105-000000-{stem}a1", "schematic", baseline)
    b = _record(dir / f"{stem}_b.md", f"20260106-000000-{stem}b2", "extracted", candidate)
    return cmp_mod.parse_results(a), cmp_mod.parse_results(b)


def _row(rows: list[dict], measurement: str) -> dict:
    return {row["measurement"]: row for row in rows}[measurement]


class ParseTests(unittest.TestCase):
    def setUp(self):
        self.dir = make_temp_dir(self)

    def test_parses_measurements_corners_and_verdicts(self):
        record = _record(
            self.dir / "a.md",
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
            self.dir / "a.md",
            "20260101-000000-abcdef1",
            "schematic",
            [("tt_27c_3.30v", "0.5", "3.05", "PASS")],
        )
        _, values, _ = cmp_mod.parse_results(record)
        self.assertEqual(list(values), ["tt_27c_3.30v"])

    def test_record_without_a_result_table_is_an_error(self):
        path = self.dir / "empty.md"
        path.write_text("# Record\n\nno tables here\n")
        with self.assertRaises(cmp_mod.RecordError) as caught:
            cmp_mod.parse_results(cmp_mod.load_record(path))
        self.assertIn(str(path), str(caught.exception))

    def test_provenance_is_reported(self):
        record = _record(
            self.dir / "a.md",
            "20260101-000000-abcdef1",
            "extracted — DUT `layout/sim/x.spice`",
            [("tt_27c_3.30v", "0.5", "3.05", "PASS")],
        )
        self.assertEqual(cmp_mod.provenance(record), "extracted")

    def test_provenance_falls_back_when_unstated(self):
        path = self.dir / "a.md"
        path.write_text("# Record\n\n- **Record ID**: 20260101-000000-abcdef1\n")
        self.assertEqual(cmp_mod.provenance(cmp_mod.load_record(path)), "(unstated)")


class CompareTests(unittest.TestCase):
    def setUp(self):
        self.dir = make_temp_dir(self)
        a = _record(
            self.dir / "a.md",
            "20260101-000000-abcdef1",
            "schematic",
            [
                ("tt_27c_3.30v", "0.500", "3.05", "PASS"),
                ("ss_125c_2.97v", "0.400", "3.06", "PASS"),
            ],
        )
        b = _record(
            self.dir / "b.md",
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
            self.dir,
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
            self.dir,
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
            self.dir,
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
            self.dir,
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
            self.dir / "c.md",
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
            self.dir / "d.md",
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
            self.dir / "wide_a.md",
            "20260107-000000-abcdef7",
            "schematic",
            [
                ("ff_-40c_3.63v", "0.520", "3.04", "PASS"),
                ("ss_125c_2.97v", "0.400", "3.06", "PASS"),
                ("tt_27c_3.30v", "0.500", "3.05", "PASS"),
            ],
        )
        b = _record(
            self.dir / "wide_b.md",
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
            self.dir,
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
            self.dir,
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
            self.dir,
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
            self.dir,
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
        a, b = _pair(self.dir, "flat", [("tt_27c_3.30v", "0.000", "0.050", "3.05", "3.05")])
        rows, unmatched, verdicts = cmp_mod.compare(a, b)
        text = cmp_mod.render(
            rows, "demo", "a", "b", "schematic", "extracted", unmatched, verdicts
        )
        self.assertIn("| `swing` | 1/1 | 0 | 0.05 | 0.05 | n/a | `tt_27c_3.30v` | n/a |", text)

    def test_lookup_inputs_are_built_once_per_comparison(self):
        a, b = _pair(
            self.dir,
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


class RecordPathTests(unittest.TestCase):
    def test_malformed_record_id_is_rejected(self):
        with self.assertRaises(cmp_mod.RecordError):
            cmp_mod.record_path("cml-driver-eye", "not-a-record-id")

    def test_missing_record_is_reported(self):
        with self.assertRaises(cmp_mod.RecordError):
            cmp_mod.record_path("cml-driver-eye", "19700101-000000-0000000")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
