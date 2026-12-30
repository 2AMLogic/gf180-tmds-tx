#!/usr/bin/env python3
"""Check a collected duty-eye envelope against its realmux control.

    python3 sim/cml-driver-duty-eye/compare_realmux.py <record-id> [--realmux <record-id>]

At 50 % duty the duty bench is the realmux bench's ``dj_ui_c*`` row run again
under another name: same data, clock, mux, driver and four loads. The control
a collected whole-grid envelope owes that row (issue #825) is computed here
instead of transcribed -- across 45 PVT points and four loads a hand-copied
delta table cannot be checked by its reader.

Coverage is held first, against the request the report was collected from:
every process x temperature x (supply, rate, duty) point exactly once, every
measurement a finite number. A gap, a duplicate or an unmeasured corner is a
PROBLEM and the comparison is not valid.

What is then reported, per duty slice:

- the largest ideal-grid DJ (``grid_dj_ui_*``, DR-0013 row 4's graded
  quantity), its PVT point and load, and the signed margin
  ``0.15 UI - measured DJ``;
- beside it, from the same corner, the clock-referenced DJ (``dj_ui_*``) --
  the duty-blind figure the realmux row reports -- and its largest value
  anywhere in the slice;
- per load, the largest ``|duty - realmux|`` over the matched 50 % points.

Read-only: envelopes are append-only evidence. stdlib only. The 0.15 UI limit
is reported here, not graded; ``sim/run_envelope.py verify`` grades it.
"""

from __future__ import annotations

import argparse
import json
import math
import operator
import sys
from collections import Counter, defaultdict
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DUTY_ENVELOPES = Path(__file__).resolve().parent / "envelopes"
REALMUX_ENVELOPES = REPO_ROOT / "sim" / "cml-driver-eye-realmux" / "envelopes"

LOADS = ("c0", "c1", "c2", "cmis")
CONTROL_DUTY_PCT = 50.0
RATE_MBPS = 270.0
#: DR-0013 row 4's remaining-jitter allocation, in ideal UI peak to peak.
ROW4_LIMIT_UI = 0.15
#: The archived realmux envelope the nominal control was taken against.
DEFAULT_REALMUX_ID = "20261124-052136-d358846"
#: A corner klt sim measured; ``fail`` overran a limit but is still a value.
MEASURED_STATUSES = ("pass", "fail")

#: ``(process, temperature_c, vdd_val)`` -- what a duty point shares with
#: its realmux control.
Pvt = tuple[str, float, float]
#: A duty point: its ``Pvt`` followed by ``rate_val`` and ``duty_pct``.
Point = tuple[str, float, float, float, float]


class CompareError(RuntimeError):
    pass


def load_report(directory: Path, record_id: str) -> dict:
    path = directory / f"{record_id}.json"
    if not path.is_file():
        raise CompareError(f"no such envelope: {path}")
    return json.loads(path.read_text())


def load_request(record_id: str) -> dict:
    path = DUTY_ENVELOPES / f"{record_id}.request.json"
    if not path.is_file():
        raise CompareError(f"no such request: {path}")
    return json.loads(path.read_text())


def point_of(corner: dict) -> Point:
    params = corner["params"]
    return (
        str(corner["process"]),
        float(corner["temperature_c"]),
        float(params["vdd_val"]),
        float(params["rate_val"]),
        float(params["duty_pct"]),
    )


def pvt_of(corner: dict) -> Pvt:
    """``(process, temperature_c, vdd_val)`` of a duty or a realmux corner:
    the three a control and its reference are matched on."""
    params = corner["params"]
    return str(corner["process"]), float(corner["temperature_c"]), float(params["vdd_val"])


def rate_of(corner: dict) -> float:
    return float(corner["params"]["rate_val"])


def duty_of(corner: dict) -> float:
    return float(corner["params"]["duty_pct"])


def values_of(corner: dict) -> dict[str, object]:
    return {m["name"]: m["value"] for m in corner["measurements"]}


def expected_points(request: dict) -> set[Point]:
    """The grid the request declares: its process and temperature axes over
    the zipped ``(supply, rate, duty)`` combinations."""
    corners = request["corners"]
    params = corners["params"]
    combinations = list(zip(params["vdd_val"], params["rate_val"], params["duty_pct"]))
    return {
        (process["name"], float(temperature), float(vdd), float(rate), float(duty))
        for process in corners["process"]
        for temperature in corners["temperature_c"]
        for vdd, rate, duty in combinations
    }


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def coverage_problems(report: dict, request: dict) -> list[str]:
    """Where the report departs from the request's grid: a point reported
    more or less than once, a corner klt sim did not measure, or a
    measurement that is not a finite number."""
    expected = expected_points(request)
    names = [m["name"] for m in report.get("measurements") or []]
    corners = report.get("corners") or []
    counts = Counter(point_of(c) for c in corners)
    problems = [
        f"point {point}: {n} report entries, expected exactly 1"
        for point, n in sorted(counts.items())
        if n != 1
    ]
    problems += [f"missing point {point}" for point in sorted(expected - counts.keys())]
    problems += [f"unexpected point {point}" for point in sorted(counts.keys() - expected)]
    for corner in corners:
        point = point_of(corner)
        if corner["status"] not in MEASURED_STATUSES:
            problems.append(f"corner {point}: status {corner['status']!r}, not measured")
        values = values_of(corner)
        problems += [
            f"corner {point}: measurement {name} is {values.get(name)!r}"
            for name in names
            if not _is_number(values.get(name))
        ]
    return problems


