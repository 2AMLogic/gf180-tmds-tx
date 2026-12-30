"""Batch backend: run a PVT grid through ``klt sim --backend batch``.

Dispatch workers must not hand-launch ``ngspice -b`` grids (see the host
rules), so the local ``runner.run_grid`` cannot produce a recorded PVT result
there. This module is the boundary that turns a grid of ``PvtPoint`` into
``klt sim`` requests, submits them to the Spot batch fleet, and maps the
returned reports back into the existing ``PointResult`` shape so ``report.py``
(and ``check_records.py``) work unchanged -- and **no local fallback**, ever.

Request construction reuses the same pieces ``runner.compose_deck`` uses (the
``.param`` block, the PDK design include, tolerances, the DUT and testbench
includes, the ``measure`` entries) -- literally the same code, via ``runner``'s
shared assembly helpers, so the two backends cannot drift into describing
different circuits (issue #308). ``klt sim`` wants a circuit *body*, so the
pieces that ``compose_deck`` puts in a full deck go into a generated body file
and the model library / process sections / temperature / analysis go into the
request fields.

A record leg is one swept request per analysis the grid runs (issue #910):
``run_swept`` composes one circuit body per analysis and submits each as one
``klt sim`` request whose ``corners`` block sweeps process x temperature x
(supply, rate) over it -- the shape the signoff envelopes and the PEX
generator already use -- so a 90-point leg is a few split fleet jobs instead
of 90 launches, klt's own capacity retries and resume cover the shards, and
every receipt echoes the supply and rate it ran. This replaced the earlier
one-request-per-point form once an extracted-DUT leg had recorded through it
(``sim/tmds-final-mux-eye/records/20261227-222348-5b5d448.md``, zero delta
against the per-point leg beside it). The record is built from the returned
corners: the grid exactly once (``assemble``), a completed limit failure kept
as a measured point, one log per corner, a job id per corner read from where
klt kept its artifacts, and nothing recorded from a leg with a point that
never ran.

Loud failure: every problem (klt missing, submit refused, unparseable report,
a report that does not map onto the grid exactly once, a corner whose echo
names no point, a missing measurement) ends the leg with a ``BatchError``
before any result leaves ``run_swept``, or makes that corner a non-``ok``
``PointResult``. A record built from such results has status ``error`` --
never ``pass``.

A fleet capacity refusal started nothing, so a refused request is submitted
again, up to ``CAPACITY_RESUBMITS`` times (issue #899); one still refused
after that raises ``CapacityRefused`` before the leg writes its record. A
report whose corners never ran on the fleet gets one ``--resume`` when klt
kept state to resume from (issue #942); corners still unrun after it raise
``LegIncomplete``. Neither leaves a record to build.
"""

from __future__ import annotations

import itertools
import json
import os
import re
import subprocess
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

from .corners import CORNERS, Corner, PvtPoint
from .pdk import GF180_NGSPICE_INIT, Pdk
from .runner import (
    DEFAULT_TIMEOUT_S,
    PointResult,
    PreparedDut,
    PreparedOptions,
    _param_lines,
    _pdk_include_lines,
    _prepare_dut,
    _prepare_options,
    _rate_note,
    _testbench_include_lines,
)
from .testbench import Testbench

KLT = os.environ.get("KLT_BIN", "klt")
#: Seconds `klt sim` waits for fleet capacity per submit (host rule: every
#: batch `klt sim` passes --wait-for-capacity 600).
CAPACITY_WAIT_S = 600
#: Default bound on the fleet jobs klt keeps in flight for one leg's request
#: (``-j`` overrides it): a burst of split shards trips the fleet's shared
#: vCPU budget, so the count stays modest.
MAX_IN_FLIGHT = 2
#: ``error.code`` of the ``klt sim`` exit-1 envelope that reports a fleet
#: capacity refusal (klt docs/cli/sim.md, "Capacity refusal and
#: ``batch_no_capacity``"): the launch started no instance and computed
#: nothing, so the request is safe to submit again. Matched on the code,
#: never on the message.
CAPACITY_REFUSAL_CODES = frozenset({"batch_no_capacity", "batch_concurrency_cap"})
#: Times one request is submitted again after a capacity refusal before its
#: leg stops (issue #899) -- the count ``klt sim`` itself defaults to for a
#: sharded request's capacity-retry passes. Every submit waits up to
#: ``CAPACITY_WAIT_S`` inside ``klt sim``, so the resubmits add at most
#: ``CAPACITY_RESUBMITS * CAPACITY_WAIT_S`` (30 minutes) to a refused request.
CAPACITY_RESUBMITS = 3
#: The ``batch_job_interrupted`` diagnostic: a corner's shard job was
#: reclaimed by Spot. One of :data:`UNRUN_CODES`.
INTERRUPTED_CODE = "batch_job_interrupted"
#: ``klt sim`` corner diagnostics that say a unit never ran on the fleet:
#: its shard job was lost (a capacity refusal after klt's own retry passes
#: included), never launched, failed, was killed at the whole-job ceiling,
#: polled out, or was reclaimed by Spot (klt docs/cli/sim.md, "Lost and
#: interrupted shards are resumable too"). Matched on the code, never on the
#: message. A corner carrying one has no measurement, so a swept leg that
#: ends with any of them has points it did not measure.
UNRUN_CODES = frozenset({
    "lost_shard",
    "batch_launch_credentials",
    "batch_job_failed",
    "batch_job_timeout",
    "batch_poll_timeout",
    INTERRUPTED_CODE,
})
#: The stem of the one swept request's files when a leg has one request;
#: several (a bench with per-rate windows) take ``swept-1``, ``swept-2`` ...
SWEPT_STEM = "swept"

