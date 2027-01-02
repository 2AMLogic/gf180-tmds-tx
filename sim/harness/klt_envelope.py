"""Whole-grid ``klt sim`` envelope requests for T1 item 5 (issue #229).

``klt signoff`` grades an analog partition's "full corner verification vs a
ratified spec" (item 5) only from ``klt sim`` JSON envelopes: every cited
envelope must pass, must carry at least one limited measurement, and --
through ``measurements[].spec_row`` tags -- names the spec rows its graded
checks belong to (klayout-tools ``docs/design-evidence-tiers.md`` item 5 and
``docs/cli/signoff.md`` "Derived coverage"). The Markdown records under
``sim/*/records/`` are this repo's own evidence format and are rejected by
the grader however sound they are.

This module derives such a request from one *existing* testbench definition
-- ``tb.json``, its netlist fragment and its DUT, all unchanged -- so the
envelope grades the same circuit, the same measures and the same limits as
the bench's records:

- **One body, one request, the whole grid.** The circuit body is composed
  once per bench with the nominal ``.param`` values; the request's
  ``corners`` block sweeps process x temperature x (supply, rate) over it.
  ``corners.params`` applies ``alterparam`` + ``reset`` per corner, which
  re-expands the benches' ``{tbit_s}``-style PWL stimuli (checked after the
  run: :func:`grid_problems` re-applies the harness's own
  ``min_spread_pct`` check, which exists to prove the rate axis reached the
  stimulus). One report therefore covers the full mandated matrix and pins
  one netlist hash -- except for a bench declaring ``analyses_by_rate``,
  which gets one request per rate.
- **Limits.** Every ``checks`` entry's ``min``/``max`` becomes its
  measurement's ``limits``. The grid-level spread checks have no per-corner
  meaning, so ``klt sim`` cannot grade them; :func:`grid_problems` re-applies
  the harness's own ``evaluate_results`` to the collected report instead.
- **Row tags.** ``spec_rows`` maps measurement names to spec row ids; each
  is emitted as that measurement's ``spec_row``.
- **Fleet-safe init.** ``options.ngspice_init`` selects the per-finger width
  binning the driver's ``w=128u nf=64`` devices need. The batch fleet's
  ngspice reads no ambient init, and without it every corner aborts with
  ``could not find a valid modelname`` (klayout-tools#5593).
- **One request layout.** The request is ``batch.build_mc_request``'s
  deterministic branch over the resolved grid -- the builder the batch
  record leg and the PEX requests come from too -- extended with the
  envelope's own swept axis and collection fields, so a change to the common
  request schema reaches the envelopes with every other caller.

The body is composed for ``models.param_file`` (the PDK's design include as
a request field) and repo-relative ``.include``s, so a committed body carries
no host path, and ``sim/run_envelope.py`` can regenerate it byte for byte to
prove a cited envelope still matches its bench.

A body names its DUT and fragment by path, and the simulator opens them when
it runs, so a body that regenerates says nothing about the bytes that run
read. The report does: ``klt sim`` records the digest of every file of the
run's include closure (``environment.netlist_closure``).
:func:`include_problems` holds those digests to the bench's own files -- the
pairs the body was rendered from (``Testbench.direct_includes``, issue
#2100).
"""

from __future__ import annotations

import itertools
import math
import os
from collections import Counter
from collections.abc import Iterable, Sequence
from pathlib import Path

