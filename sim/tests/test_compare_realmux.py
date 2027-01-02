"""Tests for sim/cml-driver-duty-eye/compare_realmux.py -- no PDK, no ngspice,
no fleet.

    python3 -m unittest sim.tests.test_compare_realmux -v

The control a collected duty-eye envelope owes the realmux bench, and the
per-duty response its README reports, are computed rather than transcribed
(issue #825), so the thing computing them needs its own tests: a table that
mis-pairs a control, reports the last corner of a slice as its worst, or
declares 12 of 180 expected points is worse than no table. So is one that
pairs a control with the realmux corner of its name when the saved request
sent another corner's models under that name (issue #2184). The last class
holds the committed full-grid envelope to the claims the bench's README
makes from it.
"""

from __future__ import annotations

import contextlib
import copy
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

from _harness_fixtures import (  # noqa: E402
    REPEATED_STATUSES,
    load_script,
    make_temp_dir,
    repeat_corner_status,
)
from harness import klt_envelope as klt  # noqa: E402
from harness.corners import CORNERS, RequestCornerError  # noqa: E402
from harness.testbench import load as load_tb  # noqa: E402

#: The whole-grid duty envelope the bench README reports from.
FULL_GRID_ID = "20261221-161307-63b4402"
#: Every archived duty record: the process names its saved request sends and
#: the points it declares. The two nominal runs send ``tt`` alone.
ARCHIVED_REQUESTS = {
    "20261221-161045-9c4f639": (["tt"], 4),
    FULL_GRID_ID: (["tt", "ff", "ss", "fs", "sf"], 180),
    "20261221-161308-63b4402": (["tt"], 4),
}
#: What the shared reader says of a request that overrides its grid.
OVERRIDE_ERROR = "error: the saved request overrides corners.process with _explicit_points\n"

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


def _grid(
    processes: tuple[str, ...] = ("tt", "ss"),
    temperatures: tuple[float, ...] = (27.0, -40.0),
    combinations: tuple[tuple[float, float, float], ...] = ((3.3, 270.0, 50.0), (3.3, 270.0, 45.0)),
) -> tuple[dict, list[cmp_mod.Point]]:
    """Build the request and its points independently from the same
    combinations. Each process sends its harness corner's own sections, as
    every request the comparator reads must."""
    names = [f"{prefix}_{load}" for load in cmp_mod.LOADS for prefix in ("dj_ui", "grid_dj_ui")]
    request = {
        "corners": {
            "process": [
                {"name": name, "sections": list(CORNERS[name].sections)} for name in processes
            ],
            "temperature_c": list(temperatures),
            "temperature_param": "temp_c",
            "params": {
                "vdd_val": [c[0] for c in combinations],
                "rate_val": [c[1] for c in combinations],
                "duty_pct": [c[2] for c in combinations],
            },
        },
        "measurements": [{"name": name} for name in names],
    }
    points = [
        (process, temperature, *combination)
        for process in processes
        for temperature in temperatures
        for combination in combinations
    ]
    return request, points


def _section_edits(name: str) -> dict[str, dict]:
    """What a process entry named ``name`` can carry beside its name in
    place of that corner's sections: another corner's whole bundle, one
    diode section, the list reversed, no list (issue #2107's four edits)."""
    own = list(CORNERS[name].sections)
    other = CORNERS["tt" if name != "tt" else "ss"]
    diode = next(i for i, section in enumerate(own) if section.startswith("diode_"))
    swapped = list(own)
    swapped[diode] = "diode_ss" if own[diode] == "diode_typical" else "diode_typical"
    return {
        "another corner's bundle": {"sections": list(other.sections)},
        "one diode section": {"sections": swapped},
        "reversed": {"sections": own[::-1]},
        "omitted": {},
    }


def _resent(request: dict, name: str, entry: dict) -> dict:
    """A copy of ``request`` whose process entry ``name`` keeps its name and
    its place and carries ``entry``'s keys instead of its own."""
    doctored = copy.deepcopy(request)
    processes = doctored["corners"]["process"]
    index = [process["name"] for process in processes].index(name)
    processes[index] = {"name": name, **entry}
    return doctored


def _section_error(name: str, entry: dict) -> str:
    """The comparator's whole stderr for :func:`_resent`'s request: the
    corner, the sections sent and the harness's. Spelled out, not taken
    from the reader under test."""
    return (
        f"error: the saved request's corner {name!r} sends sections"
        f" {entry.get('sections')!r}, not the harness's {list(CORNERS[name].sections)!r}\n"
    )


