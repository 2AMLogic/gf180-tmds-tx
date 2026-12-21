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
import platform
import re
import socket
import sys
from collections.abc import Callable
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
from .runner import PointResult, filter_progress_trace
from .testbench import SpiceInput, SpiceInputs, Testbench, digest_and_text

#: Subdirectories of ``sim/<experiment-slug>/`` defined by ``sim/README.md``.
#: The three evidence directories are ``sim/harness/evidence_lint.py``'s own
#: constants, imported rather than repeated, so this writer and the checker
#: that reads its output cannot disagree about the layout; ``TESTBENCH_DIR``
#: is the writer's alone (the checker does not look inside it).
TESTBENCH_DIR = "testbench"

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


def _status_porcelain(repo_root: Path) -> str:
    """``git status --porcelain``, stripped only of trailing newlines.

    Deliberately not :func:`_run_git`: its ``.strip()`` trims the whole
    multi-line output, eating the leading space of an unstaged ``" M"`` /
    ``" D"`` code when that is the first line, which leaves ``line[3:]`` one
    character short and defeats the ignore match (issue #100).
    """
    result = _git(repo_root, "status", "--porcelain")
    if result is None or result.returncode != 0:
        return ""
    return result.stdout.rstrip("\n")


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
    for line in _status_porcelain(repo_root).splitlines():
        path = line[3:].strip().strip('"')
        # Renames read "old -> new"; the destination is what matters here.
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        if path and not ignore.match(path):
            return True
    return False


def git_identity(repo_root: Path) -> dict:
    """The checkout's HEAD ``commit`` (full and ``short``) and ``branch``, each
    ``"unknown"`` when git cannot answer.

    :func:`git_provenance` adds the working-tree check on top of this. A
    caller that records a run made from a known commit and takes its dirty
    flag from that commit -- the Spot campaign recorder -- reads this instead,
    and never pays for a checkout-wide ``git status`` it would discard.
    """
    commit = _run_git("rev-parse", "HEAD", cwd=repo_root)
    return {
        "commit": commit or "unknown",
        "short": (commit[:7] if commit else "unknown"),
        "branch": _run_git("rev-parse", "--abbrev-ref", "HEAD", cwd=repo_root) or "unknown",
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
    git: dict | None = None,
    occupied: Callable[[Path, str], bool] = _markdown_record_exists,
) -> str:
    """Mint a fresh, unused ``<record-id>``.

    Append-only: if a record with this id already exists (same second, same
    commit) we advance the timestamp until the id is free rather than
    overwriting or inventing a non-conforming suffix.

    ``occupied(records_dir, record_id)`` is that "already exists" test over
    the directory the caller writes into -- the harness's Markdown record
    by default. The ``klt`` envelope and yield writers
    (``sim/run_envelope.py``, ``sim/cml-driver-mismatch/run_yield.py``)
    pass the rule for the artifacts they write, so each keeps the
    append-only check its own files need while sharing this one loop.

    ``git`` defaults to :func:`git_identity`, not :func:`git_provenance`:
    the id carries the sha alone, so an allocation that only mints never
    pays for the working-tree scan. A caller that records the run -- and so
    needs ``dirty`` for the record body -- samples the full provenance
    itself and hands it in.
    """
    when = when or _dt.datetime.now(_dt.timezone.utc)
    short_sha = (git or git_identity(repo_root))["short"]
    while True:
        record_id = format_record_id(short_sha, when)
        if not occupied(records_dir, record_id):
            return record_id
        when += _dt.timedelta(seconds=1)


def _summarize(ok_results: list[PointResult], measure_names: list[str]) -> dict:
    """Min / max / mean / spread of each measurement across the PVT grid.

    ``ok_results`` are the grid's ``ok`` results in grid order, selected
    once by :func:`evaluate_results` -- the one place a point's eligibility
    is decided, so the summary cannot adopt a reading the limit checks or
    the completion count reject. A result without a measurement is left out
    of that measurement's summary alone.
    """
    summary: dict[str, dict] = {}
    for name in measure_names:
        samples = [(r.measurements[name], r.point) for r in ok_results if name in r.measurements]
        if not samples:
            summary[name] = {"n": 0}
            continue
        lo_value, lo_point = min(samples, key=lambda s: s[0])
        hi_value, hi_point = max(samples, key=lambda s: s[0])
        mean = sum(v for v, _ in samples) / len(samples)
        spread_pct = (hi_value - lo_value) / abs(mean) * 100.0 if mean else None
        summary[name] = {
            "n": len(samples),
            "min": lo_value,
            "min_at": lo_point.corner_id,
            "max": hi_value,
            "max_at": hi_point.corner_id,
            "mean": mean,
            "spread_pct": spread_pct,
        }
    return summary


