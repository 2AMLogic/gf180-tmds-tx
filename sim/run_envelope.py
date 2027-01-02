#!/usr/bin/env python3
"""Write and verify the whole-grid ``klt sim`` envelopes T1 item 5 cites.

    python3 sim/run_envelope.py write <experiment> [--rate MBPS] [--record-id ID]
    klt sim sim/<experiment>/envelopes/<ID>.request.json --backend batch \
        --wait-for-capacity 600 --format json \
        --report-out sim/<experiment>/envelopes/<ID>.json -o sim/.work/envelopes/<ID>
    python3 sim/run_envelope.py verify <experiment> [<ID> ...]

``write`` derives a ``klt sim`` request (and its circuit body) from the
experiment's existing testbench definition -- the same DUT, fragment,
measures, limits and corner grid its Markdown records were taken against --
and writes them under ``sim/<experiment>/envelopes/``. An explicit
``--record-id`` must be a single filename with no directory component.
Any existing ``<ID>.*`` file reserves that ID. One request covers the
whole grid unless the bench has per-rate transient windows
(``analyses_by_rate``), in which case it gets one request per rate,
each its own record. Every graded check is tagged with the DR-0013 row it
grades, read from ``signoff/analog-spec.json``, so ``klt signoff`` derives
the envelope's row coverage from the report itself.

The ``klt sim`` run itself is not driven from here: a multi-corner grid goes
to the batch fleet (``--wait-for-capacity`` per the host rule) and may
outlive any one shell, so the report is collected with ``--report-out``
straight into its committed path. ``write`` prints that command, and the
``verify`` after it, for the record it wrote, every argument quoted for a
POSIX shell: paste them as printed, because an ID is a literal filename and
a shell rewrites an unquoted ``[``, ``*``, ``$`` or space in one.
``verify`` then holds that report to the
bench's contract (``harness.klt_envelope.grid_problems``: ``klt sim``'s own
verdict, the full mandated grid exactly once, and the harness's grid-level
checks ``klt sim`` cannot grade) and prints the per-row worst case with its
binding corner. The report's ``environment.netlist_closure`` must record
the current digests of the DUT and fragment the bench selects
(``harness.batch.include_problems``, issue #2100). The saved request's
``measurements`` must match the bench's current formulas, limits and row
tags in order (``harness.klt_envelope.measurements_mismatch``, issue #2065).
The report must then summarise each graded check once, under that check's
limits and row tag, and give no other summary limits or a tag
(``harness.klt_envelope.summaries_mismatch``, issue #2194): the printed rows
and ``klt signoff``'s row coverage are both read from the summaries' tags.
An envelope that fails ``verify`` is not cited. Without an
``ID``, ``verify`` reads the bench's item-5 citations from
``signoff/manifest.json``, each as the path the manifest names: a citation
that is not a ``.json`` report is an error, never a pointer to the report
beside it. Before a whole grid can pass, its saved request must specify
the analysis the bench resolves now. For a sliced bench, ``verify`` checks
and displays the analysis for each rate. A mismatch names both analyses.
Each saved request must also send every process corner once with its
model sections in order, every temperature once, and exactly the bench's
aligned parameter rows for that grid or rate slice. The shared request
reader rejects overrides, exclusions and extra sweep axes that change
the product of those coordinates.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SIM_DIR = REPO_ROOT / "sim"
sys.path.insert(0, str(SIM_DIR))

from harness import corners, klt_envelope  # noqa: E402
from harness.batch import (  # noqa: E402
    engine_version_from_report,
    fleet_receipts,
    format_engine_version,
    include_problems,
    printed_record_command,
    printed_sim_command,
    worker_pdk,
)
from harness.report import RecordExists, _create_exclusive, allocate_record_id  # noqa: E402
from harness.testbench import ManifestRefused  # noqa: E402
from harness.testbench import load_for_command as load_testbench  # noqa: E402

ENVELOPES_DIRNAME = "envelopes"
REPORT_SUFFIX = ".json"
ANALOG_SPEC = REPO_ROOT / "signoff" / "analog-spec.json"
MANIFEST = Path("signoff") / "manifest.json"
WORK_DIR = SIM_DIR / ".work" / ENVELOPES_DIRNAME
#: Problems ``verify`` lists before summarising the rest as a count.
MAX_PRINTED_PROBLEMS = 12


def spec_row_tags(tb) -> dict[str, str]:
    """Measurement name -> DR-0013 row id for this bench, from
    ``signoff/analog-spec.json``: every ``checks`` entry of every row's
    evidence names that row's graded checks in its testbench. A check the
    map grades for two different rows has no single ``spec_row`` and is
    refused."""
    doc = json.loads(ANALOG_SPEC.read_text())
    bench = f"sim/{tb.experiment}"
    tags: dict[str, str] = {}
    for row in doc["rows"]:
        for evidence in row.get("evidence") or []:
            if evidence.get("testbench") != bench:
                continue
            for check in evidence.get("checks") or []:
                other = tags.setdefault(check, row["id"])
                if other != row["id"]:
                    raise klt_envelope.EnvelopeError(
                        f"{ANALOG_SPEC.relative_to(REPO_ROOT)}: check {check!r} in {bench}"
                        f" is tagged with rows {other!r} and {row['id']!r}"
                    )
    return tags


def _envelopes_dir(tb) -> Path:
    return tb.experiment_dir / ENVELOPES_DIRNAME


def _envelope_files(directory: Path, record_id: str) -> list[Path]:
    """The files already under ``record_id`` -- its body, request or
    collected report -- in name order. The id is read as written: a ``*``,
    ``?`` or ``[`` in it matches only itself. A directory not made yet holds
    none; one that cannot be listed is an error, because ``Path.glob`` skips
    it in silence and every id in it would read as free."""
    prefix = f"{record_id}."
    try:
        return sorted(p for p in directory.iterdir() if p.name.startswith(prefix))
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise klt_envelope.EnvelopeError(f"cannot check for files under {record_id}: {exc}") from exc


def _envelope_occupied(directory: Path, record_id: str) -> bool:
    """An id is taken once any envelope file under it exists."""
    return bool(_envelope_files(directory, record_id))


def _refusal(path: Path) -> str:
    return f"{path.relative_to(REPO_ROOT)} already exists; envelopes are append-only"


def _write_one(tb, record_id: str, rate: float | None, *, spec_rows: dict[str, str]) -> None:
    """Write the body and request of one fresh record. An id with any file
    under it is refused before either is written -- the rule the allocator
    skips ids by -- because a lone request or report would otherwise gain
    files it was not made with. The ``"x"`` creates still settle two writers
    that both find the id free."""
    directory = _envelopes_dir(tb)
    taken = _envelope_files(directory, record_id)
    if taken:
        raise SystemExit(_refusal(taken[0]))
    body_path = directory / f"{record_id}.body.spice"
    request_path = directory / f"{record_id}.request.json"
    body, request = klt_envelope.render_envelope(
        tb, body_path, rate=rate, spec_rows=spec_rows
    )
    directory.mkdir(parents=True, exist_ok=True)
    for path, text in ((body_path, body), (request_path, json.dumps(request, indent=2) + "\n")):
        try:
            _create_exclusive(path, text, _refusal(path))
        except RecordExists as exists:
            raise SystemExit(str(exists)) from None
        print(f"wrote {path.relative_to(REPO_ROOT)}")
    report = directory / f"{record_id}.json"
    command, outputs = printed_sim_command(
        request_path.relative_to(REPO_ROOT),
        report.relative_to(REPO_ROOT),
        WORK_DIR.relative_to(REPO_ROOT) / record_id,
    )
    print(f"run from the repo root:\n  {command} \\\n      {outputs}")


def cmd_write(slug: str, record_id: str | None, rate: float | None) -> int:
    # With "new/../id", the lookup could see a missing directory and
    # mkdir would then make the write land beside an existing report.
    if record_id is not None and (record_id in ("", ".", "..") or Path(record_id).name != record_id):
        raise klt_envelope.EnvelopeError("--record-id must be a single filename")
    tb = load_testbench(SIM_DIR / slug)
    directory = _envelopes_dir(tb)
    sliced = bool(tb.analyses_by_rate)
    rates = klt_envelope.request_rates(tb)
    if sliced:
        if rate is not None and rate not in tb.rates_mbps:
            raise SystemExit(f"{slug}: {rate:g} Mbps is not one of its declared rates")
        if rate is not None:
            rates = [rate]
        if record_id is not None and len(rates) != 1:
            raise SystemExit("--record-id needs --rate: each rate slice is its own record")
    else:
        if rate is not None:
            raise SystemExit(f"{slug}: one request covers its whole grid; there is no --rate")
    # Read once, so every record of this command carries the same row tags.
    spec_rows = spec_row_tags(tb)
    ids = []
    for r in rates:
        # Minted just before its write, so it sees the preceding records.
        new_id = record_id or allocate_record_id(REPO_ROOT, directory, occupied=_envelope_occupied)
        _write_one(tb, new_id, r, spec_rows=spec_rows)
        ids.append(new_id)
    if sliced and len(rates) != len(tb.rates_mbps):
        print(f"verify {slug} with the record IDs for all declared rates")
    else:
        verify = printed_record_command("sim/run_envelope.py", "verify", slug, *ids)
        print(f"then: {verify}")
    return 0


def _slice_of(
    tb, request: dict, record_id: str
) -> tuple[float | None, list[tuple[float, ...]] | None]:
    """Select one rate from validated rows and keep them for the grid check.

    A whole-grid bench needs no rate lookup. Its rows are read with the
    other request axes, even for a bench with no rate column at all.
    """
    if not tb.analyses_by_rate:
        return None, None
    block = request.get("corners")
    params = block.get("params") if isinstance(block, dict) else None
    rows = corners.request_param_rows(params)
    if klt_envelope.RATE_PARAM not in params:
        raise corners.RequestCornerError(f"corners.params is missing {klt_envelope.RATE_PARAM!r}")
    index = tuple(params).index(klt_envelope.RATE_PARAM)
    rates = {row[index] for row in rows}
    if len(rates) != 1:
        raise SystemExit(
            f"{record_id}: expected one rate in a per-rate request, found {sorted(rates)}"
        )
    return rates.pop(), rows


def _saved_analysis(tb, rate: float | None, request: dict, record_id: str) -> tuple[str, str]:
    """Check the saved ``(kind, args)`` against the bench's effective analysis
    for the whole grid (``rate=None``) or one rate slice, including any
    documented ``TRANSIENT_WINDOWS`` exception. The comparison is exact so
    even an equivalent spelling (``5.6e-7`` for ``560e-9``) counts as a
    different request, as it does in the citation regeneration tests.
    """
    kind, args = klt_envelope.analysis_for(tb, rate)
    saved = request.get("analysis")
    found = (saved.get("kind"), saved.get("args")) if isinstance(saved, dict) else None
    if found != (kind, args):
        suffix = f" at {rate:g} Mbps/lane" if rate is not None else ""
        raise klt_envelope.EnvelopeError(
            f"{record_id}: the saved request's analysis is {json.dumps(saved)}, but"
            f" {tb.name} resolves {json.dumps({'kind': kind, 'args': args})}{suffix}"
        )
    return kind, args


def _row_order(tag: object) -> tuple[int, int]:
    """Put unreadable tags after numbered rows and before untagged checks."""
    if tag is None:
        return 2, 0
    try:
        return 0, int(str(tag))
    except ValueError:
        return 1, 0


def _print_rows(report: dict, tb, definitions: list[dict]) -> None:
    """Per summary of a measurement the envelope grades: limits, worst case
    and its binding corner, under the DR-0013 row the report tags it with.
    Rows are in number order with the untagged summaries last, and within a
    row in ``checks`` order. ``definitions`` is the bench's measurement
    list, and the entries with ``limits`` are the graded ones. Every summary
    of a graded name is printed, a repeated one included: nothing is looked
    up by name, and ``harness.klt_envelope.summaries_mismatch`` decides
    whether the names and tags shown are the bench's (issue #2194). A report
    saved before the bench gained a measurement has no summary for it, so it
    gets no row."""
    graded = frozenset(d["name"] for d in klt_envelope.graded_entries(definitions))
    order = {name: index for index, name in enumerate(tb.checks)}
    rows = [
        m for m in klt_envelope.graded_entries(report.get("measurements"), graded)
        if isinstance(m.get("name"), str) and m["name"] in graded
    ]
    rows.sort(key=lambda m: (_row_order(m.get("spec_row")), order[m["name"]]))
    print(f"{'row':>4}  {'measurement':16} {'limits':22} {'worst':>12}  {'margin':>10}  binding corner")
    for m in rows:
        row = "-" if m.get("spec_row") is None else str(m["spec_row"])
        worst = m.get("worst_case") or {}
        margin = worst.get("margin")
        margin_text = "-" if margin is None else f"{margin:.4g}"
        print(
            f"{row:>4}  {m.get('name'):16} {json.dumps(m.get('limits')):22}"
            f" {worst.get('value')!s:>12}  {margin_text:>10}"
            f"  {worst.get('corner_id')}"
        )


def _read_report(
    tb, path: Path, spec_rows: dict[str, str], grids: dict[float | None, corners.ResolvedGrid]
) -> tuple[float | None, dict, list[str]]:
    """Print one report's summary and graded rows. Return the rate, report
    and any problems with the saved corners and measurements, or -- once the
    saved measurements are the bench's -- with the report's summaries of them.
    All checks share the request decoded here."""
    report, request = klt_envelope.read_saved_pair(path)
    engine = format_engine_version(engine_version_from_report(report)) or "ngspice version unreported"
    host = (report.get("environment") or {}).get("engine_host")
    if host == "worker":
        location = "on the worker"
    elif host == "local":
        location = "locally"
    else:
        location = "(host unreported)"
    # A surviving receipt whose PDK metadata is missing or malformed reads as
    # "unreported"; it must not stop the run's own diagnostics (issue #2147).
    job_ids, stamps = [], set()
    for receipt in fleet_receipts(report):
        if receipt.get("job_id"):
            job_ids.append(str(receipt["job_id"]))
        stamp = worker_pdk(receipt).get("stamp_text")
        stamps.add(stamp if isinstance(stamp, str) and stamp else "unreported")
    print(
        f"{path.relative_to(REPO_ROOT)}: status {report.get('status')},"
        f" {report.get('corner_count')} corners ({report.get('passed')} passed,"
        f" {report.get('failed')} failed, {report.get('errored')} errored),"
        f" fleet jobs {', '.join(job_ids) or 'none'},"
        f" {engine} {location},"
        f" worker PDK {', '.join(sorted(stamps)) or 'unreported'}"
    )
    try:
        rate, rows = _slice_of(tb, request, path.stem)
    except corners.RequestCornerError as exc:
        return None, report, [f"{path.stem}: the saved request's {exc}"]
    # A failed whole-grid run still needs its rows and grid diagnostics,
    # even if the request lacks an analysis.
    if rate is not None or report.get("status") == "pass":
        analysis = _saved_analysis(tb, rate, request, path.stem)
    else:
        analysis = klt_envelope.analysis_for(tb, rate)
    if rate is not None:
        print(f"rate slice {rate:g} Mbps/lane; analysis {analysis}")
    # Use the same analysis kind for the measurement cards as `write`.
    definitions = klt_envelope.envelope_measurements(tb, analysis[0], spec_rows)
    _print_rows(report, tb, definitions)

    # grid_problems names any undeclared rate. There is no matching grid
    # against which to check that request.
    problems = []
    if rate in grids:
        problems = klt_envelope.process_problems(request, tb, grids[rate], path.stem, rows=rows)
    mismatch = klt_envelope.measurements_mismatch(request.get("measurements"), definitions)
    if mismatch:
        problems.append(f"{path.stem}: the saved request's measurements are not the bench's: {mismatch}")
    else:
        # The request is the bench's, so the report must summarise it: the
        # table above shows each summary under the row the report claims.
        mismatch = klt_envelope.summaries_mismatch(report.get("measurements"), definitions)
        if mismatch:
            problems.append(
                f"{path.stem}: the report's graded summaries, in name order, are not the"
                f" bench's: {mismatch}"
            )
    return rate, report, problems


def cited_reports(manifest: dict, slug: str) -> list[Path]:
    """The bench's item-5 (analog) citations: repo-relative report paths, in
    manifest order, duplicates kept. A citation is read as the file it names,
    so one that is not a ``.json`` report is refused here instead of being
    resolved to a report nearby. The manifest's own string is checked, because
    ``Path`` drops a trailing ``/`` or ``/.`` and would open the report that
    ``<report>.json/`` does not name."""
    directory = Path("sim") / slug / ENVELOPES_DIRNAME
    files = [c["file"] for c in manifest["evidence"]["5.analog"]]
    cited = [file for file in files if Path(file).parent == directory]
    for file in cited:
        if not file.endswith(REPORT_SUFFIX):
            raise klt_envelope.EnvelopeError(
                f"{MANIFEST.as_posix()}: item-5 citation {file} is not a {REPORT_SUFFIX} report"
            )
    return [Path(file) for file in cited]


def cmd_verify(slug: str, record_ids: list[str]) -> int:
    """Grade the bench's reports together, by record ID or by citation.
    List input file problems alongside grid failures. If the grid passes,
    report any corner or measurement problems in the saved requests."""
    tb = load_testbench(SIM_DIR / slug)
    if record_ids:
        paths = [_envelopes_dir(tb) / f"{record_id}{REPORT_SUFFIX}" for record_id in record_ids]
    else:
        manifest = json.loads((REPO_ROOT / MANIFEST).read_text())
        paths = [REPO_ROOT / path for path in cited_reports(manifest, slug)]
    # Read the bench's row tags and input files once across all rate slices.
    spec_rows = spec_row_tags(tb)
    includes = tb.direct_includes()
    grids = klt_envelope.envelope_grids(tb)
    reports, problems, request_problems = [], [], []
    for path in paths:
        rate, report, issues = _read_report(tb, path, spec_rows, grids)
        if rate is not None or not tb.analyses_by_rate:
            reports.append((rate, report))
        problems.extend(include_problems(path.stem, report, includes))
        request_problems.extend(issues)
    # A malformed sweep has no rate to grade. Report its row error once
    # without inventing a missing slice or grading an incomplete union.
    if len(reports) == len(paths):
        problems.extend(klt_envelope.grid_problems(reports, tb, grids=grids) or request_problems)
    else:
        problems.extend(request_problems)
    for problem in problems[:MAX_PRINTED_PROBLEMS]:
        print(f"PROBLEM: {problem}")
    if len(problems) > MAX_PRINTED_PROBLEMS:
        print(f"PROBLEM: ... and {len(problems) - MAX_PRINTED_PROBLEMS} more")
    if problems:
        print(f"FAIL: {len(problems)} problem(s); do not cite this envelope")
        return 1
    print("PASS: whole-grid envelope passes klt sim and every harness check")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="run_envelope.py",
        description="Write and verify the whole-grid klt sim envelopes T1 item 5 cites.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    write = sub.add_parser("write", help="write a fresh <ID>.body.spice + <ID>.request.json")
    write.add_argument("experiment", metavar="EXPERIMENT")
    write.add_argument(
        "--record-id", default=None,
        help="use a single filename as the ID. Any existing <ID>.* file reserves that ID",
    )
    write.add_argument(
        "--rate", type=float, default=None,
        help="build only this rate's request (benches with per-rate transient windows)",
    )
    verify = sub.add_parser("verify", help="check the complete set of reports against its bench")
    verify.add_argument("experiment", metavar="EXPERIMENT")
    verify.add_argument(
        "record_ids", metavar="RECORD_ID", nargs="*",
        help="all reports for the bench (default: item-5 citations)",
    )
    args = parser.parse_args(argv)
    try:
        if args.command == "write":
            return cmd_write(args.experiment, args.record_id, args.rate)
        return cmd_verify(args.experiment, args.record_ids)
    except (klt_envelope.EnvelopeError, ManifestRefused) as exc:
        # A manifest the shared loader refuses -- a check limit that is not
        # a number, say -- is reported by the loader's own text, before a
        # request is written or a report graded (issue #2038).
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
