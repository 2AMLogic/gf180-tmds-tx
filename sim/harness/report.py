"""Summaries, spec checks, and append-only evidence records.

The output format here is the one ratified in ``sim/README.md``: a run
produces a Markdown summary record at

    sim/<experiment-slug>/records/<record-id>.md

alongside a frozen netlist at ``netlist-snapshots/<record-id>.spice`` and the
raw per-corner ngspice logs. Storage is manifest-forward: the harness stages
the logs, stores them as artifact-store objects, and cites them from the
repo-root ``manifests/artifacts/<experiment-slug>-<record-id>.manifest.json``
(see ``sim/README.md``'s "Stored evidence (manifest-forward)" block) -- a
manifest-backed record has no ``corners/<record-id>/`` directory. Committed
logs under ``corners/<record-id>/`` remain for legacy (pre-migration)
records only.

``<record-id>`` is ``<YYYYMMDD>-<HHMMSS>-<short-git-sha>``.

CLAUDE.md and ``sim/README.md``: "sim/ results are append-only evidence."
This module never overwrites an existing record -- on a collision it mints a
new (still conforming) record-id rather than clobbering, and corrections are
expected to reference the prior record via ``Supersedes``. Deleting evidence
is a human decision, not a script's.

Ported from `2AMLogic/gf180-bandgap` (sim/harness/report.py). ``render_record``
gains two conditional fields -- **Operating point** and **Transient
settings** -- emitted only when the run's grid carries a bit-rate axis (see
``sim/harness/corners.py``/``sim/harness/testbench.py``'s module docstrings);
a DC/op-point record renders identically to the un-adapted source harness.
"""

from __future__ import annotations

import datetime as _dt
import getpass
import os
import platform
import re
import socket
import sys
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path

from . import HARNESS_VERSION
from .corners import (
    CORNER_SETS,
    DEFAULT_SUPPLY_TOLERANCE,
    DEFAULT_TEMPERATURES_C,
    RATE_FALLBACK_MBPS,
    RATE_TARGET_MBPS,
    PvtPoint,
    ResolvedGrid,
    format_axis_label,
    supply_points,
)
from . import evidence_store
from .evidence_lint import (
    CORNERS_DIR,
    EVIDENCE_DIR_PREFIX,
    MANIFEST_DIR,
    RECORDS_DIR,
    SNAPSHOT_DIR,
    _git,
)
from .pdk import Pdk
from .provenance import digest_and_text
from .runner import PointResult
from .testbench import (
    MANIFEST_NAME,
    POINT_CHECKS,
    SPREAD_CHECKS,
    TESTBENCH_DIRNAME,
    TRAN_TIME_TOKENS,
    TRAN_TOLERANCES,
    SpiceInput,
    SpiceInputs,
    Testbench,
    configured_limits,
)

#: Subdirectories of ``sim/<experiment-slug>/`` defined by ``sim/README.md``.
#: The three evidence directories are ``sim/harness/evidence_lint.py``'s own
#: constants, imported rather than repeated, so this writer and the checker
#: that reads its output cannot disagree about the layout. The testbench
#: directory and manifest names are the loader's (``sim/harness/testbench.py``).

#: The process corners a matrix must hold to count as "full" without a
#: written justification: the five MOS corners DR-0013
#: (``spec/decisions/0013-operating-conditions.md``) ratifies as the minimum
#: for every recorded result. They are named, not counted -- ``tt res_ff
#: res_ss`` is three distinct corners and none of the four skewed MOS ones.
#: A selection may add to them (the ``full`` set's resistor/BJT skews).
REQUIRED_PROCESS_CORNERS: tuple[str, ...] = CORNER_SETS["mos"]


def _run_git(*args: str, cwd: Path) -> str:
    """Run ``git`` in ``cwd`` and return stripped stdout, or ``""`` on failure.

    Thin wrapper around the canonical :func:`sim.harness.evidence_lint._git`
    (structured ``CompletedProcess``/``None`` contract) that adapts it to the
    bare-string contract this module's callers expect.
    """
    result = _git(cwd, *args)
    if result is None or result.returncode != 0:
        return ""
    return result.stdout.strip()


#: Paths whose git state says nothing about whether a run is reproducible:
#: the append-only evidence tree, which runs *write into*. Both alternations
#: are bare directory prefixes, so they match the directory itself -- with
#: the trailing slash and no filename ``git status --porcelain`` gives an
#: entirely untracked directory -- and everything below it. The layout half
#: is the linter's own ``EVIDENCE_DIR_PREFIX`` and its manifest half its own
#: ``MANIFEST_DIR``, so the writer and the checker cannot disagree about
#: which directories hold evidence.
_EVIDENCE_PATH_RE = re.compile(
    rf"^(?:{EVIDENCE_DIR_PREFIX}|{re.escape(MANIFEST_DIR)}/)"
)


def working_tree_dirty(repo_root: Path, ignore: re.Pattern[str] = _EVIDENCE_PATH_RE) -> bool:
    """Is the *input* tree dirty -- design, testbench, harness, docs?

    "Dirty" exists on a record to answer one question: can this result be
    reproduced from a commit? Uncommitted evidence cannot make it
    unreproducible -- and evidence is exactly what a run leaves behind, so a
    naive ``git status --porcelain`` check reports every run after the first
    as dirty (the previous bench's own logs are sitting in the tree). Only
    changes outside the paths matched by ``ignore`` (default: the append-only
    evidence directories) count. Callers whose runs write elsewhere (the
    ``flow/`` drivers) pass their own output-path pattern.
    """
    # ``-z``: NUL-delimited, unquoted paths. The display format quotes some
    # names and writes renames as "old -> new", which a name can also contain.
    result = _git(repo_root, "status", "--porcelain=v1", "-z", text=False)
    if result is None or result.returncode != 0:
        return False
    # Each entry is "XY path"; do not strip it, X is often a space.
    fields = iter(result.stdout.split(b"\0"))
    for entry in fields:
        if not entry:
            continue
        # A rename or copy names its destination here and its source in the
        # next field; the destination is what matters, so consume the source.
        if b"R" in entry[:2] or b"C" in entry[:2]:
            next(fields, None)
        if not ignore.match(os.fsdecode(entry[3:])):
            return True
    return False