def _evaluate_checks(
    checks: dict[str, dict],
    ok_results: list[PointResult],
    summary: dict,
) -> list[dict]:
    """Return a list of check failures (empty list == everything passed).

    The point-level limits read ``ok_results`` -- the grid's ``ok`` results
    in grid order, selected once by :func:`evaluate_results` -- and the
    spread limits read the ``summary`` built from that same list. A result
    without the measurement contributes no reading to that limit.
    """
    failures: list[dict] = []
    for name, spec in checks.items():
        low = spec.get("min")
        high = spec.get("max")
        if low is not None or high is not None:
            for result in ok_results:
                if name not in result.measurements:
                    continue
                value = result.measurements[name]
                if low is not None and value < low:
                    failures.append(
                        {
                            "measurement": name,
                            "kind": "min",
                            "limit": low,
                            "value": value,
                            "at": result.point.corner_id,
                        }
                    )
                if high is not None and value > high:
                    failures.append(
                        {
                            "measurement": name,
                            "kind": "max",
                            "limit": high,
                            "value": value,
                            "at": result.point.corner_id,
                        }
                    )
        # Grid-level spread checks. max_spread_pct is the usual "this must be
        # stable over PVT" assertion; min_spread_pct is its inverse and exists
        # to prove the harness is actually *moving* the corner -- a measurement
        # that is supposed to be strongly PVT-sensitive but comes back flat
        # means .temp / .lib never took effect.
        for kind, limit in (
            ("max_spread_pct", spec.get("max_spread_pct")),
            ("min_spread_pct", spec.get("min_spread_pct")),
        ):
            if limit is None:
                continue
            observed = (summary.get(name) or {}).get("spread_pct")
            violated = (
                observed is None
                or (kind == "max_spread_pct" and observed > limit)
                or (kind == "min_spread_pct" and observed < limit)
            )
            if violated:
                failures.append(
                    {
                        "measurement": name,
                        "kind": kind,
                        "limit": limit,
                        "value": observed,
                        "at": "grid",
                    }
                )
    return failures


def evaluate_results(
    tb: Testbench, results: list[PointResult], *, expected_points: int
) -> dict:
    """The PVT verdict of one grid: summary, check failures, points ok, status.

    Shared by :func:`build_record` (the corner CLI's evidence runs and the
    Spot ``record`` command), the corner CLI's ``--no-write`` runs, which
    skip record construction, and the ``run`` command of
    ``sim/harness/spot_campaign.py``, so a runner's exit code and the record
    rebuilt from the same results cannot disagree on what the measurements
    mean. ``expected_points`` is the grid the caller holds its results to:
    record construction and a ``--no-write`` run classify the results they
    were supplied (``len(results)``), the Spot runner checks against the
    grid it requested. A grid with fewer ``ok`` points than that
    is ``error`` whatever the checks say (their failures are still
    returned); otherwise a violated check is ``fail`` and a clean grid is
    ``pass``. Each caller keeps its own exit code and precedence -- the Spot
    runner's missing and empty log checks stay in its wrapper.

    The ``ok`` results are selected here, once, in grid order: that one
    list is the completion count, the only input to the measurement summary
    (:func:`_summarize`) and the only input to the point-level limits
    (:func:`_evaluate_checks`), so a change to what makes a point eligible
    reaches all three together. Every point of ``results`` is still the
    caller's to serialize.
    """
    ok_results = [r for r in results if r.status == "ok"]
    summary = _summarize(ok_results, list(tb.measure))
    failures = _evaluate_checks(tb.checks, ok_results, summary)
    n_ok = len(ok_results)
    if n_ok != expected_points:
        status = "error"
    elif failures:
        status = "fail"
    else:
        status = "pass"
    return {"summary": summary, "failures": failures, "n_ok": n_ok, "status": status}


def _models_staged_summary(results: list) -> object:
    """Collapse the per-point worker-reported staging states to one record value.

    ``True``/``False`` when every receipt agrees, ``None`` when no receipt
    carried the metadata (older klt), the string ``"mixed"`` when the reports
    disagree. Kept separate from ``environment.pdk`` (the *local* PDK the
    request was built against) so worker evidence stays distinguishable from
    client metadata.
    """
    return models_staged_summary(r.models_staged for r in results)