_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class BatchError(RuntimeError):
    """The grid cannot be expressed or assembled as a batch run."""


class CapacityRefused(BatchError):
    """The leg stopped on a fleet capacity refusal: a request was still
    refused after its resubmits, so the grid holds points that never ran
    and nothing may be recorded from it (issue #899)."""


class LegIncomplete(BatchError):
    """The leg ended with points that never ran on the fleet (issue #910):
    klt's own capacity retry passes and the leg's one resume did not
    bring every unit back, so the grid holds points that never ran and
    nothing may be recorded from it."""


def _parse_analysis(tb: Testbench, analyses: tuple[str, ...]) -> tuple[str, str]:
    """Split one analysis list into the ``(kind, args)`` of a ``klt sim``
    request, refusing every length but exactly one line.

    The one parser for both the swept request builder and the grid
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
    request of the grid then takes read-only: the grid's one measurements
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
    completed limit failure as a ``fail`` corner that :func:`swept_results`
    keeps as a graded point. The grid-level spread checks are not per-corner
    limits and stay with the harness.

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
    it again per request: the one measurements rendering, validated for the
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
    header: list[str] | None = None,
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
    ``None`` prepares it here, as ``compose_deck`` does. ``header`` replaces
    the two comment lines the body opens with -- the swept body
    (:func:`compose_swept_body`) says over its own header what its ``.param``
    defaults are, and everything after the header is composed here for both
    bodies alike.
    """
    if pdk_version is None:
        pdk_version = pdk.version
    if options is None:
        options = _prepare_options(tb)
    if dut is None:
        dut = _prepare_dut(tb)
    lines = list(header) if header is not None else [
        f"* {tb.name} @ {point.corner_id} -- GENERATED by sim/harness (batch), do not edit",
        f"* temp={point.temp_c} C  vdd={point.vdd} V  rate={_rate_note(point)}  pdk={pdk.variant}@{pdk_version}",
    ]
    lines += _param_lines(tb, point)
    lines += _pdk_include_lines(pdk)
    lines += options.lines
    lines += dut.lines
    lines += _testbench_include_lines(tb)
    lines += options.after_includes
    return "\n".join(lines) + "\n"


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
    ``sim/pex/gen_requests.py`` call it directly, ``build_swept_request``
    calls it for a record leg's grid, and the whole-grid envelope writer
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
    :func:`build_swept_request`); a local single-unit run already executes
    this host's own models, so staging it would be meaningless.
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
    The one reader of the receipt's layout; batch PVT
    (:func:`job_ids_from_report`, for :func:`swept_results`) makes an empty
    id a point error."""
    remote = (report.get("environment") or {}).get("remote") or {}
    return str(remote.get("job_id") or "")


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
    readers -- batch PVT (:func:`swept_results`) and the item 5 envelope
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
    the text is used stays with each: batch PVT reads it only for a corner
    that is not ``ok`` and falls back to the corner's status when it is
    empty (:func:`swept_results`); the envelope mapper keeps it on every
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


# ---- The swept leg (issue #910) ---------------------------------------------
#
# One ``klt sim`` request per analysis the grid runs, over one circuit body.
# The request is ``build_mc_request``'s deterministic branch over the grid's
# own axes with the envelope's swept (supply, rate) axis and temperature
# binding on top, carrying the PDK, ``ngspice_init``, timeout and staging
# option every batch request of this module takes. What a single receipt per
# point would have made explicit, the report gives back: every corner echoes
# the process, temperature, supply and rate it ran, and its artifacts path
# names the job that ran it.


@dataclass(frozen=True)
class SweptAxes:
    """The axes one swept request expands to a grid's points exactly, each in
    the grid's first-seen order: its process corners, temperatures, and the
    (supply, rate) pairs zipped as one ``corners.params`` axis -- ``rates_mbps``
    is ``None`` for a grid with no rate axis."""

    corners: tuple[Corner, ...]
    temperatures_c: tuple[float, ...]
    supplies: tuple[float, ...]
    rates_mbps: tuple[float, ...] | None


def swept_axes(points: list[PvtPoint]) -> SweptAxes:
    """The :class:`SweptAxes` a swept request over ``points`` sweeps.

    ``klt sim`` expands ``corners.process`` x ``temperature_c`` x ``params``,
    so the grid has to be that product: the distinct corners, temperatures
    and (supply, rate) pairs are taken in first-seen order -- the harness's
    own grid order, supply outer and rate inner -- and the product they stand
    for is checked against the points before anything is built. A grid that
    is not a full product (a corner run at one supply only, a duplicated
    point, rateless points beside rated ones) cannot be expressed as one
    request and is refused here, by the ``--dry-run`` preview and the
    submission alike. A subset that is itself a product (``--corners res_ff
    res_ss``, a rate or temperature slice) passes unchanged.
    """
    corners = tuple(dict.fromkeys(p.corner for p in points))
    temperatures = tuple(dict.fromkeys(p.temp_c for p in points))
    pairs = tuple(dict.fromkeys((p.vdd, p.rate_mbps) for p in points))
    rates = {rate for _, rate in pairs}
    if None in rates and len(rates) > 1:
        raise BatchError(
            "a swept request sweeps one rate axis; the grid mixes rateless and "
            "rated points"
        )
    supplies = tuple(vdd for vdd, _ in pairs)
    rates_mbps = None if pairs[0][1] is None else tuple(rate for _, rate in pairs)
    product = set(itertools.product(corners, temperatures, supplies, rates_mbps or (None,)))
    have = {(p.corner, p.temp_c, p.vdd, p.rate_mbps) for p in points}
    if product != have or len(have) != len(points):
        raise BatchError(
            "a swept request needs a full process x temperature x (supply, rate) "
            f"grid; {len(points)} points do not form one ({len(product)} points in "
            "the product of the grid's own axes)"
        )
    return SweptAxes(corners, temperatures, supplies, rates_mbps)


def _analysis_groups(
    points: list[PvtPoint], analyses: Mapping[float | None, tuple[str, str]]
) -> list[tuple[tuple[str, str], list[PvtPoint]]]:
    """``points`` grouped by the parsed analysis the preflight selected for
    each, in the first-seen order of the analyses: one swept request runs
    one analysis line, so a bench with per-rate windows (issue #405) takes
    one request per distinct window -- rates that declare the same line
    share a request."""
    groups: dict[tuple[str, str], list[PvtPoint]] = {}
    for point in points:
        groups.setdefault(analyses[point.rate_mbps], []).append(point)
    return list(groups.items())


def _swept_stem(index: int, count: int) -> str:
    """The file stem of the ``index``-th (1-based) of the leg's ``count``
    swept requests: ``swept`` when the leg has one, ``swept-<index>`` otherwise."""
    return SWEPT_STEM if count == 1 else f"{SWEPT_STEM}-{index}"


def compose_swept_body(
    tb: Testbench,
    pdk: Pdk,
    points: list[PvtPoint],
    pdk_version: str | None = None,
    options: PreparedOptions | None = None,
    dut: PreparedDut | None = None,
) -> str:
    """The one circuit body a swept request sweeps ``points`` over.

    :func:`compose_body` at a nominal point -- the grid's first corner and
    temperature, its nominal supply when the grid has one and its first rate
    -- under a header that says so: the ``.param`` block holds the defaults
    every corner overrides with ``alterparam`` (``corners.params`` and
    ``corners.temperature_param`` in the request), and everything after it
    is composed by :func:`compose_body` from the same shared helpers the
    local deck's composer uses, so the two backends cannot describe
    different circuits. A bench with no ``dut`` composes here as it does
    there: nothing to include, nothing to refuse. ``pdk_version`` is the
    leg's one reading of ``pdk.version`` for the header's ``pdk=``
    annotation, as ``compose_body`` takes it; ``None`` reads the current one
    here, once, for the header and the body alike.
    """
    if pdk_version is None:
        pdk_version = pdk.version
    axes = swept_axes(points)
    nominal_vdd = next(
        (vdd for vdd in axes.supplies if vdd == round(tb.nominal_supply_v, 6)),
        axes.supplies[0],
    )
    nominal = PvtPoint(
        corner=axes.corners[0],
        temp_c=axes.temperatures_c[0],
        vdd=nominal_vdd,
        rate_mbps=axes.rates_mbps[0] if axes.rates_mbps is not None else None,
    )
    header = [
        f"* {tb.name} -- swept over {len(points)} corners -- GENERATED by sim/harness (batch), do not edit",
        f"* temp={nominal.temp_c} C  vdd={nominal.vdd} V  rate={_rate_note(nominal)}  "
        f"pdk={pdk.variant}@{pdk_version}: the defaults",
        "* swept in the request JSON (corners.process / temperature_c / params) over this one",
        "* body; the .param lines below are the defaults each corner overrides with alterparam.",
    ]
    return compose_body(tb, pdk, nominal, pdk_version, options=options, dut=dut, header=header)


def build_swept_request(
    tb: Testbench,
    pdk: Pdk,
    points: list[PvtPoint],
    body_name: str,
    *,
    timeout_s: int = DEFAULT_TIMEOUT_S,
    stage_model_inputs: bool = False,
    measurements: tuple[dict, ...] | None = None,
    analysis: tuple[str, str] | None = None,
    max_concurrent_jobs: int | None = None,
) -> dict:
    """The ``klt sim`` request document that sweeps ``points`` over the body
    file ``body_name`` (resolved by ``klt sim`` beside the request).

    :func:`build_mc_request`'s deterministic branch over :func:`swept_axes`,
    with the PDK, ``ngspice_init``, per-unit timeout and staging option the
    Monte Carlo and PEX requests carry, extended the way the envelope writer
    extends it: the zipped (supply, rate) axis as ``corners.params`` and
    ``temperature_param`` binding the body's ``temp_c`` to the sweep, so
    every returned corner echoes all four of its conditions. A manifest that
    already defines one of those three parameters is refused: the sweep
    would override it on every corner and the body would say otherwise.

    ``measurements`` and ``analysis`` are the grid preflight's preparation
    for the grid this request's points come from; ``None`` derives them here
    from the first point, as a standalone request does. ``batch`` carries
    ``job_ceiling_check: "split"`` -- the fleet's whole-job ceiling against a
    300 s per-unit timeout fits 11 units, so klt itself splits a wide grid
    into balanced jobs of that size, each its own launch, and retries and
    resumes lost shards -- and ``max_concurrent_jobs`` bounds how many of
    those jobs are in flight at once when given.
    """
    from .klt_envelope import RATE_PARAM, SUPPLY_PARAM, TEMP_PARAM

    for name in (SUPPLY_PARAM, RATE_PARAM, TEMP_PARAM):
        if name in tb.params:
            raise BatchError(
                f"{tb.name}: manifest 'params' already defines the swept parameter {name!r}"
            )
    axes = swept_axes(points)
    kind, args = _analysis(tb, points[0]) if analysis is None else analysis
    request = build_mc_request(
        pdk, axes.corners, body_name,
        measurements=_measurements(tb, kind) if measurements is None else measurements,
        temperatures_c=axes.temperatures_c,
        analysis=(kind, args), ngspice_init=GF180_NGSPICE_INIT,
        backend="batch", timeout_s=timeout_s, stage_model_inputs=stage_model_inputs,
    )
    params = {SUPPLY_PARAM: list(axes.supplies)}
    if axes.rates_mbps is not None:
        params[RATE_PARAM] = list(axes.rates_mbps)
    request["corners"]["params"] = params
    request["corners"]["temperature_param"] = TEMP_PARAM
    request["batch"]["job_ceiling_check"] = "split"
    if max_concurrent_jobs is not None:
        request["batch"]["max_concurrent_jobs"] = max(1, max_concurrent_jobs)
    return request


def dry_run_swept_text(
    tb: Testbench,
    pdk: Pdk,
    points: list[PvtPoint],
    timeout_s: int = DEFAULT_TIMEOUT_S,
    stage_model_inputs: bool = False,
    max_concurrent_jobs: int | None = None,
) -> str:
    """Printable swept request(s) for the grid; submits nothing.

    Runs the same grid preflight as :func:`run_swept` and groups the grid
    the same way, so the preview refuses exactly the grids a submission
    would refuse -- an inexpressible grid, one that is not a full product --
    and prints, under a ``# request`` heading naming the units and the
    analysis, the one document :func:`run_swept` writes. No body is composed
    and nothing is written.
    """
    prepared = _preflight(tb, points)
    groups = _analysis_groups(points, prepared.analyses)
    chunks = []
    for index, (analysis, group) in enumerate(groups, 1):
        request = build_swept_request(
            tb, pdk, group, f"{_swept_stem(index, len(groups))}.body.spice",
            timeout_s=timeout_s, stage_model_inputs=stage_model_inputs,
            measurements=prepared.measurements, analysis=analysis,
            max_concurrent_jobs=max_concurrent_jobs,
        )
        chunks.append(
            f"# request {_swept_stem(index, len(groups))}: {len(group)} unit(s), "
            f"analysis {analysis[0]} {analysis[1]}\n" + json.dumps(request, indent=2)
        )
    return "\n".join(chunks) + "\n"


def fleet_receipts(report: dict) -> list[dict]:
    """The ``environment.remote`` receipt of each fleet job one ``klt sim``
    report names: the ``fleet[]`` entries of a split run -- ``klt sim`` leaves
    a ``null`` slot for a shard that never returned, skipped here -- or the
    one flat receipt of an unsplit run. ``[]`` when the report names none."""
    remote = (report.get("environment") or {}).get("remote") or {}
    fleet = remote.get("fleet")
    if isinstance(fleet, list):
        return [entry for entry in fleet if isinstance(entry, dict)]
    return [remote] if remote else []


def job_ids_from_report(report: dict) -> list[str]:
    """Every fleet job id one ``klt sim`` report names: the ``job_ids``
    roll-up a split run's receipt carries beside ``fleet[]``, else the one
    ``job_id`` of an unsplit run (:func:`job_id_from_report`); ``[]`` when it
    names none."""
    remote = (report.get("environment") or {}).get("remote") or {}
    rollup = remote.get("job_ids")
    if isinstance(rollup, list):
        return [str(job_id) for job_id in rollup if job_id]
    job_id = job_id_from_report(report)
    return [job_id] if job_id else []


def _job_of_corner(entry: dict, job_ids: Iterable[str]) -> str:
    """The fleet job that ran one report corner, read from where ``klt sim``
    kept its artifacts: a split run writes each job's units under
    ``<outdir>/<job_id>/``, so the corner's ``artifacts.log`` or ``deck``
    path names its job among the receipt's ``job_ids``. ``""`` when neither
    path names one of them (an unsplit run keeps the flat layout; the
    caller then uses the receipt's one job id or its roll-up)."""
    known = set(job_ids)
    artifacts = entry.get("artifacts")
    for key in ("log", "deck"):
        path = artifacts.get(key) if isinstance(artifacts, dict) else None
        if isinstance(path, str):
            segment = next((part for part in re.split(r"[\\/]", path) if part in known), "")
            if segment:
                return segment
    return ""


def _unrun_corners(report: dict) -> list[dict]:
    """The report corners that never ran on the fleet: one carrying any
    :data:`UNRUN_CODES` diagnostic."""
    return [
        corner
        for corner in report.get("corners") or []
        if isinstance(corner, dict)
        and any(
            isinstance(d, dict) and d.get("code") in UNRUN_CODES
            for d in corner.get("diagnostics") or []
        )
    ]


def _resumable(report: dict) -> bool:
    """Whether klt says it kept state to resume the run from:
    ``environment.remote.resumable`` is exactly ``True`` (an older client
    that writes no such field is not taken as resumable)."""
    remote = (report.get("environment") or {}).get("remote") or {}
    return remote.get("resumable") is True


def _unrun_summary(unrun: list[dict]) -> str:
    """``code: n corner(s) (a, b, c, ...)`` per diagnostic code, a corner
    counted under each of its unrun codes and named by its harness corner
    id where its echo gives one (klt's own id otherwise), at most three
    per code."""
    by_code: dict[str, list[str]] = {}
    for corner in unrun:
        codes = {
            d.get("code") for d in corner.get("diagnostics") or [] if isinstance(d, dict)
        } & UNRUN_CODES
        try:
            name = swept_point(corner).corner_id
        except BatchError:
            name = str(corner.get("corner_id"))
        for code in sorted(codes):
            by_code.setdefault(code, []).append(name)
    parts = []
    for code, ids in by_code.items():
        named = ", ".join(ids[:3]) + (", ..." if len(ids) > 3 else "")
        parts.append(f"{code}: {len(ids)} corner(s) ({named})")
    return "; ".join(parts)


def _submit_swept(
    request_path: Path, out_dir: Path, klt: str
) -> tuple[dict | None, list[tuple[str, subprocess.CompletedProcess]], str, int]:
    """Submit one swept request; return ``(report, attempts, refusal, resubmits)``.

    ``attempts`` is every ``klt sim`` run in order as ``(separator,
    process)``, the separator naming why that run was made ("" for the
    first) -- what the per-corner logs are written from. The fleet's own
    capacity wait runs inside each submit. A whole request that ``klt sim``
    exits ``1`` on with a capacity code (:func:`_capacity_refusal`) is
    submitted again, up to :data:`CAPACITY_RESUBMITS` times; ``refusal`` is
    the last code and ``resubmits`` how many were made. A report that came
    back with corners that never ran (:func:`_unrun_corners`) gets one
    ``--resume`` when klt kept state to resume from -- its own capacity
    retry passes have run by then -- the one receipt-aware resume of issue
    #942; the resume stays set on any later resubmit, so the shards already
    finished are harvested, not rerun. ``report`` is the last run's,
    complete or not, or ``None`` when it printed none; what either means for
    the leg is :func:`run_swept`'s to decide.
    """
    resubmits = 0
    resume = False
    separator = ""
    attempts: list[tuple[str, subprocess.CompletedProcess]] = []
    while True:
        proc, _transcript = _exec_klt(request_path, out_dir, klt=klt, resume=resume)
        attempts.append((separator, proc))
        separator = ""
        try:
            report = json.loads(proc.stdout)
        except ValueError:
            report = None
        refusal = _capacity_refusal(proc)
        if isinstance(report, dict):
            unrun = _unrun_corners(report)
            if not unrun or resume or not _resumable(report):
                break
            resume = True
            separator = f"=== resume after {len(unrun)} corner(s) that never ran ===\n"
        elif refusal and resubmits < CAPACITY_RESUBMITS:
            resubmits += 1
            separator = (
                f"=== resubmit {resubmits} of {CAPACITY_RESUBMITS} after capacity "
                f"refusal [{refusal}] ===\n"
            )
        else:
            break
    return (report if isinstance(report, dict) else None), attempts, refusal, resubmits


def swept_point(entry: dict) -> PvtPoint:
    """The :class:`PvtPoint` one report corner says it ran, read from the
    identity ``klt sim`` echoes on every corner of a swept request: the
    ``process`` name, ``temperature_c``, and ``params``' supply and (when
    the grid has a rate axis) rate. The one decoder of that identity, shared
    by :func:`swept_results` and the envelope verifier
    (``klt_envelope.report_points``). Coordinates must be JSON numbers: a
    string or boolean is not coerced. Refuses a corner whose echo cannot name
    a point -- an unknown process, a missing or non-numeric temperature or
    supply, or a non-numeric rate -- as :class:`BatchError`: a measurement
    tied to no condition is never recorded or graded under any point."""
    from .klt_envelope import RATE_PARAM, SUPPLY_PARAM

    name = str(entry.get("process") or "")
    params = entry.get("params") if isinstance(entry.get("params"), dict) else {}

    def number(value) -> bool:
        return isinstance(value, (int, float)) and not isinstance(value, bool)

    if name not in CORNERS:
        raise BatchError(
            f"report corner {entry.get('corner_id')!r}: unknown process corner {name!r}"
        )
    unnamed = [
        label
        for label, value in (
            ("temperature_c", entry.get("temperature_c")),
            (SUPPLY_PARAM, params.get(SUPPLY_PARAM)),
        )
        if not number(value)
    ]
    rate = params.get(RATE_PARAM)
    if rate is not None and not number(rate):
        unnamed.append(RATE_PARAM)
    if unnamed:
        raise BatchError(
            f"report corner {entry.get('corner_id')!r} names no {', '.join(unnamed)}"
        )
    return PvtPoint(
        corner=CORNERS[name],
        temp_c=float(entry["temperature_c"]),
        vdd=float(params[SUPPLY_PARAM]),
        rate_mbps=None if rate is None else float(rate),
    )


def _agreed(values: Iterable[bool | None]) -> bool | None:
    """The one state every known value in ``values`` agrees on, else ``None``."""
    known = {value for value in values if value is not None}
    return known.pop() if len(known) == 1 else None


def swept_results(report: dict, tb: Testbench) -> list[PointResult]:
    """``report``'s corner entries as harness results, in report order.

    The record path's rules over a multi-corner report. Each corner's point
    is the one its echo names (:func:`swept_point`); its measurements and
    the ones it left out come from the shared corner readers
    (:func:`corner_coverage`). A corner ``klt sim`` completed is ``ok`` when
    it answered every measurement -- a ``fail`` verdict included, since the
    record grades the harness's own checks over its values into a ``fail``
    record (issue #406) -- and ``failed`` when it did not; an ``error`` or
    ``inconclusive`` corner is ``error``. Only a corner's own status counts,
    never the report's aggregate, which one failed or errored corner
    anywhere sets.

    The job id is the shard job that ran the corner -- read from the
    corner's artifacts path (:func:`_job_of_corner`), which every completed
    split run carries -- and otherwise the receipt's job id(s) for every
    corner: a corner nothing attributes takes every job the receipt names,
    joined, rather than none. A receipt that names no job at all makes
    every corner an error. The engine version is the report's; the staging
    state is the one its own job's receipt reported, else the state every
    job agreed on, else unknown -- never a guess.
    """
    job_ids = job_ids_from_report(report)
    staging_by_job: dict[str, bool | None] = {}
    for receipt in fleet_receipts(report):
        job_id = receipt.get("job_id")
        if isinstance(job_id, str) and job_id:
            staging_by_job[job_id] = models_staged_from_report(
                {"environment": {"remote": receipt}}
            )
    agreed = _agreed(staging_by_job.values())
    engine = engine_version_from_report(report)
    results = []
    for entry in report.get("corners") or []:
        point = swept_point(entry)
        values, missing = corner_coverage(entry, tb.measure)
        status = "ok" if entry.get("status") in ("pass", "fail") else "error"
        if missing and status == "ok":
            status = "failed"
        message = ""
        if status != "ok":
            message = diagnostic_summary(entry) or f"klt sim corner status {entry.get('status')!r}"
        if not job_ids:
            status, values, missing = "error", {}, []
            message = (message + "; " if message else "") + "report names no batch job_id"
        own = _job_of_corner(entry, job_ids)
        results.append(
            PointResult(
                point=point,
                status=status,
                measurements=values,
                missing=missing,
                seconds=float(entry.get("runtime_s") or 0.0),
                log=f"{point.corner_id}.log",
                message=message,
                backend="batch",
                job_id=own or ", ".join(job_ids),
                engine_version=engine,
                models_staged=staging_by_job[own] if own in staging_by_job else agreed,
            )
        )
    return results


def _command_line(proc: subprocess.CompletedProcess) -> str:
    """The ``klt sim`` command line a completed process ran, as
    ``subprocess.run`` was given it (``proc.args``); ``""`` when the process
    object names none."""
    args = proc.args
    return " ".join(str(arg) for arg in args) if isinstance(args, (list, tuple)) else str(args or "")


def _write_swept_logs(
    results: list[PointResult],
    attempts: list[tuple[str, subprocess.CompletedProcess]],
    report: dict,
    log_dir: Path,
) -> None:
    """One log per corner under ``log_dir``, from the leg's ``attempts``.

    Each log is every submit's command line, exit status and stderr -- klt's
    own progress, job ids and capacity waits, with the separator saying why
    the request was submitted again -- and then, from the final report, the
    corner's own entry and the receipt's job ids. The request's full stdout
    report holds every corner; it stays in ``report.json`` under the output
    directory rather than being copied into each corner's log. The entry is
    found by the identity it echoes, which is how :func:`swept_results`
    matched it to its point.
    """
    entries = {swept_point(entry).corner_id: entry for entry in report.get("corners") or []}
    remote = (report.get("environment") or {}).get("remote") or {}
    fleet = {
        key: remote[key]
        for key in ("job_ids", "job_id", "unrun_units", "unlaunched_shards", "resumable", "shard_map")
        if key in remote
    }
    head = ""
    for separator, proc in attempts:
        head += (
            f"{separator}$ {_command_line(proc)}\nexit={proc.returncode}\n"
            f"--- stderr ---\n{proc.stderr}\n"
        )
    log_dir.mkdir(parents=True, exist_ok=True)
    for result in results:
        entry = entries.get(result.point.corner_id)
        body = json.dumps(entry, indent=2) if entry is not None else "(no report corner for this point)"
        (log_dir / result.log).write_text(
            f"{head}--- report corner ---\n{body}\n--- fleet ---\n{json.dumps(fleet, indent=2)}\n"
        )


def swept_request_count(tb: Testbench, points: list[PvtPoint]) -> int:
    """How many swept requests :func:`run_swept` submits for ``points``: one
    per distinct analysis the grid preflight selects (issue #405), so the
    ``--dry-run`` summary can say so without composing a request. Refuses
    the grids the preflight refuses."""
    return len(_analysis_groups(points, _preflight(tb, points).analyses))


def _write_no_report_log(
    attempts: list[tuple[str, subprocess.CompletedProcess]], log_dir: Path, stem: str
) -> None:
    """Keep every submit's transcript of a request that printed no report
    under ``log_dir`` as ``<stem>.no-report.log``: nothing is recorded from
    such a leg, so no corner log is written, and this is where what klt
    said stays. A stage directory of a recorded leg never holds it -- the
    evidence store takes ``*.log`` by corner id."""
    text = ""
    for separator, proc in attempts:
        text += (
            f"{separator}$ {_command_line(proc)}\nexit={proc.returncode}\n"
            f"--- stdout ---\n{proc.stdout}\n--- stderr ---\n{proc.stderr}\n"
        )
    log_dir.mkdir(parents=True, exist_ok=True)
    (log_dir / f"{stem}.no-report.log").write_text(text)


def run_swept(
    tb: Testbench,
    pdk: Pdk,
    points: list[PvtPoint],
    workdir: Path,
    *,
    jobs: int = MAX_IN_FLIGHT,
    timeout_s: int = DEFAULT_TIMEOUT_S,
    on_result=None,
    log_dir: Path | None = None,
    klt: str | None = None,
    stage_model_inputs: bool = False,
) -> list[PointResult]:
    """Submit the grid as swept request(s); results come back in grid order.

    The batch backend's one record leg (issue #910), beside the local
    backend's ``runner.run_grid``. The preflight prepares the one
    measurements rendering once; the grid's options, DUT preparation and PDK
    version are read once, before any body is composed (issues #675, #710);
    and the points are grouped by their analysis (:func:`_analysis_groups`):
    each group's body is composed once and its request submitted once
    (:func:`_submit_swept`), ``jobs`` bounding the shard jobs klt keeps in
    flight. Every returned corner becomes a result under the record path's
    rules (:func:`swept_results`) and gets its log written; then
    :func:`assemble` holds the whole grid to exactly once and ``on_result``
    fires per point, in grid order, once the leg is complete.

    Nothing is recorded from a leg that did not measure every point: a
    request still refused for capacity raises :class:`CapacityRefused`, one
    that printed no report for any other reason raises :class:`BatchError`
    with klt's diagnosis, and one whose final report still holds corners
    that never ran raises :class:`LegIncomplete` -- each before any result
    leaves this function, and each after the leg's logs are written, so the
    transcripts of what the fleet said stay in ``log_dir``.
    """
    if not points:
        return []
    klt = klt or KLT
    log_dir = workdir if log_dir is None else log_dir
    workdir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)
    prepared = _preflight(tb, points)
    options = _prepare_options(tb)
    dut = _prepare_dut(tb)
    pdk_version = pdk.version
    groups = _analysis_groups(points, prepared.analyses)
    results: list[PointResult] = []
    for index, (analysis, group) in enumerate(groups, 1):
        stem = _swept_stem(index, len(groups))
        (workdir / f"{stem}.body.spice").write_text(
            compose_swept_body(tb, pdk, group, pdk_version, options=options, dut=dut)
        )
        request = build_swept_request(
            tb, pdk, group, f"{stem}.body.spice", timeout_s=timeout_s,
            stage_model_inputs=stage_model_inputs, measurements=prepared.measurements,
            analysis=analysis, max_concurrent_jobs=jobs,
        )
        request_path = workdir / f"{stem}.request.json"
        request_path.write_text(json.dumps(request, indent=2) + "\n")
        out_dir = workdir / f"{stem}.out"
        try:
            report, attempts, refusal, resubmits = _submit_swept(request_path, out_dir, klt)
        except FileNotFoundError as exc:
            raise BatchError(
                f"{klt!r} not found on PATH; batch backend needs klt (no local fallback)"
            ) from exc
        group_results: list[PointResult] = []
        if report is not None:
            group_results = swept_results(report, tb)
            _write_swept_logs(group_results, attempts, report, log_dir)
            results += group_results
            unrun = _unrun_corners(report)
            if not unrun:
                continue
            resumed = any(separator.startswith("=== resume") for separator, _ in attempts)
            raise LegIncomplete(
                f"batch leg incomplete: {len(unrun)} of this request's {len(group)} unit(s) "
                f"never ran on the fleet ({_unrun_summary(unrun)}), so nothing may be "
                f"recorded from the leg. klt sim "
                f"{'resumed the request once and kept' if resumed else 'kept'} its shard map "
                f"under {out_dir}; submit the leg again when the fleet has capacity"
            )
        if refusal:
            _write_no_report_log(attempts, log_dir, stem)
            raise CapacityRefused(
                f"batch leg stopped on a fleet capacity refusal: the swept request "
                f"was still refused after {_resubmit_count(resubmits)} [{refusal}] "
                f"(limit {CAPACITY_RESUBMITS}, each submit waiting up to {CAPACITY_WAIT_S} s "
                f"for capacity). 0 of {len(points)} points measured, {len(points)} not measured "
                f"(1 request refused for capacity)"
            )
        _write_no_report_log(attempts, log_dir, stem)
        raise BatchError(_no_json_message(attempts[-1][1]))
    ordered = assemble(points, results)
    for result in ordered:
        result.dut_sha256 = dut.sha256
    if on_result is not None:
        for result in ordered:
            on_result(result)
    return ordered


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
