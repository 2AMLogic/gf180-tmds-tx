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
against the per-point leg beside it). Each report must cover its request's
points exactly once (``assemble``). The record keeps a completed limit failure
as a measured point, one log per corner and a job id per corner read from
where klt kept its artifacts. A leg with a point that never ran leaves no
record.

Loud failure: every problem (klt missing, submit refused, unparseable report,
a report that does not map onto the grid exactly once, a corner whose echo
names no point or names a parameter the request never swept, a missing
measurement) ends the leg with a ``BatchError``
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

import json
import os
import re
import shlex
import subprocess
from collections import defaultdict
from collections.abc import Container, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, fields, replace
from pathlib import Path
from types import MappingProxyType

from . import REPO_ROOT
from .artifact_manifest import sha256_of
from .corners import CORNERS, MAX_BASENAME_BYTES, Corner, PvtPoint
from .evidence_lint import _git
from .pdk import GF180_NGSPICE_INIT, Pdk
from .provenance import RepeatedKeyError, decode_json
from .request_inputs import (
    BatchError,
    _parse_analysis,
    # The record leg's measurements (issue #406) are the request builders'
    # one step as it stands: every ``measure`` entry held to the name and
    # one-line rules before translation, no node rewrites, no ``spec_row``
    # tags. Called as ``_measurements(tb, kind)``.
    request_measurements as _measurements,
)
from .runner import (
    DEFAULT_TIMEOUT_S,
    RATE_PARAM,
    SUPPLY_PARAM,
    SWEPT_PARAMS,
    TEMP_PARAM,
    PointResult,
    PreparedDut,
    PreparedOptions,
    _checked_manifest_params,
    _options_and_include_lines,
    _param_lines,
    _pdk_include_line,
    _prepare_dut,
    _prepare_options,
    _rate_note,
)
from .testbench import (
    DUT_ROLE,
    PDK_ROLE,
    DirectInclude,
    Testbench,
    digest_and_netlist,
    is_finite_number,
)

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


class CapacityRefused(BatchError):
    """The leg stopped on a fleet capacity refusal: a request was still
    refused after its resubmits, so the grid holds points that never ran
    and nothing may be recorded from it (issue #899)."""


class LegIncomplete(BatchError):
    """The leg ended with points that never ran on the fleet (issue #910):
    klt's own capacity retry passes and the leg's one resume did not
    bring every unit back, so the grid holds points that never ran and
    nothing may be recorded from it."""


@dataclass(frozen=True)
class GridPreflight:
    """What :func:`_preflight` prepares once for a batch grid and every
    request of the grid then takes read-only: the grid's one measurements
    rendering (issue #610) and, keyed by the rate that selects it, the
    ``(kind, args)`` each distinct rate's analysis parsed to (issue #665).
    """

    measurements: tuple[dict, ...]
    analyses: Mapping[float | None, tuple[str, str]]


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
            "vary": "mismatch",
            "seed_mode": "sequential",
            "seed_scope": "point",
        }
    if backend == "batch":
        batch_cfg = {"capacity_wait_s": CAPACITY_WAIT_S}
        if max_units_per_job is not None:
            batch_cfg["max_units_per_job"] = max_units_per_job
        request["batch"] = batch_cfg
    return request


def apply_schematic_signoff_settings(request: dict) -> None:
    """Configure a batch request in place for committed schematic signoff evidence."""
    # Kept artifacts would record the collecting host's scratch paths.
    request["options"]["keep_artifacts"] = False
    request["batch"]["job_ceiling_check"] = "split"
    request["netlist_source"] = "schematic"


def worker_pdk(receipt: dict) -> dict:
    """The ``worker_environment.pdk`` mapping of one job's receipt (klt
    ``docs/cli/sim.md``, worker receipt fields), or ``{}`` when the receipt
    has none: an older receipt, or a worker environment or PDK block that is
    absent, null or not a mapping. The one walk of that path, so the record
    and ``verify`` agree on which receipts say nothing about the worker's PDK.
    """
    worker_env = receipt.get("worker_environment")
    pdk = worker_env.get("pdk") if isinstance(worker_env, dict) else None
    return pdk if isinstance(pdk, dict) else {}


def _models_staged_from_receipt(receipt: dict) -> bool | None:
    """The worker-reported model-staging state of one job's receipt.

    Read from the receipt's ``worker_environment.pdk.models_staged``
    (:func:`worker_pdk`): ``True`` = the worker ran the submitted model
    closure, ``False`` = its own image PDK. Anything else -- an older receipt,
    a missing or non-boolean field, an unavailable worker environment -- is
    ``None`` (unknown), never a guess.
    """
    staged = worker_pdk(receipt).get("models_staged")
    return staged if isinstance(staged, bool) else None


def engine_version_from_report(report: dict) -> str:
    """The raw ngspice version string one ``klt sim`` report states:
    ``environment.engine_version``, or ``""`` when the report has no
    environment, a null one, or no (or a null) version field."""
    return str((report.get("environment") or {}).get("engine_version") or "")


def format_engine_version(version: str) -> str:
    """Prefix a bare version number and preserve any other reported text."""
    return f"ngspice-{version}" if version.isdigit() else version


def sim_command(klt: str, request_path: str | os.PathLike[str]) -> list[str]:
    """The common prefix of every batch ``klt sim`` command for one request:
    the one place the fleet flags live, shared by the automated submit
    (:func:`_exec_klt`) and, through :func:`printed_sim_command`, the
    commands the signoff writers print. Callers append their own report
    destination and scratch directory."""
    return [
        klt, "sim", str(request_path), "--backend", "batch",
        "--wait-for-capacity", str(CAPACITY_WAIT_S), "--format", "json",
    ]