def _short_sha(commit: str) -> str:
    """The seven-character form of ``commit``, or ``"unknown"`` if empty."""
    return commit[:7] if commit else "unknown"


def git_identity(repo_root: Path) -> dict:
    """The checkout's HEAD ``commit`` (full and ``short``) and ``branch``, each
    ``"unknown"`` when git cannot answer.

    :func:`git_provenance` adds the working-tree check on top of this. A
    caller that records a run made from a known commit and takes its dirty
    flag from that commit -- the Spot campaign recorder -- reads this instead,
    and never pays for a checkout-wide ``git status`` it would discard.
    """
    identity = _run_git("rev-parse", "HEAD", "--abbrev-ref", "HEAD", cwd=repo_root)
    commit, _, branch = identity.partition("\n")
    if not commit:
        # An unborn checkout with a file named HEAD accepts the separate queries.
        commit = _run_git("rev-parse", "HEAD", cwd=repo_root)
        branch = _run_git("rev-parse", "--abbrev-ref", "HEAD", cwd=repo_root)
    return {
        "commit": commit or "unknown",
        "short": _short_sha(commit),
        "branch": branch.strip() or "unknown",
    }


def git_provenance(repo_root: Path) -> dict:
    return {**git_identity(repo_root), "dirty": working_tree_dirty(repo_root)}


def format_record_id(short_sha: str, when: _dt.datetime) -> str:
    """``<YYYYMMDD>-<HHMMSS>-<short-git-sha>`` -- see ``sim/README.md``.

    The git sha is the *only* provenance carried in the id; a dirty tree is
    reported inside the record body instead, so the id keeps the exact shape
    the ratified convention specifies.
    """
    return f"{when.strftime('%Y%m%d-%H%M%S')}-{short_sha}"


def _markdown_record_exists(records_dir: Path, record_id: str) -> bool:
    """The harness's own occupancy rule: ``records_dir`` holds the Markdown
    record of that id."""
    return (records_dir / f"{record_id}.md").exists()


def allocate_record_id(
    repo_root: Path,
    records_dir: Path,
    when: _dt.datetime | None = None,
    short_sha: str | None = None,
    occupied: Callable[[Path, str], bool] = _markdown_record_exists,
) -> str:
    """Find the first record ID available to this publication.

    Advance the timestamp by one second while ``occupied(records_dir, record_id)``
    returns true. By default, an existing Markdown record occupies the ID.
    The envelope and yield writers check their own artifacts. The Spot
    predicate treats an existing record as available when its job and
    parsed ``Supersedes`` value match the publication being retried.

    The id carries the short sha alone, so when ``short_sha`` is omitted
    this reads ``HEAD`` and nothing else: no branch lookup and no
    working-tree scan. A caller that records the run samples
    :func:`git_provenance` itself and passes its ``short``.
    """
    when = when or _dt.datetime.now(_dt.timezone.utc)
    if short_sha is None:
        short_sha = _short_sha(_run_git("rev-parse", "HEAD", cwd=repo_root))
    while True:
        record_id = format_record_id(short_sha, when)
        if not occupied(records_dir, record_id):
            return record_id
        when += _dt.timedelta(seconds=1)


# Measurement name -> the ``ok`` results that report it, in result order. A
# result is its own sample: it already holds the reading and the point.
_SamplesByName = dict[str, list[PointResult]]


def _summarize(samples_by_name: _SamplesByName, measure_names: Iterable[str]) -> dict:
    """Min / max / mean / spread in the testbench's measurement order."""
    summary: dict[str, dict] = {}
    for name in measure_names:
        samples = samples_by_name[name]
        if not samples:
            summary[name] = {"n": 0}
            continue
        lo = min(samples, key=lambda r: r.measurements[name])
        hi = max(samples, key=lambda r: r.measurements[name])
        lo_value = lo.measurements[name]
        hi_value = hi.measurements[name]
        mean = sum(r.measurements[name] for r in samples) / len(samples)
        spread_pct = (hi_value - lo_value) / abs(mean) * 100.0 if mean else None
        summary[name] = {
            "n": len(samples),
            "min": lo_value,
            "min_at": lo.point.corner_id,
            "max": hi_value,
            "max_at": hi.point.corner_id,
            "mean": mean,
            "spread_pct": spread_pct,
        }
    return summary


def _limit_failures(
    name: str,
    comparisons: dict[str, Callable[[float, float], bool]],
    limits: dict,
    observed: float | None,
    at: str,
) -> Iterator[dict]:
    """One failure per limit of ``limits`` that ``observed`` violates, in
    their order: the one place a check failure is built, for a point limit
    and a spread limit alike. An undefined observation -- the spread of a
    measurement with no readings, or with a zero mean -- fails each limit it
    is held against."""
    for kind, limit in limits.items():
        if observed is None or comparisons[kind](observed, limit):
            yield {
                "measurement": name,
                "kind": kind,
                "limit": limit,
                "value": observed,
                "at": at,
            }


def _evaluate_checks(
    checks: dict[str, dict],
    samples_by_name: _SamplesByName,
    summary: dict,
) -> list[dict]:
    """Return each measurement's point and spread failures in check order.

    Both kinds take their limits from ``configured_limits``, the selection
    the loader validated (``testbench.validate_checks``), so a limit is
    compared only if it is a number the manifest set (issue #2038)."""
    failures: list[dict] = []
    for name, spec in checks.items():
        # Minimum first. Only configured limits survive; with none, the
        # samples are not read.
        point_limits = configured_limits(spec, POINT_CHECKS)
        if point_limits:
            for result in samples_by_name[name]:
                failures.extend(
                    _limit_failures(
                        name,
                        POINT_CHECKS,
                        point_limits,
                        result.measurements[name],
                        result.point.corner_id,
                    )
                )
        # Grid-level spread checks. max_spread_pct is the usual "this must be
        # stable over PVT" assertion; min_spread_pct is its inverse and exists
        # to prove the harness is actually *moving* the corner -- a measurement
        # that is supposed to be strongly PVT-sensitive but comes back flat
        # means .temp / .lib never took effect.
        failures.extend(
            _limit_failures(
                name,
                SPREAD_CHECKS,
                configured_limits(spec, SPREAD_CHECKS),
                (summary.get(name) or {}).get("spread_pct"),
                "grid",
            )
        )
    return failures