from .batch import (
    apply_schematic_signoff_settings,
    build_mc_request,
    checked_corners,
    corner_coverage,
    diagnostic_summary,
    grid_coverage,
    swept_point,
)
from .corners import (
    PointNameError,
    PvtPoint,
    RequestCornerError,
    ResolvedGrid,
    request_param_rows,
    resolve_corners,
    resolve_grid,
    saved_request_processes,
)
from .pdk import (
    DEFAULT_VARIANT,
    GF180_NGSPICE_DESIGN_INCLUDE,
    GF180_NGSPICE_INIT as NGSPICE_INIT,
    GF180_NGSPICE_MODEL_LIB,
    PINNED_PDK,
)
from .report import evaluate_results
from .request_inputs import (
    BatchError,
    EnvelopeError,
    _parse_analysis,
    analysis_of,
    limits_of,  # noqa: F401 -- re-exported for tests
    measurement_refs,  # noqa: F401 -- re-exported for tests
    request_measurements,
    tag_measurements,  # noqa: F401 -- re-exported for tests
    translate_measurements,  # noqa: F401 -- re-exported for tests
)
from .runner import (
    RATE_PARAM,
    SUPPLY_PARAM,
    TEMP_PARAM,
    PointResult,
    _checked_manifest_params,
    _options_and_include_lines,
    _param_lines,
    _prepare_options,
)
from .testbench import (
    MANIFEST_NAME,
    TESTBENCH_DIRNAME,
    DirectInclude,
    Testbench,
    is_finite_number,
)

#: DR-0010 pins the PDK variant for this block; a committed request must not
#: depend on which PDK install happened to generate it. The request's
#: ``models`` block is therefore built against ``harness.pdk``'s offline
#: ``PINNED_PDK`` -- the PEX generator's and the item 6 yield writer's too, so
#: no writer looks an install up. The three names below stay as aliases for
#: this module's callers.
PDK_VARIANT = DEFAULT_VARIANT
MODELS_LIB = GF180_NGSPICE_MODEL_LIB
#: The PDK's design include (the globals its model sections reference) rides
#: as a request field rather than a body ``.include``, so the body names no
#: absolute PDK path.
MODELS_PARAM_FILE = GF180_NGSPICE_DESIGN_INCLUDE

#: Per-unit wall-clock budget. The fleet's whole-job ceiling is 3600 s and a
#: job's conservative bound is ``options.timeout_s`` x units + 120 s, so 60 s
#: lets ``job_ceiling_check: "split"`` fit 58 of a bench's 90 units in one
#: job (two jobs per bench) while still standing ~6x above the slowest
#: measured unit (the PRBS7 mask bench, ~9 s).
TIMEOUT_S = 60


#: Documented envelope window exceptions, as (declared analysis, collected
#: analysis) pairs. Issue #405 was closed by #412, which gave the mask bench
#: a 205 ns window at 742.5 Mbps and retained 560 ns at 270 Mbps. The cited
#: fast slice ran for 300 ns before that fix. Its longer window contains
#: the entire 205 ns bench window (all driven bits and measurement windows
#: end at 202 ns) and stops before the Linux ngspice-47 convergence failure
#: at 404.04 ns. The eye-mask values were identical at 300 ns, 403 ns and
#: in the aborted 560 ns run. Keep the 300 ns envelope reproducible only
#: against the exact declared analysis for which this exception is justified.
TRANSIENT_WINDOWS = {
    "cml-driver-eye-mask": {
        742.5: ("tran 20e-12 205e-9 0 40e-12", "tran 20e-12 300e-9 0 40e-12"),
    },
}

def _resolve_analysis(tb: Testbench, rate: float | None) -> tuple[tuple[str, str], bool]:
    """Return the effective analysis and whether it differs from the declaration."""
    declared = analysis_of(tb, rate)
    exception = TRANSIENT_WINDOWS.get(tb.experiment, {}).get(rate)
    if exception is None:
        return declared, False
    expected, collected = exception
    if declared != _parse_analysis(tb, (expected,)):
        raise EnvelopeError(
            f"{tb.name}: {rate:g} Mbps declared analysis changed; "
            f"the {collected!r} envelope window requires {expected!r}, "
            f"found {' '.join(declared)!r}. Re-evaluate the window exception."
        )
    effective = _parse_analysis(tb, (collected,))
    return effective, effective != declared


def analysis_for(tb: Testbench, rate: float | None) -> tuple[str, str]:
    """Resolve the bench analysis, validating any documented exception."""
    analysis, _ = _resolve_analysis(tb, rate)
    return analysis