def printed_sim_command(
    request_path: str | os.PathLike[str],
    report_path: str | os.PathLike[str],
    out_dir: str | os.PathLike[str],
) -> tuple[str, str]:
    """Shell text for the ``klt sim`` command a signoff writer prints for one
    request: :func:`sim_command`, then the report destination and scratch
    directory, as two strings so each writer wraps the line its own way.

    Every argument is quoted for a POSIX shell. A record id is a literal
    filename, and pasted unquoted a ``[``, ``*``, ``$`` or space in it is the
    shell's to rewrite: ``<id>[7]`` became the request and the report of the
    record whose id ends in ``7`` (issue #2063). An argument with nothing
    for a shell to read prints as it always did."""
    return (
        shlex.join(sim_command("klt", request_path)),
        shlex.join(["--report-out", str(report_path), "-o", str(out_dir)]),
    )


def printed_record_command(
    script: str, action: str, *names: str, options: Sequence[str] = ()
) -> str:
    """Print a shell-safe ``verify`` or ``derive`` command for the written records.

    Shell quoting alone leaves argparse free to consume names like ``--``
    and ``--help`` (#2214). Both readers join these names with Path, so
    ``./`` preserves the filename while keeping trailing options active.
    """
    paths = [f"./{name}" if name.startswith("-") else name for name in names]
    return shlex.join(["python3", script, action, *paths, *options])


def _exec_klt(
    request_path: Path, out_dir: Path, *, klt: str | None = None, resume: bool = False
) -> tuple[subprocess.CompletedProcess, str]:
    """Submit one ``klt sim`` request file to the batch fleet; return
    ``(proc, transcript)``.

    The command starts with :func:`sim_command`, so every submit carries
    the host-mandated ``--wait-for-capacity``. The transcript is this one
    submit as :func:`_attempt_transcript` writes it with both streams --
    ``$ cmd`` / ``exit=`` / ``--- stdout ---`` / ``--- stderr ---`` -- the
    text the leg's logs keep for the same process, so there is one
    rendering of a submit's command line (issue #2101).
    ``FileNotFoundError`` (no ``klt`` on PATH) propagates; parsing
    ``proc.stdout`` is left to the caller, which maps a missing klt and a
    run that printed no JSON to its own failure contract.
    """
    cmd = [*sim_command(klt or KLT, request_path), "-o", str(out_dir)]
    if resume:
        cmd.append("--resume")
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    return proc, _attempt_transcript([("", proc)], include_stdout=True)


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


def _no_json_message(proc: subprocess.CompletedProcess, error: tuple[str, str] | None) -> str:
    """The diagnosis for a ``klt sim`` run without a usable JSON report: the
    exit status and the repeated key on stdout, if any. Otherwise use the
    reason klt gave on stderr -- a JSON error envelope's
    ``error.message`` (where a ``batch backend failed: ...`` fault lands),
    prefixed ``[error.code]`` when klt classified the fault (issue #807),
    else the last stderr line, else ``no output`` when klt said nothing."""
    if error is None:
        reason = (proc.stderr.strip().splitlines() or ["no output"])[-1]
    else:
        code, message = error
        reason = f"[{code}] {message}" if code else message
    return f"klt sim exit {proc.returncode}, no JSON report: {reason}"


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


def grid_coverage(expected: Sequence[PvtPoint], results: list[PointResult]) -> GridCoverage:
    """Check ``results`` covers ``expected`` exactly once and restore grid order.

    Batch assembly and envelope verification both count by corner id because
    two results with the same id would share a log. The id rounds coordinates,
    so we raise ``BatchError`` if a unique match differs from the requested point.
    """
    buckets: dict[str, list[PointResult]] = {p.corner_id: [] for p in expected}
    unexpected: list[str] = []
    for result in results:
        cid = result.point.corner_id
        if cid in buckets:
            buckets[cid].append(result)
        else:
            unexpected.append(cid)
    mismatches = tuple(
        (p.corner_id, count)
        for p in expected
        if (count := len(buckets[p.corner_id])) != 1
    )
    if mismatches or unexpected:
        return GridCoverage(mismatches, tuple(unexpected), ())

    ordered = tuple(buckets[p.corner_id][0] for p in expected)
    for point, result in zip(expected, ordered):
        if result.point == point:
            continue
        differences = []
        for field in fields(PvtPoint):
            want = getattr(point, field.name)
            got = getattr(result.point, field.name)
            if got != want:
                differences.append(f"{field.name}: expected {want!r}, got {got!r}")
        raise BatchError(f"point {point.corner_id}: " + "; ".join(differences))
    return GridCoverage((), (), ordered)


def corner_coverage(corner: dict, expected: Iterable[str]) -> tuple[dict[str, float], list[str]]:
    """``corner``'s numeric measurements and the ``expected`` names it did not
    answer: ``(values, missing)``.

    The one measurement-coverage rule behind both ``klt sim`` corner
    readers -- batch PVT (:func:`swept_results`) and the item 5 envelope
    verifier (``klt_envelope.report_points``) -- so the two cannot disagree
    on which of the bench's measurements a corner left out (issue #782).
    This is the one numeric decoder, over the manifest loader's number rule
    (``testbench.is_finite_number``, issue #1937): a measurement whose
    ``value`` is null, a boolean, nonnumeric, absent, ``NaN``, infinite or
    an integer too large for a float is not a value, so a reading no check
    can compare is missing rather than present. ``values`` holds every
    numeric measurement as a float, expected or not, the last one winning a
    repeated name; ``missing`` lists the expected names not among them, in
    the caller's order.
    What a missing measurement does to the point's status stays with each
    reader.
    """
    values: dict[str, float] = {}
    for m in corner.get("measurements") or []:
        value = m.get("value")
        if is_finite_number(value):
            values[m.get("name")] = float(value)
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

    Raises ``BatchError`` on a missing, duplicate, unexpected or mismatched
    point. A grid that is not fully accounted for must never become a record.
    """
    coverage = grid_coverage(points, results)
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
    (supply, rate) pairs zipped as one ``corners.params`` axis -- every rate
    is ``None`` for a grid with no rate axis."""

    corners: tuple[Corner, ...]
    temperatures_c: tuple[float, ...]
    pairs: tuple[tuple[float, float | None], ...]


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
    if not points:
        raise BatchError("a swept request needs at least one point")
    corners = tuple(dict.fromkeys(p.corner for p in points))
    temperatures = tuple(dict.fromkeys(p.temp_c for p in points))
    pairs = tuple(dict.fromkeys((p.vdd, p.rate_mbps) for p in points))
    rates = {rate for _, rate in pairs}
    if None in rates and len(rates) > 1:
        raise BatchError(
            "a swept request sweeps one rate axis; the grid mixes rateless and "
            "rated points"
        )
    # Every point lies in the product of the grid's own axes, so the distinct
    # points cover that product exactly when they number as many as it does.
    expected = len(corners) * len(temperatures) * len({vdd for vdd, _ in pairs}) * len(rates)
    if len(points) != expected or len(set(points)) != expected:
        raise BatchError(
            "a swept request needs a full process x temperature x (supply, rate) "
            f"grid; {len(points)} points do not form one ({expected} points in "
            "the product of the grid's own axes)"
        )
    return SweptAxes(corners, temperatures, pairs)