def evaluate_results(
    tb: Testbench, results: list[PointResult], *, expected_points: int | None = None
) -> dict:
    """The PVT verdict of one grid: summary, check failures, points ok, status.

    Shared by :func:`build_record` (the corner CLI's evidence runs and the
    Spot ``record`` command), the corner CLI's ``--no-write`` runs, which
    skip record construction, and the ``run`` command of
    ``sim/harness/spot_campaign.py``, so a runner's exit code and the record
    rebuilt from the same results cannot disagree on what the measurements
    mean. ``expected_points`` defaults to the number of supplied results.
    The Spot runner passes the size of the grid it requested. If the number
    of ``ok`` points differs from the expected count, the status is ``error``
    and any check failures are still returned. Otherwise a violated check
    is ``fail`` and a clean grid is ``pass``. The corner and Spot commands
    share ``VERDICT_EXIT_CODES``. Missing, extra or empty logs take precedence
    over the verdict in the Spot runner.

    Each ``ok`` point counts toward completion, even when it has no
    readings. Summaries and point limits share the available readings
    for each measurement in result order.
    """
    if expected_points is None:
        expected_points = len(results)
    samples_by_name: _SamplesByName = {name: [] for name in tb.measure.keys() | tb.checks.keys()}
    n_ok = 0
    for result in results:
        if result.status != "ok":
            continue
        n_ok += 1
        for name in result.measurements:
            if name in samples_by_name:
                samples_by_name[name].append(result)

    summary = _summarize(samples_by_name, tb.measure)
    failures = _evaluate_checks(tb.checks, samples_by_name, summary)
    if n_ok != expected_points:
        status = "error"
    elif failures:
        status = "fail"
    else:
        status = "pass"
    return {"summary": summary, "failures": failures, "n_ok": n_ok, "status": status}


def _models_staged_summary(results: list[PointResult]) -> object:
    """Collapse the per-point worker-reported staging states to one record value.

    ``True``/``False`` when every receipt agrees, ``None`` when no receipt
    carried the metadata (older klt), the string ``"mixed"`` when the reports
    disagree. Kept separate from ``environment.pdk`` (the *local* PDK the
    request was built against) so worker evidence stays distinguishable from
    client metadata.
    """
    states = {r.models_staged for r in results}
    if len(states) == 1:
        return states.pop()
    return "mixed"


def models_staged_state(staged) -> str:
    """Short per-point label for a worker-reported staging state."""
    if staged is True:
        return "staged"
    if staged is False:
        return "image models"
    return "unknown"


def models_staged_text(staged) -> str:
    """The one-line Markdown summary of the worker-reported staging state."""
    if staged is True:
        return ("staged from this client (`options.stage_model_inputs`: the "
                "worker ran the submitted model closure)")
    if staged is False:
        return "fleet image models (nothing staged; the worker ran its own PDK tree)"
    if staged == "mixed":
        return "mixed worker reports (each point's state is listed with its batch job below)"
    return "unknown (the receipt omits the worker staging field)"


def runtime_metadata() -> dict:
    """The host-probed half of a record's ``environment``.

    Which harness, Python, platform, host and user produced a run. Sampled
    where the run happens: the corner CLI calls :func:`environment`, and
    the Spot ``run`` command writes it into
    ``results.json`` for ``record`` to read back on the submitting worker,
    which never probes its own host for a run that happened elsewhere.
    """
    try:
        user = getpass.getuser()
    except Exception:  # pragma: no cover - unusual environments
        user = "unknown"
    return {
        "harness_version": HARNESS_VERSION,
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "host": socket.gethostname(),
        "user": user,
    }


def environment(
    pdk: Pdk,
    ngspice: str,
    repo_root: Path,
    git: dict | None = None,
    pdk_provenance: dict | None = None,
) -> dict:
    """Reproducibility provenance for the record.

    This host's :func:`runtime_metadata`, the PDK and ngspice the run used,
    and its git provenance. ``git`` should be sampled *before* the run
    starts: the record must describe the tree the netlist came from, not the
    tree after the run wrote its evidence out of it. ``pdk_provenance`` is
    likewise the ``pdk.provenance()`` captured at run start, whose revision
    the decks cite.
    """
    env = runtime_metadata()
    env["ngspice"] = ngspice
    env["pdk"] = pdk_provenance if pdk_provenance is not None else pdk.provenance()
    env["git"] = git if git is not None else git_provenance(repo_root)
    return env


def matrix_conformance(tb: Testbench, points: list[PvtPoint]) -> dict:
    """Is this run the full PVT (x rate) matrix CLAUDE.md/sim/README.md
    mandates, or a subset?

    ``sim/README.md`` requires every record's *Corner matrix run* field to be
    the full matrix (−40/27/125 °C, ±10 % supply, the five MOS process
    corners) unless the record states why a subset was used, plus -- for a
    testbench that declares a ``rates_mbps`` axis -- every declared rate.
    This returns what is missing so the CLI can insist on a written
    justification instead of quietly recording a thinner run.

    The process axis is checked by name against
    :data:`REQUIRED_PROCESS_CORNERS`: a selection missing any of them is a
    subset however many other corners it holds, and one that holds them all
    is full whatever it adds.
    """
    temps = {round(p.temp_c, 6) for p in points}
    supplies = {round(p.vdd, 6) for p in points}
    process = {p.corner.name for p in points}
    rates = {round(p.rate_mbps, 6) for p in points if p.rate_mbps is not None}

    required_temps = {round(t, 6) for t in DEFAULT_TEMPERATURES_C}
    required_rates = {round(r, 6) for r in tb.rates_mbps}

    missing: list[str] = []
    missing_temps = required_temps - temps
    if missing_temps:
        missing.append(
            "temperature: missing "
            + ", ".join(f"{format_axis_label(t)} C" for t in sorted(missing_temps))
        )
    # The requested grid already has finite rails. The wider reference
    # range can still overflow, in which case no finite grid can cover it.
    try:
        required_supplies = supply_points(tb.nominal_supply_v, DEFAULT_SUPPLY_TOLERANCE)
    except ValueError:
        missing.append(
            f"supply: missing ±{DEFAULT_SUPPLY_TOLERANCE:.0%} range "
            f"(reference rail overflows at {tb.nominal_supply_v} V nominal)"
        )
    else:
        missing_supplies = set(required_supplies) - supplies
        if missing_supplies:
            missing.append(
                "supply: missing "
                + ", ".join(f"{v:.2f} V" for v in sorted(missing_supplies))
            )
    missing_corners = [name for name in REQUIRED_PROCESS_CORNERS if name not in process]
    if missing_corners:
        missing.append(
            "process: missing MOS corner"
            + ("s " if len(missing_corners) > 1 else " ")
            + ", ".join(missing_corners)
        )
    missing_rates = required_rates - rates
    if missing_rates:
        missing.append(
            "rate: missing "
            + ", ".join(f"{format_axis_label(r)} Mbps/lane" for r in sorted(missing_rates))
        )

    return {"full": not missing, "missing": missing}


