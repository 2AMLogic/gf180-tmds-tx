"""Command line front end: ``python3 sim/run_corners.py <testbench> [...]``.

Ported from `2AMLogic/gf180-bandgap` (sim/harness/cli.py). ``run`` gains the
bit-rate axis: when a testbench declares ``rates_mbps`` (see
``sim/harness/corners.py``/``sim/harness/testbench.py``'s module docstrings)
every point in the grid is cross-producted with that axis too, and the
progress/summary output reports it alongside process/temperature/supply. A
testbench with no ``rates_mbps`` behaves identically to the un-adapted
source harness.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import os
import sys
import time
from pathlib import Path

from . import (
    HARNESS_VERSION,
    corners as corners_mod,
    evidence_store,
    report,
    runner,
    testbench as tb_mod,
)
from . import batch as batch_mod
from .pdk import PdkConfigError, PdkNotFound, find_pdk
from .runner import NgspiceMissing

REPO_ROOT = Path(__file__).resolve().parents[2]
SIM_DIR = REPO_ROOT / "sim"
WORK_DIR = SIM_DIR / ".work"

EXIT_OK = 0
EXIT_CHECK_FAILED = 1
EXIT_SIM_ERROR = 2
EXIT_ENVIRONMENT = 3


def _resolve_tb_path(argument: str) -> Path:
    """Return the first matching candidate for the loader to resolve."""
    candidates = [Path(argument), SIM_DIR / argument]
    for candidate in candidates:
        if tb_mod.locate_manifest(candidate, prefer_nested=False) is not None:
            return candidate
    raise FileNotFoundError(
        f"no experiment {argument!r}; tried: "
        + ", ".join(str(c) for c in candidates)
        + ".\nAvailable: "
        + ", ".join(p.name for p in tb_mod.discover(SIM_DIR))
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="run_corners.py",
        description="Run a testbench across the gf180mcu PVT (and, for a "
        "transient bench, bit-rate) corner grid.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  python3 sim/run_corners.py smoke-cml-pair\n"
            "  python3 sim/run_corners.py smoke-cml-pair --corners tt --temps 27 \\\n"
            "      --subset-reason 'debugging convergence, not evidence'\n"
            "  python3 sim/run_corners.py smoke-cml-pair --corner-set full -j 8\n"
            "  python3 sim/run_corners.py --list\n"
            "  python3 sim/run_corners.py --check-env\n"
        ),
    )
    parser.add_argument(
        "testbench",
        nargs="?",
        metavar="EXPERIMENT",
        help="experiment slug under sim/ (i.e. sim/<slug>/testbench/tb.json)",
    )
    parser.add_argument("--list", action="store_true", help="list testbenches and corners")
    parser.add_argument(
        "--check-env",
        action="store_true",
        help="report ngspice / PDK availability and exit",
    )
    parser.add_argument(
        "--print-env",
        action="store_true",
        help="print shell exports for the resolved PDK (used by sim/env.sh)",
    )
    parser.add_argument(
        "--corners",
        nargs="+",
        metavar="NAME",
        help="explicit corner or corner-set names (overrides the manifest)",
    )
    parser.add_argument(
        "--corner-set",
        choices=sorted(corners_mod.CORNER_SETS),
        help="shorthand for --corners <set>",
    )
    parser.add_argument(
        "--temps",
        nargs="+",
        type=float,
        metavar="C",
        help="temperatures in degrees C (overrides the manifest)",
    )
    parser.add_argument(
        "--supply",
        type=float,
        metavar="V",
        help="nominal supply in volts (overrides the manifest)",
    )
    parser.add_argument(
        "--supply-tol",
        type=float,
        metavar="FRAC",
        help="supply tolerance as a fraction, e.g. 0.10 (0 disables the V axis)",
    )
    parser.add_argument(
        "--rates",
        nargs="+",
        type=float,
        metavar="MBPS",
        help="bit rates in Mbps/lane (overrides the manifest's 'rates_mbps'; "
        "only meaningful for a testbench that declares a rate axis)",
    )
    parser.add_argument(
        "--backend",
        choices=("local", "batch"),
        default="local",
        help="where the points run: 'local' (ngspice on this host, default) or "
        "'batch' (klt sim --backend batch on the Spot fleet; never falls back to local)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print the klt sim request for every point and submit nothing "
        "(requires --backend batch)",
    )
    parser.add_argument(
        "--swept",
        action="store_true",
        help="with --backend batch, submit the grid as one swept klt sim "
        "request per analysis the grid runs (process x temperature x "
        "(supply, rate) over one circuit body, split into fleet jobs by klt) "
        "instead of one request per point; the record is built the same way "
        "(issue #910)",
    )
    parser.add_argument(
        "--stage-models",
        action="store_true",
        help="set options.stage_model_inputs on every request so the fleet "
        "runs this client's own model closure (models.lib plus its "
        ".include/.lib tree) instead of the fleet image's PDK; requires "
        "--backend batch",
    )
    parser.add_argument("-j", "--jobs", type=int, default=0, help="parallel ngspice runs")
    parser.add_argument(
        "--timeout",
        type=int,
        default=runner.DEFAULT_TIMEOUT_S,
        help="per-point ngspice timeout in seconds",
    )
    parser.add_argument(
        "--dut",
        default=None,
        metavar="PATH",
        help="DUT netlist to simulate, overriding the manifest's 'dut' (e.g. a "
        "frozen copy, or a post-layout extracted netlist)",
    )
    parser.add_argument(
        "--solver-method",
        choices=tb_mod.SOLVER_METHODS,
        default=None,
        help="ngspice transient integration method for every point of the run "
        "(.options method=... after the DUT and testbench includes). Pass the "
        "same value to pre- and post-layout runs for a matched comparison. "
        "Refused for a bench "
        "whose manifest 'options' already name method=, or that runs no 'tran' "
        "analysis; the method is recorded in the record's Transient settings",
    )
    parser.add_argument(
        "--claim",
        default="",
        help="spec line this run substantiates, e.g. 'spec/tmds-tx.md#dr-0002' "
        "(overrides the manifest's 'claim')",
    )
    parser.add_argument(
        "--supersedes",
        default="",
        metavar="RECORD_ID",
        help="prior record-id this record corrects or replaces",
    )
    parser.add_argument(
        "--statistical-convention",
        default="",
        metavar="TEXT",
        help="N samples / sigma level, for distribution (Monte Carlo) claims",
    )
    parser.add_argument(
        "--subset-reason",
        default="",
        metavar="TEXT",
        help="why this run is not the full mandated PVT matrix; required before "
        "a subset run may be recorded as evidence (overrides the manifest's "
        "'subset_reason')",
    )
    parser.add_argument(
        "--no-write",
        action="store_true",
        help="run but do not record evidence (debugging only)",
    )
    parser.add_argument("--quiet", action="store_true", help="only print the summary")
    parser.add_argument(
        "--version", action="version", version=f"gf180-tmds-tx harness {HARNESS_VERSION}"
    )
    return parser


def cmd_list() -> int:
    print("Experiments (sim/<slug>/testbench/tb.json):")
    for directory in tb_mod.discover(SIM_DIR):
        try:
            tb = tb_mod.load(directory)
            rate_note = f"  [rates: {', '.join(f'{r:g}' for r in tb.rates_mbps)} Mbps/lane]" if tb.rates_mbps else ""
            print(f"  {directory.name:<20} {tb.description or tb.name}{rate_note}")
        except Exception as exc:  # noqa: BLE001 - surface bad manifests, keep listing
            print(f"  {directory.name:<20} !! {exc}")
    print("\nCorner sets:")
    for name, members in sorted(corners_mod.CORNER_SETS.items()):
        print(f"  {name:<20} {', '.join(members)}")
    print("\nCorners:")
    for name, corner in corners_mod.CORNERS.items():
        print(f"  {name:<20} {corner.description}")
        print(f"  {'':<20} sections: {' '.join(corner.sections)}")
    return EXIT_OK


def cmd_check_env() -> int:
    status = EXIT_OK
    try:
        version = runner.ngspice_version()
        print(f"ngspice : OK   {version}")
    except NgspiceMissing as exc:
        print(f"ngspice : MISSING\n{exc}")
        status = EXIT_ENVIRONMENT
    try:
        pdk = find_pdk()
        print(f"PDK     : OK   {pdk.variant} ({pdk.path}, open_pdks {pdk.version}, via {pdk.source})")
        print(f"  models: {pdk.model_lib}")
        print(f"  xschem: {pdk.xschem_dir}")
    except (PdkConfigError, PdkNotFound) as exc:
        print(f"PDK     : MISSING\n{exc}")
        status = EXIT_ENVIRONMENT
    return status


def cmd_print_env() -> int:
    """Emit shell exports so xschem/ngspice see the same PDK the harness picked."""
    try:
        pdk = find_pdk()
    except (PdkConfigError, PdkNotFound) as exc:
        print(f"# gf180mcu PDK not found\n# {exc.args[0].splitlines()[0]}", file=sys.stderr)
        return EXIT_ENVIRONMENT
    library_path = ":".join(
        str(p)
        for p in [REPO_ROOT / "design"]
        + [d / tb_mod.TESTBENCH_DIRNAME for d in tb_mod.discover(SIM_DIR)]
    )
    print(f'export PDK_ROOT="{pdk.path.parent}"')
    print(f'export PDK="{pdk.variant}"')
    print(f'export GF180_PDK_PATH="{pdk.path}"')
    print(f'export GF180_MODELS="{pdk.ngspice_dir}"')
    print(f'export XSCHEM_USER_LIBRARY_PATH="{library_path}"')
    return EXIT_OK


def run(args: argparse.Namespace) -> int:
    tb_path = _resolve_tb_path(args.testbench)
    tb = tb_mod.load(tb_path, dut=args.dut, solver_method=args.solver_method)

    if args.dry_run and args.backend != "batch":
        print("error: --dry-run is only meaningful with --backend batch", file=sys.stderr)
        return EXIT_ENVIRONMENT
    if args.stage_models and args.backend != "batch":
        print("error: --stage-models is only meaningful with --backend batch", file=sys.stderr)
        return EXIT_ENVIRONMENT
    if args.swept and args.backend != "batch":
        print("error: --swept is only meaningful with --backend batch", file=sys.stderr)
        return EXIT_ENVIRONMENT
    batch = args.backend == "batch"
    swept = batch and args.swept
    try:
        pdk = find_pdk()
        # The batch runner reports its own ngspice version; none runs here.
        ngspice = "pending (batch runner)" if batch else runner.ngspice_version()
    except (PdkConfigError, PdkNotFound, NgspiceMissing) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ENVIRONMENT

    grid = corners_mod.resolve_grid(
        tb,
        corners=args.corners,
        corner_set=args.corner_set,
        temperatures_c=args.temps,
        nominal_supply_v=args.supply,
        supply_tolerance=args.supply_tol,
        rates_mbps=args.rates,
    )
    points = list(grid.points)

    if args.dry_run:
        try:
            if swept:
                print(
                    batch_mod.dry_run_swept_text(
                        tb, pdk, points, args.timeout, stage_model_inputs=args.stage_models,
                        max_concurrent_jobs=args.jobs or batch_mod.MAX_IN_FLIGHT,
                    ),
                    end="",
                )
            else:
                print(
                    batch_mod.dry_run_text(
                        tb, pdk, points, args.timeout, stage_model_inputs=args.stage_models
                    ),
                    end="",
                )
        except batch_mod.BatchError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return EXIT_ENVIRONMENT
        if tb.solver_method:
            # The method rides in each point's circuit body, which a preview
            # does not compose; say so, or the flag would look to be ignored.
            print(
                f"# solver method={tb.solver_method} (--solver-method): one .options "
                f"method={tb.solver_method} line in every point's circuit body, which "
                "this preview does not compose",
                file=sys.stderr,
            )
        count = (
            f"{batch_mod.swept_request_count(tb, points)} request(s) over {len(points)} point(s)"
            if swept else f"{len(points)} request(s)"
        )
        print(f"# {count}; nothing submitted", file=sys.stderr)
        return EXIT_OK

    subset_reason = args.subset_reason or tb.subset_reason
    conformance = None
    if not args.no_write:
        # sim/README.md: an evidence record must cover the full mandated PVT
        # (and, for a transient bench, rate) matrix unless it states why a
        # subset was used. Refuse to record a thin run without that
        # justification rather than quietly banking weak evidence.
        conformance = report.matrix_conformance(tb, points)
        if not conformance["full"] and not subset_reason:
            print(
                "error: this run is a subset of the PVT matrix CLAUDE.md mandates:\n  - "
                + "\n  - ".join(conformance["missing"])
                + "\nRecord it with --subset-reason '<why>', or re-run the full matrix,"
                "\nor use --no-write if this is just a debugging run.",
                file=sys.stderr,
            )
            return EXIT_ENVIRONMENT

        # Raw logs are stored through the artifact broker, never committed.
        # Fail before simulating if that is impossible (no option commits
        # bytes).
        try:
            evidence_store.preflight(REPO_ROOT)
        except evidence_store.EvidenceStoreError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return EXIT_ENVIRONMENT

    experiment_dir = tb.experiment_dir
    records_dir = experiment_dir / report.RECORDS_DIR

    jobs = args.jobs or min(8, (os.cpu_count() or 2))
    if batch:
        # The per-point form keeps at most MAX_IN_FLIGHT submits in flight;
        # the swept form's jobs are klt's split shard jobs, which default to
        # the same modest count and take -j as given (issue #910).
        jobs = (args.jobs or batch_mod.MAX_IN_FLIGHT) if swept else min(jobs, batch_mod.MAX_IN_FLIGHT)
    started = _dt.datetime.now(_dt.timezone.utc)
    # Sample git state *before* the run: the record must describe the tree
    # the netlist was generated from. (Raw per-corner logs are staged under
    # the git-ignored scratch root and stored via the artifact broker, so
    # the run itself never dirties the tracked tree.) A ``--no-write`` run
    # builds no record, so it takes only the commit identity its record id
    # and work directory need, and skips the working-tree scan.
    git = report.git_identity(REPO_ROOT) if args.no_write else report.git_provenance(REPO_ROOT)
    record_id = report.allocate_record_id(REPO_ROOT, records_dir, started, git=git)
    workdir = WORK_DIR / tb.experiment / record_id
    log_dir = None if args.no_write else evidence_store.stage_dir(tb.experiment, record_id)

    if not args.quiet:
        print(f"experiment: {tb.experiment}"
              + (f"  ({tb.description})" if tb.description else ""))
        print(f"pdk       : {pdk.variant} @ {pdk.version}  ({pdk.path})")
        print(f"backend   : {args.backend}" + (" (swept: one klt sim request per analysis)" if swept else ""))
        if not batch:
            print(f"ngspice   : {ngspice}")
        if tb.dut is not None:
            print(f"dut       : {tb.dut_path}  ({tb.dut_provenance_class})")
        method = tb.effective_solver_method
        if method:
            source = "--solver-method, every point" if tb.solver_method else "manifest options"
            print(f"solver    : method={method}  ({source})")
        for line in report.console_grid_lines(grid, jobs):
            print(line)
        print(f"record id : {record_id}")
        print()

    completed = 0

    def progress(result):
        nonlocal completed
        completed += 1
        if args.quiet:
            return
        print(report.console_progress_row(result, completed, len(points), list(tb.measure)))

    wall_start = time.monotonic()
    stage_kw = {"stage_model_inputs": args.stage_models} if batch else {}
    try:
        if swept:
            grid_runner = batch_mod.run_swept
        elif batch:
            grid_runner = batch_mod.run_grid
        else:
            grid_runner = runner.run_grid
        results = grid_runner(
            tb,
            pdk,
            points,
            workdir,
            jobs=jobs,
            timeout_s=args.timeout,
            on_result=progress,
            log_dir=log_dir,
            **stage_kw,
        )
    except NgspiceMissing as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ENVIRONMENT
    except batch_mod.CapacityRefused as exc:
        # The fleet was still refusing a point after its resubmits, so the
        # leg stopped with points that never ran (issue #899). Nothing is
        # recorded from it; the refused launches' transcripts stay in scratch.
        print(
            f"error: {exc}\nnothing recorded: no record, netlist snapshot or artifact "
            "manifest was written. Submit the leg again when the fleet has capacity; "
            f"the klt sim transcripts are in {workdir if log_dir is None else log_dir}",
            file=sys.stderr,
        )
        return EXIT_SIM_ERROR
    except batch_mod.LegIncomplete as exc:
        # The swept leg's request came back with corners that never ran, so
        # the grid holds points it did not measure (issue #910). Nothing is
        # recorded from it; klt's shard map and the transcripts stay in scratch.
        print(
            f"error: {exc}\nnothing recorded: no record, netlist snapshot or artifact "
            f"manifest was written; the klt transcripts are in {log_dir}",
            file=sys.stderr,
        )
        return EXIT_SIM_ERROR
    except batch_mod.BatchError as exc:
        # Never fall back to a local run: report and stop.
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_SIM_ERROR
    wall = time.monotonic() - wall_start

    if args.no_write:
        verdict = report.evaluate_results(tb, results, expected_points=len(results))
    else:
        if batch:
            ngspice = batch_mod.engine_summary(results)
        inputs = report.capture_inputs(tb)
        # Every netlist was composed from one read of the DUT, but ngspice
        # and klt opened the file by path to simulate. A DUT that changed in
        # between was simulated under bytes no netlist cites, so the record
        # would describe a run that never happened (issue #710).
        drift = report.dut_digest_drift(results, inputs)
        if drift:
            cited = ", ".join(sorted({r.dut_sha256 or "<none>" for r in drift}))
            print(
                f"error: the DUT netlist {tb.dut_path} changed during the run: the "
                f"generated netlists of {len(drift)} of {len(results)} points cite "
                f"sha256 {cited}, not the file's current digest; nothing recorded "
                "-- re-run against a stable DUT",
                file=sys.stderr,
            )
            return EXIT_ENVIRONMENT
        record = report.build_record(
            tb=tb,
            points=points,
            results=results,
            env=report.environment(pdk, ngspice, REPO_ROOT, git),
            record_id=record_id,
            started_utc=started.isoformat(timespec="seconds"),
            wall_seconds=wall,
            claim=args.claim,
            supersedes=args.supersedes,
            statistical_convention=args.statistical_convention,
            subset_reason=subset_reason,
            backend=args.backend,
            conformance=conformance,
            testbench_provenance=tb.provenance(inputs=inputs),
        )
        verdict = {
            "n_ok": record["grid"]["points_ok"],
            "summary": record["summary"],
            "failures": record["checks"]["failures"],
            "status": record["status"],
        }

    print()
    print(f"summary ({verdict['n_ok']}/{len(points)} points ok, {wall:.1f}s):")
    for line in report.console_summary_lines(verdict["summary"], verdict["failures"]):
        print(line)

    if not args.no_write:
        try:
            record["stored_evidence"] = evidence_store.store_run(
                tb.experiment, record_id, log_dir, REPO_ROOT
            )
        except evidence_store.EvidenceStoreError as exc:
            print(f"error: evidence not recorded: {exc}", file=sys.stderr)
            return EXIT_ENVIRONMENT
        snapshot = report.write_netlist_snapshot(tb, experiment_dir, record_id, inputs=inputs)
        record_path = report.write_record(record, experiment_dir)
        print()
        print(f"record    : {record_path}")
        print(f"snapshot  : {snapshot}")
        print(f"manifest  : {record['stored_evidence']['manifest']}")
        print(f"staged    : {log_dir}  (bytes stored via klt artifact; not committed)")
    else:
        print()
        print("evidence  : not recorded (--no-write)")
    print(f"work dir  : {workdir}")
    print(f"status    : {verdict['status'].upper()}")

    if verdict["status"] == "error":
        return EXIT_SIM_ERROR
    if verdict["status"] == "fail":
        return EXIT_CHECK_FAILED
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.list:
        return cmd_list()
    if args.check_env:
        return cmd_check_env()
    if args.print_env:
        return cmd_print_env()
    if not args.testbench:
        parser.print_help()
        return EXIT_ENVIRONMENT
    try:
        return run(args)
    except (FileNotFoundError, ValueError, KeyError, report.RecordExists) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ENVIRONMENT
