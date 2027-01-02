"""Spot campaign: one bench's full PVT grid as a single ``repo-script`` job on
the Spot batch fleet, recorded manifest-forward on the submitting worker.

    python3 sim/run_spot_campaign.py run <experiment> [--out DIR] [-j N]
    python3 sim/run_spot_campaign.py record <experiment> --collected <shard dir> \\
        --stage <staged shard dir> [--ledger-record <completion record>]

Why there is a third way to run a grid. Dispatch workers must not hand-launch
``ngspice -b`` grids, and the recording CLI (``sim/run_corners.py``) does
exactly that under its default backend, so nobody on a worker can mint a
record from a full local grid. The batch backend (``--backend batch``)
sends the grid as swept ``klt sim`` request(s) that the fleet splits into
jobs, and needs the broker before it simulates. A campaign splits the work
the other way:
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
about the source. Its environment is the one the job collected in
``results.json`` -- the recorder never probes its own PDK or host for a run
that happened elsewhere. The envelope is built from allowlisted fields only
and is refused if it names a storage location, an ARN, a URL or an account id.

Layout and rules: ``sim/README.md`` (``Spot campaigns``).
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as _dt
import fcntl
import io
import json
import math
import os
import re
import sys
import tempfile
import time
from pathlib import Path

from . import (
    EXIT_CHECK_FAILED,  # noqa: F401 -- re-exported for callers
    EXIT_ENVIRONMENT,
    EXIT_OK,
    EXIT_SIM_ERROR,
    HARNESS_VERSION,
    REPO_ROOT,
    SIM_DIR,
    VERDICT_EXIT_CODES,
    artifact_manifest,
    corners as corners_mod,
    evidence_store,
    report,
    runner,
)
from .evidence_lint import parse_fields
from .pdk import Pdk, PdkConfigError, PdkNotFound, find_pinned_pdk
from .provenance import decode_json
from .runner import NgspiceMissing, PointResult
from .testbench import Testbench, load as load_testbench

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
MAX_JOBS = runner.MAX_DEFAULT_LOCAL_JOBS
IMAGE_MANIFEST = Path("/etc/eda-batch-image.json")
ENTRY_POINT = "sim/run_spot_campaign.py"

#: The receipt's runtime metadata that ``record`` takes as it finds it: a
#: receipt without one leaves the field ``None`` in the record rather than
#: filling it in from the submitting host.
OPTIONAL_METADATA_KEYS = ("python", "platform", "host", "user")

#: The recorder requires the PDK identity. Older receipts may omit the version.
REQUIRED_PDK_KEYS = ("path", "variant", "discovered_via")

#: An envelope is committed to a public repository: it may name a job, an
#: image and a commit, never where the job's bytes live or who pays for them.
#: The first is the stored-evidence manifests' rule, shared so the two cannot
#: drift apart; the 12-digit account id is the envelope's alone.
PUBLIC_SAFE_RE = re.compile(rf"{artifact_manifest.STORAGE_LOCATION}|\b\d{{12}}\b")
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


def _distinct_points(grid: corners_mod.ResolvedGrid) -> list[corners_mod.PvtPoint]:
    """Refuse colliding or overlong point filenames before launch or recording."""
    try:
        return grid.points_with_distinct_logs()
    except corners_mod.PointNameError as exc:
        raise CampaignError(str(exc)) from exc


def default_grid(tb: Testbench) -> list[corners_mod.PvtPoint]:
    """The testbench's own mandated matrix: its corners, temperatures, supply
    rails and, when it declares them, rates -- the grid ``run_corners.py``
    runs for it with no axis override."""
    return _distinct_points(corners_mod.resolve_grid(tb))


def pinned_pdk() -> Pdk:
    """The PDK this repo pins (``sim/pdk.json``), whatever the host exports.

    The resolver owns the pin: it reads the committed config once, takes the
    variant from it and overlays the local overrides for the search. A
    missing or malformed config, a ``GF180_PDK_PATH`` naming another variant
    and an unlocatable pin are all the campaign's environment failure.
    """
    try:
        return find_pinned_pdk(SIM_DIR)
    except (PdkConfigError, PdkNotFound) as exc:
        raise CampaignError(str(exc)) from exc


def image_identity() -> dict:
    """What the instance says it is: the baked image's pin digest and build
    time, the tool versions its bake recorded, and its gf180mcu open_pdks
    commit. Empty if the optional manifest is missing or invalid."""
    try:
        doc = _read_json(IMAGE_MANIFEST, "the image manifest")
    except CampaignError:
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


def _read_json(path: Path, what: str) -> dict:
    try:
        doc = decode_json(path.read_text(encoding="utf-8"))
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
    grid = corners_mod.resolve_grid(tb)
    points = _distinct_points(grid)
    conformance = report.matrix_conformance(tb, points)
    if not conformance["full"]:
        raise CampaignError(
            "this grid is a subset of the PVT matrix CLAUDE.md mandates ("
            + "; ".join(conformance["missing"])
            + "); a campaign records full-matrix evidence only"
        )
    try:
        # One lookup: the receipt's banner is read from the executable every
        # point launches (issue #2064).
        engine = runner.find_ngspice()
    except NgspiceMissing as exc:
        raise CampaignError(str(exc)) from exc
    ngspice = engine.version

    out_dir = REPO_ROOT / out
    log_dir = out_dir / LOGS_DIRNAME
    if (out_dir / RESULTS_NAME).exists() or any(log_dir.glob("*.log")):
        raise CampaignError(f"{out_dir} already holds a campaign's outputs")
    out_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)
    workdir = SIM_DIR / ".work" / experiment / SCRATCH_DIRNAME
    workers = jobs or runner.default_local_jobs()
    rs = runner_identity()
    started = _dt.datetime.now(_dt.timezone.utc)

    # One PDK sample per run: startup, decks and receipt cite the same revision.
    pdk_provenance = pdk.provenance()
    pdk_version = pdk_provenance["open_pdks_version"]

    print(f"experiment: {tb.experiment}" + (f"  ({tb.description})" if tb.description else ""))
    print(f"pdk       : {pdk.variant} @ {pdk_version}  ({pdk.path}, via {pdk.source})")
    print(f"ngspice   : {ngspice}")
    if tb.dut is not None:
        dut_path, dut_class = tb.dut_identity()
        print(f"dut       : {dut_path}  ({dut_class})")
    for line in report.console_grid_lines(grid, workers, sort_corners_and_supplies=True):
        print(line)
    print(
        f"source    : commit {rs[ENV_SOURCE_COMMIT] or '(none)'}; "
        f"tarball sha256 {rs[ENV_SRC_SHA256] or '(unknown)'}"
    )
    print()

    wall_start = time.monotonic()
    try:
        results = runner.run_grid(
            tb,
            pdk,
            points,
            workdir,
            jobs=workers,
            timeout_s=timeout_s,
            on_result=report.progress_callback(
                len(points), tb.measure, emit=lambda row: sys.stdout.write(row + "\n")
            ),
            log_dir=log_dir,
            pdk_version=pdk_version,
            ngspice=engine.executable,
        )
    except (NgspiceMissing, ValueError) as exc:
        raise CampaignError(str(exc)) from exc
    wall = time.monotonic() - wall_start

    try:
        inputs = report.capture_unchanged_inputs(tb, results)
    except ValueError as exc:
        raise CampaignError(str(exc)) from exc

    logs, missing = evidence_store._log_inventory(log_dir, points)
    empty = [log.name for log in logs if log.stat().st_size == 0]
    payload = {
        "schema_version": SCHEMA_VERSION,
        "kind": PAYLOAD_KIND,
        "experiment": tb.experiment,
        # What this instance is running, for ``record`` to put in the
        # record's environment on the submitting worker.
        **report.runtime_metadata(),
        "started_utc": started.isoformat(timespec="seconds"),
        "wall_seconds": round(wall, 2),
        "jobs": workers,
        "requested_jobs": jobs,
        "timeout_s": timeout_s,
        "out": out_rel,
        "ngspice": ngspice,
        "pdk": pdk_provenance,
        "testbench": tb.provenance(inputs=inputs),
        "points": [p.as_dict() for p in points],
        "results": [r.as_dict() for r in results],
        "image": image_identity(),
        "runner": rs,
    }
    (out_dir / RESULTS_NAME).write_text(
        json.dumps(payload, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )

    verdict = report.evaluate_results(tb, results, expected_points=len(points))
    print()
    print(f"summary ({verdict['n_ok']}/{len(points)} points ok, {wall:.1f}s):")
    if missing is not None:
        print(f"  MISSING LOGS: {missing}", file=sys.stderr)
    if empty:
        print(f"  EMPTY LOGS (the store holds non-empty objects): {empty}", file=sys.stderr)
    for line in report.console_summary_lines(verdict["summary"], verdict["failures"]):
        print(line)
    print(f"results   : {out_dir / RESULTS_NAME}")
    if missing is not None or empty:
        return EXIT_SIM_ERROR
    return VERDICT_EXIT_CODES[verdict["status"]]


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
    pdk = payload["pdk"]
    if not isinstance(pdk, dict):
        pdk = {}
    missing = [key for key in REQUIRED_PDK_KEYS if key not in pdk]
    if missing:
        raise CampaignError(
            "results.json's pdk lacks the PDK identity the job ran: " + ", ".join(missing)
        )
    if not isinstance(pdk["path"], str):
        raise CampaignError("results.json's pdk.path must be a string")


def _grid_results(
    points: list[corners_mod.PvtPoint], payload: dict, required: dict[str, str]
) -> list[PointResult]:
    """Match both copies of each point to the local grid before using its measurements."""
    for name in ("points", "results"):
        rows = payload[name]
        if not isinstance(rows, list) or len(rows) != len(points):
            raise CampaignError(f"results.json: {name} must be an array of {len(points)} rows")

    results = []
    for point, submitted, data in zip(points, payload["points"], payload["results"]):
        expected = point.as_dict()
        for name, row in (("points", submitted), ("results", data)):
            where = f"results.json: {name} for {point.corner_id}"
            if not isinstance(row, dict):
                raise CampaignError(f"{where}: expected an object")
            for field, value in expected.items():
                actual = row.get(field)
                if isinstance(actual, bool) or actual != value:
                    raise CampaignError(f"{where}: expected {field}={value!r}, got {actual!r}")
            if "rate_mbps" not in expected and "rate_mbps" in row:
                raise CampaignError(f"{where}: unexpected rate_mbps")
        results.append(_result_from(point, data, required))
    return results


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
    run: dict, status: dict, group_json_path: Path, job_id: str,
    declared: list, expected_exit: int,
) -> dict:
    """Require the runner, fleet and collector to agree with the measurement verdict.

    ``declared`` is the staged output list ``_check_staged_identity`` validated.
    Returns the job's entry in the submitter's ``group.json``, or an empty
    mapping when the collection has no ``group.json``. Every entry the file
    lists for the job is checked, so a receipt that disagrees refuses the
    record wherever it is listed.
    """
    outputs = run.get("outputs")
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
    if not group_json_path.exists():
        return {}
    group_json = _read_json(group_json_path, "the submitter's group.json")
    entries = [
        entry
        for entry in group_json.get("shards") or []
        if isinstance(entry, dict) and entry.get("job") == job_id
    ]
    if not entries:
        raise CampaignError(f"group.json lists no shard {job_id!r}")
    for entry in entries:
        if (
            entry.get("state") != state
            or entry.get("ok") is not passed
            or type(entry.get("exit_code")) is not int
            or entry["exit_code"] != code
            or entry.get("failure_reason")
            or entry.get("found_outputs") != declared
            or entry.get("missing_outputs") != []
        ):
            raise CampaignError("group.json shard disagrees with the completed campaign")
    return entries[0]


def _check_staged_identity(
    run: dict, status: dict, spec: dict, job: dict, payload: dict,
    start_record: dict | None, out_rel: str,
) -> list:
    """Bind the dry-run stage to what the collected job observably did.

    The source tarball hash does not cover the command line, so a stale or
    edited dry run can share it with the executed job. The script, repository
    and capacity must agree with the runner and fleet receipts, and the
    arguments must parse to the campaign the results record.

    ``out_rel`` is the output directory ``payload`` and the logs were read
    from. It must be the one the staged command wrote and one the stage
    declares, so a job's other declared outputs cannot supply the readings.
    Returns the declared output list for the receipt checks.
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
    job_capacity = job.get("capacity")
    seen = {"job.json": job_capacity, "status.json lifecycle": status.get("lifecycle")}
    if start_record is not None:
        seen["launch record"] = start_record.get("capacity")
    for source, capacity in seen.items():
        if capacity is not None and capacity != observed:
            raise CampaignError(
                f"{source} says capacity {capacity!r} but the job ran {observed!r}"
            )
    if job_capacity is None:
        raise CampaignError(f"job.json capacity {job_capacity!r} is not {observed!r}")

    argv = spec.get("args")
    if not isinstance(argv, list) or not all(isinstance(a, str) for a in argv):
        raise CampaignError("spec.json args must be a list of strings")
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            parsed = build_parser().parse_args(argv)
    except SystemExit as exc:
        raise CampaignError(f"the staged arguments {argv!r} are not a campaign command") from exc
    experiment = payload.get("experiment")
    staged_out = parsed.out or default_out(experiment)
    if (
        parsed.command != "run"
        or parsed.experiment != experiment
        or staged_out != payload.get("out")
        or parsed.timeout != payload.get("timeout_s")
        or not _jobs_agree(parsed.jobs, payload)
    ):
        raise CampaignError(
            f"the staged arguments {argv!r} are not the campaign results.json records "
            f"(experiment {experiment!r}, out {payload.get('out')!r}, "
            f"timeout {payload.get('timeout_s')!r}, "
            f"requested_jobs {payload.get('requested_jobs')!r}, jobs {payload.get('jobs')!r})"
        )
    # Compared as paths: a leading ./ or a trailing slash names the same directory.
    if Path(out_rel) != Path(staged_out):
        raise CampaignError(
            f"the recorded output {out_rel!r} is not the output {staged_out!r} "
            "that the staged command wrote"
        )
    declared = spec.get("outputs")
    if not isinstance(declared, list) or out_rel not in declared:
        raise CampaignError(f"spec.json does not declare campaign output {out_rel!r}")
    return declared