def request_rates(tb: Testbench) -> list[float | None]:
    """The rate of each request the bench's manifest calls for. A request
    carries one analysis, so a bench with per-rate windows is sliced into
    every declared rate, in manifest order (default-window rates included);
    any other bench is one whole-grid request, ``None``."""
    return list(tb.rates_mbps) if tb.analyses_by_rate else [None]


def resolve_envelope_grid(tb: Testbench, rate: float | None = None) -> ResolvedGrid:
    """The bench's mandated grid -- the same :func:`corners.resolve_grid` the
    corner runner and the Spot campaigns resolve, so its points are those
    ``sim/run_corners.py`` runs for the bench's Markdown records. Given a
    ``rate``, only that slice (every process corner, temperature and supply
    at that bit rate), passed to the resolver as a singleton rate override."""
    if rate is not None and rate not in tb.rates_mbps:
        raise EnvelopeError(f"{tb.name}: {rate!r} is not one of its declared rates")
    return resolve_grid(tb, rates_mbps=None if rate is None else [rate])


def swept_params(
    grid: ResolvedGrid, extra_axes: dict[str, tuple[float, ...]] | None = None
) -> dict[str, list[float]]:
    """``grid``'s (supply, rate) points as one zipped ``corners.params``
    axis -- supply outer, rate inner, the harness's own grid order -- crossed
    with any ``extra_axes``, innermost.

    Shared with ``sim/pex/gen_requests.py``, whose requests sweep the same
    two harness parameters over one body and pass no extra axis."""
    axes = {SUPPLY_PARAM: grid.supplies}
    if grid.rates_mbps is not None:
        axes[RATE_PARAM] = grid.rates_mbps
    axes.update(extra_axes or {})
    columns: dict[str, list[float]] = {name: [] for name in axes}
    for row in itertools.product(*axes.values()):
        for column, value in zip(columns.values(), row):
            column.append(value)
    return columns


def _relative_to(path: Path, resolved_dir: Path) -> str:
    """A portable forward-slash relative path from ``resolved_dir`` to ``path``."""
    return os.path.relpath(path.resolve(), resolved_dir).replace(os.sep, "/")


def render_envelope(
    tb: Testbench,
    body_path: Path,
    *,
    rate: float | None = None,
    spec_rows: dict[str, str] | None = None,
) -> tuple[str, dict]:
    """Render the SPICE body and its request from one resolved grid and analysis."""
    if tb.dut is None:
        raise EnvelopeError(f"{tb.name}: an envelope request needs the manifest's 'dut'")
    per_rate = bool(tb.analyses_by_rate)
    if per_rate and rate is None:
        raise EnvelopeError(
            f"{tb.name}: this bench has per-rate transient windows; build one"
            " request per rate (rate=...)"
        )
    if rate is not None and not per_rate:
        raise EnvelopeError(f"{tb.name}: single-request bench; there is no rate slice to build")
    grid = resolve_envelope_grid(tb, rate)
    analysis, window_overridden = _resolve_analysis(tb, rate)
    return (
        compose_body(
            tb, grid, body_path.parent, analysis=analysis, window_overridden=window_overridden
        ),
        build_request(tb, grid, body_path.name, analysis=analysis, spec_rows=spec_rows),
    )