def _run(*argv: str) -> tuple[int, str, str]:
    """The comparator's exit code, stdout and stderr for ``argv``."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cmp_mod.main(list(argv))
    return code, out.getvalue(), err.getvalue()


def _report(corners: list[dict], status: str = "pass") -> dict:
    return {
        "status": status,
        "passed": sum(c["status"] == "pass" for c in corners),
        "failed": sum(c["status"] == "fail" for c in corners),
        "errored": sum(c["status"] not in ("pass", "fail") for c in corners),
        "corners": corners,
        "environment": {"backend": {"resolved": "batch"}},
    }


def _grid_corners(points: list[cmp_mod.Point]) -> list[dict]:
    return [
        _corner(process, temperature, vdd, 1e-4, 1e-5, duty=duty, rate=rate)
        for process, temperature, vdd, rate, duty in points
    ]


def _measured(corners: list[dict]) -> list[cmp_mod.MeasuredCorner]:
    """Each corner's point and reading map as ``check_coverage`` returns
    them; no name is required here, so the problems are not the subject."""
    return [(cmp_mod.point_of(corner), cmp_mod.values_of(corner, ())[0]) for corner in corners]


#: Readings that are not a finite number, by the way a JSON report carries
#: them. The integer is finite but too large for a float.
UNUSABLE_READINGS = {
    "missing": None,
    "null": None,
    "true": True,
    "false": False,
    "NaN": float("nan"),
    "Infinity": float("inf"),
    "-Infinity": float("-inf"),
    "400-digit integer": 10**400,
    "text": "1e-4",
}


def _spoil(corner: dict, name: str, how: str) -> str:
    """Make one reading of ``corner`` unusable in the ``UNUSABLE_READINGS``
    way ``how`` and return how a problem names it."""
    measurements = corner["measurements"]
    index = next(i for i, m in enumerate(measurements) if m["name"] == name)
    value = UNUSABLE_READINGS[how]
    if how == "missing":
        del measurements[index]
    else:
        measurements[index]["value"] = value
    return f"measurement {name} is {value!r}"


#: The eight readings the tables take from every duty corner, in load order.
#: Spelled out: names rebuilt the script's way could only agree with it.
TABLE_READINGS = (
    "dj_ui_c0",
    "grid_dj_ui_c0",
    "dj_ui_c1",
    "grid_dj_ui_c1",
    "dj_ui_c2",
    "grid_dj_ui_c2",
    "dj_ui_cmis",
    "grid_dj_ui_cmis",
)


class ExpectedPointsTests(unittest.TestCase):
    def test_every_process_and_temperature_gets_every_combination(self):
        request, points = _grid(
            processes=("tt", "ff", "ss"),
            temperatures=(-40.0, 27.0),
            combinations=((2.97, 270.0, 50.0), (3.3, 270.0, 45.0), (3.63, 270.0, 55.0)),
        )
        expected = cmp_mod.expected_points(request)
        self.assertEqual(len(expected), 18)
        self.assertEqual(expected, set(points))

    def test_reordered_columns_and_one_rate_and_duty_across_supplies(self):
        request, points = _grid(combinations=((2.97, 270.0, 50.0), (3.3, 270.0, 50.0)))
        corners = request["corners"]
        corners["params"] = dict(reversed(corners["params"].items()))
        self.assertEqual(cmp_mod.expected_points(request), set(points))

    def test_any_subset_of_the_harness_corners_is_expanded_as_sent(self):
        """The nominal run sends ``tt`` alone. Which corners a bench owes is
        counted by ``run_envelope.py verify``, not here."""
        for processes in (("tt",), ("ss",), ("sf", "tt"), ("res_ss", "bjt_ff", "ss")):
            with self.subTest(processes=processes):
                request, points = _grid(processes=processes)
                self.assertEqual(cmp_mod.expected_points(request), set(points))

    def test_supported_temperature_strings_preserve_a_subset(self):
        request, points = _grid(processes=("tt",), temperatures=(27.0, -12.5, 0.5, 0.125))
        request["corners"]["temperature_c"] = ["27", "-12.5", "+.5", "1.25e-1"]
        self.assertEqual(cmp_mod.expected_points(request), set(points))

    def test_a_name_is_a_process_only_with_its_own_sections(self):
        """Issue #2184: with the typical bundle sent as ``ss`` this returned
        the slow corner's points, and every one of them was in the report."""
        request, points = _grid()
        self.assertEqual(cmp_mod.expected_points(request), set(points))
        for name in ("tt", "ss"):
            for label, entry in _section_edits(name).items():
                with self.subTest(corner=name, case=label):
                    doctored = _resent(request, name, entry)
                    self.assertEqual(
                        [process["name"] for process in doctored["corners"]["process"]],
                        [process["name"] for process in request["corners"]["process"]],
                    )
                    with self.assertRaises(RequestCornerError) as refused:
                        cmp_mod.expected_points(doctored)
                    self.assertEqual(f"error: {refused.exception}\n", _section_error(name, entry))

    def test_a_process_that_is_no_harness_corner_has_no_points(self):
        """A custom duty request supplies the named bundles or is refused:
        a name of its own stands for no realmux corner."""
        request, _ = _grid(processes=("tt",))
        slow = list(CORNERS["ss"].sections)
        for entry in (
            {"name": "slow", "sections": slow},
            {"name": "typical", "sections": ["typical"]},
            "ss",
        ):
            with self.subTest(entry=entry):
                request["corners"]["process"] = [entry]
                with self.assertRaises(RequestCornerError):
                    cmp_mod.expected_points(request)

    def test_an_empty_grid_is_still_held_to_its_sections_and_its_override(self):
        """An empty column expands to no points before any rate is read;
        the process axis is read ahead of that."""
        request, _ = _grid()
        request["corners"]["params"]["duty_pct"] = []
        self.assertEqual(cmp_mod.expected_points(request), set())
        with self.assertRaises(RequestCornerError):
            cmp_mod.expected_points(_resent(request, "ss", {"sections": list(CORNERS["tt"].sections)}))
        with self.assertRaises(RequestCornerError):
            cmp_mod.expected_points({**request, "_explicit_points": []})