def _jobs_agree(staged_jobs: int, payload: dict) -> bool:
    """Do the staged ``-j`` and the workers the run used describe one command?

    ``results.json`` records the ``-j`` the run was given (``requested_jobs``);
    the stage must match it exactly, so a dry run that dropped or changed ``-j``
    is refused. An older payload does not record it. Either way the workers
    actually used (``jobs``) must be the count that ``-j`` runs: an explicit
    ``-j`` equals them, above ``MAX_JOBS`` included, and with no ``-j`` staged
    they are the default, which is at most ``MAX_JOBS`` on any instance. The
    record prints that count, so a matching request does not excuse it
    (issue #2209).
    """
    requested = payload.get("requested_jobs")
    if requested is not None and (type(requested) is not int or requested != staged_jobs):
        return False
    workers = payload.get("jobs")
    if type(workers) is not int:
        return False
    return workers == staged_jobs if staged_jobs else 0 < workers <= MAX_JOBS


def build_envelope(
    payload: dict,
    collected: Path,
    job: dict,
    spec: dict,
    ledger: dict | None,
    record: dict,
    out_rel: str,
    start_record: dict | None = None,
    price_per_hour: float | None = None,
) -> tuple[dict, str]:
    """The public-safe job envelope of one recorded campaign, and the JSON
    text it is published as.

    Allowlisted fields of the runner's ``run.json``, the job's ``status.json``
    and the submitter's ``group.json``, plus the identity the job was staged
    with (``job.json``, ``spec.json``) and, when the batch fleet's reconcile
    has closed the job, its completion record (wall clock and estimated
    cost). The collected shard must be the staged job: the source tarball
    sha256 and the commit agree across all three, or nothing is built.

    Returns ``(envelope, text)``. ``text`` is the envelope under the strict
    encoding (sorted keys, no nonfinite numbers) that the public-safety scan
    checked. The caller writes it as the published file, plus a trailing
    newline, so the scan and the file always read the same text.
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

    declared = _check_staged_identity(run, status, spec, job, payload, start_record, out_rel)

    # Check the runner's exit code against the rebuilt verdict before copying it.
    expected_exit = VERDICT_EXIT_CODES[record["status"]]
    shard_entry = _check_shard_receipts(
        run, status, collected.parent / "group.json", job_id, declared, expected_exit
    )
    envelope = {
        "schema_version": ENVELOPE_SCHEMA_VERSION,
        "kind": "repo-script",
        "repo": job["repo"],
        "issue": job.get("issue"),
        "group": group,
        "job": job_id,
        "shard": shard,
        "image_profile": job.get("image_profile"),
        "capacity": job.get("capacity"),
        "timeout_seconds": job.get("timeout_seconds"),
        "script": spec["script"],
        "args": list(spec["args"]),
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
        "shard_ok": shard_entry.get("ok"),
        "failure_reason": shard_entry.get("failure_reason"),
        "outputs": {
            "found": run["outputs"]["found"],
            "missing": run["outputs"]["missing"],
        },
        "campaign": {
            "record_id": record["record_id"],
            "experiment": payload["experiment"],
            "points": record["grid"]["points"],
            "points_ok": record["grid"]["points_ok"],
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
    return envelope, text


def _campaign_record_id(
    records_dir: Path, started: _dt.datetime, short_sha: str, job_id: str, supersedes: str,
) -> str:
    """Reuse this publication's ID on retry, even if the last file already landed."""
    # Read the predecessor the way a saved record is read, so the text this
    # command was given matches the line it wrote (issue #2177).
    pending, _ = parse_fields(report.supersedes_line(supersedes))

    def occupied(directory: Path, record_id: str) -> bool:
        record = directory / f"{record_id}.md"
        if not record.exists():
            return False
        envelope = directory / f"{record_id}{ENVELOPE_SUFFIX}"
        if not envelope.is_file() or _read_json(envelope, "job envelope").get("job") != job_id:
            return True
        fields, _ = parse_fields(record.read_text(encoding="utf-8"))
        predecessor = fields.get("Supersedes")
        if predecessor is None:
            raise CampaignError(f"{record} is missing its Supersedes field")
        return predecessor.value != pending["Supersedes"].value

    return report.allocate_record_id(
        REPO_ROOT, records_dir, when=started, short_sha=short_sha, occupied=occupied,
    )