def _testbench_source(tb: Testbench) -> str:
    """Repository-relative fragment path for the snapshot and Markdown citations.

    The Spot receipt keeps only the basename in its ``netlist`` field.
    """
    return str(tb.netlist.relative_to(tb.experiment_dir.parent.parent))


def build_record(
    tb: Testbench,
    points: list[PvtPoint],
    results: list[PointResult],
    env: dict,
    record_id: str,
    started_utc: str,
    wall_seconds: float,
    claim: str = "",
    supersedes: str = "",
    statistical_convention: str = "",
    subset_reason: str = "",
    backend: str = "local",
    *,
    conformance: dict | None = None,
    testbench_provenance: dict | None = None,
) -> dict:
    """Assemble the record dict from a grid's results and a prepared environment.

    ``env`` is an :func:`environment` dict the caller sampled where the run
    happened: the corner CLI probes its own host, the Spot ``record``
    command passes what the job collected in its receipt. Record
    construction never probes the host itself, so a record rebuilt on
    another machine cannot pick up that machine's PDK or identity.

    ``conformance`` is a :func:`matrix_conformance` result the caller
    already holds for ``tb`` and ``points``: the corner CLI passes the one
    that admitted the run, so the record's ``matrix`` field is that
    decision rather than a second check over the same points. Omitted, it
    is calculated here for a caller that assembles a record without one --
    the Spot ``record`` command, which rebuilds from collected results in a
    separate process from the run that checked the grid.

    ``testbench_provenance`` is a :meth:`Testbench.provenance` dict the
    caller already collected: both publication paths -- the Spot ``record``
    command and the corner CLI -- pass the one built from their capture of
    the SPICE inputs (:func:`capture_inputs`), so the record cites the hashes
    the receipt was checked against and the snapshot freezes. A caller that
    omits it gets the testbench's own, read and hashed here.
    """
    if conformance is None:
        conformance = matrix_conformance(tb, points)
    verdict = evaluate_results(tb, results)

    corners = []
    seen = set()
    for point in points:
        if point.corner.name not in seen:
            seen.add(point.corner.name)
            corners.append(
                {
                    "name": point.corner.name,
                    "sections": list(point.corner.sections),
                    "description": point.corner.description,
                }
            )

    rates = sorted({p.rate_mbps for p in points if p.rate_mbps is not None})

    env = dict(env)
    if backend != "local":
        # A batch-run record is told apart from a local one by its backend and
        # per-point job ids; `ngspice` is the version the runner reported.
        env["backend"] = backend
        # What the worker *reported* about its model inputs -- separate from
        # env["pdk"], which is the local PDK the request was built against.
        env["models_staged"] = _models_staged_summary(results)

    return {
        "record_id": record_id,
        "experiment": tb.experiment,
        "status": verdict["status"],
        "started_utc": started_utc,
        "wall_seconds": round(wall_seconds, 2),
        "claim": claim or tb.claim,
        "supersedes": supersedes,
        "statistical_convention": statistical_convention,
        "subset_reason": subset_reason,
        "matrix": conformance,
        "testbench_source": _testbench_source(tb),
        "testbench": testbench_provenance if testbench_provenance is not None else tb.provenance(),
        "environment": env,
        "grid": {
            "corners": corners,
            "temperatures_c": sorted({p.temp_c for p in points}),
            "supplies_v": sorted({p.vdd for p in points}),
            "rates_mbps": rates,
            "points": len(points),
            "points_ok": verdict["n_ok"],
        },
        "checks": {
            "spec": tb.checks,
            "passed": not verdict["failures"],
            "failures": verdict["failures"],
        },
        "summary": verdict["summary"],
        "points": [r.as_dict() for r in results],
    }


def _fmt(value) -> str:
    """Human-readable scalar for the Markdown record.

    Both ``None`` (this module's own "missing" sentinel) and NaN (the
    sentinel ``sim/compare_records.py`` uses for unparseable/missing table
    cells) render as ``"n/a"``.
    """
    if value is None:
        return "n/a"
    if isinstance(value, float):
        if value != value:  # NaN
            return "n/a"
        if value != 0 and (abs(value) < 1e-3 or abs(value) >= 1e5):
            return f"{value:.6e}"
        return f"{value:.6g}"
    return str(value)


