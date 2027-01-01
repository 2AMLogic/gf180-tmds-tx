"""Tests for sim/cml-driver-duty-eye/compare_realmux.py -- no PDK, no ngspice,
no fleet.

    python3 -m unittest sim.tests.test_compare_realmux -v

The control a collected duty-eye envelope owes the realmux bench, and the
per-duty response its README reports, are computed rather than transcribed
(issue #825), so the thing computing them needs its own tests: a table that
mis-pairs a control, reports the last corner of a slice as its worst, or
declares 12 of 180 expected points is worse than no table. The last class
holds the committed full-grid envelope to the claims the bench's README
makes from it.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
SIM_DIR = REPO / "sim"
TESTS_DIR = Path(__file__).resolve().parent
for _dir in (SIM_DIR, TESTS_DIR):
    if str(_dir) not in sys.path:
        sys.path.insert(0, str(_dir))

from _harness_fixtures import load_script, make_temp_dir  # noqa: E402
from harness import klt_envelope as klt  # noqa: E402
from harness.testbench import load as load_tb  # noqa: E402

#: The whole-grid duty envelope the bench README reports from.
FULL_GRID_ID = "20261221-161307-63b4402"

cmp_mod = load_script(
    SIM_DIR / "cml-driver-duty-eye" / "compare_realmux.py", "compare_realmux_under_test"
)


def _corner(
    process: str,
    temperature: float,
    vdd: float,
    grid: float | dict[str, float],
    clock: float | dict[str, float],
    *,
    duty: float | None = None,
    rate: float = 270.0,
    status: str = "pass",
) -> dict:
    """A ``klt sim`` corner entry carrying the bench's eight DJ
    measurements; ``grid`` and ``clock`` are one value for every load or a
    ``load -> value`` map. A realmux corner has no ``duty``."""
    measurements = []
    for load in cmp_mod.LOADS:
        for prefix, values in (("dj_ui", clock), ("grid_dj_ui", grid)):
            value = values[load] if isinstance(values, dict) else values
            measurements.append(
                {"name": f"{prefix}_{load}", "value": value, "unit": None, "status": status, "margin": None}
            )
    params = {"rate_val": rate, "temp_c": temperature, "vdd_val": vdd}
    if duty is not None:
        params["duty_pct"] = duty
    return {
        "corner_id": "",
        "process": process,
        "temperature_c": temperature,
        "params": params,
        "status": status,
        "measurements": measurements,
    }


def _request(
    processes: tuple[str, ...] = ("tt", "ss"),
    temperatures: tuple[float, ...] = (27.0, -40.0),
    combinations: tuple[tuple[float, float, float], ...] = ((3.3, 270.0, 50.0), (3.3, 270.0, 45.0)),
) -> dict:
    """A ``klt sim`` request for the eight DJ measurements over the grid."""
    names = [f"{prefix}_{load}" for load in cmp_mod.LOADS for prefix in ("dj_ui", "grid_dj_ui")]
    return {
        "corners": {
            "process": [{"name": name, "sections": [name]} for name in processes],
            "temperature_c": list(temperatures),
            "params": {
                "vdd_val": [c[0] for c in combinations],
                "rate_val": [c[1] for c in combinations],
                "duty_pct": [c[2] for c in combinations],
            },
        },
        "measurements": [{"name": name} for name in names],
    }


def _points(request: dict):
    """``(process, temperature, vdd, rate, duty)`` for every point a
    request declares, by plain nested loops."""
    corners = request["corners"]
    params = corners["params"]
    for process in corners["process"]:
        for temperature in corners["temperature_c"]:
            for vdd, rate, duty in zip(params["vdd_val"], params["rate_val"], params["duty_pct"]):
                yield process["name"], temperature, vdd, rate, duty


def _report(corners: list[dict], status: str = "pass") -> dict:
    return {
        "status": status,
        "passed": sum(c["status"] == "pass" for c in corners),
        "failed": sum(c["status"] == "fail" for c in corners),
        "errored": sum(c["status"] not in ("pass", "fail") for c in corners),
        "corners": corners,
        "environment": {"backend": {"resolved": "batch"}},
    }


def _grid_corners(request: dict) -> list[dict]:
    return [
        _corner(process, temperature, vdd, 1e-4, 1e-5, duty=duty, rate=rate)
        for process, temperature, vdd, rate, duty in _points(request)
    ]


def _measured(corners: list[dict]) -> list[cmp_mod.MeasuredCorner]:
    return [(cmp_mod.point_of(corner), cmp_mod.values_of(corner)) for corner in corners]


class ExpectedPointsTests(unittest.TestCase):
    def test_every_process_and_temperature_gets_every_combination(self):
        request = _request(
            processes=("tt", "ff", "ss"),
            temperatures=(-40.0, 27.0),
            combinations=((2.97, 270.0, 50.0), (3.3, 270.0, 45.0), (3.63, 270.0, 55.0)),
        )
        self.assertEqual(len(cmp_mod.expected_points(request)), 18)
        self.assertEqual(cmp_mod.expected_points(request), set(_points(request)))


class CoverageTests(unittest.TestCase):
    def setUp(self):
        self.request = _request()
        self.corners = _grid_corners(self.request)

    def _problems(self) -> list[str]:
        expected = cmp_mod.expected_points(self.request)
        _, problems = cmp_mod.check_coverage(
            _report(self.corners), expected, self.request["measurements"]
        )
        return problems

    def test_complete_grid_has_no_problems(self):
        self.assertEqual(self._problems(), [])

    def test_each_returned_corner_is_decoded_once(self):
        self.corners.append(dict(self.corners[0], status="error"))
        with mock.patch.object(cmp_mod, "point_of", wraps=cmp_mod.point_of) as decode:
            self._problems()
        self.assertEqual([c.args[0] for c in decode.call_args_list], self.corners)

    def test_duplicate_point_is_reported_with_its_count(self):
        self.corners.append(dict(self.corners[0]))
        first = cmp_mod.point_of(self.corners[0])
        self.assertEqual(self._problems(), [f"point {first}: 2 report entries, expected exactly 1"])

    def test_missing_point_is_named(self):
        dropped = self.corners.pop()
        self.assertEqual(self._problems(), [f"missing point {cmp_mod.point_of(dropped)}"])

    def test_point_outside_the_request_is_unexpected(self):
        extra = _corner("ff", 27.0, 3.3, 1e-4, 1e-5, duty=50.0)
        self.corners.append(extra)
        self.assertEqual(self._problems(), [f"unexpected point {cmp_mod.point_of(extra)}"])

    def test_grid_problems_precede_corner_problems_and_repeated_rows_are_kept(self):
        dropped = self.corners.pop()
        extra = _corner("ff", 27.0, 3.3, 1e-4, 1e-5, duty=50.0)
        repeat = dict(self.corners[0], status="error")
        self.corners[:0] = [repeat]
        self.corners.append(extra)
        first = cmp_mod.point_of(repeat)
        measured, problems = cmp_mod.check_coverage(
            _report(self.corners), cmp_mod.expected_points(self.request), self.request["measurements"]
        )
        self.assertEqual(measured, _measured(self.corners))
        self.assertEqual(
            problems,
            [
                f"point {first}: 2 report entries, expected exactly 1",
                f"missing point {cmp_mod.point_of(dropped)}",
                f"unexpected point {cmp_mod.point_of(extra)}",
                f"corner {first}: status 'error', not measured",
            ],
        )

    def test_unmeasured_corner_is_a_problem_but_a_limit_failure_is_not(self):
        point = cmp_mod.point_of(self.corners[0])
        self.corners[0]["status"] = "fail"
        self.assertEqual(self._problems(), [])
        for status in ("error", "inconclusive"):
            with self.subTest(status=status):
                self.corners[0]["status"] = status
                self.assertIn(f"corner {point}: status {status!r}, not measured", self._problems())

    def test_measurement_that_is_not_a_finite_number_is_a_problem(self):
        measurement = self.corners[0]["measurements"][0]
        point = cmp_mod.point_of(self.corners[0])
        for bad in (None, float("nan"), float("inf"), "1e-4"):
            with self.subTest(value=bad):
                measurement["value"] = bad
                self.assertIn(f"corner {point}: measurement dj_ui_c0 is {bad!r}", self._problems())
        measurement["value"] = 0.0
        self.assertEqual(self._problems(), [])


class ControlComparisonTests(unittest.TestCase):
    def test_only_fifty_percent_duty_and_270_mbps_form_pairs_at_each_pvt(self):
        corners = [_corner("tt", 27.0, vdd, 1e-4, 2e-5, duty=50.0) for vdd in (2.97, 3.3, 3.63)]
        corners.append(_corner("tt", 27.0, 3.3, 0.1, 3e-5, duty=45.0))
        reference = [_corner("tt", 27.0, vdd, 0.0, 2e-5) for vdd in (2.97, 3.3, 3.63)]
        reference.append(_corner("tt", 27.0, 3.3, 0.0, 4e-5, rate=742.5))
        rows, problems = cmp_mod.compare_controls(_measured(corners), reference)
        self.assertEqual(problems, [])
        for load in cmp_mod.LOADS:
            with self.subTest(load=load):
                self.assertEqual(rows[load]["pairs"], 3)
                self.assertEqual(rows[load]["clock"]["delta"], 0.0)

    def test_worst_delta_is_the_largest_absolute_difference_with_its_sign_and_corner(self):
        control = [
            _corner("tt", 27.0, 3.3, 1e-4, 2e-5, duty=50.0),
            _corner("ss", 125.0, 2.97, 8e-4, 2e-6, duty=50.0),
            _corner("ff", -40.0, 3.63, 1.0001e-4, 9e-5, duty=50.0),
        ]
        reference = [
            _corner("tt", 27.0, 3.3, 0.0, 1.5e-5),
            _corner("ss", 125.0, 2.97, 0.0, 1.2e-5),
            _corner("ff", -40.0, 3.63, 0.0, 1e-5),
        ]
        rows, problems = cmp_mod.compare_controls(_measured(control), reference)
        self.assertEqual(problems, [])
        clock = rows["c2"]["clock"]
        self.assertEqual(clock["pvt"], ("ff", -40.0, 3.63))
        self.assertAlmostEqual(clock["delta"], 8e-5)
        self.assertAlmostEqual(clock["duty"], 9e-5)
        self.assertAlmostEqual(clock["realmux"], 1e-5)
        self.assertAlmostEqual(rows["c0"]["grid"]["delta"], 8e-4 - 1.2e-5)
        self.assertEqual(rows["c0"]["grid"]["pvt"], ("ss", 125.0, 2.97))

    def test_opposite_sign_ties_keep_the_first_control_in_both_columns(self):
        control = [
            _corner("tt", 27.0, 3.3, 0.125, 0.0, duty=50.0),
            _corner("ss", 27.0, 3.3, 0.0, 0.125, duty=50.0),
        ]
        reference = [_corner(process, 27.0, 3.3, 0.0, 0.0625) for process in ("tt", "ss")]
        for ordered, clock_delta in ((control, -0.0625), (control[::-1], 0.0625)):
            first = cmp_mod.pvt_of(ordered[0])
            with self.subTest(first=first):
                rows, problems = cmp_mod.compare_controls(_measured(ordered), reference)
                self.assertEqual(problems, [])
                for column, delta in (("clock", clock_delta), ("grid", -clock_delta)):
                    self.assertEqual(rows["c0"][column]["pvt"], first)
                    self.assertEqual(rows["c0"][column]["delta"], delta)

    def test_clock_and_grid_columns_read_different_duty_measurements_against_one_realmux_row(self):
        grid = {"c0": 4e-4, "c1": 1e-4, "c2": 1e-4, "cmis": 1e-4}
        clock = {"c0": 1e-4, "c1": 3e-4, "c2": 1e-4, "cmis": 1e-4}
        rows, _ = cmp_mod.compare_controls(
            _measured([_corner("tt", 27.0, 3.3, grid, clock, duty=50.0)]),
            [_corner("tt", 27.0, 3.3, 0.0, 0.0)],
        )
        self.assertAlmostEqual(rows["c0"]["grid"]["delta"], 4e-4)
        self.assertAlmostEqual(rows["c0"]["clock"]["delta"], 1e-4)
        self.assertAlmostEqual(rows["c1"]["grid"]["delta"], 1e-4)
        self.assertAlmostEqual(rows["c1"]["clock"]["delta"], 3e-4)

    def test_unmatched_controls_are_reported_in_order_and_excluded_from_pairs(self):
        control = [
            _corner(process, 27.0, 3.3, 1e-4, 1e-5, duty=50.0) for process in ("sf", "tt", "ff")
        ]
        reference = [_corner("tt", 27.0, 3.3, 0.0, 1e-5)]
        rows, problems = cmp_mod.compare_controls(_measured(control), reference)
        self.assertEqual(
            problems,
            [
                "control ('sf', 27.0, 3.3): no 270 Mbps realmux corner to compare",
                "control ('ff', 27.0, 3.3): no 270 Mbps realmux corner to compare",
            ],
        )
        self.assertEqual(rows["cmis"]["pairs"], 1)

    def test_no_matched_point_leaves_the_extrema_unavailable(self):
        control = [_corner("tt", 27.0, 3.3, 1e-4, 1e-5, duty=50.0)]
        rows, problems = cmp_mod.compare_controls(_measured(control), [])
        self.assertEqual(len(problems), 1)
        self.assertEqual(rows["c0"]["pairs"], 0)
        self.assertIsNone(rows["c0"]["clock"])
        self.assertIsNone(rows["c0"]["grid"])


class DutyRowTests(unittest.TestCase):
    def test_binding_corner_is_the_largest_ideal_grid_dj_not_the_last_corner(self):
        grid = {"c0": 0.11, "c1": 0.10, "c2": 0.08, "cmis": 0.10}
        clock = {"c0": 2e-4, "c1": 1e-4, "c2": 1e-4, "cmis": 3e-4}
        corners = [
            _corner("tt", 27.0, 3.3, 0.09, 1e-4, duty=45.0),
            _corner("ss", 125.0, 2.97, grid, clock, duty=45.0),
            _corner("ff", -40.0, 3.63, 0.1005, 9e-5, duty=45.0),
        ]
        row = cmp_mod.duty_rows(_measured(corners))[45.0]
        self.assertEqual(row["corners"], 3)
        self.assertEqual(row["grid"], 0.11)
        self.assertEqual(row["grid_point"], ("ss", 125.0, 2.97, 270.0, 45.0))
        self.assertEqual(row["grid_load"], "c0")
        self.assertAlmostEqual(row["margin"], 0.04)
        self.assertEqual(row["clock"], 2e-4)
        self.assertEqual(row["clock_max"], 3e-4)

    def test_tied_grid_maxima_keep_the_first_reported_corner_and_load(self):
        request = _request(combinations=((3.3, 270.0, 45.0),))
        corners = _grid_corners(request)
        expected = cmp_mod.expected_points(request)
        for ordered in (corners, corners[::-1]):
            point = cmp_mod.point_of(ordered[0])
            with self.subTest(point=point):
                measured, problems = cmp_mod.check_coverage(
                    _report(ordered), expected, request["measurements"]
                )
                self.assertEqual(problems, [])
                row = cmp_mod.duty_rows(measured)[45.0]
                self.assertEqual(row["grid_point"], point)
                self.assertEqual(row["grid_load"], "c0")

    def test_margin_is_negative_when_the_slice_exceeds_row_4(self):
        over = _corner("ss", 125.0, 2.97, 0.16, 1e-4, duty=44.375, status="fail")
        row = cmp_mod.duty_rows(_measured([over]))[44.375]
        self.assertAlmostEqual(row["margin"], -0.01)
        self.assertEqual(row["grid"], 0.16)

    def test_slices_are_keyed_by_duty_and_keep_their_corners_apart(self):
        corners = [
            _corner("tt", 27.0, 3.3, 0.1, 1e-4, duty=45.0),
            _corner("tt", 27.0, 3.3, 1e-4, 1e-4, duty=50.0),
            _corner("ss", 27.0, 3.3, 0.2, 1e-4, duty=45.0),
        ]
        rows = cmp_mod.duty_rows(_measured(corners))
        self.assertEqual(sorted(rows), [45.0, 50.0])
        self.assertEqual([rows[duty]["corners"] for duty in (45.0, 50.0)], [2, 1])
        self.assertEqual(rows[45.0]["grid"], 0.2)
        self.assertEqual(rows[50.0]["grid"], 1e-4)


class CliTests(unittest.TestCase):
    RECORD_ID = "20260101-000000-abcdef1"

    def setUp(self):
        root = make_temp_dir(self)
        self.duty = root / "duty" / "envelopes"
        self.realmux = root / "realmux" / "envelopes"
        for directory in (self.duty, self.realmux):
            directory.mkdir(parents=True)
        for target, value in (("DUTY_ENVELOPES", self.duty), ("REALMUX_ENVELOPES", self.realmux)):
            patcher = mock.patch.object(cmp_mod, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.request = _request(
            processes=("tt",),
            temperatures=(27.0,),
            combinations=((3.3, 270.0, 50.0), (3.3, 270.0, 45.0)),
        )

    def _collect(self, report: dict) -> None:
        (self.duty / f"{self.RECORD_ID}.json").write_text(json.dumps(report))
        (self.duty / f"{self.RECORD_ID}.request.json").write_text(json.dumps(self.request))
        control = [_corner("tt", 27.0, 3.3, 0.0, 1e-5)]
        (self.realmux / f"{cmp_mod.DEFAULT_REALMUX_ID}.json").write_text(json.dumps(_report(control)))

    def _main(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cmp_mod.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_missing_envelope_exits_one_without_a_table(self):
        code, out, err = self._main(self.RECORD_ID)
        self.assertEqual((code, out), (1, ""))
        self.assertIn(f"no such envelope: {self.duty / f'{self.RECORD_ID}.json'}", err)

    def test_complete_envelope_exits_zero_and_names_its_binding_corner(self):
        corners = _grid_corners(self.request)
        corners[1]["measurements"][-1]["value"] = 0.1
        self._collect(_report(corners))
        code, out, err = self._main(self.RECORD_ID)
        self.assertEqual((code, err), (0, ""))
        self.assertIn(f"duty-eye {self.RECORD_ID}: status pass, 2 corners", out)
        self.assertIn("request declares 2 points", out)
        self.assertIn("worst: grid_dj_ui_cmis 0.1 UI at tt/27C/3.3V, 270 Mbps, duty 45 %", out)
        self.assertNotIn("PROBLEM", out)

    def test_incomplete_envelope_prints_its_problems_and_exits_one(self):
        corners = _grid_corners(self.request)
        dropped = corners.pop()
        self._collect(_report(corners))
        code, out, _ = self._main(self.RECORD_ID)
        self.assertEqual(code, 1)
        self.assertIn(f"PROBLEM: missing point {cmp_mod.point_of(dropped)}", out)
        self.assertIn("FAIL: 1 problem(s); the comparison is not valid", out)

    def test_error_envelope_reports_every_missing_point_without_a_table(self):
        self._collect({"status": "error", "error": {"code": "batch_no_capacity"}})
        code, out, err = self._main(self.RECORD_ID)
        self.assertEqual((code, err), (1, ""))
        self.assertIn(
            f"duty-eye {self.RECORD_ID}: status error, 0 corners"
            " (None passed, None failed, None errored), backend None;"
            " request declares 2 points",
            out,
        )
        self.assertEqual(out.count("PROBLEM: missing point "), 2)
        self.assertIn("FAIL: 2 problem(s); the comparison is not valid", out)
        self.assertNotIn("50 % controls", out)

    def test_error_envelope_with_an_empty_grid_exits_one_without_either_table(self):
        self.request["corners"]["params"]["duty_pct"] = []
        self._collect({"status": "error", "error": {"code": "invalid_request"}})
        code, out, err = self._main(self.RECORD_ID)
        self.assertEqual((code, err), (1, ""))
        self.assertIn("PROBLEM: request and report contain no points to compare", out)
        self.assertNotIn("50 % controls", out)
        self.assertNotIn("Per duty slice", out)

    def test_corner_without_a_measurement_is_a_problem_not_a_crash(self):
        corners = _grid_corners(self.request)
        del corners[0]["measurements"][0]
        report = _report(corners)
        report["measurements"] = self.request["measurements"]
        self._collect(report)
        code, out, err = self._main(self.RECORD_ID)
        self.assertEqual((code, err), (1, ""))
        self.assertIn(
            f"PROBLEM: corner {cmp_mod.point_of(corners[0])}: measurement dj_ui_c0 is None", out
        )
        self.assertNotIn("Per duty slice", out)

    def test_measurement_missing_from_both_summary_and_corner_stops_comparison(self):
        self.request["measurements"].append({"name": "ideal_ui"})
        for missing in ("ideal_ui", "dj_ui_c0"):
            with self.subTest(missing=missing):
                corners = _grid_corners(self.request)
                for corner in corners:
                    corner["measurements"].append({"name": "ideal_ui", "value": 3.7e-9})
                report = _report(corners)
                report["measurements"] = self.request["measurements"]
                for row in (report, corners[0]):
                    row["measurements"] = [m for m in row["measurements"] if m["name"] != missing]
                self._collect(report)
                code, out, err = self._main(self.RECORD_ID)
                self.assertEqual((code, err), (1, ""))
                point = cmp_mod.point_of(corners[0])
                self.assertIn(f"PROBLEM: corner {point}: measurement {missing} is None", out)
                self.assertIn("FAIL: 1 problem(s); the comparison is not valid", out)
                self.assertNotIn("50 % controls", out)
                self.assertNotIn("Per duty slice", out)


class CommittedEnvelopeTests(unittest.TestCase):
    """The whole-grid duty envelope the bench README reports from, held to
    what the README claims of it: complete, passing the bench's grid checks,
    its 50 % slice equal to the realmux row, and its off-band slices
    carrying the clock's duty error where only the ideal grid can see it."""

    @classmethod
    def setUpClass(cls):
        request = cmp_mod.load_request(FULL_GRID_ID)
        cls.report = cmp_mod.load_report(cmp_mod.DUTY_ENVELOPES, FULL_GRID_ID)
        cls.realmux = cmp_mod.load_report(cmp_mod.REALMUX_ENVELOPES, cmp_mod.DEFAULT_REALMUX_ID)
        cls.corners, cls.problems = cmp_mod.check_coverage(
            cls.report, cmp_mod.expected_points(request), request["measurements"]
        )

    def test_report_covers_the_request_exactly_once_and_passes_the_bench_checks(self):
        self.assertEqual(self.problems, [])
        self.assertEqual(len(self.corners), 180)
        self.assertEqual((self.report["status"], self.report["failed"], self.report["errored"]), ("pass", 0, 0))
        tb = load_tb(SIM_DIR / "cml-driver-duty-eye")
        self.assertEqual(klt.grid_problems([(None, self.report)], tb), [])

    def test_every_fifty_percent_control_matches_its_realmux_corner(self):
        rows, problems = cmp_mod.compare_controls(self.corners, self.realmux["corners"])
        self.assertEqual(problems, [])
        for load in cmp_mod.LOADS:
            with self.subTest(load=load):
                self.assertEqual(rows[load]["pairs"], 45)
                self.assertLess(abs(rows[load]["clock"]["delta"]), 1e-4)
                self.assertLess(abs(rows[load]["grid"]["delta"]), 1e-4)

    def test_cli_builds_one_measurement_map_per_duty_corner_and_matched_reference(self):
        with mock.patch.object(cmp_mod, "values_of", wraps=cmp_mod.values_of) as values_of:
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cmp_mod.main([FULL_GRID_ID]), 0)
        self.assertEqual(values_of.call_count, 180 + 45)

    def test_every_slice_carries_the_clock_duty_term_that_only_the_ideal_grid_sees(self):
        rows = cmp_mod.duty_rows(self.corners)
        self.assertEqual(list(rows), [44.375, 45.0, 50.0, 55.0])
        for duty, row in rows.items():
            with self.subTest(duty=duty):
                self.assertEqual(row["corners"], 45)
                term = 2 * abs(50 - duty) / 100
                self.assertLess(abs(row["grid"] - term), 1e-3)
                self.assertLess(row["clock_max"], 1e-3)
        for point, values in self.corners:
            term = 2 * abs(50 - point[4]) / 100
            for load in cmp_mod.LOADS:
                with self.subTest(point=point, load=load):
                    self.assertLess(abs(values[f"grid_dj_ui_{load}"] - term), 1e-3)


if __name__ == "__main__":
    unittest.main()
