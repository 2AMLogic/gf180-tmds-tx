"""Spot campaign: one bench's full PVT grid as a single ``repo-script`` job on
the Spot batch fleet, recorded manifest-forward on the submitting worker.

    python3 sim/run_spot_campaign.py run <experiment> [--out DIR] [-j N]
    python3 sim/run_spot_campaign.py record <experiment> --collected <shard dir> \\
        --stage <staged shard dir> [--ledger-record <completion record>]

Why there is a third way to run a grid. Dispatch workers must not hand-launch
``ngspice -b`` grids, and the recording CLI (``sim/run_corners.py``) does
exactly that under its default backend, so nobody on a worker can mint a
record from a full local grid. The per-point batch backend
(``--backend batch``) sends each point as its own ``klt sim`` job and needs
the broker before it simulates. A campaign splits the work the other way:
the *whole* grid runs as one ``repo-script`` job on a Spot instance -- where
a local grid is what the operator ruled for -- through the same
``runner.run_grid`` the local backend uses, and the submitting worker does
the half that needs the broker.

``run`` is the job's entry point (the fleet repo's
``infra/aws/repo-script-submit.py --script sim/run_spot_campaign.py --shard
"run <experiment>"``). It runs the testbench's own mandated matrix (the axes
its manifest declares, no overrides; a subset is refused), writes the
per-corner logs and one ``results.json`` -- every ``PointResult`` plus the
engine, PDK, image and runner identity -- under ``--out``, and exits with the
harness's own codes (``0`` pass, ``1`` a check failed, ``2`` a point did not
complete, ``3`` environment). It refuses to run outside a ``repo-script``
job: the grid starts only when the runner's ``RS_SYNTHETIC_HEAD=1`` is in
the environment, so a shell on a dispatch worker cannot start it by hand.

``record`` runs on the submitting worker once the shard's outputs are
collected into ignored scratch. It rebuilds the grid from the same
testbench, refuses anything that is not exactly the run that was submitted
(same testbench hashes, same grid, same source tarball, recording checkout
at the submitted commit, every point completed, nothing under
``corners/<record-id>/``), stages the collected logs under
``sim/.work/.stage/``, stores them with ``evidence_store.store_run``, and
writes the record, the netlist snapshot and a public-safe job envelope
(``records/<record-id>.job.json``) beside the record. The record's git
provenance is the submitted commit (``RS_SOURCE_COMMIT``), never the job
tree's HEAD: that HEAD is the runner's synthetic commit and says nothing
about the source. The envelope is built from allowlisted fields only and is
refused if it names a storage location, an ARN, a URL or an account id.

Layout and rules: ``sim/README.md`` (``Spot campaigns``).
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as _dt
import fcntl
import getpass
import io
import json
import math
import os
import platform
import re
import socket
import sys
import tempfile
import time
from pathlib import Path

from . import HARNESS_VERSION, corners as corners_mod, evidence_store, report, runner
from .evidence_lint import parse_fields
from .pdk import DEFAULT_VARIANT, Pdk, PdkNotFound, find_pdk
from .runner import NgspiceMissing, PointResult
from .testbench import Testbench, load as load_testbench

REPO_ROOT = Path(__file__).resolve().parents[2]
SIM_DIR = REPO_ROOT / "sim"

EXIT_OK = 0
EXIT_CHECK_FAILED = 1
EXIT_SIM_ERROR = 2
EXIT_ENVIRONMENT = 3

#: What the repo-script runner exports into the job script's environment.
ENV_RUNNER_MARKER = "RS_SYNTHETIC_HEAD"
ENV_COMMIT = "RS_COMMIT"
ENV_SRC_SHA256 = "RS_SRC_SHA256"
ENV_SOURCE_COMMIT = "RS_SOURCE_COMMIT"

SCHEMA_VERSION = 1
PAYLOAD_KIND = "gf180-tmds-tx-spot-campaign"
ENVELOPE_SCHEMA_VERSION = 1
RESULTS_NAME = "results.json"
LOGS_DIRNAME = "logs"
ENVELOPE_SUFFIX = ".job.json"
SCRATCH_DIRNAME = "spot-campaign"
DEFAULT_OUT_ROOT = f"sim/.work/{SCRATCH_DIRNAME}"
MAX_JOBS = 8
IMAGE_MANIFEST = Path("/etc/eda-batch-image.json")
ENTRY_POINT = "sim/run_spot_campaign.py"

#: An envelope is committed to a public repository: it may name a job, an
#: image and a commit, never where the job's bytes live or who pays for them.
PUBLIC_SAFE_RE = re.compile(r"(?:s3|https?)://|arn:aws:|\b\d{12}\b")
LEDGER_SPEND_KEYS = (
    "ended_at",
    "emitted_at",
    "wall_clock_sec",
    "estimated_cost_usd",
    "capacity",
    "outcome",
    "exit_code",
    "instance_type",
    "cpu_busy_fraction",
    "spot",
)
TESTBENCH_IDENTITY_KEYS = (
    "experiment",
    "netlist",
    "netlist_sha256",
    "manifest_sha256",
    "dut",
    "dut_sha256",
)


class CampaignError(RuntimeError):
    """The campaign cannot run or be recorded as asked; nothing was written."""


def default_out(experiment: str) -> str:
    """The runner output declared for one experiment (repo-relative, under the
    git-ignored scratch root)."""
    return f"{DEFAULT_OUT_ROOT}/{experiment}"


def load_experiment(experiment: str) -> Testbench:
    try:
        return load_testbench(SIM_DIR / experiment)
    except (FileNotFoundError, ValueError, KeyError) as exc:
        raise CampaignError(f"cannot load testbench sim/{experiment}: {exc}") from exc


def default_grid(tb: Testbench) -> list[corners_mod.PvtPoint]:
    """The testbench's own mandated matrix: its corners, temperatures, supply
    rails and, when it declares them, rates -- the grid ``run_corners.py``
    runs for it with no axis override."""
    corner_list = corners_mod.resolve_corners(list(tb.corners))
    supplies = corners_mod.supply_points(tb.nominal_supply_v, tb.supply_tolerance)
    rates = list(tb.rates_mbps) or None
    return corners_mod.build_grid(
        corner_list, list(tb.temperatures_c), supplies, rates
    )


def pinned_pdk() -> Pdk:
    """The PDK this repo pins (``sim/pdk.json``), whatever the host exports.

    A fleet image bakes several variants and its runner may export any of
    them as ``PDK``, which ``find_pdk`` honours; the pin is passed in
    explicitly and the answer is checked against it.
    """
    try:
        config = json.loads((SIM_DIR / "pdk.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CampaignError(f"cannot read sim/pdk.json: {exc}") from exc
    variant = config.get("variant") or DEFAULT_VARIANT
    try:
        pdk = find_pdk(variant=variant)
    except PdkNotFound as exc:
        raise CampaignError(str(exc)) from exc
    if pdk.variant != variant:
        raise CampaignError(
            f"resolved PDK variant {pdk.variant!r}, not the pinned {variant!r}"
        )
    return pdk


def image_identity() -> dict:
    """What the instance says it is: the baked image's pin digest and build
    time, the tool versions its bake recorded, and its gf180mcu open_pdks
    commit. Empty off the fleet (no image manifest)."""
    try:
        doc = json.loads(IMAGE_MANIFEST.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    tools = doc.get("tools") if isinstance(doc.get("tools"), dict) else {}
    pdk = doc.get("pdk") if isinstance(doc.get("pdk"), dict) else {}
    return {
        "pin_digest": doc.get("pin_digest"),
        "built_at": doc.get("built_at"),
        "tools": {name: tools.get(name) for name in ("ngspice", "klt")},
        "gf180mcu_open_pdks": pdk.get("gf180mcu_open_pdks"),
    }


def runner_identity() -> dict:
    """The repo-script runner's provenance variables, as this job sees them."""
    return {
        ENV_COMMIT: os.environ.get(ENV_COMMIT, ""),
        ENV_SRC_SHA256: os.environ.get(ENV_SRC_SHA256, ""),
        ENV_RUNNER_MARKER: os.environ.get(ENV_RUNNER_MARKER, ""),
        ENV_SOURCE_COMMIT: os.environ.get(ENV_SOURCE_COMMIT, ""),
    }