def console_grid_lines(
    grid: ResolvedGrid, jobs: int, *, sort_corners_and_supplies: bool = False
) -> list[str]:
    """Format the startup grid rows for the console.

    Shared by ``sim/harness/cli.py`` and the ``run`` command of
    ``sim/harness/spot_campaign.py``. Both pass the resolved grid their
    points were built from, so the display cannot disagree with the grid
    that runs. Axes are listed in resolved order; the rate row appears only
    for a grid with a rate axis. ``sort_corners_and_supplies`` lists the
    process corners alphabetized and the supply rails distinct and sorted
    (the Spot ``run`` display, where rails that coincide after rounding read
    once). Each caller keeps its own experiment, PDK, DUT and provenance
    lines around these rows.
    """
    corners = [corner.name for corner in grid.corners]
    supplies = list(grid.supplies)
    if sort_corners_and_supplies:
        corners = sorted(set(corners))
        supplies = sorted(set(supplies))
    lines = [
        f"corners   : {', '.join(corners)}",
        f"temps (C) : {', '.join(_fmt(t) for t in grid.temperatures_c)}",
        f"supply (V): {', '.join(_fmt(v) for v in supplies)} "
        f"(nominal {_fmt(grid.nominal_supply_v)} +/-{grid.supply_tolerance * 100:g}%)",
    ]
    if grid.rates_mbps:
        lines.append(f"rate (Mbps/lane): {', '.join(_fmt(r) for r in grid.rates_mbps)}")
    lines.append(f"points    : {len(grid.points)}  (jobs={jobs})")
    return lines


def console_progress_row(
    result: PointResult,
    completed: int,
    total: int,
    measure_names: Iterable[str],
) -> str:
    """Format one per-point progress row with measurements in the supplied order.

    Shared by ``sim/harness/cli.py`` and the ``run`` command of
    ``sim/harness/spot_campaign.py`` through :func:`progress_callback`, which
    holds the per-run completion count.
    """
    flag = {"ok": "ok  ", "failed": "FAIL", "error": "ERR "}[result.status]
    if result.status == "ok":
        detail = "  ".join(
            f"{name}={_fmt(result.measurements[name])}"
            for name in measure_names
            if name in result.measurements
        )
    else:
        detail = result.message
    return f"[{completed:>3}/{total}] {flag} {result.point.corner_id:<32} {detail}"


def progress_callback(
    total: int,
    measure_names: Iterable[str],
    emit: Callable[[str], object] = print,
) -> Callable[[PointResult], None]:
    """Return an ``on_result`` callback that sends one progress row to ``emit``.

    Each call returns a new callback with its own completion count. The Spot
    runner's ``emit`` writes the row and newline together to keep rows from
    interleaving when callbacks fire inside worker threads.
    """
    completed = 0

    def progress(result: PointResult) -> None:
        nonlocal completed
        completed += 1
        emit(console_progress_row(result, completed, total, measure_names))

    return progress


def console_summary_lines(
    summary: dict[str, dict],
    failures: list[dict],
    *,
    include_header: bool = True,
) -> list[str]:
    """Format console measurement summary rows and check-failure diagnostics.

    Shared by ``sim/harness/cli.py`` and both ``sim/harness/spot_campaign.py``
    commands (``run`` and ``record``). Callers keep their own count/timing
    heading, stderr warnings, and trailing lines; ``include_header=False``
    preserves Spot ``record``'s headerless output.
    """
    lines: list[str] = []
    if include_header:
        lines.append(
            f"  {'measurement':<16}{'min':>16}{'max':>16}{'mean':>16}{'spread %':>12}"
        )
    for name, stats in summary.items():
        if not stats.get("n"):
            lines.append(f"  {name:<16}{'no data':>16}")
            continue
        lines.append(
            f"  {name:<16}{_fmt(stats['min']):>16}{_fmt(stats['max']):>16}"
            f"{_fmt(stats['mean']):>16}{_fmt(stats['spread_pct']):>12}"
        )
    for failure in failures:
        lines.append(
            f"  CHECK FAIL {failure['measurement']} {failure['kind']}="
            f"{_fmt(failure['limit'])} got {_fmt(failure['value'])} at {failure['at']}"
        )
    return lines


class RecordExists(RuntimeError):
    """Refused to overwrite an existing append-only record."""


def _create_exclusive(path: Path, payload: str, message: str) -> None:
    """Shared append-only writer: create ``path`` and write ``payload`` in one
    step, or raise :class:`RecordExists` if it is already there.

    The destination is opened with ``"x"`` (``O_CREAT | O_EXCL``), so claiming
    the name and writing it are one operation: of two writers reaching the
    same record-id at once, exactly one gets the file and the other gets
    :class:`RecordExists`, where a check-then-write pair could both pass the
    check and then both write (issue #575). Every evidence writer below calls
    this with its payload fully prepared -- the inputs are read and rendered
    *before* the destination is claimed, so an input failure leaves no empty
    evidence file behind.

    ``payload`` is text, written as the bytes ``Path.write_text`` produces (in
    the platform default encoding).
    """
    try:
        with path.open("x") as handle:
            handle.write(payload)
    except FileExistsError:
        raise RecordExists(message) from None


def capture_inputs(tb: Testbench) -> SpiceInputs:
    """Read each of ``tb``'s SPICE inputs once: the testbench fragment and,
    when the manifest names one, the DUT it includes.

    A publication captures them where it collects the record's provenance and
    hands the capture to both writers: the Markdown cites each digest and the
    snapshot freezes the text it was computed from, so a file an edit swaps in
    between is described by neither (issue #654). Each input's digest and text
    come from one read (:func:`sim.harness.provenance.digest_and_text`).
    """
    return SpiceInputs(
        netlist=SpiceInput(*digest_and_text(tb.netlist)),
        dut=None if tb.dut is None else SpiceInput(*digest_and_text(tb.dut)),
    )


def dut_digest_drift(results: list[PointResult], inputs: SpiceInputs) -> list[PointResult]:
    """The ``results`` whose deck or body cited a DUT digest other than the
    one ``inputs`` captured, in grid order; empty when every one agrees.

    A grid reads and hashes its DUT once and every deck and body it writes
    cites that read's digest (``runner._prepare_dut``, issue #710), but
    ngspice and ``klt sim`` open the included file by path when they run,
    so an edit landing between that read and the run is simulated without
    being cited. Each result carries the digest its netlist cited
    (``PointResult.dut_sha256``); a publication compares it with the capture
    its record and snapshot are written from and records nothing on a
    mismatch, rather than cite bytes the decks do not name. A result that
    cites no digest on a testbench that has a DUT is a mismatch too:
    nothing then vouches for the bytes its simulator read. A testbench with
    no DUT captures none and cites none.
    """
    captured = inputs.dut.sha256 if inputs.dut is not None else ""
    return [r for r in results if r.dut_sha256 != captured]