def _analysis_groups(
    points: list[PvtPoint], analyses: Mapping[float | None, tuple[str, str]]
) -> list[tuple[tuple[str, str], list[PvtPoint]]]:
    """``points`` grouped by the parsed analysis the preflight selected for
    each, in the first-seen order of the analyses: one swept request runs
    one analysis line, so a bench with per-rate windows (issue #405) takes
    one request per distinct window -- rates that declare the same line
    share a request."""
    groups: defaultdict[tuple[str, str], list[PvtPoint]] = defaultdict(list)
    for point in points:
        groups[analyses[point.rate_mbps]].append(point)
    return list(groups.items())


def compose_swept_body(
    tb: Testbench,
    pdk: Pdk,
    points: list[PvtPoint],
    pdk_version: str | None = None,
    options: PreparedOptions | None = None,
    dut: PreparedDut | None = None,
    axes: SweptAxes | None = None,
) -> str:
    """Compose the circuit body for one swept request using the local deck's helpers.

    The request overrides the body's ``.param`` defaults at each corner.
    Use the first point on each axis, preferring the bench's nominal supply
    when it occurs in the sweep. A leg supplies its prepared options, DUT,
    PDK version and the group's validated ``axes`` (``swept_axes(points)``).
    Standalone calls prepare each missing input once.
    """
    if pdk_version is None:
        pdk_version = pdk.version
    if axes is None:
        axes = swept_axes(points)
    first_vdd, first_rate = axes.pairs[0]
    nominal_vdd = next(
        (vdd for vdd, _ in axes.pairs if vdd == round(tb.nominal_supply_v, 6)),
        first_vdd,
    )
    temp_c = axes.temperatures_c[0]
    rate_mbps = first_rate
    if options is None:
        options = _prepare_options(tb)
    if dut is None:
        dut = _prepare_dut(tb)
    lines = [
        f"* {tb.name} -- swept over {len(points)} corners -- GENERATED by sim/harness (batch), do not edit",
        f"* temp={temp_c} C  vdd={nominal_vdd} V  rate={_rate_note(rate_mbps)}  "
        f"pdk={pdk.variant}@{pdk_version}: the defaults",
        "* swept in the request JSON (corners.process / temperature_c / params) over this one",
        "* body; the .param lines below are the defaults each corner overrides with alterparam.",
    ]
    lines += _param_lines(
        tb, vdd=nominal_vdd, temp_c=temp_c, rate_mbps=rate_mbps, error=BatchError
    )
    lines.append(_pdk_include_line(pdk))
    lines += _options_and_include_lines(options, dut.lines, tb.netlist)
    return "\n".join(lines) + "\n"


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
    axes: SweptAxes | None = None,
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
    from the first point, as a standalone request does. ``axes`` is the
    ``swept_axes(points)`` a leg has already validated; ``None`` validates
    here. ``batch`` carries
    ``job_ceiling_check: "split"`` -- the fleet's whole-job ceiling against a
    300 s per-unit timeout fits 11 units, so klt itself splits a wide grid
    into balanced jobs of that size, each its own launch, and retries and
    resumes lost shards -- and ``max_concurrent_jobs`` bounds how many of
    those jobs are in flight at once when given.
    """
    _checked_manifest_params(tb, BatchError)
    if axes is None:
        axes = swept_axes(points)
    if analysis is None:
        # Per-rate transient windows (issue #405) select through the point's
        # own rate, exactly as the local backend's compose_deck does.
        analysis = _parse_analysis(tb, tb.analyses_for_rate(points[0].rate_mbps))
    kind, args = analysis
    request = build_mc_request(
        pdk, axes.corners, body_name,
        measurements=_measurements(tb, kind) if measurements is None else measurements,
        temperatures_c=axes.temperatures_c,
        analysis=(kind, args), ngspice_init=GF180_NGSPICE_INIT,
        backend="batch", timeout_s=timeout_s, stage_model_inputs=stage_model_inputs,
    )
    supplies, rates = zip(*axes.pairs)
    params = {SUPPLY_PARAM: list(supplies)}
    if rates[0] is not None:
        params[RATE_PARAM] = list(rates)
    request["corners"]["params"] = params
    request["corners"]["temperature_param"] = TEMP_PARAM
    request["batch"]["job_ceiling_check"] = "split"
    if max_concurrent_jobs is not None:
        request["batch"]["max_concurrent_jobs"] = max(1, max_concurrent_jobs)
    return request


def _swept_requests(
    tb: Testbench,
    pdk: Pdk,
    points: list[PvtPoint],
    prepared: GridPreflight,
    *,
    timeout_s: int,
    stage_model_inputs: bool,
    max_concurrent_jobs: int | None,
) -> Iterator[tuple[str, list[PvtPoint], SweptAxes, dict]]:
    """``(stem, points, axes, request)`` for each swept request of the grid,
    one per distinct analysis in first-seen order: the one construction the
    preview prints and the submission writes. Lazy, so each group's axes are
    validated and its request built only when the caller reaches it. The
    request's ``netlist`` names the body file the submission writes."""
    groups = _analysis_groups(points, prepared.analyses)
    for index, (analysis, group) in enumerate(groups, 1):
        stem = SWEPT_STEM if len(groups) == 1 else f"{SWEPT_STEM}-{index}"
        axes = swept_axes(group)
        request = build_swept_request(
            tb, pdk, group, f"{stem}.body.spice", timeout_s=timeout_s,
            stage_model_inputs=stage_model_inputs, measurements=prepared.measurements,
            analysis=analysis, max_concurrent_jobs=max_concurrent_jobs, axes=axes,
        )
        yield stem, group, axes, request