class ValuesOfTests(unittest.TestCase):
    def test_measured_corner_yields_every_reading_and_no_problem(self):
        for status in ("pass", "fail"):
            with self.subTest(status=status):
                corner = _corner("tt", 27.0, 3.3, 1e-4, 0.0, status=status)
                values, problems = cmp_mod.values_of(corner, [m["name"] for m in corner["measurements"]])
                self.assertEqual(problems, [])
                self.assertEqual(len(values), 8)
                self.assertEqual((values["dj_ui_c0"], values["grid_dj_ui_cmis"]), (0.0, 1e-4))

    def test_status_comes_first_then_each_unusable_name_in_the_order_given(self):
        clock = {"c0": None, "c1": False, "c2": 2e-5, "cmis": 2e-5}
        corner = _corner("tt", 27.0, 3.3, 1e-4, clock, status="error")
        _, problems = cmp_mod.values_of(corner, ("dj_ui_c1", "dj_ui_c2", "ideal_ui", "dj_ui_c0"))
        self.assertEqual(
            problems,
            [
                "status 'error', not measured",
                "measurement dj_ui_c1 is False",
                "measurement ideal_ui is None",
                "measurement dj_ui_c0 is None",
            ],
        )

    def test_only_the_named_readings_are_required(self):
        corner = _corner("tt", 27.0, 3.3, None, 2e-5)
        values, problems = cmp_mod.values_of(corner, cmp_mod.REFERENCE_NAMES)
        self.assertEqual(cmp_mod.REFERENCE_NAMES, ("dj_ui_c0", "dj_ui_c1", "dj_ui_c2", "dj_ui_cmis"))
        self.assertEqual(problems, [])
        self.assertIsNone(values["grid_dj_ui_c0"])

    def test_every_unusable_reading_is_named_with_its_value(self):
        for how in UNUSABLE_READINGS:
            with self.subTest(reading=how):
                corner = _corner("tt", 27.0, 3.3, 1e-4, 2e-5)
                problem = _spoil(corner, "dj_ui_c2", how)
                self.assertEqual(cmp_mod.values_of(corner, cmp_mod.REFERENCE_NAMES)[1], [problem])