def _store_logs(
    experiment: str, record_id: str, logs: list[Path], results: list[PointResult],
    prepared: Path,
) -> dict:
    """Verify the bytes being staged against the job results before uploading."""
    stage_dir = evidence_store.stage_dir(experiment, record_id)
    stage_dir.mkdir(parents=True, exist_ok=True)
    # Retries share the staged logs. Keep them stable through the upload.
    # The OS releases the lock on process exit.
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
        return evidence_store.store_run(
            experiment, record_id, stage_dir, prepared, points=[r.point for r in results]
        )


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
    now = report.git_identity(REPO_ROOT)
    if now["commit"] != source_commit:
        raise CampaignError(
            f"this checkout is at {now['commit'][:12]} but the campaign ran at "
            f"{source_commit[:12]}; record from the commit that ran"
        )
    git = {**now, "dirty": False}

    ran = payload["testbench"]
    inputs = report.capture_inputs(tb)
    local = tb.provenance(inputs=inputs)
    drift = [key for key in TESTBENCH_IDENTITY_KEYS if local[key] != ran.get(key)]
    if drift:
        raise CampaignError(
            "the testbench is not the one the campaign ran ("
            + ", ".join(drift)
            + ")"
        )
    points = default_grid(tb)
    results = _grid_results(points, payload, tb.measure)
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

    logs, missing = evidence_store._log_inventory(files / LOGS_DIRNAME, points)
    if missing is not None:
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
    record = report.build_record(
        tb=tb,
        points=points,
        results=results,
        # The environment the job collected, not this host's: the job's PDK
        # path is the instance's, and the recorder did not run the grid.
        env={
            "harness_version": HARNESS_VERSION,
            **{key: payload.get(key) for key in OPTIONAL_METADATA_KEYS},
            "ngspice": payload["ngspice"],
            "pdk": payload["pdk"],
            "git": git,
        },
        record_id=record_id,
        started_utc=payload["started_utc"],
        wall_seconds=payload["wall_seconds"],
        claim=claim,
        supersedes=supersedes,
        statistical_convention=statistical_convention,
        subset_reason="",
        testbench_provenance=local,
    )
    envelope, envelope_text = build_envelope(
        payload,
        collected,
        job,
        _read_json(stage / "inputs" / "spec.json", "the staged spec.json"),
        ledger,
        record,
        out_rel,
        start_record=launch,
        price_per_hour=price_per_hour,
    )

    record["campaign"] = {"envelope": envelope, "envelope_rel": envelope_rel}
    record["written_by"] = f"{ENTRY_POINT} record"

    evidence_store.preflight(REPO_ROOT)
    # Prepare all four outputs under the ignored checkout directory. klt can
    # still read the source repository and commit from this working directory.
    evidence_store.STAGE_ROOT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=evidence_store.STAGE_ROOT) as tmp:
        prepared = Path(tmp)
        prepared_experiment = prepared / experiment_dir.relative_to(REPO_ROOT)
        envelope_path = prepared / envelope_rel
        envelope_path.parent.mkdir(parents=True, exist_ok=True)
        envelope_path.write_text(envelope_text + "\n", encoding="utf-8")
        snapshot = report.write_netlist_snapshot(
            tb, prepared_experiment, record_id, inputs=inputs
        )
        stored = _store_logs(experiment, record_id, logs, results, prepared)
        record["stored_evidence"] = stored
        record_path = report.write_record(record, prepared_experiment)
        _publish_evidence(
            prepared, [envelope_path, snapshot, prepared / stored["manifest"], record_path],
        )

    print()
    print(f"summary ({record['grid']['points_ok']}/{len(points)} points ok):")
    for line in report.console_summary_lines(
        record["summary"], record["checks"]["failures"], include_header=False
    ):
        print(line)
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
    return envelope["exit_code"]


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
        help="the output path the staged run wrote and declared "
        "(default: sim/.work/spot-campaign/<experiment>)",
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
    out_rel = args.out or default_out(args.experiment)
    try:
        if args.command == "run":
            return run_on_spot(args.experiment, out_rel, args.jobs, args.timeout)
        return record_on_worker(
            args.experiment,
            Path(args.collected),
            out_rel,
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