def compose_body(
    tb: Testbench,
    grid: ResolvedGrid,
    body_dir: Path,
    *,
    analysis: tuple[str, str],
    window_overridden: bool,
) -> str:
    """The circuit body for ``tb``, with ``.include`` paths relative to
    ``body_dir`` (the directory the body will live in -- ngspice and every
    ``klt sim`` backend resolve a relative include beside the netlist).

    :func:`render_envelope` supplies the bench, grid and effective analysis.
    The ``.param`` block carries the grid's nominal supply, first temperature
    and first rate (or the sliced rate) as the defaults each
    corner overrides; the options block is the harness's own, so an envelope
    deck and the harness deck cannot drift into describing different
    circuits.
    """
    rates = grid.rates_mbps if grid.rates_mbps is not None else (None,)
    resolved_dir = body_dir.resolve()
    # The files ``verify`` will hold a report's include closure to: each
    # digest cited below belongs to the path included below it.
    dut, fragment = tb.direct_includes()
    dut_rel = _relative_to(dut.path, resolved_dir)
    netlist_rel = _relative_to(fragment.path, resolved_dir)
    rate = rates[0] if tb.analyses_by_rate else None
    grid_note = (
        f" = {len(grid.points)} corners at {rate:g} Mbps/lane (one rate slice),"
        if rate is not None
        else f" x {len(rates)} rates = {len(grid.points)} corners,"
    )
    if tb.envelope_sweeps:
        combinations = math.prod(len(v) for v in tb.envelope_sweeps.values())
        grid_note = (
            f" x {len(rates)} rates x {combinations} parameter combinations"
            f" = {len(grid.points) * combinations} corners,"
        )
    default_note = "the rate above" if rate is not None else "the first declared rate"
    lines = [
        f"* {tb.name} -- whole-grid klt sim body (T1 item 5 envelope)",
        f"* GENERATED by sim/run_envelope.py from "
        f"{tb.experiment}/{TESTBENCH_DIRNAME}/{MANIFEST_NAME}, do not edit",
        f"* grid: {grid.pvt_dimensions}" + grid_note,
        "* swept in the request JSON (corners.process / temperature_c / params) over this one",
        "* body; the .param lines below are the defaults each corner overrides with",
        f"* alterparam (nominal supply, {default_note}, first declared temperature).",
        f"* analysis  : {analysis[0]} {analysis[1]}"
        + (" (TRANSIENT_WINDOWS override of the manifest's window)" if window_overridden else ""),
        f"* DUT       : {dut_rel} ({tb.dut_provenance_class}, sha256 {dut.sha256})",
        f"* testbench : {netlist_rel} (sha256 {fragment.sha256})",
    ]
    lines += _param_lines(
        tb, vdd=grid.nominal_supply_v, temp_c=grid.temperatures_c[0], rate_mbps=rates[0],
        error=EnvelopeError,
    )
    lines += _options_and_include_lines(
        _prepare_options(tb), (f'.include "{dut_rel}"',), netlist_rel
    )
    return "\n".join(lines) + "\n"


def envelope_measurements(
    tb: Testbench, kind: str, spec_rows: dict[str, str] | None = None
) -> list[dict]:
    """The ordered ``measurements`` of ``tb``'s envelope request for an
    analysis of ``kind``: each ``measure`` entry as the ``.meas`` card or
    ``expr`` that ``klt sim`` evaluates, with its ``limits`` and ``spec_row``.

    One list for both ends of an envelope (issue #2065). :func:`build_request`
    writes it into the request, and ``sim/run_envelope.py verify`` derives it
    again from the bench to hold a saved request to it
    (:func:`measurements_mismatch`), then the report's summaries
    (:func:`summaries_mismatch`), and to pick the graded rows it prints.

    It comes from the builders' one step (``request_measurements``, issue
    #1960), which refuses an ``expr`` entry ``klt sim`` would not accept --
    its name or a line break in it -- before the writer saves anything.
    """
    return request_measurements(tb, kind, spec_rows=spec_rows, check_cards=False)


def _same_json(a: object, b: object) -> bool:
    """Whether two decoded JSON values are equal, with a boolean never equal
    to a number. Python's ``==`` reads ``false`` as ``0.0`` and ``true`` as
    ``1``, at any depth of a list or an object."""
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_same_json(a[key], b[key]) for key in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(map(_same_json, a, b))
    return isinstance(a, bool) == isinstance(b, bool) and a == b