class CoverageTests(unittest.TestCase):
    def setUp(self):
        self.request, points = _grid()
        self.corners = _grid_corners(points)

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
        for how, bad in UNUSABLE_READINGS.items():
            if how == "missing":
                continue
            with self.subTest(reading=how):
                measurement["value"] = bad
                self.assertIn(f"corner {point}: measurement dj_ui_c0 is {bad!r}", self._problems())
        measurement["value"] = 0.0
        self.assertEqual(self._problems(), [])

    def test_table_readings_the_request_omits_are_owed_after_its_own_in_load_order(self):
        cases = {
            (): TABLE_READINGS,
            ("grid_dj_ui_c2", "ideal_ui", "dj_ui_c0"): (
                "grid_dj_ui_c2",
                "ideal_ui",
                "dj_ui_c0",
                "grid_dj_ui_c0",
                "dj_ui_c1",
                "grid_dj_ui_c1",
                "dj_ui_c2",
                "dj_ui_cmis",
                "grid_dj_ui_cmis",
            ),
        }
        for corner in self.corners:
            corner["measurements"].append({"name": "ideal_ui", "value": 3.7e-9})
        complete = self.corners[-1]
        bare = dict(complete, measurements=[])
        point = cmp_mod.point_of(bare)
        for requested, owed in cases.items():
            with self.subTest(requested=requested):
                self.request["measurements"] = [{"name": name} for name in requested]
                self.corners[-1] = complete
                self.assertEqual(self._problems(), [])
                self.corners[-1] = bare
                self.assertEqual(
                    self._problems(),
                    [f"corner {point}: measurement {name} is None" for name in owed],
                )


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

    def test_clock_and_grid_use_the_same_realmux_clock_for_each_load(self):
        grid = {"c0": 4e-4, "c1": 1e-4, "c2": 3e-4, "cmis": 2e-4}
        clock = {"c0": 1e-4, "c1": 3e-4, "c2": 2e-4, "cmis": 4e-4}
        references = {"c0": 1e-5, "c1": 2e-5, "c2": 3e-5, "cmis": 4e-5}
        rows, problems = cmp_mod.compare_controls(
            _measured([_corner("tt", 27.0, 3.3, grid, clock, duty=50.0)]),
            [_corner("tt", 27.0, 3.3, 0.0, references)],
        )
        self.assertEqual(problems, [])
        for load, reference in references.items():
            with self.subTest(load=load):
                row = rows[load]
                self.assertEqual(row["pairs"], 1)
                self.assertAlmostEqual(row["grid"]["delta"], grid[load] - reference)
                self.assertAlmostEqual(row["clock"]["delta"], clock[load] - reference)
                self.assertEqual(row["grid"]["realmux"], reference)
                self.assertEqual(row["clock"]["realmux"], reference)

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

    def test_duplicate_references_are_rejected_before_reading_either_corner(self):
        control = [_corner("tt", 27.0, 3.3, 1e-4, 1e-5, duty=50.0)]
        good = _corner("tt", 27.0, 3.3, 0.0, 1e-5)
        bad = _corner("tt", 27.0, 3.3, 0.0, None, status="error")
        measured = _measured(control)
        with mock.patch.object(cmp_mod, "values_of", wraps=cmp_mod.values_of) as values_of:
            rows, problems = cmp_mod.compare_controls(measured, [good, bad])
        values_of.assert_not_called()
        self.assertEqual(
            problems,
            ["control ('tt', 27.0, 3.3): 2 realmux corners at 270 Mbps, expected exactly 1"],
        )
        for load in cmp_mod.LOADS:
            self.assertEqual(rows[load], {"pairs": 0, "clock": None, "grid": None})

    def test_unusable_reference_is_reported_in_control_order_and_forms_no_pair(self):
        control = [
            _corner(process, 27.0, 3.3, 1e-4, 1e-5, duty=50.0) for process in ("sf", "tt", "ff")
        ]
        unusable = _corner("tt", 27.0, 3.3, 0.0, {"c0": 0.5, "c1": 0.5, "c2": None, "cmis": 0.5})
        unusable["status"] = "error"
        reference = [unusable, _corner("ff", 27.0, 3.3, 0.0, 1e-5)]
        rows, problems = cmp_mod.compare_controls(_measured(control), reference)
        self.assertEqual(
            problems,
            [
                "control ('sf', 27.0, 3.3): no 270 Mbps realmux corner to compare",
                "realmux ('tt', 27.0, 3.3) at 270 Mbps: status 'error', not measured",
                "realmux ('tt', 27.0, 3.3) at 270 Mbps: measurement dj_ui_c2 is None",
            ],
        )
        for load in cmp_mod.LOADS:
            with self.subTest(load=load):
                self.assertEqual(rows[load]["pairs"], 1)
                self.assertEqual(rows[load]["clock"]["pvt"], ("ff", 27.0, 3.3))
                self.assertEqual(rows[load]["clock"]["delta"], 0.0)
                self.assertEqual(rows[load]["grid"]["pvt"], ("ff", 27.0, 3.3))

    def test_reference_limit_failure_is_measured_and_can_be_the_worst_pair(self):
        control = [_corner(process, 27.0, 3.3, 1e-4, 1e-5, duty=50.0) for process in ("tt", "ss")]
        reference = [
            _corner("tt", 27.0, 3.3, 0.0, 1e-5),
            _corner("ss", 27.0, 3.3, 0.0, 4e-5, status="fail"),
        ]
        rows, problems = cmp_mod.compare_controls(_measured(control), reference)
        self.assertEqual(problems, [])
        for load in cmp_mod.LOADS:
            with self.subTest(load=load):
                self.assertEqual(rows[load]["pairs"], 2)
                self.assertEqual(rows[load]["clock"]["pvt"], ("ss", 27.0, 3.3))
                self.assertAlmostEqual(rows[load]["clock"]["delta"], -3e-5)

    def test_only_a_matched_reference_and_its_four_dj_readings_are_checked(self):
        control = [_corner("tt", 27.0, 3.3, 1e-4, 1e-5, duty=50.0)]
        other_rate = _corner("tt", 27.0, 3.3, 0.0, False, rate=742.5, status="error")
        other_pvt = _corner("ss", 27.0, 3.3, 0.0, None, status="inconclusive")
        matched = _corner("tt", 27.0, 3.3, None, 1e-5)
        for reference in (
            [other_rate, matched, other_pvt],
            [matched, other_pvt, other_rate],
            [other_rate, other_pvt, matched, other_pvt, other_rate],
        ):
            rows, problems = cmp_mod.compare_controls(_measured(control), reference)
            self.assertEqual(problems, [])
            self.assertEqual([rows[load]["pairs"] for load in cmp_mod.LOADS], [1, 1, 1, 1])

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
        request, points = _grid(combinations=((3.3, 270.0, 45.0),))
        corners = _grid_corners(points)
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
        self.request, self.points = _grid(processes=("tt",), temperatures=(27.0,))

    def _collect(self, report: dict, reference: list[dict] | None = None) -> None:
        """Archive a duty report, its request and the realmux ``reference``
        corners -- by default one that matches the ``tt`` control."""
        (self.duty / f"{self.RECORD_ID}.json").write_text(json.dumps(report))
        (self.duty / f"{self.RECORD_ID}.request.json").write_text(json.dumps(self.request))
        if reference is None:
            reference = [_corner("tt", 27.0, 3.3, 0.0, 1e-5)]
        (self.realmux / f"{cmp_mod.DEFAULT_REALMUX_ID}.json").write_text(json.dumps(_report(reference)))

    def _two_controls(self) -> tuple[list[dict], list[dict]]:
        """Duty corners with a ``tt`` and an ``ss`` control, and the realmux
        corners they match. ``tt`` would be the worst pair on every load."""
        self.request, self.points = _grid(processes=("tt", "ss"), temperatures=(27.0,))
        reference = [_corner("tt", 27.0, 3.3, 0.0, 0.125), _corner("ss", 27.0, 3.3, 0.0, 1e-5)]
        return _grid_corners(self.points), reference

    @staticmethod
    def _control_table(out: str) -> dict[str, list[str]]:
        """The control table's cells after the load name, by load."""
        rows = (line.split() for line in out.splitlines())
        return {row[0]: row[1:] for row in rows if row and row[0] in cmp_mod.LOADS}

    def _main(self, *argv: str) -> tuple[int, str, str]:
        return _run(*argv)

    def test_missing_envelope_exits_one_without_a_table(self):
        code, out, err = self._main(self.RECORD_ID)
        self.assertEqual((code, out), (1, ""))
        self.assertIn(f"no such envelope: {self.duty / f'{self.RECORD_ID}.json'}", err)

    def test_missing_request_exits_one_without_a_table(self):
        (self.duty / f"{self.RECORD_ID}.json").write_text("{}")
        path = self.duty / f"{self.RECORD_ID}.request.json"
        self.assertEqual(self._main(self.RECORD_ID), (1, "", f"error: no such request: {path}\n"))

    def test_repeated_key_in_either_report_or_the_duty_request_stops_before_the_table(self):
        self._collect(_report(_grid_corners(self.points)))
        for path in (
            self.duty / f"{self.RECORD_ID}.json",
            self.realmux / f"{cmp_mod.DEFAULT_REALMUX_ID}.json",
        ):
            original = path.read_text()
            for statuses in REPEATED_STATUSES:
                with self.subTest(path=path, statuses=statuses):
                    path.write_text(repeat_corner_status(original, statuses))
                    code, out, err = self._main(self.RECORD_ID)
                    self.assertEqual((code, out), (1, ""))
                    self.assertIn(f"{path}: object repeats key 'status'", err)
            path.write_text(original)
        request = self.duty / f"{self.RECORD_ID}.request.json"
        request.write_text('{"analysis": {}, "analysis": {}, ' + request.read_text()[1:])
        code, out, err = self._main(self.RECORD_ID)
        self.assertEqual((code, out), (1, ""))
        self.assertIn(f"{request}: object repeats key 'analysis'", err)

    def test_complete_envelope_exits_zero_and_names_its_binding_corner(self):
        corners = _grid_corners(self.points)
        corners[1]["measurements"][-1]["value"] = 0.1
        self._collect(_report(corners))
        code, out, err = self._main(self.RECORD_ID)
        self.assertEqual((code, err), (0, ""))
        self.assertIn(f"duty-eye {self.RECORD_ID}: status pass, 2 corners", out)
        self.assertIn("request declares 2 points", out)
        self.assertIn("worst: grid_dj_ui_cmis 0.1 UI at tt/27C/3.3V, 270 Mbps, duty 45 %", out)
        self.assertNotIn("PROBLEM", out)

    def test_incomplete_envelope_prints_its_problems_and_exits_one(self):
        corners = _grid_corners(self.points)
        dropped = corners.pop()
        self._collect(_report(corners))
        code, out, _ = self._main(self.RECORD_ID)
        self.assertEqual(code, 1)
        self.assertIn(f"PROBLEM: missing point {cmp_mod.point_of(dropped)}", out)
        self.assertIn("FAIL: 1 problem(s); the comparison is not valid", out)

    def test_repeated_process_cannot_collapse_into_a_nominal_subset(self):
        processes = self.request["corners"]["process"]
        processes.append(processes[0])
        self._collect(_report(_grid_corners(self.points)))
        code, out, err = self._main(self.RECORD_ID)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("process corner 'tt': 2 entries in the saved request, expected exactly 1", err)

    def test_aligned_extra_sweep_cannot_disappear_from_the_comparison(self):
        self.request["corners"]["params"]["rterm"] = [50, 27]
        self._collect(_report(_grid_corners(self.points)))
        code, out, err = self._main(self.RECORD_ID)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("corners.params: unexpected column 'rterm'", err)

    def test_repeated_request_row_exits_one_before_either_table(self):
        # The report covers both distinct rows. A set would hide the third.
        for column in self.request["corners"]["params"].values():
            column.append(column[0])
        self._collect(_report(_grid_corners(self.points)))
        code, out, err = self._main(self.RECORD_ID)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("corners.params row 3 repeats row 1", err)

    def test_short_extra_column_is_refused_before_either_table(self):
        self.request["corners"]["params"]["extra"] = [1]
        self._collect(_report(_grid_corners(self.points)))
        code, out, err = self._main(self.RECORD_ID)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("extra=1", err)
        self.assertIn("duty_pct=2", err)

    def test_uneven_request_columns_exit_one_without_a_table(self):
        # Supply exactly the observations a truncating zip would accept.
        corners = _grid_corners(self.points)
        params = self.request["corners"]["params"]
        for name in ("vdd_val", "rate_val", "duty_pct"):
            values = params[name]
            cases = ((values[:-1], corners[:-1]), (values + [values[-1]], corners))
            for column, observed in cases:
                with self.subTest(name, size=len(column)), mock.patch.dict(params, {name: column}):
                    self._collect(_report(observed))
                    code, out, err = self._main(self.RECORD_ID)
                    self.assertEqual((code, out), (1, ""))
                    for key, entries in params.items():
                        self.assertIn(f"{key}={len(entries)}", err)

    def test_off_rate_request_exits_one_before_either_table_even_when_the_report_matches(self):
        for combinations in (
            ((3.3, 742.5, 50.0),),
            ((3.3, 742.5, 50.0), (3.3, 270.0, 45.0)),
            ((3.3, 270.0, 50.0), (3.3, 742.5, 45.0)),
        ):
            with self.subTest(combinations=combinations):
                self.request, points = _grid(("tt",), (27.0,), combinations)
                self._collect(_report(_grid_corners(points)))
                code, out, err = self._main(self.RECORD_ID)
                self.assertEqual((code, out), (1, ""))
                self.assertIn("742.5 Mbps", err)
                self.assertIn("270 Mbps", err)

    def test_sections_of_another_corner_exit_one_before_either_table(self):
        """Issue #2184. The report is the one that passes; only the saved
        request changes, and it still names ``tt`` and ``ss``. Typical
        sections sent as ``ss`` were paired with the realmux slow corner."""
        corners, reference = self._two_controls()
        self._collect(_report(corners), reference)
        passing = self._main(self.RECORD_ID)
        self.assertEqual((passing[0], passing[2]), (0, ""))
        self.assertIn("50 % controls", passing[1])
        as_sent = self.request
        edits = 0
        for name in ("tt", "ss"):
            for label, entry in _section_edits(name).items():
                with self.subTest(corner=name, case=label):
                    self.request = _resent(as_sent, name, entry)
                    self._collect(_report(corners), reference)
                    self.assertEqual(self._main(self.RECORD_ID), (1, "", _section_error(name, entry)))
                    edits += 1
        self.assertEqual(edits, 2 * 4)
        # The issue's own case, word for word.
        self.request = _resent(as_sent, "ss", {"sections": list(CORNERS["tt"].sections)})
        self._collect(_report(corners), reference)
        self.assertEqual(
            self._main(self.RECORD_ID)[2],
            "error: the saved request's corner 'ss' sends sections ['typical', 'res_typical',"
            " 'bjt_typical', 'diode_typical', 'moscap_typical', 'mimcap_typical'], not the"
            " harness's ['ss', 'res_ss', 'bjt_ss', 'diode_ss', 'moscap_ss', 'mimcap_ss']\n",
        )
        self.request = as_sent
        self._collect(_report(corners), reference)
        self.assertEqual(self._main(self.RECORD_ID), passing)

    def test_explicit_points_exit_one_before_either_table_and_null_is_no_override(self):
        """The declared axis keeps each corner's own sections; the worker
        point alone selects typical models for ``ss``. ``klt sim`` runs the
        points for any non-null value, an empty list included."""
        corners, reference = self._two_controls()
        self._collect(_report(corners), reference)
        passing = self._main(self.RECORD_ID)
        self.assertEqual((passing[0], passing[2]), (0, ""))
        self.request["_explicit_points"] = None
        self._collect(_report(corners), reference)
        self.assertEqual(self._main(self.RECORD_ID), passing)
        worker = {
            "process": "ss",
            "temperature_c": 27.0,
            "params": {"temp_c": 27.0, "vdd_val": 3.3, "rate_val": 270.0, "duty_pct": 50.0},
            "process_sections": list(CORNERS["tt"].sections),
        }
        for points in ([worker], [], {}, False, 0, ""):
            with self.subTest(points=points):
                self.request["_explicit_points"] = points
                self._collect(_report(corners), reference)
                self.assertEqual(self._main(self.RECORD_ID), (1, "", OVERRIDE_ERROR))

    def test_request_naming_no_harness_corner_or_no_process_exits_one_not_a_crash(self):
        corners, reference = self._two_controls()
        typical, slow = self.request["corners"]["process"]
        known = ", ".join(sorted(CORNERS))
        cases = {
            "a name of its own": (
                [typical, {**slow, "name": "slow"}],
                "error: the saved request's corners.process names 'slow', which is not a"
                f" harness corner (known corners: {known})\n",
            ),
            "bare section names": (
                ["tt", "ss"],
                "error: the saved request's corners.process entry 'tt' is not a named section bundle\n",
            ),
            "no process axis": (
                None,
                "error: the saved request's corners.process is None, not a list of named"
                " section bundles\n",
            ),
        }
        for label, (processes, error) in cases.items():
            with self.subTest(case=label):
                if processes is None:
                    del self.request["corners"]["process"]
                else:
                    self.request["corners"]["process"] = processes
                self._collect(_report(corners), reference)
                self.assertEqual(self._main(self.RECORD_ID), (1, "", error))

    def test_rate_changed_only_in_the_report_fails_coverage(self):
        corners = _grid_corners(self.points)
        corners[0]["params"]["rate_val"] = 742.5
        self._collect(_report(corners))
        code, out, err = self._main(self.RECORD_ID)
        self.assertEqual((code, err), (1, ""))
        self.assertIn(f"PROBLEM: missing point {self.points[0]}", out)
        self.assertIn("PROBLEM: unexpected point ('tt', 27.0, 3.3, 742.5, 50.0)", out)
        self.assertNotIn("50 % controls", out)
        self.assertNotIn("Per duty slice", out)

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
        corners = _grid_corners(self.points)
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
                corners = _grid_corners(self.points)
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

    def test_table_reading_absent_from_request_and_report_is_a_problem_per_corner_not_a_crash(self):
        corners, reference = self._two_controls()
        requested = self.request["measurements"]
        for name in TABLE_READINGS:
            with self.subTest(omitted=name):
                self.request["measurements"] = [m for m in requested if m["name"] != name]
                trimmed = copy.deepcopy(corners)
                for corner in trimmed:
                    _spoil(corner, name, "missing")
                self._collect(_report(trimmed), reference)
                code, out, err = self._main(self.RECORD_ID)
                self.assertEqual((code, err), (1, ""))
                self.assertEqual(
                    [line for line in out.splitlines() if line.startswith("PROBLEM: ")],
                    [
                        f"PROBLEM: corner {cmp_mod.point_of(corner)}: measurement {name} is None"
                        for corner in trimmed
                    ],
                )
                self.assertIn("FAIL: 4 problem(s); the comparison is not valid", out)
                self.assertNotIn("50 % controls", out)
                self.assertNotIn("Per duty slice", out)

    def test_table_reading_the_request_omits_is_compared_when_finite_and_a_problem_when_not(self):
        corners, reference = self._two_controls()
        requested = self.request["measurements"]
        self._collect(_report(corners), reference)
        named = self._main(self.RECORD_ID)
        self.assertEqual((named[0], named[2]), (0, ""))
        for name in TABLE_READINGS:
            self.request["measurements"] = [m for m in requested if m["name"] != name]
            with self.subTest(omitted=name, reading="finite"):
                self._collect(_report(corners), reference)
                self.assertEqual(self._main(self.RECORD_ID), named)
            # A 50 % control, which both tables read, then a 45 % point.
            for index in (0, 1):
                for how in UNUSABLE_READINGS:
                    with self.subTest(omitted=name, corner=index, reading=how):
                        spoiled = copy.deepcopy(corners)
                        problem = _spoil(spoiled[index], name, how)
                        self._collect(_report(spoiled), reference)
                        code, out, err = self._main(self.RECORD_ID)
                        self.assertEqual((code, err), (1, ""))
                        point = cmp_mod.point_of(spoiled[index])
                        self.assertIn(f"PROBLEM: corner {point}: {problem}\n", out)
                        self.assertIn("FAIL: 1 problem(s); the comparison is not valid", out)
                        self.assertNotIn("50 % controls", out)
                        self.assertNotIn("Per duty slice", out)

    def test_usable_references_are_all_paired_and_the_worst_is_reported(self):
        corners, reference = self._two_controls()
        self._collect(_report(corners), reference)
        code, out, err = self._main(self.RECORD_ID)
        self.assertEqual((code, err), (0, ""))
        self.assertNotIn("PROBLEM", out)
        worst = ["2", "0.12499", "tt/27C/3.3V", "0.1249", "tt/27C/3.3V"]
        self.assertEqual(self._control_table(out), {load: worst for load in cmp_mod.LOADS})

    def test_duplicate_references_leave_only_the_unique_pair_on_every_load(self):
        corners, (tt, ss) = self._two_controls()
        other = _corner("tt", 27.0, 3.3, 0.0, 0.0625)
        remaining = ["1", "0", "ss/27C/3.3V", "9e-05", "ss/27C/3.3V"]
        for case, duplicates in (
            ("first", [other, tt]),
            ("last", [tt, other]),
            ("identical", [tt, tt]),
            ("triple", [tt, other, tt]),
        ):
            with self.subTest(case=case):
                self._collect(_report(corners), [*duplicates, ss])
                code, out, err = self._main(self.RECORD_ID)
                self.assertEqual((code, err), (1, ""))
                self.assertIn(
                    f"PROBLEM: control ('tt', 27.0, 3.3): {len(duplicates)} realmux corners"
                    " at 270 Mbps, expected exactly 1\n",
                    out,
                )
                self.assertIn("FAIL: 1 problem(s); the comparison is not valid", out)
                self.assertEqual(
                    self._control_table(out), {load: remaining for load in cmp_mod.LOADS}
                )

    def test_unusable_reference_reading_is_a_problem_not_a_pair_or_a_crash(self):
        corners, reference = self._two_controls()
        remaining = ["1", "0", "ss/27C/3.3V", "9e-05", "ss/27C/3.3V"]
        for load in cmp_mod.LOADS:
            for how in UNUSABLE_READINGS:
                with self.subTest(load=load, reading=how):
                    spoiled = copy.deepcopy(reference)
                    problem = _spoil(spoiled[0], f"dj_ui_{load}", how)
                    self._collect(_report(corners), spoiled)
                    code, out, err = self._main(self.RECORD_ID)
                    self.assertEqual((code, err), (1, ""))
                    self.assertIn(f"PROBLEM: realmux ('tt', 27.0, 3.3) at 270 Mbps: {problem}\n", out)
                    self.assertIn("FAIL: 1 problem(s); the comparison is not valid", out)
                    self.assertEqual(
                        self._control_table(out), {load: remaining for load in cmp_mod.LOADS}
                    )

    def test_unmeasured_reference_is_a_problem_but_its_limit_failure_is_compared(self):
        corners, reference = self._two_controls()
        for status in ("error", "inconclusive"):
            with self.subTest(status=status):
                reference[0]["status"] = status
                self._collect(_report(corners), reference)
                code, out, err = self._main(self.RECORD_ID)
                self.assertEqual((code, err), (1, ""))
                self.assertIn(
                    f"PROBLEM: realmux ('tt', 27.0, 3.3) at 270 Mbps: status {status!r}, not measured\n",
                    out,
                )
                self.assertIn("FAIL: 1 problem(s); the comparison is not valid", out)
                self.assertEqual([row[0] for row in self._control_table(out).values()], ["1"] * 4)
        reference[0]["status"] = "fail"
        self._collect(_report(corners), reference)
        code, out, err = self._main(self.RECORD_ID)
        self.assertEqual((code, err), (0, ""))
        self.assertNotIn("PROBLEM", out)
        self.assertEqual(
            [row[:2] for row in self._control_table(out).values()], [["2", "0.12499"]] * 4
        )

    def test_out_of_range_literal_in_the_reference_is_reported_as_infinity(self):
        corners, reference = self._two_controls()
        reference[0]["measurements"][0]["value"] = "1e999"
        self._collect(_report(corners), reference)
        archived = self.realmux / f"{cmp_mod.DEFAULT_REALMUX_ID}.json"
        archived.write_text(archived.read_text().replace('"1e999"', "1e999"))
        code, out, err = self._main(self.RECORD_ID)
        self.assertEqual((code, err), (1, ""))
        self.assertIn("PROBLEM: realmux ('tt', 27.0, 3.3) at 270 Mbps: measurement dj_ui_c0 is inf\n", out)
        self.assertEqual([row[0] for row in self._control_table(out).values()], ["1"] * 4)

    def test_unusable_reading_at_another_rate_is_ignored(self):
        corners, reference = self._two_controls()
        reference.append(_corner("tt", 27.0, 3.3, 0.0, False, rate=742.5, status="error"))
        self._collect(_report(corners), reference)
        code, out, err = self._main(self.RECORD_ID)
        self.assertEqual((code, err), (0, ""))
        self.assertNotIn("PROBLEM", out)
        self.assertEqual([row[0] for row in self._control_table(out).values()], ["2"] * 4)


