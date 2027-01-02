#!/usr/bin/env python3
"""Check a collected duty-eye envelope against its realmux control.

    python3 sim/cml-driver-duty-eye/compare_realmux.py <record-id> [--realmux <record-id>]

At 50 % duty the duty bench is the realmux bench's ``dj_ui_c*`` row run again
under another name: same data, clock, mux, driver and four loads. The control
a collected whole-grid envelope owes that row (issue #825) is computed here
instead of transcribed -- across 45 PVT points and four loads a hand-copied
delta table cannot be checked by its reader.

A report names the process of each corner and none of the model sections
that ran, so the saved duty request must first show that each name stands
for its own models (issue #2184): every ``corners.process`` entry names a
harness corner and sends that corner's ``.lib`` sections in order, and no
``_explicit_points`` replaces the declared grid. The typical sections sent
as ``ss`` would otherwise be paired with the realmux bench's slow corner.
The request may send any subset of the harness corners -- a nominal run
sends ``tt`` alone -- but each under its own bundle. The reader is the
harness's ``corners.saved_request_processes``, the one ``sim/run_envelope.py
verify`` holds a saved request to.

Require distinct processes and temperatures in the saved request. The
three sweep columns must form distinct (supply, rate, duty) rows, all
at 270 Mbps. In the report, each process x temperature x (supply, rate,
duty) point must occur exactly once and supply a finite value for every
requested measurement, and for each load's ``dj_ui_*`` and
``grid_dj_ui_*`` whether or not the request names them: both tables are
computed from those eight. A gap, a duplicate or an unmeasured corner is a
PROBLEM and invalidates the comparison.

Each 50 % control needs exactly one 270 Mbps realmux corner at the same
PVT. It must be measured and supply a finite ``dj_ui_*`` for each load.
Any violation is a PROBLEM and excludes that pair from the count and the
largest differences on every load.

What is then reported, per duty slice:

- the largest ideal-grid DJ (``grid_dj_ui_*``, DR-0013 row 4's graded
  quantity), its PVT point and load, and the signed margin
  ``0.15 UI - measured DJ``;
- beside it, from the same corner, the clock-referenced DJ (``dj_ui_*``) --
  the duty-blind figure the realmux row reports -- and its largest value
  anywhere in the slice;
- per load, the largest ``|duty - realmux|`` over the matched 50 % points.

This read-only comparison uses the stdlib and the simulation harness.
It reports the 0.15 UI limit. ``sim/run_envelope.py verify`` grades it.
"""

from __future__ import annotations

import argparse
import itertools
import math
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SIM_DIR = REPO_ROOT / "sim"
if str(SIM_DIR) not in sys.path:
    sys.path.insert(0, str(SIM_DIR))

from harness import klt_envelope  # noqa: E402
from harness.corners import (  # noqa: E402
    RequestCornerError,
    request_param_rows,
    request_temperatures,
    saved_request_processes,
)

DUTY_ENVELOPES = Path(__file__).resolve().parent / "envelopes"
REALMUX_ENVELOPES = SIM_DIR / "cml-driver-eye-realmux" / "envelopes"

LOADS = ("c0", "c1", "c2", "cmis")
CONTROL_DUTY_PCT = 50.0
RATE_MBPS = 270.0
#: DR-0013 row 4's remaining-jitter allocation, in ideal UI peak to peak.
ROW4_LIMIT_UI = 0.15
#: The archived realmux envelope the nominal control was taken against.
DEFAULT_REALMUX_ID = "20261124-052136-d358846"
#: A corner klt sim measured; ``fail`` overran a limit but is still a value.
MEASURED_STATUSES = ("pass", "fail")
#: The two DJ readings both tables take from a duty corner, per load: the
#: clock-referenced ``dj_ui_*`` and the ideal-grid ``grid_dj_ui_*``.
DJ_NAMES = {load: {"clock": f"dj_ui_{load}", "grid": f"grid_dj_ui_{load}"} for load in LOADS}
#: Those eight names in load order: what every duty corner must supply.
TABLE_NAMES = tuple(name for names in DJ_NAMES.values() for name in names.values())
#: What a control reads from its realmux corner: one ``dj_ui_*`` per load.
REFERENCE_NAMES = tuple(names["clock"] for names in DJ_NAMES.values())