def dry_run_swept_text(
    tb: Testbench,
    pdk: Pdk,
    points: list[PvtPoint],
    timeout_s: int = DEFAULT_TIMEOUT_S,
    stage_model_inputs: bool = False,
    max_concurrent_jobs: int | None = None,
) -> tuple[str, int]:
    """Printable swept request(s) for the grid and how many there are;
    submits nothing.

    Runs the same grid preflight as :func:`run_swept` and groups the grid
    the same way, so the preview refuses exactly the grids a submission
    would refuse -- an inexpressible grid, one that is not a full product --
    and prints, under a ``# request`` heading naming the units and the
    analysis, the one document :func:`run_swept` writes. No body is composed
    and nothing is written. The count is one per distinct analysis the
    preflight selects (issue #405), as :func:`run_swept` submits.
    """
    prepared = _preflight(tb, points)
    chunks = []
    for stem, group, _axes, request in _swept_requests(
        tb, pdk, points, prepared, timeout_s=timeout_s,
        stage_model_inputs=stage_model_inputs, max_concurrent_jobs=max_concurrent_jobs,
    ):
        analysis = request["analysis"]
        chunks.append(
            f"# request {stem}: {len(group)} unit(s), "
            f"analysis {analysis['kind']} {analysis['args']}\n" + json.dumps(request, indent=2)
        )
    return "\n".join(chunks) + "\n", len(chunks)


def _remote_receipt(report: dict) -> dict:
    """Return the report's remote receipt or an empty mapping when absent or null."""
    return (report.get("environment") or {}).get("remote") or {}


def fleet_receipts(report: dict) -> list[dict]:
    """The ``environment.remote`` receipt of each fleet job one ``klt sim``
    report names: the ``fleet[]`` entries of a split run -- ``klt sim`` leaves
    a ``null`` slot for a shard that never returned, skipped here -- or the
    one flat receipt of an unsplit run. ``[]`` when the report names none."""
    remote = _remote_receipt(report)
    fleet = remote.get("fleet")
    if isinstance(fleet, list):
        return [entry for entry in fleet if isinstance(entry, dict)]
    return [remote] if remote else []


def _job_id_text(value: object) -> str:
    """One receipt job id as the text every reader knows the job by: a
    receipt may spell an id as a number, and a corner's artifacts path
    spells it in text either way. ``""`` for a null, absent or empty id."""
    return str(value or "")


def job_ids_from_report(report: dict) -> list[str]:
    """Every fleet job id one ``klt sim`` report names: the ``job_ids``
    roll-up a split run's receipt carries beside ``fleet[]``, else the one
    ``job_id`` of an unsplit run; ``[]`` when it names none (no environment,
    no or a null ``remote`` receipt, no or a null id). A roll-up takes
    precedence even when it is empty."""
    remote = _remote_receipt(report)
    rollup = remote.get("job_ids")
    if isinstance(rollup, list):
        return [job_id for job_id in map(_job_id_text, rollup) if job_id]
    job_id = _job_id_text(remote.get("job_id"))
    return [job_id] if job_id else []


def _job_of_corner(entry: dict, known: Container[str]) -> str:
    """The fleet job that ran one report corner, read from where ``klt sim``
    kept its artifacts: a split run writes each job's units under
    ``<outdir>/<job_id>/<unit>/``, so the directory above the unit holding
    the corner's ``artifacts.log`` or ``deck`` names its job among the
    receipt's ``known`` ids. Only that one directory is read. Everything
    above it is where the caller keeps its scratch tree, and a directory
    there that spells a job id says nothing about which job ran the corner
    (issue #2060). ``""`` when neither path names one of them there (an
    unsplit run keeps the flat layout; the caller then uses the receipt's
    one job id or its roll-up)."""
    artifacts = entry.get("artifacts")
    for key in ("log", "deck"):
        path = artifacts.get(key) if isinstance(artifacts, dict) else None
        if isinstance(path, str):
            # <job id>/<unit>/<file>, under either separator.
            parts = path.replace("\\", "/").rsplit("/", 3)
            if len(parts) >= 3 and parts[-3] in known:
                return parts[-3]
    return ""


_UnrunCorner = tuple[dict, set[str]]


def _unrun_corners(report: dict) -> list[_UnrunCorner]:
    """Pair each unrun report corner with the distinct codes that matched it."""
    unrun = []
    for corner in report.get("corners") or []:
        if not isinstance(corner, dict):
            continue
        codes = {
            code for diagnostic in corner.get("diagnostics") or []
            if isinstance(diagnostic, dict)
            and isinstance(code := diagnostic.get("code"), str)
            and code in UNRUN_CODES
        }
        if codes:
            unrun.append((corner, codes))
    return unrun


def _resumable(report: dict) -> bool:
    """Whether klt says it kept state to resume the run from:
    ``environment.remote.resumable`` is exactly ``True`` (an older client
    that writes no such field is not taken as resumable)."""
    return _remote_receipt(report).get("resumable") is True


def _diagnostic_point(entry: object) -> PvtPoint | None:
    """The point a report corner names, or None when its echo identifies none."""
    if not isinstance(entry, dict):
        return None
    try:
        return swept_point(entry)
    except BatchError:
        return None


def _unrun_summary(unrun: list[_UnrunCorner]) -> str:
    """``code: n corner(s) (a, b, c, ...)`` per diagnostic code, a corner
    counted under each of its unrun codes and named by its harness corner
    id where its echo gives one (klt's own id otherwise), at most three
    per code."""
    by_code: dict[str, list[str]] = {}
    for corner, codes in unrun:
        point = _diagnostic_point(corner)
        name = point.corner_id if point else str(corner.get("corner_id"))
        for code in sorted(codes):
            by_code.setdefault(code, []).append(name)
    parts = []
    for code, ids in by_code.items():
        named = ", ".join(ids[:3]) + (", ..." if len(ids) > 3 else "")
        parts.append(f"{code}: {len(ids)} corner(s) ({named})")
    return "; ".join(parts)