class CommittedEnvelopeTests(unittest.TestCase):
    """The whole-grid duty envelope the bench README reports from, held to
    what the README claims of it: complete, passing the bench's grid checks,
    its 50 % slice equal to the realmux row, and its off-band slices
    carrying the clock's duty error where only the ideal grid can see it."""

    @classmethod
    def setUpClass(cls):
        cls.report, cls.request = klt.read_saved_pair(cmp_mod.DUTY_ENVELOPES / f"{FULL_GRID_ID}.json")
        cls.realmux = klt.read_saved_json(cmp_mod.REALMUX_ENVELOPES / f"{cmp_mod.DEFAULT_REALMUX_ID}.json")
        cls.corners, cls.problems = cmp_mod.check_coverage(
            cls.report, cmp_mod.expected_points(cls.request), cls.request["measurements"]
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

    def test_every_archived_request_sends_its_own_sections_and_still_compares(self):
        """The whole grid's five corners and the two nominal runs' ``tt``
        alone: a subset is read as sent, and all three still exit 0."""
        for record_id, (processes, points) in ARCHIVED_REQUESTS.items():
            with self.subTest(record=record_id):
                request = klt.read_saved_json(cmp_mod.DUTY_ENVELOPES / f"{record_id}.request.json")
                self.assertNotIn("_explicit_points", request)
                self.assertEqual(
                    [(p["name"], p["sections"]) for p in request["corners"]["process"]],
                    [(name, list(CORNERS[name].sections)) for name in processes],
                )
                self.assertEqual(len(cmp_mod.expected_points(request)), points)
                code, out, err = _run(record_id)
                self.assertEqual((code, err), (0, ""))
                self.assertIn(f"request declares {points} points", out)
                self.assertNotIn("PROBLEM", out)

    def test_grid_modifiers_stop_the_comparison_before_either_table(self):
        # The unchanged report covers 180 points. Excluding 125 C leaves
        # 120, and sweeping two solver tolerances would require 360.
        corners = self.request["corners"]
        swept = {**corners, "options": {"reltol": [1e-6, 1e-5]}}
        redirected = {**corners, "temperature_param": "rterm"}
        for field, saved in (
            ("exclude", {**self.request, "exclude": [{"temperature_c": 125}]}),
            ("corners.options", {**self.request, "corners": swept}),
            ("corners.temperature_param", {**self.request, "corners": redirected}),
        ):
            with self.subTest(field=field), mock.patch.object(
                klt, "read_saved_pair", return_value=(self.report, saved)
            ):
                code, out, err = _run(FULL_GRID_ID)
                self.assertEqual((code, out), (1, ""))
                self.assertIn(field, err)

    def test_both_readers_reject_repeated_or_invalid_temperatures_before_expansion(self):
        tb = load_tb(SIM_DIR / "cml-driver-duty-eye")
        grid = klt.resolve_envelope_grid(tb)
        request = copy.deepcopy(self.request)
        for temperatures in (
            [-40, 27, 125, 125], [-40, 27, 125, "27"], [False], [None], ["nan"],
            [-40, "27.0", 125], [-40, 27, "125e0"], [float("inf")], [10**400], [], "125", None,
            [-40, 27, "125\n"], [-40, 27, "125\t"], [-40, 27, "1_25"], [-40, 27, "１２５"],
            [" -12.5"], ["-12.5\n"], ["-1_2.5"],
        ):
            with self.subTest(temperatures=temperatures):
                request["corners"]["temperature_c"] = temperatures
                with mock.patch.object(klt, "read_saved_pair", return_value=(self.report, request)):
                    code, out, err = _run(FULL_GRID_ID)
                self.assertEqual((code, out), (1, ""))
                self.assertIn("corners.temperature_c", err)
                self.assertEqual(
                    klt.process_problems(request, tb, grid, FULL_GRID_ID),
                    [f"{FULL_GRID_ID}: {err.removeprefix('error: ').strip()}"],
                )

    def test_doctored_archived_request_is_refused_in_the_verifiers_words(self):
        """Issue #2184 on the cited record: with typical sections saved as
        ``ss`` and the report untouched, the comparison still declared 180
        points and 45 pairs per load and exited 0, while ``run_envelope.py
        verify`` refused the same request (issue #2107). Both now read it
        through one function, so they refuse it in the same words. Doctored
        in memory: the archive is append-only evidence."""
        tb = load_tb(SIM_DIR / "cml-driver-duty-eye")
        grid = klt.resolve_envelope_grid(tb)
        request = self.request
        path = cmp_mod.DUTY_ENVELOPES / f"{FULL_GRID_ID}.request.json"
        archived = path.read_bytes()
        self.assertEqual(klt.process_problems(request, tb, grid, FULL_GRID_ID), [])
        worker = {
            "process": "ss",
            "temperature_c": 125,
            "params": {"temp_c": 125, "vdd_val": 2.97, "rate_val": 270, "duty_pct": 50},
            "process_sections": list(CORNERS["tt"].sections),
        }
        cases = [
            (f"{name}: {label}", _resent(request, name, entry), _section_error(name, entry))
            for name in ARCHIVED_REQUESTS[FULL_GRID_ID][0]
            for label, entry in _section_edits(name).items()
        ]
        self.assertEqual(len(cases), 5 * 4)
        # A bad sweep must not mask the process error in either command.
        typical = {"sections": list(CORNERS["tt"].sections)}
        repeated = _resent(request, "ss", typical)
        for column in repeated["corners"]["params"].values():
            column.append(column[0])
        cases += [
            ("wrong sections and repeated row", repeated, _section_error("ss", typical)),
            ("worker point", {**request, "_explicit_points": [worker]}, OVERRIDE_ERROR),
            ("empty override", {**request, "_explicit_points": []}, OVERRIDE_ERROR),
        ]
        for label, saved, error in cases:
            with self.subTest(case=label):
                refusal = error.removeprefix("error: ").rstrip("\n")
                self.assertEqual(
                    klt.process_problems(saved, tb, grid, FULL_GRID_ID), [f"{FULL_GRID_ID}: {refusal}"]
                )
                with mock.patch.object(klt, "read_saved_pair", return_value=(self.report, saved)):
                    self.assertEqual(_run(FULL_GRID_ID), (1, "", error))
        self.assertEqual(path.read_bytes(), archived)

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