#: ``(process, temperature_c, vdd_val)`` -- what a duty point shares with
#: its realmux control.
Pvt = tuple[str, float, float]
#: A duty point: its ``Pvt`` followed by ``rate_val`` and ``duty_pct``.
Point = tuple[str, float, float, float, float]
MeasuredCorner = tuple[Point, dict[str, object]]


class CompareError(RuntimeError):
    pass


def point_of(corner: dict) -> Point:
    return (*pvt_of(corner), rate_of(corner), float(corner["params"]["duty_pct"]))


def pvt_of(corner: dict) -> Pvt:
    """``(process, temperature_c, vdd_val)`` of a duty or a realmux corner:
    the three a control and its reference are matched on."""
    params = corner["params"]
    return str(corner["process"]), float(corner["temperature_c"]), float(params["vdd_val"])


def rate_of(corner: dict) -> float:
    return float(corner["params"]["rate_val"])


def _is_number(value: object) -> bool:
    """Whether ``value`` can be a reading: an ``int`` or a ``float`` that is
    finite. A boolean is not, although Python counts it as an integer, and
    neither is an integer too large for the float arithmetic that follows."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def values_of(corner: dict, names: Iterable[str]) -> tuple[dict[str, object], list[str]]:
    """A duty or a realmux corner's readings by name, and what stops them
    being compared: a status klt sim did not measure, then each of ``names``
    that is absent or not a finite number, in the order given. The caller
    says which corner the problems belong to."""
    values = {m["name"]: m["value"] for m in corner["measurements"]}
    problems = []
    if corner["status"] not in MEASURED_STATUSES:
        problems.append(f"status {corner['status']!r}, not measured")
    problems += [
        f"measurement {name} is {values.get(name)!r}"
        for name in names
        if not _is_number(values.get(name))
    ]
    return values, problems


def expected_points(request: dict) -> set[Point]:
    """Expand the aligned (supply, duty) pairs at the bench's fixed rate
    over all requested processes and temperatures.

    The processes are the names ``saved_request_processes`` returns, so a
    request that does not run each named corner's own model sections is a
    ``RequestCornerError`` here, whatever else it declares, and no point of
    it is expected."""
    processes = saved_request_processes(request)
    if problems := klt_envelope.process_count_problems(processes):
        raise CompareError(problems[0])
    corners = request["corners"]
    temperatures = request_temperatures(corners.get("temperature_c"))
    params = corners.get("params")
    names = ("vdd_val", "rate_val", "duty_pct")
    if isinstance(params, dict) and any(params.get(name) == [] for name in names):
        return set()
    rows = request_param_rows(params, *names)
    for name in params:
        if name not in names:
            raise CompareError(f"the saved request's corners.params: unexpected column {name!r}")
    for _, rate, _ in rows:
        if rate != RATE_MBPS:
            raise CompareError(f"request rate_val={rate!r} Mbps, expected {RATE_MBPS:g} Mbps")

    grid = itertools.product(processes, temperatures, rows)
    return {
        (process, temperature, float(supply), RATE_MBPS, float(duty))
        for process, temperature, (supply, _, duty) in grid
    }


def check_coverage(
    report: dict, expected: set[Point], requested_measurements: list[dict]
) -> tuple[list[MeasuredCorner], list[str]]:
    """Return the points and values in report order, along with any grid,
    status or measurement problems that prevent their comparison. A corner
    owes each requested measurement, in request order, and then whichever of
    ``TABLE_NAMES`` the request left out: the tables read those regardless."""
    corners = report.get("corners") or []
    if not expected and not corners:
        return [], ["request and report contain no points to compare"]
    names = [m["name"] for m in requested_measurements]
    names += [name for name in TABLE_NAMES if name not in names]
    counts = Counter()
    measured = []
    corner_problems = []
    for corner in corners:
        point = point_of(corner)
        counts[point] += 1
        values, unusable = values_of(corner, names)
        measured.append((point, values))
        corner_problems += [f"corner {point}: {problem}" for problem in unusable]
    problems = []
    if len(counts) != len(measured):
        problems = [
            f"point {point}: {n} report entries, expected exactly 1"
            for point, n in sorted(counts.items())
            if n != 1
        ]
    problems += [f"missing point {point}" for point in sorted(expected - counts.keys())]
    problems += [f"unexpected point {point}" for point in sorted(counts.keys() - expected)]
    problems += corner_problems
    return measured, problems


def compare_controls(
    measured: list[MeasuredCorner], realmux: list[dict]
) -> tuple[dict[str, dict], list[str]]:
    """Match 50 % duty points to 270 Mbps realmux corners by PVT.

    Per load, find the largest ``|duty - realmux|`` for the clock-referenced
    ``dj_ui_*`` (the same definition in both benches) and for the ideal-grid
    ``grid_dj_ui_*``. The first match wins ties. All loads share the same
    pairs, each with a unique reference and four usable readings."""
    by_pvt: defaultdict[Pvt, list[dict]] = defaultdict(list)
    for corner in realmux:
        if rate_of(corner) == RATE_MBPS:
            by_pvt[pvt_of(corner)].append(corner)

    rows = {load: {"clock": None, "grid": None} for load in LOADS}
    pairs = 0
    problems = []
    for point, values in measured:
        if point[4] != CONTROL_DUTY_PCT:
            continue
        pvt = point[:3]
        matches = by_pvt.get(pvt)
        if not matches:
            problems.append(f"control {pvt}: no {RATE_MBPS:g} Mbps realmux corner to compare")
            continue
        if len(matches) > 1:
            problems.append(
                f"control {pvt}: {len(matches)} realmux corners at {RATE_MBPS:g} Mbps,"
                " expected exactly 1"
            )
            continue
        reference_values, unusable = values_of(matches[0], REFERENCE_NAMES)
        if unusable:
            problems += [f"realmux {pvt} at {RATE_MBPS:g} Mbps: {problem}" for problem in unusable]
            continue
        pairs += 1
        for load, row in rows.items():
            names = DJ_NAMES[load]
            reference = reference_values[names["clock"]]
            for column, name in names.items():
                duty = values[name]
                delta = duty - reference
                worst = row[column]
                if worst is None or abs(delta) > abs(worst["delta"]):
                    row[column] = {"delta": delta, "duty": duty, "realmux": reference, "pvt": pvt}
    for row in rows.values():
        row["pairs"] = pairs
    return rows, problems


def duty_rows(corners: list[MeasuredCorner]) -> dict[float, dict]:
    """Per duty slice: how many corners it holds, the largest
    ideal-grid DJ, the binding point and load, the signed margin to row 4's
    limit, the clock-referenced DJ at that same corner and load, and the
    largest clock-referenced DJ anywhere in the slice. The first corner and
    load win ties."""
    rows = defaultdict(lambda: {"corners": 0, "grid": -math.inf, "clock_max": -math.inf})
    for point, values in corners:
        row = rows[point[4]]
        row["corners"] += 1
        for load, names in DJ_NAMES.items():
            grid = values[names["grid"]]
            clock = values[names["clock"]]
            if grid > row["grid"]:
                row.update(
                    grid=grid,
                    grid_point=point,
                    grid_load=load,
                    margin=ROW4_LIMIT_UI - grid,
                    clock=clock,
                )
            if clock > row["clock_max"]:
                row["clock_max"] = clock
    return dict(sorted(rows.items()))


def _ui(value: float) -> str:
    return f"{value:.6g}"


def _pvt(pvt: Pvt) -> str:
    process, temperature, vdd = pvt
    return f"{process}/{temperature:g}C/{vdd:g}V"


def _point(point: Point) -> str:
    return f"{_pvt(point[:3])}, {point[3]:g} Mbps, duty {point[4]:g} %"


def header(record_id: str, report: dict, n_points: int) -> str:
    """The report's identity and verdict counts, safe to print for an error
    envelope that carries no corners."""
    environment = report.get("environment") or {}
    backend = (environment.get("backend") or {}).get("resolved")
    corners = report.get("corners") or []
    return (
        f"duty-eye {record_id}: status {report.get('status')}, {len(corners)} corners"
        f" ({report.get('passed')} passed, {report.get('failed')} failed,"
        f" {report.get('errored')} errored), backend {backend};"
        f" request declares {n_points} points"
    )


def render(realmux_id: str, controls: dict[str, dict], rows: dict[float, dict]) -> str:
    """The control table and the per-duty table, for a report whose
    coverage held."""
    out = [
        "",
        f"50 % controls vs realmux {realmux_id} at {RATE_MBPS:g} Mbps,"
        " largest |duty - realmux| in UI",
        "load  pairs  clock-referenced  at                    ideal-grid     at",
    ]
    for load in LOADS:
        row = controls[load]
        clock = row["clock"]
        grid = row["grid"]
        if clock is None or grid is None:
            out.append(f"{load:5} {row['pairs']:5}  (no matched PVT point)")
            continue
        out.append(
            f"{load:5} {row['pairs']:5}  {_ui(abs(clock['delta'])):16}"
            f"  {_pvt(clock['pvt']):21} {_ui(abs(grid['delta'])):14}  {_pvt(grid['pvt'])}"
        )
    out += [
        "",
        "Per duty slice: ideal-grid DJ (DR-0013 row 4) at its binding corner, the",
        "clock-referenced DJ from the same corner, and the slice's largest",
        "clock-referenced DJ, in UI p-p",
        "",
        "duty %  corners  ideal-grid DJ  margin to 0.15  at                            load  clock-ref. DJ  slice max",
    ]
    for duty, row in rows.items():
        out.append(
            f"{duty:6g}  {row['corners']:7}  {_ui(row['grid']):13}"
            f"  {_ui(row['margin']):15}  {_pvt(row['grid_point'][:3]):28}  {row['grid_load']:4}"
            f"  {_ui(row['clock']):14}  {_ui(row['clock_max'])}"
        )
    if rows:
        binding = max(rows.values(), key=lambda row: row["grid"])
        out += [
            "",
            f"worst: {DJ_NAMES[binding['grid_load']]['grid']} {_ui(binding['grid'])} UI at"
            f" {_point(binding['grid_point'])}, {binding['grid_load']} load;"
            f" margin {binding['margin']:.6f} UI",
        ]
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("record_id", help="collected duty-eye <record-id>")
    parser.add_argument(
        "--realmux",
        default=DEFAULT_REALMUX_ID,
        help="realmux control <record-id> (default: %(default)s)",
    )
    args = parser.parse_args(argv)
    duty_path = DUTY_ENVELOPES / f"{args.record_id}.json"
    realmux_path = REALMUX_ENVELOPES / f"{args.realmux}.json"
    try:
        report, request = klt_envelope.read_saved_pair(duty_path)
        expected = expected_points(request)
        realmux = klt_envelope.read_saved_json(realmux_path)
    except FileNotFoundError as exc:
        kind = "envelope" if Path(exc.filename) in (duty_path, realmux_path) else "request"
        print(f"error: no such {kind}: {exc.filename}", file=sys.stderr)
        return 1
    except (CompareError, RequestCornerError, klt_envelope.EnvelopeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print(header(args.record_id, report, len(expected)))
    measured, problems = check_coverage(report, expected, request["measurements"])
    if not problems:
        controls, problems = compare_controls(measured, realmux["corners"])
        print(render(args.realmux, controls, duty_rows(measured)))
    for problem in problems:
        print(f"PROBLEM: {problem}")
    if problems:
        print(f"FAIL: {len(problems)} problem(s); the comparison is not valid")
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