@dataclass(frozen=True)
class _SweptSubmission:
    """Final report or diagnostic and the retry state for one swept request."""

    report: dict | None
    unrun: list[_UnrunCorner]
    resumed: bool
    attempts: list[tuple[str, subprocess.CompletedProcess]]
    error: tuple[str, str] | None
    refusal: str
    resubmits: int


def _submit_swept(request_path: Path, out_dir: Path, klt: str) -> _SweptSubmission:
    """Submit one swept request and keep its final report and retry state.

    ``attempts`` is every ``klt sim`` run in order as ``(separator,
    process)``, the separator naming why that run was made ("" for the
    first) -- what the per-corner logs are written from. The fleet's own
    capacity wait runs inside each submit. A whole request that ends with
    blank stdout and a stderr code in :data:`CAPACITY_REFUSAL_CODES` is
    submitted again, up to :data:`CAPACITY_RESUBMITS` times; ``refusal`` is
    the last code and ``resubmits`` how many were made. A report that came
    back with corners that never ran (:func:`_unrun_corners`) gets one
    ``--resume`` when klt kept state to resume from -- its own capacity
    retry passes have run by then -- the one receipt-aware resume of issue
    #942; the resume stays set on any later resubmit, so the shards already
    finished are harvested, not rerun. ``unrun`` pairs each corner that never
    ran in the final report with its matched codes, or is empty without a report.
    A decoded report is held only while something reads it: the one a resume
    replaces is released before the resume is submitted, so it is not kept
    through a submit's capacity wait (issue #2201).
    """
    resubmits = 0
    resume = False
    separator = ""
    attempts: list[tuple[str, subprocess.CompletedProcess]] = []
    while True:
        proc, _transcript = _exec_klt(request_path, out_dir, klt=klt, resume=resume)
        attempts.append((separator, proc))
        separator = ""
        error = None
        try:
            report = decode_json(proc.stdout)
        except RepeatedKeyError as exc:
            # Even the decision to resume depends on the report. Keep the
            # raw reply in the no-report log before raising the diagnostic.
            report = None
            error = ("", f"stdout: {exc}")
        except ValueError:
            report = None
        if not isinstance(report, dict) and error is None:
            error = _stderr_error(proc.stderr)
        code = error[0] if error and not proc.stdout.strip() else ""
        refusal = code if code in CAPACITY_REFUSAL_CODES else ""
        if isinstance(report, dict):
            unrun = _unrun_corners(report)
            if not unrun or resume or not _resumable(report):
                break
            resume = True
            separator = f"=== resume after {len(unrun)} corner(s) that never ran ===\n"
            # Released before a submit that may wait for capacity (issue #2201).
            del report, unrun
        elif refusal and resubmits < CAPACITY_RESUBMITS:
            resubmits += 1
            separator = (
                f"=== resubmit {resubmits} of {CAPACITY_RESUBMITS} after capacity "
                f"refusal [{refusal}] ===\n"
            )
        else:
            report = None
            unrun = []
            break
    return _SweptSubmission(
        report=report,
        unrun=unrun,
        resumed=resume,
        attempts=attempts,
        error=error,
        refusal=refusal,
        resubmits=resubmits,
    )


#: The ``scope`` of an ``environment.netlist_closure`` entry (klayout-tools
#: ``docs/cli/sim.md``): a file of the checkout is placed by its path from
#: the root. Any other file, and by default one Git ignores, carries no path
#: and is known by its digest.
CLOSURE_REPO = "repo"
CLOSURE_EXTERNAL = "external"


def include_problems(
    record_id: str,
    report: dict,
    includes: Iterable[DirectInclude],
    *,
    require_named_positions: bool = False,
) -> list[str]:
    """Where ``report`` fails to show that its run read the bench's own
    inputs. Name ``record_id`` and the affected input or malformed entry.

    ``Testbench.direct_includes`` captures the expected files and digests
    before a batch leg or when verifying a saved envelope. The body names
    these files by path, so a temporary edit can leave its digest unchanged.
    ``klt sim`` records the digests of the files it captured for the run in
    ``environment.netlist_closure``, one ``{path, scope, sha256}`` entry per
    file (issues #2100, #2163).

    Each input must therefore be recorded as the bytes the bench holds:

    - a file of the checkout by exactly one entry naming its path, with
      scope ``repo`` and the bench file's digest. A second entry for the
      path is a problem whatever it says, since two entries cannot both
      describe the one file the run opened;
    - a file outside the checkout, which a report gives no path, by an
      ``external`` entry carrying its digest at the position of that include;
    - a Git-ignored file of the checkout (``DirectInclude.ignored``, set only
      by a batch leg) by either form, since klt releases differ: the first
      rule applies if any entry names its path, otherwise the second.

    klt lists the body, then its direct includes in order, then their
    dependencies. A leading ``PDK_ROLE`` takes a position only if klt lists
    its digest there. An include left to the worker comes last, unhashed.
    An unnamed input is identified by position. A batch reply also needs
    each named input at its direct position (``require_named_positions``),
    since a wrapper can include the expected file and change the circuit.
    Envelope verification accepts named entries in any order.

    Nothing is opened here. A path in the report is compared, never read.
    """
    environment = report.get("environment")
    closure = environment.get("netlist_closure") if isinstance(environment, dict) else None
    entries = closure if isinstance(closure, list) else None
    # Keep every position, including duplicates. Dropping a malformed entry
    # could promote a nested file to a direct input.
    positions: dict[str, list[int]] = defaultdict(list)
    for index, entry in enumerate(entries or ()):
        if not isinstance(entry, dict):
            return [f"{record_id}: environment.netlist_closure[{index}] must be an object"]
        path = entry.get("path")
        if isinstance(path, str):
            positions[path].append(index)

    problems = []
    inputs = list(includes)
    first = 1  # entry 0 is the body
    if inputs and inputs[0].role == PDK_ROLE:
        pdk = inputs.pop(0)
        if entries and len(entries) > 1 and entries[1].get("sha256") == pdk.sha256:
            first += 1
    for position, include in enumerate(inputs, first):
        path = include.repo_path
        subject = f"{record_id}: {include.role} {path or include.path}"
        if entries is None:
            problems.append(
                f"{subject}: the report has no environment.netlist_closure list,"
                f" so nothing shows its run read sha256 {include.sha256}"
            )
            continue

        if path is None or (include.ignored and path not in positions):
            direct = entries[position] if position < len(entries) else {}
            if (
                direct.get("path", "") is not None  # must be present and null
                or direct.get("scope") != CLOSURE_EXTERNAL
                or direct.get("sha256") != include.sha256
            ):
                kind = "file outside the checkout" if path is None else "Git-ignored file"
                problems.append(
                    f"{subject}: environment.netlist_closure[{position}] is not an"
                    f" {CLOSURE_EXTERNAL!r} entry with sha256 {include.sha256},"
                    f" the digest of this {kind}"
                )
        else:
            named = positions[path]
            if len(named) != 1:
                problems.append(
                    f"{subject}: {len(named)} environment.netlist_closure entries name"
                    " this path, expected exactly 1"
                )
                continue
            index = named[0]
            if require_named_positions and index != position:
                problems.append(
                    f"{subject}: expected a direct include at environment.netlist_closure[{position}],"
                    f" found this path at [{index}]"
                )
            scope, found = entries[index].get("scope"), entries[index].get("sha256")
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