def _user() -> str:
    try:
        return getpass.getuser()
    except Exception:
        return "unknown"


def _read_json(path: Path, what: str) -> dict:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CampaignError(f"cannot read {what} at {path}: {exc}") from exc
    if not isinstance(doc, dict):
        raise CampaignError(f"{what} at {path} is not a JSON object")
    return doc


# ---- run: the job's entry point ---------------------------------------------


def run_on_spot(experiment: str, out_rel: str, jobs: int, timeout_s: int) -> int:
    """Run the full grid on this instance; logs and ``results.json`` land
    under ``out_rel`` (relative to the source root) for the runner to collect.
    """
    if os.environ.get(ENV_RUNNER_MARKER) != "1":
        raise CampaignError(
            f"the grid runs only inside a repo-script job on the Spot batch "
            f"fleet ({ENV_RUNNER_MARKER} is not set), never by hand on a dispatch "
            "worker; submit it with the fleet repo's "
            "infra/aws/repo-script-submit.py (sim/README.md, Spot campaigns)"
        )
    out = Path(out_rel)
    if out.is_absolute() or ".." in out.parts or not out.parts:
        raise CampaignError(f"--out {out_rel!r} must be a path relative to the source root")
    tb = load_experiment(experiment)
    pdk = pinned_pdk()
    points = default_grid(tb)
    conformance = report.matrix_conformance(tb, points)
    if not conformance["full"]:
        raise CampaignError(
            "this grid is a subset of the PVT matrix CLAUDE.md mandates ("
            + "; ".join(conformance["missing"])
            + "); a campaign records full-matrix evidence only"
        )
    try:
        ngspice = runner.ngspice_version()
    except NgspiceMissing as exc:
        raise CampaignError(str(exc)) from exc

    out_dir = REPO_ROOT / out
    log_dir = out_dir / LOGS_DIRNAME
    if (out_dir / RESULTS_NAME).exists() or any(log_dir.glob("*.log")):
        raise CampaignError(f"{out_dir} already holds a campaign's outputs")
    out_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)
    workdir = SIM_DIR / ".work" / experiment / SCRATCH_DIRNAME
    workers = jobs or min(MAX_JOBS, os.cpu_count() or 2)
    rs = runner_identity()
    started = _dt.datetime.now(_dt.timezone.utc)

    print(f"experiment: {tb.experiment}" + (f"  ({tb.description})" if tb.description else ""))
    print(f"pdk       : {pdk.variant} @ {pdk.version}  ({pdk.path}, via {pdk.source})")
    print(f"ngspice   : {ngspice}")
    if tb.dut is not None:
        print(f"dut       : {tb.dut_path}  ({tb.dut_provenance_class})")
    print(f"corners   : {', '.join(sorted({p.corner.name for p in points}))}")
    print(f"temps (C) : {', '.join(report._fmt(t) for t in tb.temperatures_c)}")
    print(
        f"supply (V): {', '.join(report._fmt(v) for v in sorted({p.vdd for p in points}))} "
        f"(nominal {report._fmt(tb.nominal_supply_v)} +/-{tb.supply_tolerance * 100:g}%)"
    )
    if tb.rates_mbps:
        print(f"rate (Mbps/lane): {', '.join(report._fmt(r) for r in tb.rates_mbps)}")
    print(f"points    : {len(points)}  (jobs={workers})")
    print(
        f"source    : commit {rs[ENV_SOURCE_COMMIT] or '(none)'}; "
        f"tarball sha256 {rs[ENV_SRC_SHA256] or '(unknown)'}"
    )
    print()

    completed = 0

    def progress(result: PointResult) -> None:
        nonlocal completed
        completed += 1
        if result.status == "ok":
            detail = "  ".join(
                f"{name}={report._fmt(result.measurements[name])}"
                for name in tb.measure
                if name in result.measurements
            )
        else:
            detail = result.message
        flag = {"ok": "ok  ", "failed": "FAIL", "error": "ERR "}[result.status]
        sys.stdout.write(
            f"[{completed:>3}/{len(points)}] {flag} {result.point.corner_id:<32} {detail}\n"
        )

    wall_start = time.monotonic()
    try:
        results = runner.run_grid(
            tb,
            pdk,
            points,
            workdir,
            jobs=workers,
            timeout_s=timeout_s,
            on_result=progress,
            log_dir=log_dir,
        )
    except NgspiceMissing as exc:
        raise CampaignError(str(exc)) from exc
    wall = time.monotonic() - wall_start

    expected = sorted(f"{p.corner_id}.log" for p in points)
    logs = sorted(log_dir.glob("*.log"))
    found = [log.name for log in logs]
    empty = [log.name for log in logs if log.stat().st_size == 0]
    payload = {
        "schema_version": SCHEMA_VERSION,
        "kind": PAYLOAD_KIND,
        "experiment": tb.experiment,
        "harness_version": HARNESS_VERSION,
        "started_utc": started.isoformat(timespec="seconds"),
        "wall_seconds": round(wall, 2),
        "jobs": workers,
        "requested_jobs": jobs or 0,
        "timeout_s": timeout_s,
        "out": out_rel,
        "ngspice": ngspice,
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "host": socket.gethostname(),
        "user": _user(),
        "pdk": pdk.provenance(),
        "testbench": tb.provenance(),
        "points": [p.as_dict() for p in points],
        "results": [r.as_dict() for r in results],
        "image": image_identity(),
        "runner": rs,
    }
    (out_dir / RESULTS_NAME).write_text(
        json.dumps(payload, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )

    print()
    n_ok = sum(1 for r in results if r.status == "ok")
    print(f"summary ({n_ok}/{len(points)} points ok, {wall:.1f}s):")
    if found != expected:
        print(f"  MISSING LOGS: {sorted(set(expected) - set(found))}", file=sys.stderr)
    if empty:
        print(f"  EMPTY LOGS (the store holds non-empty objects): {empty}", file=sys.stderr)
    summary = report.summarize(results, list(tb.measure))
    failures = report.evaluate_checks(tb.checks, results, summary)
    print(f"  {'measurement':<16}{'min':>16}{'max':>16}{'mean':>16}{'spread %':>12}")
    for name, stats in summary.items():
        if not stats.get("n"):
            print(f"  {name:<16}{'no data':>16}")
            continue
        print(
            f"  {name:<16}{report._fmt(stats['min']):>16}{report._fmt(stats['max']):>16}"
            f"{report._fmt(stats['mean']):>16}{report._fmt(stats['spread_pct']):>12}"
        )
    for failure in failures:
        print(
            f"  CHECK FAIL {failure['measurement']} {failure['kind']}="
            f"{report._fmt(failure['limit'])} got {report._fmt(failure['value'])} at {failure['at']}"
        )
    print(f"results   : {out_dir / RESULTS_NAME}")
    if found != expected or empty or n_ok != len(points):
        return EXIT_SIM_ERROR
    return EXIT_CHECK_FAILED if failures else EXIT_OK


# ---- record: on the submitting worker ---------------------------------------


def _require_payload(payload: dict, experiment: str) -> None:
    if (
        payload.get("schema_version") != SCHEMA_VERSION
        or payload.get("kind") != PAYLOAD_KIND
    ):
        raise CampaignError(
            f"not a spot-campaign results file (schema_version {SCHEMA_VERSION}, "
            f"kind {PAYLOAD_KIND})"
        )
    if payload.get("experiment") != experiment:
        raise CampaignError(
            f"results.json is for {payload.get('experiment')!r}, not {experiment!r}"
        )
    for key in ("started_utc", "wall_seconds", "ngspice", "pdk", "testbench", "points", "results", "runner"):
        if key not in payload:
            raise CampaignError(f"results.json lacks {key!r}")


def _result_from(
    point: corners_mod.PvtPoint, data: dict, required: dict[str, str]
) -> PointResult:
    raw = data.get("measurements")
    if not isinstance(raw, dict):
        raise CampaignError(f"{point.corner_id}: expected a measurements object")
    measurements = {}
    for name, value in raw.items():
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise CampaignError(f"{point.corner_id}: invalid measurement {name!r}") from exc
        if isinstance(value, bool) or not math.isfinite(number):
            raise CampaignError(f"{point.corner_id}: invalid measurement {name!r}")
        measurements[name] = number

    missing = data.get("missing_measurements") or []
    if data.get("status") == "ok":
        absent = sorted(required.keys() - measurements.keys())
        if absent or missing:
            raise CampaignError(f"{point.corner_id}: missing measurements {absent or missing}")
    return PointResult(
        point=point,
        status=data.get("status", "error"),
        measurements=measurements,
        missing=missing,
        seconds=float(data.get("seconds") or 0.0),
        deck=data.get("deck", ""),
        log=data.get("log", ""),
        message=data.get("message", ""),
    )


def _shard_entry(group_json: dict, job: str) -> dict:
    for entry in group_json.get("shards") or []:
        if isinstance(entry, dict) and entry.get("job") == job:
            return entry
    raise CampaignError(f"group.json lists no shard {job!r}")


def _utc(stamp: object, what: str) -> _dt.datetime:
    if not isinstance(stamp, str) or not stamp:
        raise CampaignError(f"{what}: no timestamp")
    text = stamp[:-1] + "+00:00" if stamp.endswith("Z") else stamp
    try:
        parsed = _dt.datetime.fromisoformat(text)
    except ValueError as exc:
        raise CampaignError(f"{what}: {stamp!r} is not an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=_dt.timezone.utc)
    return parsed.astimezone(_dt.timezone.utc)


def spend_block(
    job_id: str,
    status: dict,
    ledger: dict | None,
    start_record: dict | None,
    price_per_hour: float | None,
    run: dict | None = None,
) -> dict | None:
    """Wall clock and cost of the job, from the batch fleet's own ledger.

    The completion record the fleet's reconcile writes (``end-*.json``) is
    authoritative and is passed as ``ledger``. Until it exists -- it is
    emitted up to one reconcile interval after the job -- the same formula is
    applied here and the result is labelled an estimate: the wall clock from
    the launch record's ``emitted_at`` to the guest's last status write, times
    the price per hour of the instance type in its zone.
    """
    for kind, event, receipt in (("completion", "end", ledger), ("launch", "start", start_record)):
        if receipt is None:
            continue
        if receipt.get("job") != job_id:
            raise CampaignError(f"the {kind} record must name job {job_id!r}")
        if receipt.get("event") != event:
            raise CampaignError(f"the {kind} record must have event {event!r}")
    run = run or {}
    retries = run.get("retry_count")
    # Only a confirmed count makes one receipt job-wide. The collector writes
    # null when it could not list the ledger, so None is "unknown", not zero.
    attempts_known = type(retries) is int and retries >= 0
    retried = attempts_known and retries > 0
    run_started = _utc(run["started_at"], "run.json's started_at") if run.get("started_at") else None
    if ledger is not None:
        if ledger.get("outcome") == "interrupted":
            raise CampaignError(
                "the completion record describes an interrupted attempt, not the "
                "attempt that produced this result"
            )
        if run_started is not None and ledger.get("ended_at") is not None:
            if _utc(ledger["ended_at"], "the completion record's ended_at") < run_started:
                raise CampaignError(
                    "the completion record ended before the recorded run started; "
                    "it covers an earlier attempt"
                )
        spend = {key: ledger[key] for key in LEDGER_SPEND_KEYS if key in ledger}
        spend["source"] = "batch-fleet reconcile completion record (_records/<job>/end-*.json)"
        if retried:
            spend["scope"] = (
                f"final attempt only: the job was retried {retries} time(s) and the "
                "earlier attempts' spend is not included"
            )
        elif not attempts_known:
            spend["scope"] = (
                "attempt coverage unknown: the attempt count could not be established, "
                "so this record may cover only one attempt of the job"
            )
        return spend
    if start_record is None and price_per_hour is None:
        return None
    if start_record is None or price_per_hour is None:
        raise CampaignError("an estimated spend needs both --start-record and --price-per-hour")
    if (
        isinstance(price_per_hour, bool)
        or not isinstance(price_per_hour, (int, float))
        or not math.isfinite(price_per_hour)
        or price_per_hour <= 0
    ):
        raise CampaignError(f"--price-per-hour {price_per_hour!r} must be a finite positive number")
    if not attempts_known:
        raise CampaignError(
            "the attempt count is unknown (run.json's retry_count is not a number): a "
            "launch record cannot say which attempt it started, so the spend is unknown; "
            "pass the --ledger-record instead"
        )
    if retried:
        raise CampaignError(
            f"the job was retried {retries} time(s): a launch record cannot say which "
            "attempt it started, so the spend is unknown; pass the final attempt's "
            "--ledger-record instead"
        )
    started = _utc(start_record.get("emitted_at"), "the launch record's emitted_at")
    if run_started is not None and started > run_started:
        raise CampaignError("the launch record is later than the recorded run's start")
    ended = _utc(status.get("updated_at"), "status.json's updated_at")
    wall = int((ended - started).total_seconds())
    cost = round(wall / 3600 * price_per_hour, 4)
    if not math.isfinite(cost):
        raise CampaignError("the estimated cost is not a finite number")
    if wall < 0:
        raise CampaignError(
            f"status.json was updated at {ended.isoformat()}, before the launch record at {started.isoformat()}"
        )
    spot = status.get("spot") is not False
    return {
        "capacity": "spot" if spot else "on-demand",
        "instance_type": status.get("instance_type"),
        "wall_clock_sec": wall,
        "price_kind": "spot" if spot else "on-demand",
        "price_usd_per_hour": price_per_hour,
        "estimated_cost_usd": cost,
        "wall_clock_from": started.isoformat(timespec="seconds").replace("+00:00", "Z"),
        "wall_clock_to": ended.isoformat(timespec="seconds").replace("+00:00", "Z"),
        "source": (
            "estimate: launch record emitted_at to the guest's last status write, times "
            "the price per hour of the instance type in its zone -- the formula the "
            "batch fleet's reconcile applies when it emits the completion record, which "
            "is authoritative and follows up to one reconcile interval after the job"
        ),
    }


def _check_shard_receipts(
    run: dict, status: dict, shard_entry: dict | None,
    spec: dict, out_rel: str, expected_exit: int,
) -> None:
    """Require the runner, fleet and collector to agree with the measurement verdict."""
    outputs = run.get("outputs")
    declared = spec.get("outputs")
    if not isinstance(declared, list) or out_rel not in declared:
        raise CampaignError(f"spec.json does not declare campaign output {out_rel!r}")
    if (
        not isinstance(outputs, dict)
        or outputs.get("missing") != []
        or outputs.get("found") != declared
    ):
        raise CampaignError(f"run.json does not confirm all declared outputs {declared!r}")

    code = run.get("exit_code")
    if type(code) is not int or code != expected_exit:
        raise CampaignError(
            f"run.json exit_code {code!r} disagrees with the measurement verdict "
            f"(expected {expected_exit})"
        )
    setup = run.get("requirements_exit_code")
    if type(setup) is not int or setup != 0:
        raise CampaignError(f"run.json must confirm successful requirements setup (got {setup!r})")
    passed = expected_exit == EXIT_OK
    # The fleet may mark the job failed when the script exits 1 for a measured violation.
    states = ("done",) if passed else ("done", "failed")
    state = status.get("state")
    if (
        state not in states
        or str(status.get("exit_code")) != str(code)
        or status.get("failure_reason")
    ):
        raise CampaignError(f"status.json does not confirm a completed campaign with exit {code}")
    if shard_entry is not None and (
        shard_entry.get("state") != state
        or shard_entry.get("ok") is not passed
        or type(shard_entry.get("exit_code")) is not int
        or shard_entry["exit_code"] != code
        or shard_entry.get("failure_reason")
        or shard_entry.get("found_outputs") != declared
        or shard_entry.get("missing_outputs") != []
    ):
        raise CampaignError("group.json shard disagrees with the completed campaign")


def _check_staged_identity(
    run: dict, status: dict, spec: dict, job: dict, payload: dict,
    start_record: dict | None,
) -> None:
    """Bind the dry-run stage to what the collected job observably did.

    The source tarball hash does not cover the command line, so a stale or
    edited dry run can share it with the executed job. The script, repository
    and capacity must agree with the runner and fleet receipts, and the
    arguments must parse to the campaign the results record.
    """
    script = run.get("script")
    if script != ENTRY_POINT or spec.get("script") != script:
        raise CampaignError(
            f"the staged script {spec.get('script')!r} is not the {script!r} that "
            f"run.json says ran (expected {ENTRY_POINT!r})"
        )
    repo = run.get("repo")
    if not repo or spec.get("repo") != repo or job.get("repo") != repo:
        raise CampaignError(
            f"the staged repository ({job.get('repo')!r}, {spec.get('repo')!r}) "
            f"is not the {repo!r} that run.json says ran"
        )
    spot = status.get("spot")
    if not isinstance(spot, bool):
        raise CampaignError("status.json does not say whether the job ran on Spot capacity")
    observed = "spot" if spot else "on-demand"
    seen = {"job.json": job.get("capacity"), "status.json lifecycle": status.get("lifecycle")}
    if start_record is not None:
        seen["launch record"] = start_record.get("capacity")
    for source, capacity in seen.items():
        if capacity is not None and capacity != observed:
            raise CampaignError(
                f"{source} says capacity {capacity!r} but the job ran {observed!r}"
            )
    if job.get("capacity") != observed:
        raise CampaignError(f"job.json capacity {job.get('capacity')!r} is not {observed!r}")

    argv = spec.get("args")
    if not isinstance(argv, list) or not all(isinstance(a, str) for a in argv):
        raise CampaignError("spec.json args must be a list of strings")
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            parsed = build_parser().parse_args(argv)
    except SystemExit as exc:
        raise CampaignError(f"the staged arguments {argv!r} are not a campaign command") from exc
    experiment = payload.get("experiment")
    if (
        parsed.command != "run"
        or parsed.experiment != experiment
        or (parsed.out or default_out(experiment)) != payload.get("out")
        or parsed.timeout != payload.get("timeout_s")
        or not _jobs_agree(parsed.jobs, payload)
    ):
        raise CampaignError(
            f"the staged arguments {argv!r} are not the campaign results.json records "
            f"(experiment {experiment!r}, out {payload.get('out')!r}, "
            f"timeout {payload.get('timeout_s')!r}, jobs {payload.get('jobs')!r})"
        )


def _jobs_agree(staged_jobs: int, payload: dict) -> bool:
    """Do the staged ``-j`` and the workers the run used describe one command?

    ``results.json`` records the ``-j`` the run was given (``requested_jobs``);
    the stage must match it exactly, so a dry run that dropped or changed ``-j``
    is refused. An older payload has only the workers actually used: an
    explicit ``-j`` must equal them, and with no ``-j`` staged the receipts
    establish only that the default (at most ``MAX_JOBS``) was in force.
    """
    workers = payload.get("jobs")
    requested = payload.get("requested_jobs")
    if requested is not None:
        return type(requested) is int and (staged_jobs or 0) == requested
    if staged_jobs:
        return staged_jobs == workers
    return type(workers) is int and 0 < workers <= MAX_JOBS


def build_envelope(
    payload: dict,
    collected: Path,
    job: dict,
    spec: dict,
    ledger: dict | None,
    record_id: str,
    out_rel: str,
    expected_exit: int,
    start_record: dict | None = None,
    price_per_hour: float | None = None,
) -> dict:
    """The public-safe job envelope of one recorded campaign.

    Allowlisted fields of the runner's ``run.json``, the job's ``status.json``
    and the submitter's ``group.json``, plus the identity the job was staged
    with (``job.json``, ``spec.json``) and, when the batch fleet's reconcile
    has closed the job, its completion record (wall clock and estimated
    cost). The collected shard must be the staged job: the source tarball
    sha256 and the commit agree across all three, or nothing is built.
    """
    run = _read_json(collected / "run.json", "the runner's run.json")
    status = _read_json(collected / "status.json", "the job's status.json")
    rs = payload["runner"]
    source_sha256 = rs.get(ENV_SRC_SHA256) or ""
    source_commit = rs.get(ENV_SOURCE_COMMIT) or ""
    staged = job["repo_script"]
    if not source_sha256 or not source_commit:
        raise CampaignError("the job recorded no source tarball sha256 or commit")
    if staged.get("source_sha256") != source_sha256 or staged.get("commit") != source_commit:
        raise CampaignError(
            "the collected shard was not produced by the staged job: its source "
            "tarball sha256 or commit differs"
        )
    if (run.get("input_sha256") or {}).get("source_tarball") != source_sha256:
        raise CampaignError("run.json's source tarball sha256 is not the one the job ran")
    if (run.get("commit") or "") != source_commit or (spec.get("commit") or "") != source_commit:
        raise CampaignError("run.json, spec.json and the job disagree on the source commit")
    group, shard = staged["group"], staged["shard"]
    if spec.get("shard") != shard or run.get("shard") != shard:
        raise CampaignError("run.json and the staged job must name the same shard")
    job_id = f"{group}-{shard}"
    if status.get("job_id") not in (None, job_id):
        raise CampaignError(f"status.json is for job {status.get('job_id')!r}, not {job_id!r}")

    _check_staged_identity(run, status, spec, job, payload, start_record)

    group_json_path = collected.parent / "group.json"
    shard_entry = None
    if group_json_path.exists():
        group_json = _read_json(group_json_path, "the submitter's group.json")
        shard_entry = _shard_entry(group_json, job_id)
    _check_shard_receipts(run, status, shard_entry, spec, out_rel, expected_exit)
    envelope = {
        "schema_version": ENVELOPE_SCHEMA_VERSION,
        "kind": "repo-script",
        "repo": job.get("repo") or run.get("repo"),
        "issue": job.get("issue"),
        "group": group,
        "job": job_id,
        "shard": shard,
        "image_profile": job.get("image_profile"),
        "capacity": job.get("capacity"),
        "timeout_seconds": job.get("timeout_seconds"),
        "script": spec.get("script") or run.get("script"),
        "args": list(spec.get("args") or []),
        # A payload without requested_jobs cannot confirm the staged -j was the
        # executed one, so the arguments are not evidence of the command run.
        "args_verified": payload.get("requested_jobs") is not None,
        "commit": source_commit,
        "source_sha256": source_sha256,
        "runner_sha256": (run.get("input_sha256") or {}).get("runner"),
        "exit_code": run.get("exit_code"),
        "requirements_exit_code": run.get("requirements_exit_code"),
        "started_at": run.get("started_at"),
        "wall_seconds": run.get("wall_seconds"),
        "instance_type": run.get("instance_type"),
        "image_id": run.get("image_id"),
        "image_pin_digest": (payload.get("image") or {}).get("pin_digest"),
        "retry_count": run.get("retry_count"),
        "state": status.get("state"),
        "spot": status.get("spot"),
        "vcpus": status.get("vcpus"),
        "physical_cores": status.get("physical_cores"),
        "cpu_busy_fraction": status.get("cpu_busy_fraction"),
        "shard_ok": shard_entry["ok"] if shard_entry is not None else None,
        "failure_reason": shard_entry.get("failure_reason") if shard_entry is not None else None,
        "outputs": {
            "found": run["outputs"]["found"],
            "missing": run["outputs"]["missing"],
        },
        "campaign": {
            "record_id": record_id,
            "experiment": payload["experiment"],
            "points": len(payload["points"]),
            "points_ok": sum(1 for r in payload["results"] if r.get("status") == "ok"),
            "workers": payload.get("jobs"),
            "grid_wall_seconds": payload["wall_seconds"],
            "ngspice": payload["ngspice"],
            "pdk_variant": (payload.get("pdk") or {}).get("variant"),
            "open_pdks_version": (payload.get("pdk") or {}).get("open_pdks_version"),
            "image": payload.get("image") or {},
        },
        "spend": spend_block(job_id, status, ledger, start_record, price_per_hour, run),
    }
    try:
        text = json.dumps(envelope, indent=1, sort_keys=True, allow_nan=False)
    except ValueError as exc:
        raise CampaignError(f"the job envelope holds a nonfinite number: {exc}") from exc
    if PUBLIC_SAFE_RE.search(text):
        raise CampaignError(
            "the job envelope names a storage location, an ARN, a URL or a "
            "12-digit account id; refusing to write it"
        )
    return envelope


def _campaign_record_id(
    records_dir: Path, started: _dt.datetime, short_sha: str, job_id: str, supersedes: str,
) -> str:
    """Reuse this publication's ID on retry, even if the last file already landed."""
    while True:
        record_id = report.format_record_id(short_sha, started)
        record = records_dir / f"{record_id}.md"
        if not record.exists():
            return record_id
        envelope = records_dir / f"{record_id}{ENVELOPE_SUFFIX}"
        if envelope.is_file() and _read_json(envelope, "job envelope").get("job") == job_id:
            fields, _ = parse_fields(record.read_text(encoding="utf-8"))
            predecessor = fields.get("Supersedes")
            if predecessor is None:
                raise CampaignError(f"{record} is missing its Supersedes field")
            if predecessor.value == (supersedes or "(none)"):
                return record_id
        # A distinct run or an explicit correction gets the next free timestamp.
        started += _dt.timedelta(seconds=1)


def _store_logs(
    experiment: str, record_id: str, logs: list[Path], results: list[PointResult],
    prepared: Path,
) -> dict:
    """Verify the bytes being staged against the job results before uploading."""
    stage_dir = evidence_store.stage_dir(experiment, record_id)
    stage_dir.mkdir(parents=True, exist_ok=True)
    # store_run assembles one pending manifest per record. Keep simultaneous
    # retries from editing it together. The OS releases the lock on process exit.
    with (stage_dir / ".upload.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        expected = {result.point.corner_id: result.measurements for result in results}
        if any(staged.stem not in expected for staged in stage_dir.glob("*.log")):
            raise CampaignError(f"{stage_dir} contains logs outside the collected grid")
        for log in logs:
            data = log.read_bytes()
            measured = runner.parse_measurements(data.decode("utf-8", errors="replace"))
            for name, value in expected[log.stem].items():
                if measured.get(name) != value:
                    raise CampaignError(
                        f"{log.name}: {name} is {measured.get(name)!r} in the log "
                        f"but {value!r} in results.json"
                    )
            staged = stage_dir / log.name
            if staged.exists():
                if staged.read_bytes() != data:
                    raise CampaignError(f"staged log {staged} differs from the collected bytes")
            else:
                partial = staged.with_suffix(".partial")
                partial.write_bytes(data)
                partial.replace(staged)
        return evidence_store.store_run(experiment, record_id, stage_dir, prepared)


def _require_same_evidence(source: Path, destination: Path) -> None:
    if (
        destination.is_symlink()
        or not destination.is_file()
        or destination.read_bytes() != source.read_bytes()
    ):
        raise CampaignError(f"{destination} differs from the evidence being published")


def _publish_evidence(prepared: Path, paths: list[Path]) -> None:
    """Install complete files without overwriting evidence. Publish the record last."""
    missing = []
    for source in paths:
        destination = REPO_ROOT / source.relative_to(prepared)
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists() or destination.is_symlink():
            _require_same_evidence(source, destination)
        else:
            missing.append((source, destination))

    for source, destination in missing:
        try:
            os.link(source, destination)
        except FileExistsError:
            # Another recorder published this path after the preflight.
            _require_same_evidence(source, destination)


def record_on_worker(
    experiment: str,
    collected: Path,
    out_rel: str,
    stage: Path,
    ledger_record: Path | None,
    claim: str,
    supersedes: str,
    statistical_convention: str,
    start_record: Path | None = None,
    price_per_hour: float | None = None,
) -> int:
    """Store the collected logs and write manifest, snapshot, record and job
    envelope for a finished campaign. Refuses, writing nothing, unless the
    checkout is the commit that ran and the collected run is whole.
    """
    tb = load_experiment(experiment)
    collected = Path(collected).resolve()
    files = collected / "files" / out_rel
    payload = _read_json(files / RESULTS_NAME, "the campaign's results.json")
    _require_payload(payload, experiment)
    rs = payload["runner"]
    source_commit = rs.get(ENV_SOURCE_COMMIT) or ""
    if not source_commit:
        raise CampaignError(
            "the job recorded no source commit (submit with --commit); the "
            "record would carry no provenance"
        )
    now = report.git_provenance(REPO_ROOT)
    if now["commit"] != source_commit:
        raise CampaignError(
            f"this checkout is at {now['commit'][:12]} but the campaign ran at "
            f"{source_commit[:12]}; record from the commit that ran"
        )
    git = {
        "commit": source_commit,
        "short": source_commit[:7],
        "branch": now["branch"],
        "dirty": False,
    }

    ran = payload["testbench"]
    local = tb.provenance()
    drift = [key for key in TESTBENCH_IDENTITY_KEYS if local[key] != ran.get(key)]
    if drift:
        raise CampaignError(
            "the testbench is not the one the campaign ran ("
            + ", ".join(drift)
            + ")"
        )
    points = default_grid(tb)
    grid_ids = [p.corner_id for p in points]
    if [p.get("corner_id") for p in payload["points"]] != grid_ids:
        raise CampaignError("the campaign's grid is not this testbench's mandated matrix")
    if [r.get("corner_id") for r in payload["results"]] != grid_ids:
        raise CampaignError("the campaign's results do not cover its grid exactly once")
    results = [
        _result_from(point, data, tb.measure)
        for point, data in zip(points, payload["results"])
    ]
    not_ok = [r for r in results if r.status != "ok"]
    if not_ok:
        raise CampaignError(
            "points did not complete ("
            + ", ".join(f"{r.point.corner_id}: {r.message or r.status}" for r in not_ok)
            + "); nothing recorded -- re-run the campaign"
        )
    try:
        started = _dt.datetime.fromisoformat(payload["started_utc"])
    except ValueError as exc:
        raise CampaignError(f"results.json: started_utc: {exc}") from exc

    logs = sorted((files / LOGS_DIRNAME).glob("*.log"))
    if [log.name for log in logs] != sorted(f"{p.corner_id}.log" for p in points):
        raise CampaignError(
            "the collected logs are not one per grid point under "
            f"{files / LOGS_DIRNAME}"
        )
    if any(log.stat().st_size == 0 for log in logs):
        raise CampaignError("a collected log is empty; the store holds non-empty objects")

    experiment_dir = tb.experiment_dir
    records_dir = experiment_dir / report.RECORDS_DIR
    job = _read_json(stage / "job.json", "the staged job.json")
    staged = job.get("repo_script")
    if not isinstance(staged, dict) or not staged.get("group") or not staged.get("shard"):
        raise CampaignError("job.json names no repo_script group or shard")
    job_id = f"{staged['group']}-{staged['shard']}"
    record_id = _campaign_record_id(records_dir, started, git["short"], job_id, supersedes)
    if (experiment_dir / report.CORNERS_DIR / record_id).exists():
        raise CampaignError(
            f"sim/{experiment}/{report.CORNERS_DIR}/{record_id}/ already exists; "
            "a manifest-backed record has no committed logs"
        )
    envelope_rel = f"sim/{experiment}/{report.RECORDS_DIR}/{record_id}{ENVELOPE_SUFFIX}"
    ledger = (
        _read_json(Path(ledger_record), "the job's completion record")
        if ledger_record
        else None
    )
    launch = _read_json(Path(start_record), "the job's launch record") if start_record else None
    ran_pdk = payload["pdk"]
    pdk = Pdk(
        path=Path(ran_pdk["path"]),
        variant=ran_pdk["variant"],
        source=ran_pdk["discovered_via"],
    )
    record = report.build_record(
        tb=tb,
        pdk=pdk,
        points=points,
        results=results,
        ngspice=payload["ngspice"],
        repo_root=REPO_ROOT,
        record_id=record_id,
        started_utc=payload["started_utc"],
        wall_seconds=payload["wall_seconds"],
        claim=claim,
        supersedes=supersedes,
        statistical_convention=statistical_convention,
        subset_reason="",
        git=git,
    )
    expected_exit = EXIT_CHECK_FAILED if record["status"] == "fail" else EXIT_OK
    envelope = build_envelope(
        payload,
        collected,
        job,
        _read_json(stage / "inputs" / "spec.json", "the staged spec.json"),
        ledger,
        record_id,
        out_rel,
        expected_exit,
        start_record=launch,
        price_per_hour=price_per_hour,
    )

    record["environment"].update(
        pdk=ran_pdk,
        python=payload.get("python"),
        platform=payload.get("platform"),
        host=payload.get("host"),
        user=payload.get("user"),
    )
    record["campaign"] = {
        "kind": "repo-script",
        "job": envelope["job"],
        "group": envelope["group"],
        "shard": envelope["shard"],
        "image_profile": envelope["image_profile"],
        "image_id": envelope["image_id"],
        "image_pin_digest": envelope["image_pin_digest"],
        "instance_type": envelope["instance_type"],
        "capacity": envelope["capacity"],
        "script": envelope["script"],
        "args": envelope["args"],
        "args_verified": envelope["args_verified"],
        "commit": source_commit,
        "source_sha256": envelope["source_sha256"],
        "exit_code": envelope["exit_code"],
        "wall_seconds": envelope["wall_seconds"],
        "grid_wall_seconds": payload["wall_seconds"],
        "workers": payload.get("jobs"),
        "retry_count": envelope["retry_count"],
        "envelope": envelope_rel,
    }
    record["written_by"] = f"{ENTRY_POINT} record"

    evidence_store.preflight()
    evidence_store.require_ignored_stage(evidence_store.STAGE_ROOT, REPO_ROOT)
    # Prepare all four outputs under the ignored checkout directory. klt can
    # still read the source repository and commit from this working directory.
    evidence_store.STAGE_ROOT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=evidence_store.STAGE_ROOT) as tmp:
        prepared = Path(tmp)
        prepared_experiment = prepared / experiment_dir.relative_to(REPO_ROOT)
        envelope_path = prepared / envelope_rel
        envelope_path.parent.mkdir(parents=True, exist_ok=True)
        envelope_path.write_text(
            json.dumps(envelope, indent=1, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8"
        )
        snapshot = report.write_netlist_snapshot(tb, prepared_experiment, record_id)
        stored = _store_logs(experiment, record_id, logs, results, prepared)
        record["stored_evidence"] = stored
        record_path = report.write_record(record, prepared_experiment)
        _publish_evidence(
            prepared, [envelope_path, snapshot, prepared / stored["manifest"], record_path],
        )

    print()
    print(f"summary ({record['grid']['points_ok']}/{len(points)} points ok):")
    for name, stats in record["summary"].items():
        if not stats.get("n"):
            print(f"  {name:<16}{'no data':>16}")
            continue
        print(
            f"  {name:<16}{report._fmt(stats['min']):>16}{report._fmt(stats['max']):>16}"
            f"{report._fmt(stats['mean']):>16}{report._fmt(stats['spread_pct']):>12}"
        )
    for failure in record["checks"]["failures"]:
        print(
            f"  CHECK FAIL {failure['measurement']} {failure['kind']}="
            f"{report._fmt(failure['limit'])} got {report._fmt(failure['value'])} at {failure['at']}"
        )
    print()
    print(f"record    : {REPO_ROOT / record_path.relative_to(prepared)}")
    print(f"snapshot  : {REPO_ROOT / snapshot.relative_to(prepared)}")
    print(f"manifest  : {stored['manifest']}")
    print(f"envelope  : {REPO_ROOT / envelope_rel}")
    print(f"job       : {envelope['job']} ({envelope['instance_type']}, {envelope['image_id']})")
    spend = envelope["spend"]
    if spend is None:
        print("spend     : not recorded (no completion record or estimate given)")
    elif spend["source"].startswith("estimate"):
        print(
            f"spend     : est. ${spend['estimated_cost_usd']:.4f} ({spend['wall_clock_sec']} s "
            f"at ${spend['price_usd_per_hour']}/h; the reconcile completion record is authoritative)"
        )
    else:
        cost = spend.get("estimated_cost_usd")
        wall = spend.get("wall_clock_sec")
        amount = "cost unknown" if cost is None else f"${cost}"
        duration = "wall time unknown" if wall is None else f"{wall} s"
        print(f"spend     : {amount} ({duration}, reconcile completion record)")
        if spend.get("scope"):
            print(f"            scope: {spend['scope']}")
    print(f"status    : {record['status'].upper()}")
    return expected_exit


# ---- CLI --------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="run_spot_campaign.py",
        description="Run one bench's full PVT grid as a single Spot repo-script "
        "job (run, inside the job) and record it manifest-forward on the "
        "submitting worker (record). See sim/README.md, Spot campaigns.",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    run = commands.add_parser("run", help="inside the repo-script job: run the grid")
    run.add_argument("experiment", metavar="EXPERIMENT", help="experiment slug under sim/")
    run.add_argument(
        "--out",
        default=None,
        metavar="DIR",
        help="output directory relative to the source root, declared as the "
        "runner's --output (default: sim/.work/spot-campaign/<experiment>)",
    )
    run.add_argument(
        "-j", "--jobs", type=int, default=0, help="parallel ngspice runs (default: 8 at most)"
    )
    run.add_argument(
        "--timeout",
        type=int,
        default=runner.DEFAULT_TIMEOUT_S,
        help="per-point ngspice timeout in seconds",
    )

    record = commands.add_parser(
        "record", help="on the submitting worker: store the logs, write the evidence"
    )
    record.add_argument("experiment", metavar="EXPERIMENT", help="experiment slug under sim/")
    record.add_argument(
        "--collected",
        required=True,
        metavar="DIR",
        help="the collected shard directory (<out>/sNN: run.json, status.json, files/)",
    )
    record.add_argument(
        "--out",
        default=None,
        metavar="DIR",
        help="the output path the run declared (default: sim/.work/spot-campaign/<experiment>)",
    )
    record.add_argument(
        "--stage",
        required=True,
        metavar="DIR",
        help="the shard's staged job folder (repo-script-submit.py --dry-run exports it: "
        "job.json and inputs/spec.json)",
    )
    record.add_argument(
        "--ledger-record",
        default=None,
        metavar="FILE",
        help="the job's reconcile completion record (end-*.json): the authoritative "
        "wall clock and estimated cost",
    )
    record.add_argument(
        "--start-record",
        default=None,
        metavar="FILE",
        help="the job's launch record (start-*.json), for an estimated spend until "
        "the completion record exists",
    )
    record.add_argument(
        "--price-per-hour",
        type=float,
        default=None,
        metavar="USD",
        help="price per hour of the instance type in its zone, for the estimated spend",
    )
    record.add_argument("--claim", default="", help="spec line this record substantiates")
    record.add_argument("--supersedes", default="", metavar="RECORD_ID", help="prior record-id this record corrects or replaces")
    record.add_argument(
        "--statistical-convention",
        default="",
        metavar="TEXT",
        help="N samples / sigma level, for distribution claims",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "run":
            return run_on_spot(
                args.experiment, args.out or default_out(args.experiment), args.jobs, args.timeout
            )
        return record_on_worker(
            args.experiment,
            Path(args.collected),
            args.out or default_out(args.experiment),
            Path(args.stage),
            Path(args.ledger_record) if args.ledger_record else None,
            args.claim,
            args.supersedes,
            args.statistical_convention,
            Path(args.start_record) if args.start_record else None,
            args.price_per_hour,
        )
    except (CampaignError, evidence_store.EvidenceStoreError, report.RecordExists, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ENVIRONMENT


if __name__ == "__main__":
    raise SystemExit(main())