def models_staged_state(staged) -> str:
    """Short per-point label for a worker-reported staging state."""
    if staged is True:
        return "staged"
    if staged is False:
        return "image models"
    return "unknown"


def models_staged_summary(values) -> object:
    """Collapse worker-reported staging states (True/False/None) to one value:
    the common value, or ``"mixed"`` when they disagree."""
    values = set(values)
    if len(values) == 1:
        return values.pop()
    return "mixed"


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
    where the run happens: the corner CLI and the Monte Carlo driver call
    :func:`environment`, and the Spot ``run`` command writes it into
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


def environment(pdk: Pdk, ngspice: str, repo_root: Path, git: dict | None = None) -> dict:
    """Reproducibility provenance for the record.

    This host's :func:`runtime_metadata`, the PDK and ngspice the run used,
    and its git provenance. ``git`` should be sampled *before* the run
    starts: the record must describe the tree the netlist came from, not the
    tree after the run wrote its evidence out of it.
    """
    env = runtime_metadata()
    env["ngspice"] = ngspice
    env["pdk"] = pdk.provenance()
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
    required_supplies = set(supply_points(tb.nominal_supply_v, DEFAULT_SUPPLY_TOLERANCE))
    required_rates = {round(r, 6) for r in tb.rates_mbps}

    missing: list[str] = []
    if not required_temps <= temps:
        missing.append(
            "temperature: missing "
            + ", ".join(f"{t:g} C" for t in sorted(required_temps - temps))
        )
    if not required_supplies <= supplies:
        missing.append(
            "supply: missing "
            + ", ".join(f"{v:.2f} V" for v in sorted(required_supplies - supplies))
        )
    missing_corners = [name for name in REQUIRED_PROCESS_CORNERS if name not in process]
    if missing_corners:
        missing.append(
            "process: missing MOS corner"
            + ("s " if len(missing_corners) > 1 else " ")
            + ", ".join(missing_corners)
        )
    if not required_rates <= rates:
        missing.append(
            "rate: missing "
            + ", ".join(f"{r:g} Mbps/lane" for r in sorted(required_rates - rates))
        )

    return {"full": not missing, "missing": missing}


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
    verdict = evaluate_results(tb, results, expected_points=len(results))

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
        "measure": dict(tb.measure),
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
    measure_names: list[str],
) -> str:
    """Format one per-point progress row for the console.

    Shared by ``sim/harness/cli.py`` and the ``run`` command of
    ``sim/harness/spot_campaign.py``. Each caller keeps its own completion
    count and output: the corner CLI's ``--quiet`` guard, and the Spot
    runner's single ``sys.stdout.write`` of row plus newline, which keeps
    rows from interleaving when callbacks fire inside worker threads.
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


def _create_exclusive(
    path: Path, payload: str | bytes, message: str, *, encoding: str | None = None
) -> None:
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

    A ``str`` is written as text, the bytes ``Path.write_text`` produces (in
    ``encoding``, or the platform default); ``bytes`` are written verbatim.
    """
    if isinstance(payload, bytes):
        mode = "xb"
    elif isinstance(payload, str):
        mode = "x"
    else:
        raise TypeError(f"payload must be str or bytes, not {type(payload).__name__}")
    try:
        with path.open(mode, encoding=encoding) as handle:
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
    come from one read (:func:`sim.harness.testbench.digest_and_text`).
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
            f"* source     : {tb.netlist.relative_to(tb.experiment_dir.parent.parent)}",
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
        body += "\n".join(
            [
                "",
                "* ---------------------------------------------------------------",
                f"* DUT netlist included by this testbench ({tb.dut_provenance_class})",
                f"* source     : {tb.dut_path}",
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
        "  - Temperature: " + ", ".join(f"{t:g} °C" for t in grid["temperatures_c"]),
        "  - Supply: " + ", ".join(f"{v:.2f} V" for v in grid["supplies_v"]),
    ]
    if grid["rates_mbps"]:
        lines.append("  - Rate: " + ", ".join(f"{r:g} Mbps/lane" for r in grid["rates_mbps"]))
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
    """
    rates = record["grid"]["rates_mbps"]
    method = record["testbench"].get("solver_method")
    method_setting = f"method={method}" if method else ""
    source = record["testbench"].get("solver_method_source")
    if source and method:
        method_setting += f" ({source})"
    if not rates:
        return [f"- **Transient settings**: {method_setting}"] if method_setting else []
    labels = ", ".join(f"{r:g} Mbps/lane ({_operating_point_label(r)})" for r in rates)
    lines = [f"- **Operating point**: {labels}"]
    t = record["testbench"].get("transient", {})
    settings = [
        f"tstep={_fmt(t.get('tstep_s'))}s",
        f"tstop={_fmt(t.get('tstop_s'))}s",
        f"tmax={_fmt(t.get('tmax_s'))}s",
        f"reltol={_fmt(t.get('reltol'))}",
        f"abstol={_fmt(t.get('abstol'))}",
        f"vntol={_fmt(t.get('vntol'))}",
    ]
    if method_setting:
        settings.append(method_setting)
    # Per-rate windows (issue #405): when a rate maps to its own tstop, the
    # default tstop above no longer describes every point's deck, so each
    # mapped rate's actual window is spelled out beside it.
    tstop_by_rate = t.get("tstop_s_by_rate") or {}
    if tstop_by_rate:
        per_rate = ", ".join(
            f"{_fmt(v)}s@{float(rate):g} Mbps"
            for rate, v in sorted(tstop_by_rate.items(), key=lambda kv: -float(kv[0]))
        )
        settings.append(f"tstop-per-rate=({per_rate})")
    if t.get("pattern"):
        settings.append(f"pattern={t['pattern']}")
    lines.append("- **Transient settings**: " + " ".join(settings))
    return lines


def _result_lines(record: dict) -> list[str]:
    measure_names = list(record["measure"])
    failures_at: dict[str, list[str]] = {}
    for failure in record["checks"]["failures"]:
        failures_at.setdefault(failure["at"], []).append(
            f"{failure['measurement']} {failure['kind']}={_fmt(failure['limit'])} "
            f"(got {_fmt(failure['value'])})"
        )

    lines = ["- **Result**:", ""]
    lines.append("  | corner-id | " + " | ".join(measure_names) + " | pass/fail |")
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
        lines.append(f"  | `{point['corner_id']}` | " + " | ".join(cells) + f" | {verdict} |")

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
            for key in ("min", "max", "max_spread_pct", "min_spread_pct")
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
    retries = campaign.get("retry_count")
    pin = campaign.get("image_pin_digest")
    return [
        "## Campaign",
        "",
        "- Kind: `repo-script` job on the Spot batch fleet",
        f"- Job: `{campaign['job']}` (group `{campaign['group']}`, shard "
        f"`{campaign['shard']}`), image profile `{campaign['image_profile']}`, "
        f"{campaign['capacity']}",
        f"- Instance: `{campaign['instance_type']}`, image `{campaign['image_id']}`"
        + (f" (pin digest `{pin}`)" if pin else ""),
        (
            f"- Script: `{' '.join([campaign['script'], *campaign['args']])}` at "
            if campaign.get("args_verified", True)
            else f"- Script: `{campaign['script']}` (arguments not verified: this "
            f"result predates the recorded request; {campaign['workers']} worker(s) "
            "observed) at "
        )
        + f"commit `{campaign['commit']}`",
        f"- Source tarball sha256: `{campaign['source_sha256']}`",
        f"- Exit code {campaign['exit_code']}; job wall {campaign['wall_seconds']} s "
        f"(grid {_fmt(campaign['grid_wall_seconds'])} s on {campaign['workers']} "
        f"worker(s)); retries {'unknown' if retries is None else retries}",
        f"- Job envelope (public-safe): `{campaign['envelope']}`",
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


def render_record(record: dict, experiment: str) -> str:
    """Render the ratified ``records/<record-id>.md`` summary.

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
    git = env["git"]
    pdk = env["pdk"]

    if tb.get("dut"):
        provenance = (
            f"{tb['dut_provenance_class']} — DUT `{tb['dut']}` "
            f"(sha256 `{tb['dut_sha256']}`), driven by "
            f"`sim/{experiment}/{TESTBENCH_DIR}/{tb['netlist']}`"
        )
    else:
        provenance = f"schematic (`sim/{experiment}/{TESTBENCH_DIR}/{tb['netlist']}`)"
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
        f"  - Testbench: `sim/{experiment}/{TESTBENCH_DIR}/{tb['netlist']}`, "
        f"`sim/{experiment}/{TESTBENCH_DIR}/tb.json`",
    ]
    if tb.get("dut"):
        lines.append(f"  - DUT netlist: `{tb['dut']}`")
    stored = record.get("stored_evidence")
    raw_logs = (
        f"  - Stored evidence manifest: `{stored['manifest']}`"
        if stored
        else f"  - Raw logs: `sim/{experiment}/{CORNERS_DIR}/{record_id}/`"
    )
    lines += [
        f"  - Netlist snapshot: `sim/{experiment}/{SNAPSHOT_DIR}/{record_id}.spice`",
        raw_logs,
        f"- **Timestamp / author**: {record['started_utc']}, {env['user']}",
        f"- **Supersedes**: {record['supersedes'] or '(none)'}",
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
    if stored:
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


# --------------------------------------------------------------------------
# Device-level evidence plumbing
#
# The ``sim/device-*/run_*.py`` experiments (none exist in this repo yet) do
# not go through the ``tb.json``/``PvtPoint``-grid contract the functions
# above serve (they would sweep DC tables, run Monte Carlo, or interpolate at
# a current criterion), so they compose and run their own decks. What they
# would share with each other is the *evidence* plumbing below: where a
# corner log is written, and freezing the deck as a record's netlist
# snapshot. The corner-log comment header is deliberately *not* shared --
# each device-level experiment composes its own banner, because the fields
# worth recording differ per experiment (a Monte Carlo run records its seed
# and mismatch switches; a DC sweep does not).
# --------------------------------------------------------------------------


def write_device_corner_log(
    dest_dir: Path,
    cid: str,
    header: str,
    log: str,
    *,
    keep_progress_trace: bool = False,
) -> Path:
    """Write ``<dest-dir>/<corner-id>.log`` -- one ngspice output per corner.

    The destination directory is supplied *flat*, with no per-record nesting:
    a manifest-forward device bench passes the artifact store's stage
    directory (``evidence_store.stage_dir(bench, record_id)`` -- its
    record-id path component already encodes the run, and ``store_run`` globs
    the directory flat, so a nested ``<record-id>/`` level here would hide
    the staged logs from it). A legacy committed-log layout passes
    ``corners_dir / record_id`` instead.

    ngspice's `` Reference value :`` transient solver progress trace is
    dropped from ``log`` here, through the same one shared filter the local
    backend applies at its own write site, so the two paths through which
    raw ngspice text reaches a log cannot drift apart on what they drop
    (see ``runner.filter_progress_trace``; issue #317). A device-level
    debug run that wants the trace back passes ``keep_progress_trace=True``
    -- the harness-level spelling of that escape hatch is the manifest
    ``options`` entry ``runner.KEEP_PROGRESS_TRACE_OPTION``.
    """
    dest_dir.mkdir(parents=True, exist_ok=True)
    path = dest_dir / f"{cid}.log"
    path.write_text(
        header + filter_progress_trace(log, keep=keep_progress_trace),
        encoding="utf-8",
    )
    return path


def write_device_netlist_snapshot(snapshot_dir: Path, record: str, deck: bytes) -> Path:
    """Freeze ``deck`` as ``netlist-snapshots/<record-id>.spice``.

    A device testbench is a single self-contained file with no separate DUT to
    fold in, so unlike :func:`write_netlist_snapshot` this is a verbatim copy
    of ``deck``: the bytes the caller already read, not a path this writer
    reads again. A caller that hashes the same buffer for its record thereby
    publishes a digest that describes the snapshot even if the file changes
    in between.
    """
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    path = snapshot_dir / f"{record}.spice"
    _create_exclusive(
        path, deck, f"{path} already exists; append-only evidence is never rewritten"
    )
    return path


def device_write_record(records_dir: Path, record: str, body: str) -> Path:
    """Write ``records/<record-id>.md``, refusing to overwrite (append-only).

    Unlike :func:`write_record`, which renders a structured ``dict`` via
    :func:`render_record` for the ``tb.json``/``PvtPoint``-grid record model,
    a ``device-*`` experiment composes its own pre-rendered markdown ``body``
    string and just needs an append-only-guarded string writer.
    """
    records_dir.mkdir(parents=True, exist_ok=True)
    path = records_dir / f"{record}.md"
    _create_exclusive(
        path,
        body,
        f"refusing to overwrite existing record {path} -- sim/ is append-only; "
        "a re-run must mint a new record ID",
        encoding="utf-8",
    )
    return path