def checked_corners(
    corners: object,
    *,
    declared: Iterable[str] = (),
    error: type[BatchError] = BatchError,
) -> Iterator[dict]:
    """``corners``' rows in report order, each one checked before it is yielded.

    The one row-shape rule of both ``klt sim`` corner readers --
    :func:`swept_results` and the envelope verifier
    (``klt_envelope.grid_problems``) -- ahead of :func:`swept_point`, which
    reads only the coordinates it knows and would drop any other name
    (issue #2113). ``corners`` must be an array of objects, each with a
    ``params`` object, and ``params`` may name only what the request swept:
    the harness's own :data:`~.runner.SWEPT_PARAMS` and the ``declared``
    names the caller's request added. Anything else overrides a deck
    default no request asked for, so the row is not a reading of any
    requested point. Only the names are held here. A caller keeps its own
    rules for their values, and a null or absent rate still passes.

    Raises ``error`` for the first row that breaks the rule, naming klt's
    own corner id; rows before it have already been yielded.
    """
    if not isinstance(corners, list):
        raise error("report corners must be an array")
    allowed = {*SWEPT_PARAMS, *declared}
    for entry in corners:
        if not isinstance(entry, dict):
            raise error("report corner must be an object")
        corner_id = entry.get("corner_id")
        params = entry.get("params")
        if not isinstance(params, dict):
            raise error(f"expected a params object at {corner_id}")
        extra = params.keys() - allowed
        if extra:
            raise error(f"undeclared swept parameters at {corner_id}: {sorted(extra)}")
        yield entry


def swept_point(entry: dict) -> PvtPoint:
    """The :class:`PvtPoint` one report corner says it ran, read from the
    identity ``klt sim`` echoes on every corner of a swept request: the
    ``process`` name, ``temperature_c``, and ``params``' supply and (when
    the grid has a rate axis) rate. The one decoder of that identity, shared
    by :func:`swept_results` and the envelope verifier
    (``klt_envelope.report_points``). Coordinates must be finite JSON
    numbers, by the rule measurements are read with
    (``testbench.is_finite_number``): a string or boolean is not coerced.
    Refuses a corner whose echo cannot name a point -- an unknown process, a
    missing, non-numeric or non-finite temperature or supply, or a
    non-numeric or non-finite rate -- as :class:`BatchError`: a measurement
    tied to no condition is never recorded or graded under any point."""
    name = str(entry.get("process") or "")
    params = entry.get("params") if isinstance(entry.get("params"), dict) else {}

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
        if not is_finite_number(value)
    ]
    rate = params.get(RATE_PARAM)
    if rate is not None and not is_finite_number(rate):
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


def swept_results(
    report: dict,
    tb: Testbench,
    *,
    includes: tuple[DirectInclude, ...] = (),
    stem: str = SWEPT_STEM,
) -> list[PointResult]:
    """``report``'s corner entries as harness results, in report order.

    One result per entry: ``results[i]`` is read from
    ``report["corners"][i]``, or the whole report is refused. The log writer
    (:func:`_write_swept_logs`) relies on that correspondence.

    The record path's rules over a multi-corner report. Every row is held
    to the shared shape rule first (:func:`checked_corners`): the request
    sweeps supply, rate and temperature only, so a row whose ``params``
    names anything else ran under a deck default nobody asked to change and
    the whole report is refused (issue #2113). Each corner's point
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
    every corner an error. The engine version is the report's. The staging
    state is never a guess: a corner its path attributes takes what its own
    job's receipt reported, and unknown when that job returned no receipt;
    a corner nothing attributes takes the one state the receipt's jobs
    agree on, else unknown. One lookup, keyed by the ids the receipt names
    (:func:`job_ids_from_report`), answers both the attribution and the
    staging state, so a job is the same job to both, and a ``fleet[]``
    receipt for a job the report does not name counts for nothing.

    A leg supplies its direct ``includes`` for every request. Check the
    reported files before constructing any point. Older replies with neither
    closure field remain readable, though they cannot prove which bytes ran.
    Every result carries the prepared DUT digest regardless of status.
    Standalone reads without ``includes`` open no files and leave it empty.
    """
    environment = report.get("environment") or {}
    if not isinstance(environment, dict):
        raise BatchError(f"{stem}: expected a report environment object")
    if "netlist_closure_error" in environment:
        raise BatchError(
            f"{stem}: environment.netlist_closure_error: {environment['netlist_closure_error']!r}"
        )
    if includes and "netlist_closure" in environment:
        problems = include_problems(stem, report, includes, require_named_positions=True)
        if problems:
            raise BatchError("; ".join(problems))
    dut_sha256 = next((item.sha256 for item in includes if item.role == DUT_ROLE), "")

    job_ids = job_ids_from_report(report)
    all_jobs = ", ".join(job_ids)  # for a corner no path attributes
    # Every job the receipt names, unknown until its own receipt says more.
    staging_by_job: dict[str, bool | None] = dict.fromkeys(job_ids)
    for receipt in fleet_receipts(report):
        job_id = _job_id_text(receipt.get("job_id"))
        if job_id in staging_by_job:
            staging_by_job[job_id] = _models_staged_from_receipt(receipt)
    agreed = _agreed(staging_by_job.values())
    engine = engine_version_from_report(report)
    results = []
    for entry in checked_corners(report.get("corners") or []):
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
        own = _job_of_corner(entry, staging_by_job)
        results.append(
            PointResult(
                point=point,
                status=status,
                measurements=values,
                missing=missing,
                seconds=float(entry.get("runtime_s") or 0.0),
                log=point.log_name,
                message=message,
                backend="batch",
                job_id=own or all_jobs,
                engine_version=engine,
                models_staged=staging_by_job.get(own, agreed),
                dut_sha256=dut_sha256,
            )
        )
    return results