def capture_unchanged_inputs(tb: Testbench, results: list[PointResult]) -> SpiceInputs:
    """:func:`capture_inputs` for a publication of ``results``, refused with
    ``ValueError`` when either input is no longer the one the grid ran.

    Both grid runners -- the corner CLI and a Spot campaign's ``run`` -- call
    this once when the grid returns and hand the capture to their writers,
    so the check, the cited digests and the frozen text come from one read
    of each file. It raises before anything is stored or written.

    The DUT is held to the digest the decks or bodies cited
    (:func:`dut_digest_drift`, issue #710). The fragment is held to the text
    ``load`` validated (``Testbench.netlist_text``), an empty one included:
    the simulators open it by path as they do the DUT, so a fragment that
    has changed since is not known to be the stimulus behind the readings
    (issue #1940). That comparison is of decoded text, so an edit to line
    endings alone, or one restored before this capture, passes it. The
    digests cited stay those of the raw bytes.
    """
    inputs = capture_inputs(tb)
    drift = dut_digest_drift(results, inputs)
    if drift:
        cited = ", ".join(sorted({r.dut_sha256 or "<none>" for r in drift}))
        raise ValueError(
            f"the DUT netlist {tb.dut_path} changed during the run: the "
            f"generated netlists of {len(drift)} of {len(results)} points cite "
            f"sha256 {cited}, not the file's current digest; nothing recorded "
            "-- re-run against a stable DUT"
        )
    if inputs.netlist.text != tb.netlist_text:
        raise ValueError(
            f"the testbench netlist {tb.netlist} changed during the run: its "
            "text is no longer the text the harness loaded and validated "
            "before the grid; nothing recorded -- re-run against a stable "
            "testbench"
        )
    return inputs


def write_netlist_snapshot(
    tb: Testbench, experiment_dir: Path, record_id: str, *, inputs: SpiceInputs | None = None
) -> Path:
    """Freeze the DUT netlist for this record.

    ``sim/README.md``: ``netlist-snapshots/<record-id>.spice`` is "the frozen
    DUT netlist used for this record", so later edits to ``testbench/`` never
    change what an existing record refers to.

    ``inputs`` is the capture a publication took of ``tb``'s SPICE inputs
    (:func:`capture_inputs`) when it collected the record's provenance: the
    snapshot freezes that text under those digests, so it and the record
    describe the same bytes (issue #654). Omitted, the inputs are captured
    here, each read once for both.
    """
    if inputs is None:
        inputs = capture_inputs(tb)
    out_dir = experiment_dir / SNAPSHOT_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{record_id}.spice"
    header = "\n".join(
        [
            f"* Frozen netlist snapshot for record {record_id}",
            f"* source     : {_testbench_source(tb)}",
            f"* sha256     : {inputs.netlist.sha256}",
            "* This is a verbatim copy taken at record time. Do not edit.",
            "",
        ]
    )
    body = inputs.netlist.text
    if tb.dut is not None:
        # The DUT is a separate file the testbench only .includes, so a
        # testbench-only snapshot would not actually freeze the circuit this
        # record measured. sim/README.md calls this file "the frozen DUT
        # netlist used for this record", so the DUT belongs inside it.
        dut_path, dut_class = tb.dut_identity()
        body += "\n".join(
            [
                "",
                "* ---------------------------------------------------------------",
                f"* DUT netlist included by this testbench ({dut_class})",
                f"* source     : {dut_path}",
                f"* sha256     : {inputs.dut.sha256}",
                "* ---------------------------------------------------------------",
                "",
                inputs.dut.text,
            ]
        )
    _create_exclusive(
        path, header + body, f"{path} already exists; append-only evidence is never rewritten"
    )
    return path


def _corner_matrix_lines(record: dict) -> list[str]:
    grid = record["grid"]
    lines = [
        "- **Corner matrix run**:",
        "  - Process: " + ", ".join(c["name"] for c in grid["corners"]),
        "  - Temperature: "
        + ", ".join(f"{format_axis_label(t)} °C" for t in grid["temperatures_c"]),
        "  - Supply: " + ", ".join(f"{v:.2f} V" for v in grid["supplies_v"]),
    ]
    if grid["rates_mbps"]:
        lines.append(
            "  - Rate: "
            + ", ".join(f"{format_axis_label(r)} Mbps/lane" for r in grid["rates_mbps"])
        )
    axes = "process × temperature × supply" + (" × rate" if grid["rates_mbps"] else "")
    lines.append(
        f"  - {grid['points']} point full-factorial grid ({axes}), {grid['points_ok']} completed"
    )
    if record["matrix"]["full"]:
        lines.append(
            "  - Full PVT matrix per CLAUDE.md (−40/27/125 °C, ±10 % supply, "
            "process corners" + (", every declared rate" if grid["rates_mbps"] else "") + ")."
        )
    else:
        lines.append("  - **Subset of the mandated PVT matrix.** Gaps: "
                     + "; ".join(record["matrix"]["missing"]) + ".")
        lines.append("  - Justification: " + record["subset_reason"])
    return lines


def _operating_point_label(rate_mbps: float) -> str:
    """``742.5`` -> ``target (720p60)``, ``270.0`` -> ``fallback (480p)``,
    anything else -> ``custom`` -- see spec/tmds-tx.md §1.
    """
    if abs(rate_mbps - RATE_TARGET_MBPS) < 1e-6:
        return "target (720p60)"
    if abs(rate_mbps - RATE_FALLBACK_MBPS) < 1e-6:
        return "fallback (480p)"
    return "custom"


