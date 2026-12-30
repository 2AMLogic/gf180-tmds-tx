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
"""

from __future__ import annotations

import itertools
import math
import os
import re
from collections import Counter
from pathlib import Path

from .batch import (
    BatchError,
    _parse_analysis,
    build_mc_request,
    corner_coverage,
    diagnostic_summary,
    grid_coverage,
    swept_point,
)
from .corners import PvtPoint, ResolvedGrid, resolve_grid
from .pdk import (
    DEFAULT_VARIANT,
    GF180_NGSPICE_DESIGN_INCLUDE,
    GF180_NGSPICE_INIT as NGSPICE_INIT,
    GF180_NGSPICE_MODEL_LIB,
    PINNED_PDK,
)
from .report import evaluate_results
from .runner import (
    RATE_PARAM,
    SUPPLY_PARAM,
    TEMP_PARAM,
    PointResult,
    _is_raw_meas_expr,
    _param_lines,
    _prepare_options,
)
from .testbench import Testbench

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


def _refuse_swept_params(tb, error: type[Exception]) -> None:
    """Raise ``error`` if ``tb``'s manifest ``params`` defines a swept
    parameter; the first of supply, rate, temperature is the one named. All
    three are reserved whether or not the grid has a rate axis."""
    for name in (SUPPLY_PARAM, RATE_PARAM, TEMP_PARAM):
        if name in tb.params:
            raise error(
                f"{tb.name}: manifest 'params' already defines the swept parameter {name!r}"
            )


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

#: A SPICE probe call -- ``v(node)``, ``i(src)``, ``vdb(a,b)`` ... -- whose
#: arguments are circuit node / source names, never measurement references:
#: a node that happens to be called ``m_sense`` is not the ``sense``
#: measurement. Matched first so its arguments are consumed untouched.
_PROBE_RE = re.compile(r"(?<![\w.])(?:v|i)(?:m|p|r|i|db|ph)?\s*\([^()]*\)", re.IGNORECASE)
_REF_OR_PROBE_RE = re.compile(
    rf"(?P<probe>{_PROBE_RE.pattern})|(?-i:\bm_(?P<name>[A-Za-z_][A-Za-z0-9_]*)\b)",
    re.IGNORECASE,
)


class EnvelopeError(BatchError):
    """The bench cannot be expressed as a whole-grid ``klt sim`` request."""


def analysis_of(tb, rate: float | None = None) -> tuple[str, str]:
    """``(kind, args)`` of the bench's single analysis line for the rate.

    The selected list is validated and split by the batch backend's one
    parser (:func:`batch._parse_analysis`), exactly as the batch record
    leg's requests and the PEX generator's are (issue #805), so the accepted
    analysis syntax is kept in one place. The selection stays the
    envelope's own: the rate's line when a rate is given, else the default
    list -- falling back to a bare ``tran`` for a measurement-only fixture
    object or an empty list, which the batch parser would refuse. Any other
    length is refused as the :class:`EnvelopeError` callers catch.
    """
    analyses = (
        tb.analyses_for_rate(rate) if rate is not None
        else getattr(tb, "analyses", ()) or ("tran",)
    )
    try:
        return _parse_analysis(tb, analyses)
    except BatchError as exc:
        raise EnvelopeError(
            f"{tb.name}: an envelope request carries exactly one analysis; this "
            f"testbench declares {len(analyses)}"
        ) from exc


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


def measurement_refs(expr: str) -> set[str]:
    """Harness measurement names an expression references via ``m_<name>``."""
    return {m["name"] for m in _REF_OR_PROBE_RE.finditer(expr) if m["name"]}


def translate_measurements(
    tb,
    *,
    node_rewrites: tuple[tuple[str, str], ...] = (),
    kind: str | None = None,
) -> list[dict]:
    """The bench's ``measure`` map as an ordered ``klt sim`` measurements list.

    Three forms, in emission order (order is load-bearing):

    1. Raw ``TRIG ... TARG ...`` entries become verbatim top-level
       ``.meas <kind> <name> <expr>`` cards (``spice`` form).
    2. An expression whose ``m_`` references are ALL raw-card results (the
       row-4 ``dj_ui_*`` and row-5 ``trise_ui_*`` formulas over
       ``spa_*``/``spb_*``/``trise_*``/``ui_ref``) cannot be a control-block
       ``expr`` -- a later expression cannot read a ``.meas`` card's result
       under either spelling -- so it is emitted as a FOLLOWING
       ``.meas <kind> <name> PARAM='<formula>'`` card, which does read
       earlier card results by bare name. Both behaviours are the
       fixture-verified patterns recorded on klayout-tools#371.
    3. Everything else (vector expressions, and expressions over OTHER
       expression results -- the row-6 ``height_*`` -> ``eyeh_max_*``/
       ``eyemask_margin_*`` chain) becomes an ``expr`` entry; ``klt sim``
       evaluates ``expr`` entries in declared order inside one control
       block, so a dependency-respecting order (topological, stable) lets
       each formula reference its inputs by name.

    Malformed shapes fail at generation time instead of emitting an entry
    that evaluates against an unknown vector at run time: an unknown ``m_``
    reference, a dependency cycle, an expression left in ``expr`` form
    whose dependencies reach a ``.meas`` card result -- raw or PARAM form
    (readable in neither form) -- and an un-rewritten node reference,
    asserted over every emitted form.

    Measurement names and dependency structure are preserved from the bench
    manifest; nothing is renamed except the ``m_`` prefix removal. Shared
    with ``sim/pex/gen_requests.py``, which passes its wrapper node
    rewrites.

    ``kind`` is the analysis kind every ``.meas`` card is emitted for.
    Omitted, it is the bench's own analysis (:func:`analysis_of`), as the
    envelope and PEX callers want. The batch record leg
    (``batch._measurements``) has already selected the kind its request
    runs -- a per-rate override may differ from the default -- and passes
    that, so the cards and the request's ``analysis`` cannot disagree.
    """
    if kind is None:
        kind, _args = analysis_of(tb)

    # The caller's node rewrites, compiled once per translation: the one
    # ordered set both substitution (rewrite) and the residual
    # assertion at the end read. Each pattern matches ``old`` as a complete
    # SPICE node name -- case-insensitive (SPICE node names are), and not
    # embedded in a longer hierarchical name -- so ``xvhi.tail`` matches
    # ``XVHI.TAIL`` but not ``xxvhi.tail`` (a separate instance's probe) or
    # ``xvhi.tail2``.
    patterns = tuple(
        (re.compile(rf"(?<![\w.]){re.escape(old)}(?![\w.])", re.IGNORECASE), old, new)
        for old, new in node_rewrites
    )

    def rewrite(expr: str) -> str:
        """One harness ``measure`` expression -> a ``klt sim`` expression:
        the node rewrites in table order, then ``m_<name>`` -> ``<name>``.
        The harness prefixes every measurement vector with ``m_``; a ``klt
        sim`` measurement is declared under its bare name, and both a later
        ``.meas ... PARAM`` card and a later ``expr`` reference results by
        that bare name (``m_<name>`` errors as an unknown vector) -- the
        fixture results recorded on klayout-tools#371. Probe arguments
        remain literal node or source names."""
        for pattern, _old, new in patterns:
            expr = pattern.sub(new, expr)
        return _REF_OR_PROBE_RE.sub(lambda m: m["probe"] or m["name"], expr)

    raw: dict[str, str] = {}
    exprs: dict[str, str] = {}
    for name, expr in tb.measure.items():
        (raw if _is_raw_meas_expr(expr) else exprs)[name] = expr

    entries: list[dict] = [
        {"name": name, "spice": f".meas {kind} {name} {raw[name]}"} for name in raw
    ]

    # Each non-raw measurement's m_ references, parsed once: PARAM
    # selection, the unreadable-result check and the topological pass all
    # read this one map rather than re-scanning the formula.
    dep_map: dict[str, set[str]] = {
        name: measurement_refs(expr) for name, expr in exprs.items()
    }

    param_form: dict[str, str] = {}
    for name, deps in dep_map.items():
        unknown = deps - raw.keys() - exprs.keys()
        if unknown:
            raise EnvelopeError(
                f"{tb.name}: measurement {name!r} references unknown "
                f"measurement(s) {sorted(unknown)}"
            )
        if deps and deps <= raw.keys():
            param_form[name] = rewrite(exprs[name])
    for name, rewritten in param_form.items():
        entries.append({"name": name, "spice": f".meas {kind} {name} PARAM='{rewritten}'"})
        del exprs[name]

    # An expression left in expr form must depend only on OTHER expr-form
    # names: a control-block expression reads a .meas card's result under
    # neither spelling, raw card or PARAM card (the klayout-tools#371
    # fixture finding), so a dependency reaching either cannot be expressed
    # in either klt sim form.
    for name in exprs:
        deps = dep_map[name]
        unreadable = sorted((deps & raw.keys()) | (deps & param_form.keys()))
        if unreadable:
            raise EnvelopeError(
                f"{tb.name}: measurement {name!r} depends on {unreadable} "
                "(.meas card results, raw or PARAM form), which a "
                "control-block expression cannot read (klayout-tools#371 fixture "
                "finding) -- the dependency cannot be expressed in either "
                "klt sim form"
            )

    # Topological order over remaining exprs (deps on other exprs), stable:
    # declared order wherever it already satisfies the dependencies. The
    # two checks above leave every reference of a name still in exprs
    # pointing at another name still in exprs, so the parsed references
    # are the dependency set as they stand.
    ordered: list[str] = []
    emitted: set[str] = set()
    deferred = list(exprs)
    while deferred:
        waiting: list[str] = []
        for name in deferred:
            if dep_map[name] <= emitted:
                ordered.append(name)
                emitted.add(name)
            else:
                waiting.append(name)
        if len(waiting) == len(deferred):
            raise EnvelopeError(
                f"{tb.name}: cyclic measurement dependencies among {waiting}"
            )
        deferred = waiting
    for name in ordered:
        entries.append({"name": name, "expr": rewrite(exprs[name])})

    # A node rewrite must hold for every emitted form that can carry a node
    # reference, not only expr entries: raw cards are emitted verbatim, so a
    # card probing a rewritten-away node fails HERE instead of dying on an
    # unknown node at run time, and a residual in a rewritten (PARAM or
    # expr) entry means the rewrite table did not cover it.
    for entry in entries:
        text = entry["spice"] if "spice" in entry else entry["expr"]
        for pattern, old, _new in patterns:
            if pattern.search(text):
                raise EnvelopeError(
                    f"{tb.name}: node rewrite for {old!r} incomplete in "
                    f"{entry['name']!r}"
                )
    return entries


def limits_of(check: dict) -> dict | None:
    """The per-corner ``limits`` of one harness ``checks`` entry -- its
    ``min``/``max`` only. The grid-level ``max_spread_pct``/``min_spread_pct``
    keys compare corners with each other and have no per-corner meaning, so
    ``klt sim`` cannot grade them (``grid_problems`` re-applies them to the
    collected report). ``None`` when the entry carries neither bound."""
    limits = {key: check[key] for key in ("min", "max") if check.get(key) is not None}
    return limits or None


def tag_measurements(
    entries: list[dict], tb: Testbench, spec_rows: dict[str, str] | None = None
) -> list[dict]:
    """``entries`` with each measurement's harness ``limits`` and ``spec_row``.

    ``tb.checks`` supplies ``limits`` (see :func:`limits_of`); ``spec_rows``
    maps a measurement name to the spec row it grades and is emitted as the
    measurement's ``spec_row``, from which ``klt signoff`` derives which
    rows a passing envelope covers. A check or a row tag naming no translated
    measurement, and a row tag naming an unchecked measurement (a tag
    without ``limits`` grades nothing), are refused here: each would
    silently drop a row from the envelope's coverage.
    """
    spec_rows = spec_rows or {}
    known = {entry["name"] for entry in entries}
    for name in tb.checks:
        if name not in known:
            raise EnvelopeError(f"{tb.name}: check {name!r} names no measurement")
    for name in spec_rows:
        if name not in known:
            raise EnvelopeError(
                f"{tb.name}: spec row tag names no measurement: {name!r}"
            )
        if limits_of(tb.checks.get(name) or {}) is None:
            raise EnvelopeError(
                f"{tb.name}: spec row tag on unchecked measurement {name!r} "
                "(a tag without limits grades nothing)"
            )
    out = []
    for entry in entries:
        tagged = dict(entry)
        limits = limits_of(tb.checks.get(entry["name"]) or {})
        if limits is not None:
            tagged["limits"] = limits
        if entry["name"] in spec_rows:
            tagged["spec_row"] = spec_rows[entry["name"]]
        out.append(tagged)
    return out


def _resolve_grid(tb: Testbench, rate: float | None, slice_rate: bool) -> ResolvedGrid:
    """The bench's grid -- the same :func:`corners.resolve_grid` the corner
    runner and the Spot campaigns resolve -- or its ``rate`` slice, passed
    to the resolver as a singleton rate override."""
    if slice_rate and rate not in tb.rates_mbps:
        raise EnvelopeError(f"{tb.name}: {rate!r} is not one of its declared rates")
    return resolve_grid(tb, rates_mbps=[rate] if slice_rate else None)


def grid_points(tb: Testbench, rate: float | None = None, *, slice_rate: bool = False) -> list[PvtPoint]:
    """The bench's mandated grid in harness order -- the same points
    ``sim/run_corners.py`` runs for the bench's Markdown records. With
    ``slice_rate`` only the ``rate`` slice (every process corner,
    temperature and supply at that bit rate) is returned."""
    return list(_resolve_grid(tb, rate, slice_rate).points)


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
    rows = list(itertools.product(*axes.values()))
    return {name: [row[i] for row in rows] for i, name in enumerate(axes)}


def _swept_axes(grid: ResolvedGrid, tb: Testbench) -> dict:
    """The envelope's own ``corners`` fields, on top of the process and
    temperature axes :func:`batch.build_mc_request` serializes from the same
    grid: its (supply, rate) and envelope sweep points as one zipped
    ``params`` axis (:func:`swept_params`) and the parameter that axis's
    temperature binds to."""
    return {
        "params": swept_params(grid, tb.envelope_sweeps),
        # The harness hands every deck `.param temp_c=<T>`; bind it to the
        # grid's temperature so an envelope deck carries the same parameter.
        "temperature_param": TEMP_PARAM,
    }


def _relative_to(path: Path, directory: Path) -> str:
    """A portable forward-slash relative path from ``directory`` to ``path``."""
    return os.path.relpath(path.resolve(), directory.resolve()).replace(os.sep, "/")


def render_envelope(
    tb: Testbench,
    body_path: Path,
    *,
    rate: float | None = None,
    slice_rate: bool = False,
    spec_rows: dict[str, str] | None = None,
) -> tuple[str, dict]:
    """Render the SPICE body and its request from one resolved grid and analysis."""
    if tb.dut is None:
        raise EnvelopeError(f"{tb.name}: an envelope request needs the manifest's 'dut'")
    per_rate = bool(tb.analyses_by_rate)
    if per_rate and not slice_rate:
        raise EnvelopeError(
            f"{tb.name}: this bench has per-rate transient windows; build one"
            " request per rate (rate=..., slice_rate=True)"
        )
    if slice_rate and not per_rate:
        raise EnvelopeError(f"{tb.name}: single-request bench; there is no rate slice to build")
    grid = _resolve_grid(tb, rate, slice_rate)
    analysis, window_overridden = _resolve_analysis(tb, rate if slice_rate else None)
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
    nominal = PvtPoint(
        corner=grid.corners[0],
        temp_c=grid.temperatures_c[0],
        vdd=grid.nominal_supply_v,
        rate_mbps=rates[0],
    )
    dut_rel = _relative_to(tb.dut, body_dir)
    netlist_rel = _relative_to(tb.netlist, body_dir)
    rate = nominal.rate_mbps if tb.analyses_by_rate else None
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
        f"* GENERATED by sim/run_envelope.py from {tb.experiment}/testbench/tb.json, do not edit",
        f"* grid: {grid.pvt_dimensions}" + grid_note,
        "* swept in the request JSON (corners.process / temperature_c / params) over this one",
        "* body; the .param lines below are the defaults each corner overrides with",
        f"* alterparam (nominal supply, {default_note}, first declared temperature).",
        f"* analysis  : {analysis[0]} {analysis[1]}"
        + (" (TRANSIENT_WINDOWS override of the manifest's window)" if window_overridden else ""),
        f"* DUT       : {dut_rel} ({tb.dut_provenance_class}, sha256 {tb.dut_sha256})",
        f"* testbench : {netlist_rel} (sha256 {tb.netlist_sha256})",
    ]
    lines += _param_lines(tb, nominal)
    options = _prepare_options(tb)
    lines += options.lines
    lines.append(f'.include "{dut_rel}"')
    lines.append(f'.include "{netlist_rel}"')
    lines += options.after_includes
    return "\n".join(lines) + "\n"


def build_request(
    tb: Testbench,
    grid: ResolvedGrid,
    body_name: str,
    *,
    analysis: tuple[str, str],
    spec_rows: dict[str, str] | None = None,
    timeout_s: int = TIMEOUT_S,
) -> dict:
    """The ``klt sim`` request for the resolved grid over ``body_name``, the
    body file beside the request. For a bench with per-rate analyses,
    :func:`render_envelope` supplies the grid and analysis for one declared rate.

    Built through :func:`batch.build_mc_request`'s deterministic branch, like
    the batch record leg's and the PEX requests (issue #536), so the engine,
    model configuration, process-corner and temperature serialization,
    options and batch capacity wait are the harness's one request layout
    rather than a parallel one kept in step by hand (issues #771, #775).
    The whole-grid envelope adds its own fields on top: the swept (supply,
    rate) axis and its temperature binding, no kept artifacts, the
    ``split`` job-ceiling check and the schematic netlist source -- in the
    key order the committed envelopes were written with.
    """
    _refuse_swept_params(tb, EnvelopeError)
    request = build_mc_request(
        PINNED_PDK,
        grid.corners,
        body_name,
        measurements=tag_measurements(translate_measurements(tb), tb, spec_rows),
        temperatures_c=grid.temperatures_c,
        analysis=analysis,
        ngspice_init=NGSPICE_INIT,
        backend="batch",
        timeout_s=timeout_s,
        param_file=MODELS_PARAM_FILE,
    )
    request["corners"].update(_swept_axes(grid, tb))
    # Artifacts name the collecting host's scratch directory; the committed
    # envelope stays free of it (debug a failing corner with a separate
    # keep_artifacts run).
    request["options"]["keep_artifacts"] = False
    request["batch"]["job_ceiling_check"] = "split"
    request["netlist_source"] = "schematic"
    return request


def report_points(report: dict, tb: Testbench) -> list[PointResult]:
    """``report``'s corner entries as harness results, in report order.

    Each corner's process, temperature and ``params`` echo map back onto the
    bench's :class:`PvtPoint` through the batch module's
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
    for entry in report.get("corners") or []:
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


def _report_grid(report: dict, tb: Testbench, expected: list[str]) -> tuple[list[str], list[PointResult]]:
    """Map one report onto exactly the grid its request declared."""
    problems: list[str] = []
    if report.get("status") != "pass":
        problems.append(f"klt sim status {report.get('status')!r}, not 'pass'")
    try:
        results = report_points(report, tb)
    except (EnvelopeError, KeyError, TypeError, ValueError) as exc:
        return problems + [f"a corner entry does not map onto the bench grid: {exc}"], []
    coverage = grid_coverage(expected, results)
    grid = [
        f"point {cid}: {n} report entries, expected exactly 1" for cid, n in coverage.mismatches
    ] + [f"unexpected point {cid}" for cid in sorted(set(coverage.unexpected))]
    if grid:
        return problems + grid, []
    ordered = list(coverage.ordered)
    problems += [
        f"corner {r.point.corner_id}: klt sim status not 'pass'"
        + (f" ({r.message})" if r.message else "")
        for r in ordered
        if r.status != "ok"
    ]
    return problems, ordered


def _parameter_slices(report: dict, tb: Testbench):
    """Verify each combination against its own full PVT grid, even if absent."""
    if not tb.envelope_sweeps:
        yield "", report
        return
    groups = {key: [] for key in itertools.product(*tb.envelope_sweeps.values())}
    for entry in report.get("corners") or []:
        params = entry.get("params") or {}
        key = tuple(params.get(name) for name in tb.envelope_sweeps)
        if not all(type(v) in (float, int) for v in key) or key not in groups:
            raise EnvelopeError(f"unexpected swept parameters at {entry.get('corner_id')}: {key}")
        groups[key].append(entry)
    for key, entries in groups.items():
        label = ", ".join(f"{name}={v}" for name, v in zip(tb.envelope_sweeps, key))
        yield f"{label}: ", {**report, "corners": entries}


def grid_problems(reports: list[tuple[float | None, dict]], tb: Testbench) -> list[str]:
    """Verify the complete bench, including checks that span rate slices.

    Each pair names the request's rate (None for an unsliced request) and
    its collected report. Check each report against its own grid before
    applying the bench checks to the union of the measured points.
    """
    expected = list(tb.rates_mbps) if tb.analyses_by_rate else [None]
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
            expected_ids = [p.corner_id for p in grid_points(tb, rate, slice_rate=rate is not None)]
            for label, subset in _parameter_slices(report, tb):
                errors, ordered = _report_grid(subset, tb, expected_ids)
                problems.extend(label + error for error in errors)
                points.extend(ordered)
        except EnvelopeError as exc:
            problems.append(str(exc))
    if problems:
        return problems
    verdict = evaluate_results(tb, points, expected_points=len(points))
    return [
        f"check {f['measurement']} {f['kind']}: observed {f['value']!r} at {f['at']} "
        f"(limit {f['limit']!r})"
        for f in verdict["failures"]
    ]