def _command_line(proc: subprocess.CompletedProcess) -> str:
    """The ``klt sim`` command line a completed process ran, as
    ``subprocess.run`` was given it (``proc.args``); ``""`` when the process
    object names none.

    An argument list is quoted for a POSIX shell: a logged line is copied
    back into one -- the ``--resume`` line to finish a leg by hand -- and
    joined with bare spaces a ``[``, ``$`` or space in a path was the
    shell's to rewrite, so ``eye[1]/...`` named the request and the output
    directory of the leg in ``eye1`` beside it (issue #2101). An argument
    with nothing for a shell to read prints as it always did. A command
    given as one string is shell text already and is kept as written."""
    args = proc.args
    return shlex.join(map(str, args)) if isinstance(args, (list, tuple)) else str(args or "")


def _attempt_transcript(
    attempts: list[tuple[str, subprocess.CompletedProcess]], *, include_stdout: bool = False
) -> str:
    """Every submit of one request as log text: the separator saying why it
    was submitted again, the command line (:func:`_command_line`), the exit
    status and stderr, with stdout ahead of stderr when ``include_stdout``.

    The one rendering of a submit: the launcher's returned transcript and
    the no-report log take it with stdout, a corner's log without. The
    pieces are joined once, so a stream is copied into the text and nowhere
    else on the way."""
    parts: list[str] = []
    for separator, proc in attempts:
        parts += (separator, "$ ", _command_line(proc), "\nexit=", str(proc.returncode), "\n")
        if include_stdout:
            # ``str`` of a captured text stream is the stream itself, not a copy.
            parts += ("--- stdout ---\n", str(proc.stdout), "\n")
        parts += ("--- stderr ---\n", str(proc.stderr), "\n")
    return "".join(parts)


def _reply_log_names(points: Iterable[PvtPoint | None], stem: str) -> Iterator[str]:
    """One log name per report corner, from the point its echo names.

    The grid check covers only the requested names, and a reply can echo any
    finite coordinate. A corner that names no point, or one whose log name is
    too long to write, goes under the request stem and its report position
    instead. A raw klt corner id can contain path separators.
    """
    for index, point in enumerate(points, 1):
        if point and len(point.log_name.encode()) <= MAX_BASENAME_BYTES:
            yield point.log_name
        else:
            yield f"{stem}.unmapped-{index}.log"