def measurements_mismatch(saved: object, definitions: list[dict]) -> str | None:
    """Where a saved request's ``measurements`` first differ from
    ``definitions`` -- :func:`envelope_measurements` for the bench as it is
    now -- or ``None`` when they are the same list.

    ``klt sim`` graded the saved list, and :func:`grid_problems` grades the
    reported values again under the bench's current names and limits. A
    formula that changed under an unchanged name passes both while the
    report holds readings of something else (issue #2065), so the lists must
    agree entry for entry and in order: name, formula (``expr`` or ``spice``
    card), ``limits`` and ``spec_row``. A bound saved as ``false`` is not the
    bench's ``0.0`` (:func:`_same_json`). Nothing else in the request is read.
    """
    if _same_json(saved, definitions):
        return None
    if not isinstance(saved, list):
        return "the request has no measurements list"
    for position, (old, new) in enumerate(zip(saved, definitions), start=1):
        if _same_json(old, new):
            continue
        name = new["name"]
        if not isinstance(old, dict) or old.get("name") != name:
            found = old.get("name") if isinstance(old, dict) else old
            return f"entry {position} is {found!r} where the bench has {name!r}"
        keys = [
            key for key in dict.fromkeys((*new, *old))
            if key not in old or key not in new or not _same_json(old[key], new[key])
        ]
        return f"measurement {name!r} differs in {', '.join(keys)}"
    return f"{len(saved)} measurements where the bench has {len(definitions)}"


#: What a request's measurement and the report summary of it have in common:
#: the name, the bounds it is graded by and the spec row it grades.
GRADED_FIELDS = ("name", "limits", "spec_row")


def _graded_entries(entries: object, names: frozenset[str] = frozenset()) -> list[dict]:
    """The ``entries`` that claim a grade -- those with ``limits`` or a
    ``spec_row``, and every one named in ``names`` -- each cut down to its
    :data:`GRADED_FIELDS`, in name order. Entries of one name keep the order
    they came in. ``null`` is how a report writes a field it does not have
    (``"limits": null``), so a null field is an absent one."""
    kept = []
    for entry in entries if isinstance(entries, list) else ():
        if not isinstance(entry, dict):
            continue
        fields = {key: entry[key] for key in GRADED_FIELDS if entry.get(key) is not None}
        name = fields.get("name")
        if "limits" in fields or "spec_row" in fields or (isinstance(name, str) and name in names):
            kept.append(fields)
    return sorted(kept, key=lambda fields: str(fields.get("name")))


def summaries_mismatch(summaries: object, definitions: list[dict]) -> str | None:
    """Where a report's measurement summaries first differ from the graded
    entries of ``definitions`` -- a request's ``measurements``, the bench's
    own (:func:`envelope_measurements`) or a saved list already held to
    them -- or ``None`` when every graded check is summarised once, under
    its own limits and row.

    ``klt signoff`` derives an envelope's row coverage from the ``spec_row``
    of each limited summary, and ``verify`` prints each summary's worst case
    beside the row the report gives it. Neither reads the request, so a
    report whose rise-time summary carries the jitter row passed every other
    check with a 0.197 UI reading shown against the 0.15 UI row (issue
    #2194). The comparison is :func:`measurements_mismatch` over both sides'
    :func:`_graded_entries`: name, ``limits`` and ``spec_row``, with a
    boolean never a number.

    Order is not compared; names are, and so is how often each occurs. Every
    summary of a graded name is kept, so a second one is a difference
    whichever tag it carries, and so is any other summary with ``limits`` or
    a ``spec_row``: it would claim a grade the bench does not define. A
    summary of an ungraded measurement with neither is not read. This holds
    the summaries only, not the corner readings under them.
    """
    expected = _graded_entries(definitions)
    found = _graded_entries(summaries, frozenset(fields["name"] for fields in expected))
    return measurements_mismatch(found, expected)