#: A matched control: its ``Pvt``, then the duty and realmux ``values_of`` maps.
Pair = tuple[Pvt, dict[str, object], dict[str, object]]


def _worst_delta(pairs: list[Pair], ours: str, theirs: str) -> dict | None:
    """The matched pair whose ``|duty - realmux|`` is largest for one
    measurement of one load; ``None`` with no matched pair."""
    worst = None
    for pvt, duty, realmux in pairs:
        a = duty[ours]
        b = realmux[theirs]
        if worst is None or abs(a - b) > abs(worst["delta"]):
            worst = {"delta": a - b, "duty": a, "realmux": b, "pvt": pvt}
    return worst


def compare_controls(
    control: list[dict], reference: list[dict]
) -> tuple[dict[str, dict], list[str]]:
    """Per load, over the PVT points the 50 % slice and the realmux report
    share, the largest ``|duty - realmux|`` for the clock-referenced
    ``dj_ui_*`` (the same definition in both benches) and for the ideal-grid
    ``grid_dj_ui_*``. A control point with no realmux match is a problem."""
    by_pvt = {pvt_of(c): c for c in reference}
    problems = []
    pairs: list[Pair] = []
    for corner in control:
        pvt = pvt_of(corner)
        if pvt not in by_pvt:
            problems.append(f"control {pvt}: no {RATE_MBPS:g} Mbps realmux corner to compare")
            continue
        pairs.append((pvt, values_of(corner), values_of(by_pvt[pvt])))
    rows = {}
    for load in LOADS:
        rows[load] = {
            "pairs": len(pairs),
            "clock": _worst_delta(pairs, f"dj_ui_{load}", f"dj_ui_{load}"),
            "grid": _worst_delta(pairs, f"grid_dj_ui_{load}", f"dj_ui_{load}"),
        }
    return rows, problems


MeasuredCorner = tuple[dict, dict[str, object]]


def _extreme(corners: list[MeasuredCorner], prefix: str, pick) -> dict:
    """Select the extreme over a duty slice, keeping the first corner and
    load on ties and the corner's measurement map for related readings."""
    best = None
    for corner, values in corners:
        for load in LOADS:
            value = values[f"{prefix}_{load}"]
            if best is None or pick(value, best["value"]):
                best = {
                    "value": value,
                    "corner": corner,
                    "load": load,
                    "values": values,
                }
    return best


def duty_rows(corners: list[dict]) -> dict[float, dict]:
    """Per duty slice: how many corners it holds, the largest and smallest
    ideal-grid DJ, the binding point and load, the signed margin to row 4's
    limit, the clock-referenced DJ at that same corner and load, and the
    largest clock-referenced DJ anywhere in the slice."""
    by_duty: dict[float, list[MeasuredCorner]] = defaultdict(list)
    for corner in corners:
        by_duty[duty_of(corner)].append((corner, values_of(corner)))

    rows = {}
    for duty, slice_ in sorted(by_duty.items()):
        grid = _extreme(slice_, "grid_dj_ui", operator.gt)
        clock = _extreme(slice_, "dj_ui", operator.gt)
        grid_point = point_of(grid["corner"])
        rows[duty] = {
            "corners": len(slice_),
            "grid": grid["value"],
            "grid_point": grid_point,
            "grid_load": grid["load"],
            "grid_min": _extreme(slice_, "grid_dj_ui", operator.lt)["value"],
            "margin": ROW4_LIMIT_UI - grid["value"],
            "clock": grid["values"][f"dj_ui_{grid['load']}"],
            "clock_max": clock["value"],
        }
    return rows


def _ui(value: float) -> str:
    return f"{value:.6g}"


def _pvt(pvt: Pvt) -> str:
    process, temperature, vdd = pvt
    return f"{process}/{temperature:g}C/{vdd:g}V"


def _point(point: Point) -> str:
    return f"{_pvt(point[:3])}, {point[3]:g} Mbps, duty {point[4]:g} %"


def header(record_id: str, report: dict, request: dict) -> str:
    """The report's identity and verdict counts, safe to print for an error
    envelope that carries no corners."""
    environment = report.get("environment") or {}
    backend = (environment.get("backend") or {}).get("resolved")
    corners = report.get("corners") or []
    return (
        f"duty-eye {record_id}: status {report.get('status')}, {len(corners)} corners"
        f" ({report.get('passed')} passed, {report.get('failed')} failed,"
        f" {report.get('errored')} errored), backend {backend};"
        f" request declares {len(expected_points(request))} points"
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
            f"worst: grid_dj_ui_{binding['grid_load']} {_ui(binding['grid'])} UI at"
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
    try:
        report = load_report(DUTY_ENVELOPES, args.record_id)
        request = load_request(args.record_id)
        realmux = load_report(REALMUX_ENVELOPES, args.realmux)
    except CompareError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print(header(args.record_id, report, request))
    problems = coverage_problems(report, request)
    if not problems:
        control = [c for c in report["corners"] if duty_of(c) == CONTROL_DUTY_PCT]
        reference = [c for c in realmux["corners"] if rate_of(c) == RATE_MBPS]
        controls, problems = compare_controls(control, reference)
        print(render(args.realmux, controls, duty_rows(report["corners"])))
    for problem in problems:
        print(f"PROBLEM: {problem}")
    if problems:
        print(f"FAIL: {len(problems)} problem(s); the comparison is not valid")
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