def _write_swept_logs(
    log_names: Iterable[str],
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
    directory rather than being copied into each corner's log. ``log_names``
    follows report order (:func:`_reply_log_names`). Entries that name one
    point twice share a filename, and the last one's log is what remains.
    """
    remote = _remote_receipt(report)
    fleet = {
        key: remote[key]
        for key in ("job_ids", "job_id", "unrun_units", "unlaunched_shards", "resumable", "shard_map")
        if key in remote
    }
    head = _attempt_transcript(attempts)
    foot = f"--- fleet ---\n{json.dumps(fleet, indent=2)}\n"
    log_dir.mkdir(parents=True, exist_ok=True)
    for filename, entry in zip(log_names, report.get("corners") or []):
        (log_dir / filename).write_text(f"{head}--- report corner ---\n{json.dumps(entry, indent=2)}\n{foot}")


def _write_no_report_log(
    attempts: list[tuple[str, subprocess.CompletedProcess]], log_dir: Path, stem: str
) -> None:
    """Keep every submit's transcript of a request that printed no report
    under ``log_dir`` as ``<stem>.no-report.log``: nothing is recorded from
    such a leg, so no corner log is written, and this is where what klt
    said stays. A stage directory of a recorded leg never holds it -- the
    evidence store takes ``*.log`` by corner id."""
    text = _attempt_transcript(attempts, include_stdout=True)
    log_dir.mkdir(parents=True, exist_ok=True)
    (log_dir / f"{stem}.no-report.log").write_text(text)


_CompletedRequest = tuple[list[PvtPoint], list[PointResult]]


def _assemble_swept(
    points: list[PvtPoint], completed: list[_CompletedRequest]
) -> list[PointResult]:
    """Check each report against its request, then interleave the results in grid order."""
    if len(completed) == 1:
        return assemble(*completed[0])

    by_id: dict[str, PointResult] = {}
    for requested, rows in completed:
        for result in assemble(requested, rows):
            cid = result.point.corner_id
            if cid in by_id:
                raise BatchError(
                    f"batch grid not fully accounted for: duplicate point {cid} across requests"
                )
            by_id[cid] = result
    return [by_id[p.corner_id] for p in points]


def _git_ignored(path: Path) -> bool:
    """Whether Git ignores ``path``, a resolved file of the checkout, by the
    rule ``klt sim`` applies: a tracked file never is, and neither is one Git
    cannot answer for."""
    result = _git(REPO_ROOT, "check-ignore", "-q", "--", str(path))
    return result is not None and result.returncode == 0


def _prepare_includes(tb: Testbench, pdk: Pdk, dut: PreparedDut) -> tuple[DirectInclude, ...]:
    """The direct includes every reply of a leg is held to, in body order,
    each checkout file of the bench marked when Git ignores it. The PDK's
    design include leads when this host has the file; without it klt can
    only leave that include to the worker.

    The fragment is read once. That read must still hold the text ``load``
    validated, read by the same rule. Otherwise an edit made before it and
    undone during the run would pass both later checks: the reply agrees with
    this digest, and publication compares the restored file with the loaded text
    (``report.capture_unchanged_inputs``).
    """
    changed = (
        f"the testbench netlist {tb.netlist} changed after it was loaded: its text "
        "is no longer the text the harness validated; nothing submitted -- re-run "
        "against a stable testbench"
    )
    try:
        netlist_sha256, text = digest_and_netlist(tb.netlist)
    except ValueError as exc:  # undecodable, or a carriage return ngspice drops
        raise BatchError(f"{changed}\n{exc}") from exc
    if text != tb.netlist_text:
        raise BatchError(changed)
    design = pdk.design_include
    leading = (DirectInclude(PDK_ROLE, design, sha256_of(design)),) if design.is_file() else ()
    return leading + tuple(
        replace(
            include,
            ignored=include.repo_path is not None and _git_ignored(include.path),
        )
        for include in tb.direct_includes(dut_sha256=dut.sha256, netlist_sha256=netlist_sha256)
    )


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
    pdk_version: str | None = None,
) -> list[PointResult]:
    """Submit the grid as swept request(s); results come back in grid order.

    The batch backend's one record leg (issue #910), beside the local
    backend's ``runner.run_grid``. The preflight prepares the one
    measurements rendering once; the grid's options, DUT preparation and PDK
    version are read once, before any body is composed (issues #675, #710),
    unless the caller passes the ``pdk_version`` it captured for the run;
    the fragment is read once too, and one that no longer holds the text
    ``load`` validated stops the leg there (:func:`_prepare_includes`);
    and the points are grouped by their analysis (:func:`_analysis_groups`):
    each group's axes are validated once (:func:`swept_axes`), its body is
    composed once and its request submitted once
    (:func:`_submit_swept`), ``jobs`` bounding the shard jobs klt keeps in
    flight. Each corner of a completed request becomes a result under the
    record path's rules (:func:`swept_results`) and gets its log written; its
    report is released then, before the next request is submitted (issue
    #2201).
    Once all requests have returned, :func:`assemble` checks each report
    against its own request. Only then does ``on_result`` fire per point
    in the original grid order.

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
    # Pin the paths before hashing. The body must include the very targets
    # Git and the reply checker use, even if a symlink moves mid-leg.
    tb = replace(
        tb, dut=tb.dut.resolve() if tb.dut is not None else None, netlist=tb.netlist.resolve()
    )
    dut = _prepare_dut(tb)
    includes = _prepare_includes(tb, pdk, dut)
    if pdk_version is None:
        pdk_version = pdk.version
    completed: list[_CompletedRequest] = []
    for stem, group, axes, request in _swept_requests(
        tb, pdk, points, prepared, timeout_s=timeout_s,
        stage_model_inputs=stage_model_inputs, max_concurrent_jobs=jobs,
    ):
        (workdir / request["netlist"]).write_text(
            compose_swept_body(tb, pdk, group, pdk_version, options=options, dut=dut, axes=axes)
        )
        request_path = workdir / f"{stem}.request.json"
        request_path.write_text(json.dumps(request, indent=2) + "\n")
        out_dir = workdir / f"{stem}.out"
        try:
            submission = _submit_swept(request_path, out_dir, klt)
        except FileNotFoundError as exc:
            raise BatchError(
                f"{klt!r} not found on PATH; batch backend needs klt (no local fallback)"
            ) from exc
        report = submission.report
        if report is not None:
            unrun = submission.unrun
            if not unrun:
                group_results = swept_results(report, tb, includes=includes, stem=stem)
                names = _reply_log_names((r.point for r in group_results), stem)
                _write_swept_logs(names, submission.attempts, report, log_dir)
                completed.append((group, group_results))
                # Released before the next request's submit (issue #2201).
                del submission, report
                continue
            # An incomplete request can never yield results. A bad echo must
            # not prevent logging the other corners or reporting the lost shard.
            names = _reply_log_names(map(_diagnostic_point, report["corners"]), stem)
            _write_swept_logs(names, submission.attempts, report, log_dir)
            raise LegIncomplete(
                f"batch leg incomplete: {len(unrun)} of this request's {len(group)} unit(s) "
                f"never ran on the fleet ({_unrun_summary(unrun)}), so nothing may be "
                f"recorded from the leg. klt sim "
                f"{'resumed the request once and kept' if submission.resumed else 'kept'} its shard map "
                f"under {out_dir}; submit the leg again when the fleet has capacity"
            )
        _write_no_report_log(submission.attempts, log_dir, stem)
        if submission.refusal:
            noun = "resubmit" if submission.resubmits == 1 else "resubmits"
            measured = sum(
                len(set(requested).intersection(r.point for r in rows if r.status == "ok"))
                for requested, rows in completed
            )
            raise CapacityRefused(
                f"batch leg stopped on a fleet capacity refusal: the swept request "
                f"was still refused after {submission.resubmits} {noun} [{submission.refusal}] "
                f"(limit {CAPACITY_RESUBMITS}, each submit waiting up to {CAPACITY_WAIT_S} s "
                f"for capacity). {measured} of {len(points)} points measured, "
                f"{len(points) - measured} not measured (1 request refused for capacity)"
            )
        raise BatchError(_no_json_message(submission.attempts[-1][1], submission.error))
    # Defer coverage checks so a later capacity refusal can report partial progress.
    ordered = _assemble_swept(points, completed)
    if on_result is not None:
        for result in ordered:
            on_result(result)
    return ordered


def engine_summary(results: list[PointResult]) -> str:
    """The ngspice version(s) the batch runner reported, for the record."""
    versions = sorted({r.engine_version for r in results if r.engine_version})
    if not versions:
        return "unreported (batch)"
    return ", ".join(format_engine_version(v) for v in versions)