def build_request(
    tb: Testbench,
    grid: ResolvedGrid,
    body_name: str,
    *,
    analysis: tuple[str, str],
    spec_rows: dict[str, str] | None = None,
) -> dict:
    """The ``klt sim`` request for the resolved grid over ``body_name``, the
    body file beside the request. For a bench with per-rate analyses,
    :func:`render_envelope` supplies the grid and analysis for one declared rate.

    Built through :func:`batch.build_mc_request`'s deterministic branch, like
    the batch record leg's and the PEX requests (issue #536), so the engine,
    model configuration, process-corner and temperature serialization,
    options and batch capacity wait are the harness's one request layout
    rather than a parallel one kept in step by hand (issues #771, #775).
    The envelope adds its swept axes and temperature binding, then applies
    the schematic signoff settings shared with the yield writer.

    The measurements are :func:`envelope_measurements` for ``analysis``'s
    own kind (issue #1720), so a slice whose kind differs from the bench
    default cannot carry cards for an analysis the request does not run.
    """
    _checked_manifest_params(tb, EnvelopeError)
    request = build_mc_request(
        PINNED_PDK,
        grid.corners,
        body_name,
        measurements=envelope_measurements(tb, analysis[0], spec_rows),
        temperatures_c=grid.temperatures_c,
        analysis=analysis,
        ngspice_init=NGSPICE_INIT,
        backend="batch",
        timeout_s=TIMEOUT_S,
        param_file=MODELS_PARAM_FILE,
    )
    request["corners"]["params"] = swept_params(grid, tb.envelope_sweeps)
    # The harness hands every deck `.param temp_c=<T>`; bind it to the
    # grid's temperature so an envelope deck carries the same parameter.
    request["corners"]["temperature_param"] = TEMP_PARAM
    apply_schematic_signoff_settings(request)
    return request


#: The ``scope`` of an ``environment.netlist_closure`` entry (klayout-tools
#: ``docs/cli/sim.md``): a file of the checkout is placed by its path from
#: the root, any other file carries no path and is known by its digest.
CLOSURE_REPO = "repo"
CLOSURE_EXTERNAL = "external"


def include_problems(
    record_id: str, report: dict, includes: Iterable[DirectInclude]
) -> list[str]:
    """Where ``report`` fails to show that its run read the bench's own
    inputs: one line per defect, each naming ``record_id`` and the input,
    and none for a report whose run read every one of ``includes``.

    ``includes`` are the files the bench selects and their digests now
    (``Testbench.direct_includes``) -- the pairs its envelope body is
    rendered from. ``klt sim`` records the include closure of the netlist it
    ran as ``environment.netlist_closure``: one ``{path, scope, sha256}``
    entry per file, the digest being of the bytes it captured for the run.
    The body names the DUT and the fragment by path, so its own digest does
    not move when one of them does: a grid run while the DUT was edited, and
    collected after the edit was undone, left a report that passed every
    other check of ``verify`` for a circuit the bench does not describe
    (issue #2100).

    Each input must therefore be recorded as the bytes the bench holds:

    - a file of the checkout by exactly one entry naming its path, with
      scope ``repo`` and the bench file's digest. A second entry for the
      path is a problem whatever it says, since two entries cannot both
      describe the one file the run opened;
    - a file outside the checkout, which a report gives no path, by an
      ``external`` entry carrying its digest.

    Entry order is not compared and other entries are not problems: the
    closure starts with the body and lists whatever the DUT includes in
    turn. A report with no closure list -- one saved before ``klt sim``
    recorded it, or one whose closure could not be resolved -- proves
    nothing about either input and needs a fresh run.

    Nothing is opened here. A path in the report is compared, never read.
    """
    environment = report.get("environment")
    closure = environment.get("netlist_closure") if isinstance(environment, dict) else None
    entries = [e for e in closure if isinstance(e, dict)] if isinstance(closure, list) else None
    problems = []
    for include in includes:
        path = include.repo_path
        subject = f"{record_id}: {include.role} {path or include.path}"
        if entries is None:
            problems.append(
                f"{subject}: the report has no environment.netlist_closure list,"
                f" so nothing shows its run read sha256 {include.sha256}"
            )
        elif path is None:
            if not any(
                entry.get("path", "") is None  # present and null, as klt sim writes it
                and entry.get("scope") == CLOSURE_EXTERNAL
                and entry.get("sha256") == include.sha256
                for entry in entries
            ):
                problems.append(
                    f"{subject}: no {CLOSURE_EXTERNAL!r} environment.netlist_closure entry"
                    f" has sha256 {include.sha256}, the digest of this file outside the"
                    " checkout"
                )
        else:
            named = [entry for entry in entries if entry.get("path") == path]
            if len(named) != 1:
                problems.append(
                    f"{subject}: {len(named)} environment.netlist_closure entries name"
                    " this path, expected exactly 1"
                )
                continue
            scope, found = named[0].get("scope"), named[0].get("sha256")
            if scope != CLOSURE_REPO:
                problems.append(
                    f"{subject}: environment.netlist_closure records scope {scope!r},"
                    f" not {CLOSURE_REPO!r}"
                )
            if found != include.sha256:
                problems.append(
                    f"{subject}: environment.netlist_closure records sha256 {found!r},"
                    f" but the bench's file is sha256 {include.sha256}"
                )
    return problems


