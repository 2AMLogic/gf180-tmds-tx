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
straight into its committed path. ``verify`` then holds that report to the
bench's contract (``harness.klt_envelope.grid_problems``: ``klt sim``'s own
verdict, the full mandated grid exactly once, and the harness's grid-level
checks ``klt sim`` cannot grade) and prints the per-row worst case with its
binding corner. Each report must name its sibling ``<ID>.body.spice`` from
the repo root and pin the SHA-256 of its current bytes (issue #2029).
For a rate slice, the analysis in the saved request must match the one
the bench resolves for that rate now. A mismatch names both analyses.

An envelope that fails ``verify`` is not cited. Without an ``ID``, ``verify``
reads the bench's item-5 citations from ``signoff/manifest.json``. Each must
name a ``.json`` report directly.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SIM_DIR = REPO_ROOT / "sim"
sys.path.insert(0, str(SIM_DIR))

from harness import klt_envelope  # noqa: E402
from harness.batch import fleet_receipts, sim_command  # noqa: E402
from harness.report import RecordExists, _create_exclusive, allocate_record_id  # noqa: E402
from harness.testbench import load as load_testbench  # noqa: E402

ENVELOPES_DIRNAME = "envelopes"
REPORT_SUFFIX = ".json"
BODY_SUFFIX = ".body.spice"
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
    body_path = directory / f"{record_id}{BODY_SUFFIX}"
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
    command = " ".join(sim_command("klt", request_path.relative_to(REPO_ROOT)))
    print(
        "run from the repo root:\n"
        f"  {command} \\\n"
        f"      --report-out {report.relative_to(REPO_ROOT)} -o {WORK_DIR.relative_to(REPO_ROOT)}/{record_id}"
    )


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
        print(f"then: python3 sim/run_envelope.py verify {slug} {' '.join(ids)}")
    return 0


def _slice_of(tb, request: dict, record_id: str) -> float | None:
    """The rate ``record_id``'s saved request was built for, or None for a
    whole-grid bench. ``request`` is that request already decoded: this
    selects a rate and reads no file."""
    rates = set((request.get("corners") or {}).get("params", {}).get(klt_envelope.RATE_PARAM, []))
    if not tb.analyses_by_rate:
        return None
    if len(rates) != 1:
        raise SystemExit(
            f"{record_id}: expected one rate in a per-rate request, found {sorted(rates)}"
        )
    return rates.pop()


def _saved_analysis(tb, rate: float, request: dict, record_id: str) -> tuple[str, str]:
    """The ``(kind, args)`` a rate slice's saved request ran, which must be
    what the bench resolves for that rate now (``klt_envelope.analysis_for``:
    the declared line, or its documented ``TRANSIENT_WINDOWS`` exception).

    ``verify`` reports this as the window the slice's readings were
    collected over, so it is read from the request that was submitted. A
    request saved before the bench's window changed, or one carrying no
    analysis, is refused by ID with both values instead of being described
    by the current bench (issue #2033). The comparison is exact, as the
    byte-for-byte regeneration the citation tests hold a request to is: an
    equivalent spelling (``5.6e-7`` for ``560e-9``) is a different request.
    """
    kind, args = klt_envelope.analysis_for(tb, rate)
    saved = request.get("analysis")
    found = (saved.get("kind"), saved.get("args")) if isinstance(saved, dict) else None
    if found != (kind, args):
        raise klt_envelope.EnvelopeError(
            f"{record_id}: the saved request's analysis is {json.dumps(saved)}, but"
            f" {tb.name} resolves {json.dumps({'kind': kind, 'args': args})}"
            f" at {rate:g} Mbps/lane"
        )
    return kind, args


def _print_rows(report: dict, tb) -> None:
    """Per measurement the envelope grades: limits, worst case and its
    binding corner, and the DR-0013 row it grades. A report saved before the
    bench gained a measurement has no summary for it, so it gets no row."""
    rollup = {m["name"]: m for m in report.get("measurements") or []}
    rows: dict[str, list[dict]] = {}
    for name, check in tb.checks.items():
        if klt_envelope.limits_of(check) is None or name not in rollup:
            continue
        m = rollup[name]
        rows.setdefault(str(m.get("spec_row") or "-"), []).append(m)
    print(f"{'row':>4}  {'measurement':16} {'limits':22} {'worst':>12}  {'margin':>10}  binding corner")
    for row in sorted(rows, key=lambda r: (r == "-", int(r) if r != "-" else 0)):
        for m in rows[row]:
            worst = m.get("worst_case") or {}
            margin = worst.get("margin")
            margin_text = "-" if margin is None else f"{margin:.4g}"
            print(
                f"{row:>4}  {m.get('name'):16} {json.dumps(m.get('limits')):22}"
                f" {worst.get('value')!s:>12}  {margin_text:>10}"
                f"  {worst.get('corner_id')}"
            )


def _read_report(tb, path: Path) -> tuple[float | None, dict]:
    report = json.loads(path.read_text())
    environment = report.get("environment") or {}
    receipts = fleet_receipts(report)
    job_ids = [str(r["job_id"]) for r in receipts if r.get("job_id")]
    workers = [r.get("worker_environment") or {} for r in receipts]
    stamps = sorted({(w.get("pdk") or {}).get("stamp_text") or "unreported" for w in workers})
    request = json.loads(path.with_suffix(".request.json").read_text())
    rate = _slice_of(tb, request, path.stem)
    print(
        f"{path.relative_to(REPO_ROOT)}: status {report.get('status')},"
        f" {report.get('corner_count')} corners ({report.get('passed')} passed,"
        f" {report.get('failed')} failed, {report.get('errored')} errored),"
        f" fleet jobs {', '.join(job_ids) or 'none'},"
        f" ngspice-{environment.get('engine_version')} on the worker,"
        f" worker PDK {', '.join(stamps) or 'unreported'}"
    )
    if tb.analyses_by_rate:
        analysis = _saved_analysis(tb, rate, request, path.stem)
        print(f"rate slice {rate:g} Mbps/lane; analysis {analysis}")
    _print_rows(report, tb)
    return rate, report


def _pinned_body_hash(report: dict):
    """``report``'s ``provenance.input.content_hash`` -- whatever JSON value
    it holds -- or ``None`` when a key on the way is missing or the value
    there is not a mapping."""
    node = report
    for key in ("provenance", "input", "content_hash"):
        node = node.get(key) if isinstance(node, dict) else None
    return node


def body_pin_problems(report: dict, report_path: Path) -> list[str]:
    """Where ``report``, already decoded from ``report_path``, fails to
    belong to the circuit body beside it: one line per defect, none for a
    report the request beside it produced.

    A ``klt sim`` report names the netlist it ran (``netlist``: a path with
    its ``scope``, ``repo`` for one relative to the repo root) and pins the
    bytes it read (``provenance.input.content_hash``, ``sha256:`` over the
    body). The writer puts that body at the report's sibling
    ``<ID>.body.spice`` and the request names that file, so a report belongs
    under this ID only when it names exactly that path and pins the SHA-256
    of the bytes in it now. The grid check alone lets a sweep's report filed
    under a smaller control's ID pass on the sweep's points (issue #2029).
    Only the sibling is read: the path the report names is a claim to
    compare, never a file to open. A body that cannot be read is a problem,
    not a crash, so ``verify`` still lists the run's other problems.
    """
    name = report_path.relative_to(REPO_ROOT).as_posix()
    body_path = report_path.with_suffix(BODY_SUFFIX)
    expected = {"path": body_path.relative_to(REPO_ROOT).as_posix(), "scope": "repo"}
    problems = []
    netlist = report.get("netlist")
    if netlist != expected:
        problems.append(
            f"{name}: netlist {netlist!r} is not the body beside the report, {expected!r}"
        )
    try:
        body = body_path.read_bytes()
    except OSError as exc:
        reason = exc.strerror or str(exc)
        problems.append(f"{name}: body {expected['path']} cannot be read: {reason}")
        return problems
    digest = "sha256:" + hashlib.sha256(body).hexdigest()
    pinned = _pinned_body_hash(report)
    if pinned != digest:
        problems.append(
            f"{name}: provenance.input.content_hash {pinned!r} is not {digest},"
            f" the sha256 of {expected['path']}"
        )
    return problems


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
    """Grade the bench's reports, by record ID or by citation: each is
    bound to the body beside it (:func:`body_pin_problems`) before the grid
    is graded, so an unrelated report's passing points cannot stand in for
    the record's. Both land in one problem list, after the per-report
    summaries, so an incomplete run keeps its diagnostics either way."""
    tb = load_testbench(SIM_DIR / slug)
    if record_ids:
        paths = [_envelopes_dir(tb) / f"{record_id}{REPORT_SUFFIX}" for record_id in record_ids]
    else:
        manifest = json.loads((REPO_ROOT / MANIFEST).read_text())
        paths = [REPO_ROOT / path for path in cited_reports(manifest, slug)]
    reports = [_read_report(tb, path) for path in paths]
    problems = [
        problem
        for path, (_rate, report) in zip(paths, reports)
        for problem in body_pin_problems(report, path)
    ] + klt_envelope.grid_problems(reports, tb)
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
    except klt_envelope.EnvelopeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
