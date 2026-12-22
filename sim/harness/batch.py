"""Batch backend: run a PVT grid through ``klt sim --backend batch``.

Dispatch workers must not hand-launch ``ngspice -b`` grids (see the host
rules), so the local ``runner.run_grid`` cannot produce a recorded PVT result
there. This module is the boundary that turns each ``PvtPoint`` into a
``klt sim`` request, submits it to the Spot batch fleet, and maps the returned
report back into the existing ``PointResult`` shape so ``report.py`` (and
``check_records.py``) work unchanged. It follows the sibling sky130-bandgap
``sim/bin/batch_sim.py`` boundary: one request per point, submit, collect,
assemble -- and **no local fallback**, ever.

Request construction reuses the same pieces ``runner.compose_deck`` uses (the
``.param`` block, the PDK design include, tolerances, the DUT and testbench
includes, the ``measure`` entries) -- literally the same code, via ``runner``'s
shared assembly helpers, so the two backends cannot drift into describing
different circuits (issue #308). ``klt sim`` wants a circuit *body*, so the
pieces that ``compose_deck`` puts in a full deck go into a generated body file
and the model library / process sections / temperature / analysis go into the
request fields.

Loud failure: every problem (klt missing, submit refused, unparseable report,
a point with no corner, several corners for one point, a corner that names
another process or temperature than the point requested or names none, a
missing measurement) becomes a non-``ok`` ``PointResult``; ``assemble``
additionally refuses a result list that does not cover the grid exactly once.
A record built from such results has status ``error`` -- never ``pass``.

A fleet capacity refusal started nothing, so ``run_point`` submits the point
again, up to ``CAPACITY_RESUBMITS`` times (issue #899). A point still refused
after that stops the leg. ``run_grid`` raises ``CapacityRefused`` before the leg
writes its record. A reclaimed Spot job gets one receipt-aware resume before
its point is recorded (issue #942), when the interruption report's corner is
confirmed as that point's own.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

from .corners import PvtPoint
from .pdk import GF180_NGSPICE_INIT, Pdk
from .runner import (
    DEFAULT_TIMEOUT_S,
    PointResult,
    PreparedDut,
    PreparedOptions,
    _dut_lines,
    _param_lines,
    _pdk_include_lines,
    _prepare_dut,
    _prepare_options,
    _rate_note,
    _run_grid_points,
    _testbench_include_lines,
)
from .testbench import Testbench

KLT = os.environ.get("KLT_BIN", "klt")
#: Seconds `klt sim` waits for fleet capacity per submit (host rule: every
#: batch `klt sim` passes --wait-for-capacity 600).
CAPACITY_WAIT_S = 600
#: Submits are cheap (they wait on the fleet, they do not simulate here); keep
#: the in-flight count modest anyway so a burst does not trip the vCPU budget.
MAX_IN_FLIGHT = 2
#: ``error.code`` of the ``klt sim`` exit-1 envelope that reports a fleet
#: capacity refusal (klt docs/cli/sim.md, "Capacity refusal and
#: ``batch_no_capacity``"): the launch started no instance and computed
#: nothing, so the request is safe to submit again. Matched on the code,
#: never on the message.
CAPACITY_REFUSAL_CODES = frozenset({"batch_no_capacity", "batch_concurrency_cap"})
#: Times one point is submitted again after a capacity refusal before its
#: leg stops (issue #899) -- the count ``klt sim`` itself defaults to for a
#: sharded request's capacity-retry passes. Every submit waits up to
#: ``CAPACITY_WAIT_S`` inside ``klt sim``, so the resubmits add at most
#: ``CAPACITY_RESUBMITS * CAPACITY_WAIT_S`` (30 minutes) to a refused point.
CAPACITY_RESUBMITS = 3
#: ``klt sim``'s verdict exit for a corner or measurement that failed its
#: limits with nothing errored; exit 4 is its errored / inconclusive verdict.
LIMIT_FAILED_EXIT = 3
INTERRUPTED_CODE = "batch_job_interrupted"

_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class BatchError(RuntimeError):
    """The grid cannot be expressed or assembled as a batch run."""


class CapacityRefused(BatchError):
    """The leg stopped on a fleet capacity refusal: a point was still
    refused after its resubmits, so the grid holds points that never ran
    and nothing may be recorded from it (issue #899)."""


class LegCapacity:
    """The capacity refusals the points of one leg share (issue #899).

    ``refused`` maps the corner id of each point whose submits ended on a
    capacity refusal to ``(error.code, resubmits made)``, in the order the
    points gave up. Its first entry stops the leg: from then on
    :func:`run_grid` submits no further point and :func:`run_point`
    resubmits none, so the leg ends with the submits already in flight.
    """

    def __init__(self) -> None:
        self.refused: dict[str, tuple[str, int]] = {}

    @property
    def stopped(self) -> bool:
        return bool(self.refused)


def _parse_analysis(tb: Testbench, analyses: tuple[str, ...]) -> tuple[str, str]:
    """Split one analysis list into the ``(kind, args)`` of a ``klt sim``
    request, refusing every length but exactly one line.

    The one parser for both the per-point request builder and the grid
    preflight (issue #504), so the ``--dry-run`` preview and the submission
    read the ``analyses`` / ``analyses_by_rate`` lines through the same rule.
    """
    if len(analyses) != 1:
        raise BatchError(
            f"{tb.name}: the batch backend supports exactly one analysis per "
            f"request (klt sim contract); this testbench declares {len(analyses)}"
        )
    parts = analyses[0].split(None, 1)
    return parts[0].lower(), parts[1] if len(parts) > 1 else ""


def _analysis(tb: Testbench, point: PvtPoint) -> tuple[str, str]:
    # Per-rate transient windows (issue #405) select through the point's own
    # rate, exactly as the local backend's compose_deck does.
    return _parse_analysis(tb, tb.analyses_for_rate(point.rate_mbps))


@dataclass(frozen=True)
class GridPreflight:
    """What :func:`_preflight` prepares once for a batch grid and every
    point's request then takes read-only: the grid's one measurements
    rendering (issue #610) and, keyed by the rate that selects it, the
    ``(kind, args)`` each distinct rate's analysis parsed to (issue #665).
    """

    measurements: tuple[dict, ...]
    analyses: Mapping[float | None, tuple[str, str]]


def _measurements(tb: Testbench, kind: str) -> list[dict]:
    """``tb``'s ``measure`` map as the ``klt sim`` measurements of a request
    whose analysis is of ``kind`` (issue #406).

    The bench's measurements in the three forms ``klt sim`` can evaluate,
    from the translator the whole-grid envelopes and the PEX generator share
    (:func:`klt_envelope.translate_measurements`): raw ``.meas`` cards, then
    ``.meas ... PARAM='...'`` cards over raw-card results -- the
    UI-normalised ``trise_ui_*``/``tfall_ui_*``/``dj_ui_*`` formulas, which
    a control-block ``expr`` cannot read a ``.meas`` result to evaluate --
    then dependency-ordered ``expr`` entries. Each entry then takes the
    ``limits`` of its ``checks`` entry (:func:`klt_envelope.tag_measurements`,
    no ``spec_row`` tags: those grade an envelope), so ``klt sim`` reports a
    completed limit failure as exit 3 beside a ``fail`` report, which
    :func:`run_point` keeps as a graded point. The grid-level spread checks
    are not per-corner limits and stay with the harness.

    The batch-only shape guards run first -- a ``klt sim`` measurement
    name, a one-line expression -- then the translator's own refusals
    (unknown, cyclic or unreadable dependencies) fail request generation as
    the ``BatchError`` its ``EnvelopeError`` is. ``kind`` is the one the
    caller selected for this request, so the cards and the request's
    ``analysis`` agree; the translator itself is imported here rather than
    at module level because it imports ``BatchError`` and
    ``build_mc_request`` from this module.
    """
    from .klt_envelope import tag_measurements, translate_measurements

    for name, expr in tb.measure.items():
        if not _NAME_RE.match(name):
            raise BatchError(f"measurement name {name!r} is not a valid klt sim name")
        if "\n" in expr:
            raise BatchError(f"measurement {name!r}: expression must be one line")
    return tag_measurements(translate_measurements(tb, kind=kind), tb)


def _preflight(tb: Testbench, points: list[PvtPoint]) -> GridPreflight:
    """Refuse a grid that cannot be expressed as batch requests before any
    request is built or submitted: the default ``analyses`` and every
    per-rate window the grid will run (issue #405) must each be exactly one
    line (the ``klt sim`` one-analysis-per-request contract), all of them
    must agree on their kind -- one measurements rendering is shared across
    the grid -- and every measurement must be expressible. The ``--dry-run``
    preview and the submission both run this one check (issue #504), so an
    operator catches an invalid grid before attempting a fleet run.

    Returns what every request of the grid then takes instead of deriving
    it again per point: the one measurements rendering, validated for the
    kind every analysis agreed on (issue #610), and the ``(kind, args)``
    each distinct rate's analysis parsed to, keyed by that rate (issue
    #665). A point's analysis is selected by its rate alone, so the rates
    come from the grid in first-seen order, rateless points included, and
    are parsed once each however many temperature, process and supply
    points repeat a rate (issue #584); an override the grid does not
    select is never read. The default is always parsed first, for
    validation, and a rate that selects the default's own lines -- a
    rateless point, an unmapped rate, an override with the same text --
    takes that parse rather than repeating it (issue #718).

    Built once per grid and never cached across grids, and read-only
    throughout, so the workers that share it cannot mutate it.
    """
    default = _parse_analysis(tb, tb.analyses)
    analyses: dict[float | None, tuple[str, str]] = {}
    for rate in dict.fromkeys(p.rate_mbps for p in points):
        lines = tb.analyses_for_rate(rate)
        analyses[rate] = default if lines == tb.analyses else _parse_analysis(tb, lines)
    kinds = {default[0]}
    kinds.update(parsed[0] for parsed in analyses.values())
    if len(kinds) > 1:
        raise BatchError(
            f"{tb.name}: a batch grid must run one analysis kind across all its "
            f"points (one measurements rendering serves the whole grid); got "
            f"{sorted(kinds)}"
        )
    (kind,) = kinds
    return GridPreflight(tuple(_measurements(tb, kind)), MappingProxyType(analyses))


def compose_body(
    tb: Testbench,
    pdk: Pdk,
    point: PvtPoint,
    pdk_version: str | None = None,
    options: PreparedOptions | None = None,
    dut: PreparedDut | None = None,
) -> str:
    """Circuit body for one point: the pieces of ``compose_deck`` that are not
    request fields (no ``.lib``, ``.temp``, ``.control`` or ``.end``).

    Every shared directive comes from ``runner``'s assembly helpers, so this
    body and the local backend's full deck cannot drift into describing
    different circuits (issue #308). What stays here is only what is specific
    to the batch body: its own header comment, and the absence of the deck
    banners and blank lines a request body has no use for.

    ``pdk_version`` is the grid's reading of ``pdk.version`` for the ``pdk=``
    annotation, as ``runner.compose_deck`` takes it (issue #675); ``None``
    reads the current one here. ``dut`` is the grid's preparation of the DUT
    comment and include (``runner._prepare_dut``, issue #710), likewise;
    ``None`` renders them here.
    """
    if pdk_version is None:
        pdk_version = pdk.version
    if options is None:
        options = _prepare_options(tb)
    dut_lines = _dut_lines(tb) if dut is None else dut.lines
    lines = [
        f"* {tb.name} @ {point.corner_id} -- GENERATED by sim/harness (batch), do not edit",
        f"* temp={point.temp_c} C  vdd={point.vdd} V  rate={_rate_note(point)}  pdk={pdk.variant}@{pdk_version}",
    ]
    lines += _param_lines(tb, point)
    lines += _pdk_include_lines(pdk)
    lines += options.lines
    lines += dut_lines
    lines += _testbench_include_lines(tb)
    lines += options.after_includes
    return "\n".join(lines) + "\n"


def build_request(
    tb: Testbench,
    pdk: Pdk,
    point: PvtPoint,
    netlist_name: str,
    timeout_s: int = DEFAULT_TIMEOUT_S,
    stage_model_inputs: bool = False,
    measurements: tuple[dict, ...] | None = None,
    analysis: tuple[str, str] | None = None,
) -> dict:
    """The ``klt sim`` request document for one PVT point.

    A single PVT point expressed as the degenerate ``build_mc_request``: one
    process corner, no ``monte_carlo`` block, the batch backend. Both paths
    share the one builder so the per-point and Monte Carlo request documents
    cannot drift apart; the point's ``GF180_NGSPICE_INIT`` rides along as
    ``options.ngspice_init`` exactly as a Monte Carlo request's own lines do.

    ``measurements`` and ``analysis`` are the grid preflight's preparation
    for the grid this point belongs to (:func:`_preflight`): the one
    measurements rendering, which already validated every entry for the one
    analysis kind that grid runs -- this point's kind too, since the
    preflight refused any other -- and this point's rate's parsed ``(kind,
    args)``, a per-rate transient window included. A grid hands them to
    every point so both are derived once per grid (issues #610, #665). A
    standalone request leaves them ``None`` and renders and parses its own.

    ``stage_model_inputs`` adds ``options.stage_model_inputs: true`` so the
    submitter's ``models.lib`` and its full ``.include``/``.lib`` closure
    ship with the job and the fleet executes the client's own models
    (klt docs/cli/sim.md, "Staging the request's model inputs") instead of
    the fleet image's PDK tree. The worker uses its image models by default.
    """
    kind, args = _analysis(tb, point) if analysis is None else analysis
    return build_mc_request(
        pdk, [point.corner], netlist_name,
        measurements=_measurements(tb, kind) if measurements is None else measurements,
        temp_c=point.temp_c,
        analysis=(kind, args), ngspice_init=GF180_NGSPICE_INIT,
        backend="batch", timeout_s=timeout_s, stage_model_inputs=stage_model_inputs,
    )


def _pdk_relative(pdk: Pdk, path: str | Path) -> str:
    target = Path(path)
    try:
        return target.relative_to(pdk.path).as_posix()
    except ValueError:
        return target.as_posix()


def build_mc_request(
    pdk: Pdk,
    corners,
    netlist_name: str,
    *,
    measurements: Iterable[dict],
    temp_c: float | None = None,
    temperatures_c: Iterable[float] | None = None,
    n: int | None = None,
    seed: int | None = None,
    vary: str = "mismatch",
    seed_mode: str = "sequential",
    seed_scope: str = "point",
    analysis: tuple[str, str] = ("op", ""),
    ngspice_init: tuple[str, ...] = (),
    backend: str = "batch",
    timeout_s: int = DEFAULT_TIMEOUT_S,
    stage_model_inputs: bool = False,
    param_file: str | Path | None = None,
    max_units_per_job: int | None = None,
) -> dict:
    """A ``klt sim`` request for a Monte Carlo (or, with ``n=None``, a plain
    multi-corner deterministic) run of an already-written circuit body.

    The one request builder for all ``klt sim`` request callers: the yield
    campaign (``sim/cml-driver-mismatch/run_yield.py``) and
    ``sim/pex/gen_requests.py`` call it directly, ``build_request`` calls
    it for one PVT point, and the whole-grid envelope writer
    (``klt_envelope.build_request``) calls it for a bench's resolved grid,
    so a change to the engine, common options, process-corner serialization
    or batch capacity wait reaches every caller.
    Pass either ``temp_c`` (one temperature) or ``temperatures_c`` (a
    non-empty sequence of temperatures for a multi-temperature sweep).
    ``param_file`` adds ``models.param_file`` (relativized against ``pdk.path``
    when inside it, like ``models.lib``) for callers such as ``klt pex`` whose
    bodies cannot carry a second ``.include``. ``max_units_per_job`` adds
    ``batch.max_units_per_job`` on batch requests to split wide sweeps under
    the fleet job ceiling. ``monte_carlo`` is omitted when ``n`` is None. With
    ``seed_mode`` ``sequential`` sample ``k`` (0-based) runs ``.options
    seed=<seed>+k``, so a campaign documented as ``base + draw_index`` is
    reproducible draw-for-draw. ``backend`` is ``batch`` except for a
    single-unit run (one corner, n=1), which host rules allow locally.
    ``measurements`` may be any iterable of ``klt sim`` measurement entries;
    the request carries its own list copy, so a grid can share one
    rendering across all its requests.
    ``ngspice_init`` lines become the request's ``options.ngspice_init`` (a
    ``.spiceinit`` in the unit's directory), the reproducible way to select a
    compatibility mode such as ``set ngbehavior=hsa`` instead of relying on a
    host ``~/.spiceinit``. ``stage_model_inputs`` adds
    ``options.stage_model_inputs: true`` on batch requests only (see
    ``build_request``); a local single-unit run already executes this host's
    own models, so staging it would be meaningless.
    """
    if (temp_c is None) == (temperatures_c is None):
        raise ValueError("pass exactly one of temp_c or temperatures_c")
    if temperatures_c is not None:
        if isinstance(temperatures_c, (str, bytes)):
            raise TypeError("temperatures_c must be an iterable of floats, not str/bytes")
        temps = [float(t) for t in temperatures_c]
        if not temps:
            raise ValueError("temperatures_c must not be empty")
    else:
        temps = [temp_c]
    if max_units_per_job is not None and (
        isinstance(max_units_per_job, bool)
        or not isinstance(max_units_per_job, int)
        or max_units_per_job < 1
    ):
        raise ValueError(
            f"max_units_per_job must be a positive integer, got {max_units_per_job!r}"
        )
    kind, args = analysis
    models = {"pdk": pdk.variant, "lib": _pdk_relative(pdk, pdk.model_lib)}
    if param_file is not None:
        if not str(param_file).strip():
            raise ValueError("param_file must not be empty")
        models["param_file"] = _pdk_relative(pdk, param_file)
    options = {"timeout_s": timeout_s, "keep_artifacts": True}
    if ngspice_init:
        options["ngspice_init"] = list(ngspice_init)
    if stage_model_inputs and backend == "batch":
        options["stage_model_inputs"] = True
    request = {
        "netlist": netlist_name,
        "engine": "ngspice",
        "backend": backend,
        "models": models,
        "corners": {
            "process": [{"name": c.name, "sections": list(c.sections)} for c in corners],
            "temperature_c": temps,
        },
        "analysis": {"kind": kind, "args": args},
        "measurements": list(measurements),
        "options": options,
    }
    if n is not None:
        request["monte_carlo"] = {
            "n": n,
            "seed": seed,
            "vary": vary,
            "seed_mode": seed_mode,
            "seed_scope": seed_scope,
        }
    if backend == "batch":
        batch_cfg = {"capacity_wait_s": CAPACITY_WAIT_S}
        if max_units_per_job is not None:
            batch_cfg["max_units_per_job"] = max_units_per_job
        request["batch"] = batch_cfg
    return request


def _body_name(point: PvtPoint) -> str:
    """The basename of ``point``'s circuit body file: the one spelling of it,
    so a request's ``netlist`` names the file the submission writes and the
    preview shows the same name (issue #690)."""
    return f"{point.corner_id}.body.spice"


def _point_request(
    tb: Testbench,
    pdk: Pdk,
    point: PvtPoint,
    timeout_s: int = DEFAULT_TIMEOUT_S,
    stage_model_inputs: bool = False,
    measurements: tuple[dict, ...] | None = None,
    analysis: tuple[str, str] | None = None,
) -> str:
    """``point``'s ``klt sim`` request document, serialized as the request
    file and the preview print it (issue #690).

    The one rendering behind :func:`write_point_files` and
    :func:`dry_run_text`: the ``netlist`` is :func:`_body_name`'s basename
    and the document is :func:`build_request`'s, handed the per-point options
    and the grid preflight's preparation when the caller has one -- ``None``
    has ``build_request`` derive them, as a standalone request does. A change
    to the body filename or the serialization therefore reaches the operator's
    preview and the submitted file together. Composes no body and writes
    nothing, so the preview stays independent of both. Callers that name
    their own body file call :func:`build_request` directly.
    """
    request = build_request(
        tb, pdk, point, _body_name(point), timeout_s=timeout_s,
        stage_model_inputs=stage_model_inputs, measurements=measurements, analysis=analysis,
    )
    return json.dumps(request, indent=2)


def write_point_files(
    tb: Testbench,
    pdk: Pdk,
    point: PvtPoint,
    workdir: Path,
    timeout_s: int = DEFAULT_TIMEOUT_S,
    stage_model_inputs: bool = False,
    measurements: tuple[dict, ...] | None = None,
    analysis: tuple[str, str] | None = None,
    pdk_version: str | None = None,
    options: PreparedOptions | None = None,
    dut: PreparedDut | None = None,
) -> Path:
    """Write the body and request for ``point`` under ``workdir``; return the request path.

    ``measurements`` and ``analysis`` are the grid preflight's preparation
    for ``point``'s grid, passed through to :func:`build_request`; ``None``
    derives them here. ``pdk_version`` is the grid's reading of
    ``pdk.version`` for the body's ``pdk=`` annotation and ``dut`` the
    grid's preparation of its DUT comment and include, both passed through
    to :func:`compose_body` (issues #675, #710); ``None`` derives each
    here. The body goes to :func:`_body_name`'s file, the one the request's
    ``netlist`` names (issue #690).
    """
    workdir.mkdir(parents=True, exist_ok=True)
    (workdir / _body_name(point)).write_text(
        compose_body(tb, pdk, point, pdk_version, options=options, dut=dut)
    )
    path = workdir / f"{point.corner_id}.request.json"
    path.write_text(
        _point_request(
            tb, pdk, point, timeout_s, stage_model_inputs, measurements, analysis
        )
        + "\n"
    )
    return path


def dry_run_text(
    tb: Testbench,
    pdk: Pdk,
    points: list[PvtPoint],
    timeout_s: int = DEFAULT_TIMEOUT_S,
    stage_model_inputs: bool = False,
) -> str:
    """Printable requests for every point; submits nothing.

    Runs the same grid preflight as :func:`run_grid` first, so the preview
    refuses exactly the grids a submission would refuse (issue #504), and
    like it hands every request the preflight's one measurements rendering
    (issue #610) and its own rate's parsed analysis (issue #665). Each
    point's document is the one :func:`write_point_files` renders (issue
    #690), under a ``# point <corner id>`` heading; no body is composed and
    nothing is written.
    """
    prepared = _preflight(tb, points)
    chunks = []
    for point in points:
        chunks.append(
            f"# point {point.corner_id}\n"
            + _point_request(
                tb, pdk, point, timeout_s, stage_model_inputs,
                prepared.measurements, prepared.analyses[point.rate_mbps],
            )
        )
    return "\n".join(chunks) + "\n"


def _failed(point: PvtPoint, status: str, message: str, seconds: float = 0.0, log: str = "") -> PointResult:
    return PointResult(
        point=point, status=status, seconds=seconds, log=log, message=message, backend="batch"
    )


def models_staged_from_report(report: dict) -> bool | None:
    """The worker-reported model-staging state of a ``klt sim`` report.

    Read from ``environment.remote.worker_environment.pdk.models_staged``
    (klt ``docs/cli/sim.md``, worker receipt fields): ``True`` = the worker ran
    the submitted model closure, ``False`` = its own image PDK. Anything else
    -- an older receipt, a missing or non-boolean field, an unavailable worker
    environment -- is ``None`` (unknown), never a guess.
    """
    remote = ((report or {}).get("environment") or {}).get("remote") or {}
    worker_env = remote.get("worker_environment")
    pdk = worker_env.get("pdk") if isinstance(worker_env, dict) else None
    staged = pdk.get("models_staged") if isinstance(pdk, dict) else None
    return staged if isinstance(staged, bool) else None


def engine_version_from_report(report: dict) -> str:
    """The raw ngspice version string one ``klt sim`` report states:
    ``environment.engine_version``, or ``""`` when the report has no
    environment, a null one, or no (or a null) version field. Render it
    through :func:`engine_from_versions`."""
    return str((report.get("environment") or {}).get("engine_version") or "")


def job_id_from_report(report: dict) -> str:
    """The fleet job id one ``klt sim`` report's worker receipt names:
    ``environment.remote.job_id``, or ``""`` when the report has no
    environment, no (or a null) ``remote`` receipt, or no (or a null) id.
    The one reader of the receipt's layout; batch PVT (:func:`_parse_report`)
    makes an empty id a point error."""
    remote = (report.get("environment") or {}).get("remote") or {}
    return str(remote.get("job_id") or "")


def _identity_value(value):
    """One identity value as it is compared and quoted: a real number as a
    float, so an integer echo of a requested ``27.0`` is that value and reads
    like it. Anything else -- a boolean included -- comes back as it is, and
    so is no number of degrees, volts or Mbps."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return value


def _identity_text(values: dict) -> str:
    return ", ".join(f"{name}={value!r}" for name, value in values.items())


def _identity_problem(point: PvtPoint, corner: dict) -> str:
    """Why ``corner`` cannot be taken as ``point``'s own result, or ``""``
    when the receipt confirms it (issue #819).

    ``klt sim`` echoes the request's process corner name and temperature on
    every report corner, as the structured ``process`` and ``temperature_c``
    fields. Both are compared with the point in their native units -- the
    name as a string, the temperature as a number of degrees C -- rather
    than through a formatted corner id:

    - an echo that differs is an ``identity mismatch``, quoting what the
      point requested and what the report returned;
    - a field the corner leaves out or states as null, with no other echo
      differing, is ``identity unverified``, naming the fields left out.

    Either way the caller records the point as an error, so a point counts
    as covered only when its receipt names it.

    Supply and rate are different. A per-point request writes them into the
    SPICE body (``runner._param_lines``), where ``klt sim`` cannot see them,
    so its receipt echoes neither and they cannot be checked here. They are
    compared only when the corner does echo them, under the ``params`` names
    the whole-grid requests sweep (``klt_envelope.SUPPLY_PARAM`` and
    ``RATE_PARAM``, imported here because that module imports this one); a
    rateless point is not the point of a receipt that echoes a rate.
    """
    from .klt_envelope import RATE_PARAM, SUPPLY_PARAM

    requested = {"process": point.corner.name, "temperature_c": _identity_value(point.temp_c)}
    returned = {name: _identity_value(corner.get(name)) for name in requested}
    params = corner.get("params")
    for name, value in ((SUPPLY_PARAM, point.vdd), (RATE_PARAM, point.rate_mbps)):
        echo = params.get(name) if isinstance(params, dict) else None
        if echo is not None:
            requested[name], returned[name] = _identity_value(value), _identity_value(echo)
    absent = [name for name, echo in returned.items() if echo is None]
    differs = any(
        echo is not None and (type(echo) is not type(requested[name]) or echo != requested[name])
        for name, echo in returned.items()
    )
    if differs:
        return (
            f"identity mismatch: requested {_identity_text(requested)}; "
            f"report returned {_identity_text(returned)}"
        )
    if absent:
        return (
            f"identity unverified: report corner names no {', '.join(absent)} "
            f"(requested {_identity_text(requested)})"
        )
    return ""


def _parse_report(point: PvtPoint, tb: Testbench, report: dict, log_name: str) -> PointResult:
    """``report``'s one corner as ``point``'s result.

    The corner's measurements are taken only when its identity is confirmed
    (:func:`_identity_problem`, issue #819). Otherwise the requested point
    stays in the grid as an ``error`` whose message names the problem after
    the corner's own diagnosis, with no measurements: values that belong to
    another corner, or that no receipt field ties to this one, are never
    recorded under the requested point. The job id, engine version, staging
    state and log name the receipt gives are kept, so the job that answered
    can still be traced.
    """
    corners = report.get("corners")
    if not isinstance(corners, list):
        return _failed(point, "error", "klt sim report has no corners list")
    if len(corners) != 1:
        kind = "missing" if not corners else "duplicate"
        return _failed(
            point, "error", f"{kind} point: expected exactly 1 corner, report has {len(corners)}"
        )
    corner = corners[0]
    job_id = job_id_from_report(report)
    engine = engine_version_from_report(report)
    models_staged = models_staged_from_report(report)
    values, missing = corner_coverage(corner, tb.measure)
    seconds = float(corner.get("runtime_s") or 0.0)
    status = "ok"
    message = ""
    if corner.get("status") in ("error", "inconclusive") or report.get("status") == "error":
        status = "error"
    if missing:
        status = "failed" if status == "ok" else status
    if status != "ok":
        message = diagnostic_summary(corner) or f"klt sim corner status {corner.get('status')!r}"
    identity = _identity_problem(point, corner)
    if identity:
        status, values, missing = "error", {}, []
        message = (message + "; " if message else "") + identity
    if job_id == "":
        status, message = "error", (message + "; " if message else "") + "report names no batch job_id"
    result = PointResult(
        point=point,
        status=status,
        measurements=values,
        missing=missing,
        seconds=seconds,
        log=log_name,
        message=message,
        backend="batch",
        job_id=job_id,
        engine_version=engine,
        models_staged=models_staged,
    )
    return result


def _exec_klt(
    request_path: Path, out_dir: Path, *, klt: str | None = None, resume: bool = False
) -> tuple[subprocess.CompletedProcess, str]:
    """Submit one ``klt sim`` request file to the batch fleet; return
    ``(proc, transcript)``.

    The one place the ``klt sim`` command line lives, so every submit
    carries the host-mandated ``--wait-for-capacity`` and renders the same
    ``$ cmd`` / ``exit=`` / ``--- stdout ---`` / ``--- stderr ---``
    transcript. ``FileNotFoundError`` (no ``klt`` on PATH) propagates;
    parsing ``proc.stdout`` is left to the caller, which maps a missing klt
    and a run that printed no JSON to its own failure contract.
    """
    klt = klt or KLT
    cmd = [
        klt, "sim", str(request_path), "--backend", "batch",
        "--wait-for-capacity", str(CAPACITY_WAIT_S), "--format", "json", "-o", str(out_dir),
    ]
    if resume:
        cmd.append("--resume")
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    transcript = (
        f"$ {' '.join(cmd)}\nexit={proc.returncode}\n--- stdout ---\n{proc.stdout}\n"
        f"--- stderr ---\n{proc.stderr}\n"
    )
    return proc, transcript


def _stderr_error(stderr: str) -> tuple[str, str] | None:
    """``(code, message)`` of the standalone klt error envelope stderr ends
    with, or ``None`` when it ends with none. ``code`` is ``""`` unless klt
    classified the fault with a nonempty string ``error.code``."""
    stderr = stderr.rstrip()
    if not stderr.endswith("}"):
        return None
    decoder = json.JSONDecoder()
    parsed_to = 0
    for line in re.finditer(r"^[ \t]*(\{|\[)", stderr, re.MULTILINE):
        start = line.start(1)
        if start < parsed_to:
            continue
        try:
            obj, parsed_to = decoder.raw_decode(stderr, start)
        except json.JSONDecodeError as exc:
            # A value inside a truncated document is still part of that document.
            parsed_to = exc.pos
            continue
        except (ValueError, RecursionError):
            # The document exceeded the decoder's integer or nesting limit.
            continue
        if parsed_to != len(stderr) or not isinstance(obj, dict):
            continue
        error = obj.get("error")
        message = error.get("message") if isinstance(error, dict) else None
        if isinstance(message, str) and message.strip():
            code = error.get("code")
            return (code.strip() if isinstance(code, str) else "", message.strip())
    return None


def _capacity_refusal(proc: subprocess.CompletedProcess) -> str:
    """The ``error.code`` of the fleet capacity refusal a ``klt sim`` run
    ended in, or ``""`` for any other outcome: stdout is empty, as it is
    whenever klt wrote no report, and the error envelope on stderr carries
    one of :data:`CAPACITY_REFUSAL_CODES`. A stderr line that only mentions
    capacity is not a refusal."""
    if proc.stdout.strip():
        return ""
    error = _stderr_error(proc.stderr)
    return error[0] if error is not None and error[0] in CAPACITY_REFUSAL_CODES else ""


def _resubmit_count(count: int) -> str:
    return f"{count} resubmit" + ("" if count == 1 else "s")


def _job_interrupted(point: PvtPoint, report: dict) -> bool:
    """Whether ``report`` says ``point``'s own job was reclaimed: its single
    corner carries the :data:`INTERRUPTED_CODE` diagnostic and the receipt
    confirms that corner as ``point`` (:func:`_identity_problem`).

    An interruption reported for another corner, or for one the receipt does
    not name, is no ground to resume ``point``: the report stays the identity
    error :func:`_parse_report` makes of it, under the job that answered.
    """
    corners = report.get("corners")
    if not isinstance(corners, list) or len(corners) != 1:
        return False
    corner = corners[0]
    return any(
        isinstance(diagnostic, dict) and diagnostic.get("code") == INTERRUPTED_CODE
        for diagnostic in corner.get("diagnostics") or []
    ) and not _identity_problem(point, corner)


def _no_json_message(proc: subprocess.CompletedProcess) -> str:
    """The diagnosis for a ``klt sim`` run that printed no JSON report: the
    exit status and the reason klt gave on stderr -- a JSON error envelope's
    ``error.message`` (where a ``batch backend failed: ...`` fault lands),
    prefixed ``[error.code]`` when klt classified the fault (issue #807),
    else the last stderr line, else ``no output`` when klt said nothing."""
    error = _stderr_error(proc.stderr)
    if error is None:
        reason = (proc.stderr.strip().splitlines() or ["no output"])[-1]
    else:
        code, message = error
        reason = f"[{code}] {message}" if code else message
    return f"klt sim exit {proc.returncode}, no JSON report: {reason}"


def run_point(
    tb: Testbench,
    pdk: Pdk,
    point: PvtPoint,
    workdir: Path,
    timeout_s: int = DEFAULT_TIMEOUT_S,
    log_dir: Path | None = None,
    klt: str | None = None,
    stage_model_inputs: bool = False,
    measurements: tuple[dict, ...] | None = None,
    analysis: tuple[str, str] | None = None,
    pdk_version: str | None = None,
    options: PreparedOptions | None = None,
    dut: PreparedDut | None = None,
    leg: LegCapacity | None = None,
) -> PointResult:
    """Submit one point to the batch fleet. Never raises for a sim failure and
    never runs ngspice locally.

    ``measurements`` and ``analysis`` are the grid preflight's preparation
    for ``point``'s grid, passed through to :func:`build_request`; ``None``
    derives them here. ``pdk_version`` is the grid's reading of
    ``pdk.version`` for the body's ``pdk=`` annotation and ``dut`` the
    grid's preparation of its DUT comment and include (issues #675, #710);
    ``None`` derives each here. The result's ``dut_sha256`` is the digest
    the body cited, whatever the point's outcome.

    A nonzero exit beside a complete report is an error, with one exception
    (issue #406): exit :data:`LIMIT_FAILED_EXIT` beside a ``fail`` report is
    ``klt sim``'s completed limit verdict -- every measurement answered and
    one violated its ``limits`` -- so the point stays ``ok`` and
    ``report.build_record`` grades the harness's own checks over its values
    into a ``fail`` record. A report that is incomplete or errored keeps
    the non-``ok`` status :func:`_parse_report` gave it under that exit too.

    A submit the fleet refuses for capacity (:func:`_capacity_refusal`) is
    made again, up to :data:`CAPACITY_RESUBMITS` times (issue #899): each is
    a fresh ``klt sim`` run of the same request, with its own capacity wait
    and its own job id. A reclaimed job gets one ``--resume`` on its original
    request and output directory, so klt can recover or replace that job.
    The resume is spent only on an interruption whose report corner the
    receipt confirms as this point (:func:`_job_interrupted`); one that
    names another corner, or none, ends the point on that submit as its
    identity error. The log keeps every attempt. A point still refused when
    its submits end
    is an ``error`` with no measurements. ``leg`` is the state the points of one grid share:
    such a point is entered in it, and a point of a leg that has already
    stopped is not resubmitted again.
    """
    if dut is None:
        dut = _prepare_dut(tb)
    klt = klt or KLT
    log_dir = workdir if log_dir is None else log_dir
    log_dir.mkdir(parents=True, exist_ok=True)
    request_path = write_point_files(
        tb, pdk, point, workdir, timeout_s, stage_model_inputs=stage_model_inputs,
        measurements=measurements, analysis=analysis, pdk_version=pdk_version, options=options,
        dut=dut,
    )
    out_dir = workdir / f"{point.corner_id}.out"
    log_name = f"{point.corner_id}.log"
    log_text = ""
    resubmits = 0
    resume = False
    resume_used = False
    try:
        while True:
            proc, transcript = _exec_klt(request_path, out_dir, klt=klt, resume=resume)
            log_text += transcript
            (log_dir / log_name).write_text(log_text)
            refusal = _capacity_refusal(proc)
            try:
                report = json.loads(proc.stdout)
            except ValueError:
                report = None
            interrupted = (
                proc.returncode == 4
                and isinstance(report, dict)
                and _job_interrupted(point, report)
            )
            if leg is not None and leg.stopped:
                break
            if interrupted and not resume_used:
                resume = resume_used = True
                log_text += f"=== resume after [{INTERRUPTED_CODE}] ===\n"
            elif refusal and resubmits < CAPACITY_RESUBMITS:
                resume = False
                resubmits += 1
                log_text += (
                    f"=== resubmit {resubmits} of {CAPACITY_RESUBMITS} after capacity "
                    f"refusal [{refusal}] ===\n"
                )
            else:
                break
    except FileNotFoundError:
        result = _failed(
            point,
            "error",
            f"{klt!r} not found on PATH; batch backend needs klt (no local fallback)",
        )
    else:
        if not isinstance(report, dict):
            message = _no_json_message(proc)
            if refusal:
                message += f"; still refused after {_resubmit_count(resubmits)}"
                if resubmits < CAPACITY_RESUBMITS:
                    message += " (no more: the leg had stopped on a capacity refusal)"
                if leg is not None:
                    leg.refused[point.corner_id] = (refusal, resubmits)
            result = _failed(point, "error", message, log=log_name)
        else:
            result = _parse_report(point, tb, report, log_name)
            if interrupted:
                result.status = "error"
                if INTERRUPTED_CODE not in result.message:
                    result.message = f"[{INTERRUPTED_CODE}] {result.message}"
            limit_verdict = proc.returncode == LIMIT_FAILED_EXIT and report.get("status") == "fail"
            if proc.returncode != 0 and result.status == "ok" and not limit_verdict:
                result.status = "error"
                result.message = f"klt sim exit {proc.returncode} despite a complete report"
    result.dut_sha256 = dut.sha256
    return result


def corner_values(corner: dict) -> dict[str, float]:
    """Numeric measurement values of one ``klt sim`` report corner entry.

    The one numeric decoder: a measurement whose ``value`` is null, a
    boolean or absent is not a value. :func:`corner_coverage` builds on it
    for the two PVT corner readers.
    """
    out: dict[str, float] = {}
    for m in corner.get("measurements") or []:
        value = m.get("value")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            out[m.get("name")] = float(value)
    return out


@dataclass(frozen=True)
class GridCoverage:
    """What :func:`grid_coverage` found in one returned grid. Each caller
    renders ``mismatches`` and ``unexpected`` into its own diagnostics;
    ``ordered`` is empty unless both are.
    """

    mismatches: tuple[tuple[str, int], ...]
    """``(corner id, entries)`` per expected point that came back other than
    exactly once, in grid order."""

    unexpected: tuple[str, ...]
    """The corner id of each returned entry the grid never declared, one per
    entry, in arrival order."""

    ordered: tuple[PointResult, ...]
    """The results in grid order."""


def grid_coverage(expected: list[str], results: list[PointResult]) -> GridCoverage:
    """Check ``results`` covers ``expected`` exactly once and restore grid order.

    The one exact-once rule for every returned PVT grid (issue #786): batch
    PVT's :func:`assemble` and the signoff envelope's ``_report_grid`` both
    count returned corner ids here, so a coverage defect cannot pass one
    evidence path and fail the other. Each keeps its own diagnostics and
    status handling over :class:`GridCoverage`.
    """
    got = [r.point.corner_id for r in results]
    counts = Counter(got)
    known = set(expected)
    mismatches = tuple((cid, counts[cid]) for cid in expected if counts[cid] != 1)
    unexpected = tuple(cid for cid in got if cid not in known)
    if mismatches or unexpected:
        return GridCoverage(mismatches, unexpected, ())
    by_id = dict(zip(got, results))
    return GridCoverage((), (), tuple(by_id[cid] for cid in expected))


def corner_coverage(corner: dict, expected: Iterable[str]) -> tuple[dict[str, float], list[str]]:
    """``corner``'s numeric measurements and the ``expected`` names it did not
    answer: ``(values, missing)``.

    The one measurement-coverage rule behind both ``klt sim`` corner
    readers -- batch PVT (:func:`_parse_report`) and the item 5 envelope
    verifier (``klt_envelope.report_points``) -- so the two cannot disagree
    on which of the bench's measurements a corner left out (issue #782).
    ``values`` is :func:`corner_values`' decoding; ``missing`` lists the
    expected names it did not produce, in the caller's order -- a null,
    boolean or absent value counts the same as an unreported measurement.
    What a missing measurement does to the point's status stays with each
    reader.
    """
    values = corner_values(corner)
    missing = [name for name in expected if name not in values]
    return values, missing


def diagnostic_summary(corner: dict) -> str:
    """The first three diagnostics of one ``klt sim`` report corner entry,
    joined with ``"; "``: each its ``message``, or its ``code`` when the
    message is empty or absent. ``""`` when the entry carries none.

    The one diagnostic formatter for both corner readers (issue #782). How
    the text is used stays with each: batch PVT reads it only for a point
    that is not ``ok`` and falls back to the corner's status when it is
    empty (:func:`_parse_report`); the envelope mapper keeps it on every
    point, for ``klt_envelope.grid_problems`` to quote in a failing
    corner's problem.
    """
    return "; ".join(
        str(d.get("message") or d.get("code")) for d in (corner.get("diagnostics") or [])[:3]
    )


def assemble(points: list[PvtPoint], results: list[PointResult]) -> list[PointResult]:
    """Check ``results`` covers ``points`` exactly once, in grid order.

    Raises ``BatchError`` on a missing, duplicate or unexpected point -- a
    grid that is not fully accounted for must never become a record.
    """
    coverage = grid_coverage([p.corner_id for p in points], results)
    problems = [
        f"missing point {cid}" if n == 0 else f"duplicate point {cid} (x{n})"
        for cid, n in coverage.mismatches
    ]
    problems += [f"unexpected point {cid}" for cid in coverage.unexpected]
    if problems:
        raise BatchError("batch grid not fully accounted for: " + "; ".join(problems))
    return list(coverage.ordered)


def run_grid(
    tb: Testbench,
    pdk: Pdk,
    points: list[PvtPoint],
    workdir: Path,
    jobs: int = MAX_IN_FLIGHT,
    timeout_s: int = DEFAULT_TIMEOUT_S,
    on_result=None,
    log_dir: Path | None = None,
    klt: str | None = None,
    stage_model_inputs: bool = False,
) -> list[PointResult]:
    """Submit every point; results come back in grid order.

    The preflight's one measurements rendering and its parsed analysis for
    each rate go to every point's request, so both are derived once per
    grid (issues #610, #665). The body writers share the grid's prepared
    options, PDK version and DUT comment and include -- the DUT is read and
    hashed once here, before any point's worker starts (issue #710).

    A point still refused for fleet capacity after its resubmits stops the
    leg (issue #899): no point is submitted after it, a point in flight is
    not resubmitted again, and once those submits return this raises
    :class:`CapacityRefused`, naming each refused point's code and how many
    points were and were not measured. No result list comes back, so no
    record can be built from a leg whose points never ran. ``on_result``
    fires only for the points that were submitted.
    """
    prepared = _preflight(tb, points)
    options = _prepare_options(tb) if points else None
    dut = _prepare_dut(tb) if points else None
    pdk_version = pdk.version if points else None
    jobs = max(1, min(jobs, MAX_IN_FLIGHT))
    leg = LegCapacity()
    unsubmitted: set[str] = set()

    def run_one(point: PvtPoint) -> PointResult:
        if leg.stopped:
            unsubmitted.add(point.corner_id)
            return _failed(
                point, "error", "not submitted: the leg had stopped on a capacity refusal"
            )
        return run_point(
            tb, pdk, point, workdir, timeout_s, log_dir, klt,
            stage_model_inputs=stage_model_inputs, measurements=prepared.measurements,
            analysis=prepared.analyses[point.rate_mbps], pdk_version=pdk_version, options=options,
            dut=dut, leg=leg,
        )

    def report_submitted(result: PointResult) -> None:
        if result.point.corner_id not in unsubmitted:
            on_result(result)

    results = _run_grid_points(
        points,
        run_one,
        jobs=jobs,
        on_result=None if on_result is None else report_submitted,
    )
    if leg.stopped:
        measured = sum(r.status == "ok" for r in results)
        unmeasured = len(points) - measured
        refused = "; ".join(
            f"{corner_id} [{code}] after {_resubmit_count(count)}"
            for corner_id, (code, count) in leg.refused.items()
        )
        raise CapacityRefused(
            f"batch leg stopped on a fleet capacity refusal: {refused} "
            f"(limit {CAPACITY_RESUBMITS}, each submit waiting up to {CAPACITY_WAIT_S} s "
            f"for capacity). {measured} of {len(points)} points measured, "
            f"{unmeasured} not measured ({len(leg.refused)} refused for capacity, "
            f"{unmeasured - len(leg.refused) - len(unsubmitted)} failed otherwise, "
            f"{len(unsubmitted)} never submitted)"
        )
    return assemble(points, results)


def engine_from_versions(versions) -> str:
    """Render raw ngspice version strings for the record: drop empty strings,
    deduplicate, sort lexicographically, prefix digit-only strings with
    ``ngspice-``, and join with a comma and a space. The one rule behind
    :func:`engine_summary`."""
    rendered = sorted(set(versions) - {""})
    return ", ".join(f"ngspice-{v}" if v.isdigit() else v for v in rendered) or "unreported (batch)"


def engine_summary(results: list[PointResult]) -> str:
    """The ngspice version(s) the batch runner reported, for the record."""
    return engine_from_versions(r.engine_version for r in results)