def report_points(corners: list[dict], tb: Testbench) -> list[PointResult]:
    """A report's corner rows as harness results, in row order.

    Each corner's process, temperature and ``params`` echo map back onto the
    bench's :class:`~.corners.PvtPoint` through the batch module's
    :func:`~.batch.swept_point`, so a coordinate the swept runner would refuse
    is an :class:`EnvelopeError` here too; a corner's status is ``ok`` only when ``klt
    sim`` passed it and it reports every measurement of the bench. Which
    measurements a corner left out and how its diagnostics read come from
    the batch module's corner readers -- the ones batch PVT's
    ``swept_results`` uses (issue #782) -- while the grading stays here: an
    envelope point is ``error`` unless ``klt sim`` passed the corner
    outright, whereas a batch point with ``ok`` status can still be graded
    into a ``fail`` record.
    The diagnostic text is kept on every point, for :func:`grid_problems`
    to quote.
    """
    results = []
    for entry in corners:
        try:
            point = swept_point(entry)
        except BatchError as exc:
            raise EnvelopeError(str(exc)) from exc
        values, missing = corner_coverage(entry, tb.measure)
        status = "ok" if entry.get("status") == "pass" and not missing else "error"
        results.append(
            PointResult(
                point=point,
                status=status,
                measurements=values,
                missing=missing,
                seconds=float(entry.get("runtime_s") or 0.0),
                message=diagnostic_summary(entry),
                backend="batch",
            )
        )
    return results


def _report_grid(
    status: str | None, corners: list[dict], tb: Testbench, expected: Sequence[PvtPoint]
) -> tuple[list[str], tuple[PointResult, ...]]:
    """Map corner rows onto exactly the grid their request declared.

    ``status`` is the status of the whole report the rows came from.
    """
    problems: list[str] = []
    if status != "pass":
        problems.append(f"klt sim status {status!r}, not 'pass'")
    try:
        results = report_points(corners, tb)
        coverage = grid_coverage(expected, results)
    except (BatchError, KeyError, TypeError, ValueError) as exc:
        return problems + [f"a corner entry does not map onto the bench grid: {exc}"], ()
    grid = [
        f"point {cid}: {n} report entries, expected exactly 1" for cid, n in coverage.mismatches
    ] + [f"unexpected point {cid}" for cid in sorted(set(coverage.unexpected))]
    if grid:
        return problems + grid, ()
    problems += [
        f"corner {r.point.corner_id}: klt sim status not 'pass'"
        + (f" ({r.message})" if r.message else "")
        for r in coverage.ordered
        if r.status != "ok"
    ]
    return problems, coverage.ordered