def _operating_point_lines(record: dict) -> list[str]:
    """Render operating point and transient settings for a rate-bearing grid.

    A transient without a rate axis still records its chosen method. A
    manifest setting carries its source because an included netlist can
    override a manifest option. The explicit run selection follows all includes.

    A rate-bearing grid requires the manifest's transient settings. Of the
    times checked by ``validate_transient``, only ``tmax_s`` may be absent.
    """
    rates = record["grid"]["rates_mbps"]
    method = record["testbench"].get("solver_method")
    method_setting = f"method={method}" if method else ""
    source = record["testbench"].get("solver_method_source")
    if source and method:
        method_setting += f" ({source})"
    if not rates:
        return [f"- **Transient settings**: {method_setting}"] if method_setting else []
    labels = ", ".join(
        f"{format_axis_label(r)} Mbps/lane ({_operating_point_label(r)})" for r in rates
    )
    lines = [f"- **Operating point**: {labels}"]
    t = record["testbench"]["transient"]
    settings = []
    for key in TRAN_TIME_TOKENS:
        value = t.get(key) if key == "tmax_s" else t[key]
        settings.append(f"{key.removesuffix('_s')}={_fmt(value)}s")
    settings.extend(f"{key}={_fmt(t.get(key))}" for key in TRAN_TOLERANCES)
    if method_setting:
        settings.append(method_setting)
    # Per-rate windows (issue #405): when a rate maps to its own tstop, the
    # default tstop above no longer describes every point's deck, so each
    # mapped rate's actual window is spelled out beside it.
    tstop_by_rate = t.get("tstop_s_by_rate") or {}
    if tstop_by_rate:
        per_rate = ", ".join(
            f"{_fmt(v)}s@{format_axis_label(float(rate))} Mbps"
            for rate, v in sorted(tstop_by_rate.items(), key=lambda kv: -float(kv[0]))
        )
        settings.append(f"tstop-per-rate=({per_rate})")
    if t.get("pattern"):
        settings.append(f"pattern={t['pattern']}")
    lines.append("- **Transient settings**: " + " ".join(settings))
    return lines


def _result_lines(record: dict) -> list[str]:
    def row(corner: str, cells: Iterable[str], verdict: str) -> str:
        # The comparison reader splits rows on line breaks and cells on pipes.
        verdict = " ".join(verdict.splitlines()).replace("|", "&#124;")
        return f"  | {corner} | {' | '.join(cells)} | {verdict} |"

    measure_names = record["summary"].keys()
    failures_at: dict[str, list[str]] = {}
    for failure in record["checks"]["failures"]:
        failures_at.setdefault(failure["at"], []).append(
            f"{failure['measurement']} {failure['kind']}={_fmt(failure['limit'])} "
            f"(got {_fmt(failure['value'])})"
        )

    lines = ["- **Result**:", ""]
    lines.append(row("corner-id", measure_names, "pass/fail"))
    lines.append("  |---|" + "---|" * (len(measure_names) + 1))
    for point in record["points"]:
        cells = [_fmt(point["measurements"].get(name)) for name in measure_names]
        problems = failures_at.get(point["corner_id"], [])
        if point["status"] != "ok":
            verdict = f"ERROR — {point.get('message', point['status'])}"
        elif problems:
            verdict = "FAIL — " + "; ".join(problems)
        else:
            verdict = "PASS"
        lines.append(row(f"`{point['corner_id']}`", cells, verdict))

    grid_failures = failures_at.get("grid", [])
    if grid_failures:
        lines.append("")
        lines.append("  Grid-level check failures: " + "; ".join(grid_failures) + ".")

    lines.append("")
    lines.append("  Spread across the grid:")
    lines.append("")
    lines.append("  | measurement | min | max | mean | spread % | limits |")
    lines.append("  |---|---|---|---|---|---|")
    for name, stats in record["summary"].items():
        spec = record["checks"]["spec"].get(name, {})
        limits = ", ".join(
            f"{key}={_fmt(spec[key])}"
            for key in (*POINT_CHECKS, *SPREAD_CHECKS)
            if key in spec
        ) or "—"
        if not stats.get("n"):
            lines.append(f"  | `{name}` | no data | | | | {limits} |")
            continue
        lines.append(
            f"  | `{name}` | {_fmt(stats['min'])} (`{stats['min_at']}`) "
            f"| {_fmt(stats['max'])} (`{stats['max_at']}`) "
            f"| {_fmt(stats['mean'])} | {_fmt(stats['spread_pct'])} | {limits} |"
        )

    verdict = {"pass": "PASS", "fail": "FAIL", "error": "ERROR"}[record["status"]]
    lines.append("")
    lines.append(f"  - **Overall: {verdict}**")
    return lines


def campaign_lines(campaign: dict) -> list[str]:
    """``## Campaign`` -- how a record produced off this host was executed.

    Rendered only when a record carries a ``campaign`` block (a Spot
    ``repo-script`` job, ``sim/harness/spot_campaign.py``): the job identity,
    the image and instance it ran on, the script and source commit it ran,
    and the public-safe job envelope committed beside the record. Nothing in
    it names a storage location; ``sim/README.md`` (``Spot campaigns``) owns
    the field list.
    """
    envelope = campaign["envelope"]
    grid = envelope["campaign"]
    retries = envelope.get("retry_count")
    pin = envelope.get("image_pin_digest")
    return [
        "## Campaign",
        "",
        "- Kind: `repo-script` job on the Spot batch fleet",
        f"- Job: `{envelope['job']}` (group `{envelope['group']}`, shard "
        f"`{envelope['shard']}`), image profile `{envelope['image_profile']}`, "
        f"{envelope['capacity']}",
        f"- Instance: `{envelope['instance_type']}`, image `{envelope['image_id']}`"
        + (f" (pin digest `{pin}`)" if pin else ""),
        (
            f"- Script: `{' '.join([envelope['script'], *envelope['args']])}` at "
            if envelope.get("args_verified", True)
            else f"- Script: `{envelope['script']}` (arguments not verified: this "
            f"result predates the recorded request; {grid['workers']} worker(s) "
            "observed) at "
        )
        + f"commit `{envelope['commit']}`",
        f"- Source tarball sha256: `{envelope['source_sha256']}`",
        f"- Exit code {envelope['exit_code']}; job wall {envelope['wall_seconds']} s "
        f"(grid {_fmt(grid['grid_wall_seconds'])} s on {grid['workers']} "
        f"worker(s)); retries {'unknown' if retries is None else retries}",
        f"- Job envelope (public-safe): `{campaign['envelope_rel']}`",
    ]