def _parameter_slices(corners: list[dict], tb: Testbench):
    """Verify each combination against its own full PVT grid, even if absent.

    The row shape and the names a row's ``params`` may carry are the batch
    module's :func:`~.batch.checked_corners` -- the rule the record path's
    ``swept_results`` reads under (issue #2113) -- with the bench's
    ``envelope_sweeps`` declared beside the harness's own three. Which
    values those axes may take, and the grouping by them, stay here.
    """
    # With no extra axes, product() gives one unlabeled group. Check its
    # rows too, so a report from a removed sweep cannot pass as the default.
    groups = {key: [] for key in itertools.product(*tb.envelope_sweeps.values())}
    for entry in checked_corners(corners, declared=tb.envelope_sweeps, error=EnvelopeError):
        params = entry["params"]
        key = tuple(params.get(name) for name in tb.envelope_sweeps)
        if not all(is_finite_number(v) for v in key) or key not in groups:
            raise EnvelopeError(
                f"unexpected swept parameters at {entry.get('corner_id')}: {key}"
            )
        groups[key].append(entry)
    for key, entries in groups.items():
        label = ", ".join(f"{name}={v}" for name, v in zip(tb.envelope_sweeps, key))
        yield (f"{label}: " if label else ""), entries


def process_problems(request: object, tb: Testbench, record_id: str) -> list[str]:
    """Check saved process corners and the aligned parameter rows crossed
    with them. Each distinct row must appear only once in the request.

    A report names the process of each corner and none of the model sections
    that ran, and :func:`grid_problems` maps that name back onto the harness
    corner (``batch.swept_point``). The request is the only record of the
    sections, so it is read through the harness's one reader of a saved
    request (``corners.saved_request_processes``, which holds each entry to
    ``corners.request_corners``, the check the PEX requests are held to):
    the typical bundle sent as ``ss`` is refused by ID with both section
    lists, instead of its readings being graded as the slow corner's (issue
    #2107). So is a non-null ``_explicit_points``, whose worker points run
    in place of the declared grid with model sections of their own; envelope
    writers never use it. The duty bench's ``compare_realmux.py`` reads its
    request through the same function (issue #2184).

    What stays here is the count. The corners sent are held against
    ``resolve_corners(tb.corners)`` -- every request of a bench, a rate
    slice included, sweeps the whole process axis -- so one the request
    repeats, omits or adds is named too. Order is not compared: the grid
    check places each point by its own coordinates.
    """
    try:
        sent = Counter(saved_request_processes(request))
    except RequestCornerError as exc:
        return [f"{record_id}: {exc}"]
    # Reading the process axis established that the corners object exists.
    assert isinstance(request, dict)
    try:
        request_param_rows(request["corners"].get("params"))
    except RequestCornerError as exc:
        return [f"{record_id}: the saved request's {exc}"]
    expected = Counter(corner.name for corner in resolve_corners(tb.corners))
    return [
        f"{record_id}: process corner {name!r}: {sent[name]} entries in the saved"
        f" request, expected exactly {expected[name]}"
        for name in dict.fromkeys((*expected, *sent))
        if sent[name] != expected[name]
    ]


def grid_problems(reports: list[tuple[float | None, dict]], tb: Testbench) -> list[str]:
    """Verify the complete bench, including checks that span rate slices.

    Each pair names the request's rate (None for an unsliced request) and
    its collected report. Check each report against its own grid before
    applying the bench checks to the union of the measured points.
    """
    expected = request_rates(tb)
    counts = Counter(rate for rate, _ in reports)
    problems = [
        f"rate {rate}: {counts[rate]} reports, expected exactly 1"
        for rate in expected if counts[rate] != 1
    ]
    points = []
    for rate, report in reports:
        if rate not in expected:
            problems.append(f"unexpected report rate {rate!r}")
            continue
        try:
            # Coverage matches by id within each parameter slice. The same
            # ids can recur across slices, but must be unique in the grid.
            expected_points = resolve_envelope_grid(tb, rate).points_with_distinct_logs()
            status = report.get("status")
            for label, rows in _parameter_slices(report.get("corners") or [], tb):
                errors, ordered = _report_grid(status, rows, tb, expected_points)
                problems.extend(label + error for error in errors)
                points.extend(ordered)
        except (EnvelopeError, PointNameError) as exc:
            problems.append(str(exc))
    if problems:
        return problems
    verdict = evaluate_results(tb, points)
    return [
        f"check {f['measurement']} {f['kind']}: observed {f['value']!r} at {f['at']} "
        f"(limit {f['limit']!r})"
        for f in verdict["failures"]
    ]