def _batch_job_lines(record: dict) -> list[str]:
    """One ``batch job`` line per point that names a job, in grid order.

    The worker provenance is read from the point rows, the record's own copy
    of it (``corner_id``, ``batch_job_id``, ``models_staged``); a point whose
    report named no job gets no line. Under a ``mixed`` grid each line
    carries that point's worker-reported staging state.
    """
    mixed = record["environment"].get("models_staged") == "mixed"
    lines = []
    for point in record["points"]:
        job_id = point.get("batch_job_id")
        if not job_id:
            continue
        suffix = ""
        if mixed and "models_staged" in point:
            suffix = f" -- model inputs: {models_staged_state(point['models_staged'])}"
        lines.append(f"  - batch job `{job_id}`: `{point['corner_id']}`{suffix}")
    return lines


def supersedes_line(supersedes: str) -> str:
    """Format a record's **Supersedes** field line.

    The text is written as supplied, and ``(none)`` stands for an empty one.
    A reader sees that line through ``evidence_lint.parse_fields``, which
    strips it, so compare two of these lines by their parsed value.
    """
    return f"- **Supersedes**: {supersedes or '(none)'}"


def render_record(record: dict, experiment: str) -> str:
    """Render the ratified ``records/<record-id>.md`` summary.

    After :func:`build_record`, the caller must attach the result of
    :func:`evidence_store.store_run` as ``stored_evidence``.

    Field set and order follow ``sim/README.md``: Record ID, Claim, Netlist
    provenance, Corner matrix run, [Operating point, Transient settings --
    or method alone for a rateless transient], Statistical convention, Result, Links,
    Timestamp / author, Supersedes. A record that carries a ``campaign``
    block (``sim/harness/spot_campaign.py``) adds a ``## Campaign`` section
    after the evidence tables, and names its own front end in the footer
    (``written_by``, default ``sim/run_corners.py``).
    """
    record_id = record["record_id"]
    env = record["environment"]
    tb = record["testbench"]
    stored = record["stored_evidence"]
    git = env["git"]
    pdk = env["pdk"]
    netlist = record["testbench_source"]
    manifest = f"sim/{experiment}/{TESTBENCH_DIRNAME}/{MANIFEST_NAME}"

    if tb.get("dut"):
        provenance = (
            f"{tb['dut_provenance_class']} — DUT `{tb['dut']}` "
            f"(sha256 `{tb['dut_sha256']}`), driven by "
            f"`{netlist}`"
        )
    else:
        provenance = f"schematic (`{netlist}`)"
    if git["dirty"]:
        provenance += (
            f" — **taken against a dirty working tree** at commit `{git['commit']}`; "
            "not citable as a clean-tree result"
        )

    lines = [
        f"# Record {record_id}",
        "",
        f"- **Record ID**: {record_id}",
        f"- **Claim**: {record['claim'] or 'harness self-verification — no spec claim'}",
        f"- **Netlist provenance**: {provenance}",
    ]
    lines += _corner_matrix_lines(record)
    lines += _operating_point_lines(record)
    lines.append(
        "- **Statistical convention**: "
        + (record["statistical_convention"]
           or "N/A (corner-matrix claim, not a distribution claim)")
    )
    lines += _result_lines(record)
    lines += [
        "- **Links**:",
        f"  - Testbench: `{netlist}`, `{manifest}`",
    ]
    if tb.get("dut"):
        lines.append(f"  - DUT netlist: `{tb['dut']}`")
    lines += [
        f"  - Netlist snapshot: `sim/{experiment}/{SNAPSHOT_DIR}/{record_id}.spice`",
        f"  - Stored evidence manifest: `{stored['manifest']}`",
        f"- **Timestamp / author**: {record['started_utc']}, {env['user']}",
        supersedes_line(record["supersedes"]),
        "",
        "## Environment",
        "",
        "Everything needed to re-run this record:",
        "",
        f"- PDK: {pdk.get('variant')} @ open_pdks `{pdk.get('open_pdks_version')}`"
        f" ({pdk.get('path')}, found via {pdk.get('discovered_via')})",
        f"- ngspice: {env['ngspice']}",
    ]
    if env.get("backend"):
        lines.append(
            f"- Backend: {env['backend']}; the ngspice version above is the one the runner reported"
        )
        lines += _batch_job_lines(record)
        lines.append(f"- Model inputs: {models_staged_text(env.get('models_staged'))}")
    lines += [
        f"- Harness: sim/harness {env['harness_version']}, python {env['python']}",
        f"- git: `{git['commit']}` on `{git['branch']}`"
        + (" (dirty)" if git["dirty"] else " (clean)"),
        f"- Testbench netlist sha256: `{tb['netlist_sha256']}`",
    ]
    if tb.get("dut"):
        lines.append(f"- DUT netlist: `{tb['dut']}` sha256 `{tb['dut_sha256']}`")
    lines += [
        f"- Manifest sha256: `{tb['manifest_sha256']}`",
        f"- Wall time: {record['wall_seconds']} s",
        "",
        "Per-corner model sections used:",
        "",
    ]
    for corner in record["grid"]["corners"]:
        lines.append(f"- `{corner['name']}`: {' '.join(corner['sections'])}")
    lines.append("")
    lines += evidence_store.stored_evidence_lines(stored)
    if record.get("campaign"):
        lines += campaign_lines(record["campaign"])
    lines += [
        "",
        "---",
        "",
        f"Written by `{record.get('written_by', 'sim/run_corners.py')}`. "
        "Append-only: never edit or delete this",
        "file — a re-run or correction mints a new record-id and points back here",
        "via **Supersedes** (see `sim/README.md`).",
        "",
    ]
    return "\n".join(lines)


def write_record(record: dict, experiment_dir: Path) -> Path:
    """Write ``records/<record-id>.md``; never overwrite an existing record."""
    out_dir = experiment_dir / RECORDS_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{record['record_id']}.md"
    body = render_record(record, experiment_dir.name)
    _create_exclusive(
        path, body, f"{path} already exists; records are append-only -- mint a new record-id"
    )
    return path
