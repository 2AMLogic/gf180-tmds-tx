#!/usr/bin/env python3
"""``klt yield`` evidence for T1 item 6 (analog) -- issue #229.

    python3 sim/cml-driver-mismatch/run_yield.py write [--record-id ID] [--n N]
    klt sim sim/cml-driver-mismatch/yield/<ID>/<request>.request.json --backend batch \\
        --wait-for-capacity 600 --format json \\
        --report-out sim/cml-driver-mismatch/yield/<ID>/<request>.json -o sim/.work/yield/<ID>/<request>
    python3 sim/cml-driver-mismatch/run_yield.py derive <ID> [--n N] [--klt <klt>]

``klt signoff`` grades "statistical claims carry Monte Carlo evidence" (item
6) only from ``klt yield`` JSON reports, and refuses a report whose
``sample_size.verdict`` is ``insufficient`` or whose declared negative
control did not show the seeded degradation. This driver turns the
``sim/cml-driver-mismatch`` campaign (the DUT, fragment, switch and seeds
of the committed Markdown mismatch records -- unchanged) into that
evidence. The deck settings, seed schedule and DC probes below are the ones
those records ran from, so the yield campaign stays comparable to them; the
records were written by ``run_mc.py``, a Monte Carlo sweep driver since
retired (issue #865) and kept in git history (``signoff/README.md``, item 6).

- **Per process corner, never pooled.** Each corner gets its own Monte
  Carlo request, its own negative-control request and therefore its own
  ``klt yield`` report: the five corners are the deterministic axis item 5
  already grades, and item 6's claim is made *combined with* them, not
  instead (DR-0013's matrix is the process axis this campaign adds sample
  count against, at nominal temperature and supply as the Markdown
  records ran).
- **Sized.** ``n`` defaults to 200 per corner. With zero observed failures
  the 95 % Clopper-Pearson interval reaches the default +/-1 % half-width
  only at n >= 183, so 200 clears ``sample_size.verdict`` with margin.
  ``derive`` requires exactly ``--n`` usable draws of every measurement in
  both campaigns. ``write`` prints the ``derive`` command with its own ``--n``,
  and a manual run must pass the same count.
- **A negative control that is itself a campaign.** ``klt yield-samples``
  derives the control from a second ``klt sim`` Monte Carlo report, never
  from a hand-edited one, so the control here is N samples of the seeded
  defect the Markdown records' control point used -- ``par_tail_val=1e-4``,
  an artificially tiny Pelgrom area term on the tail mirror through
  gf180mcu's own unmodified mismatch mechanism -- drawn from a seed
  independent of the nominal campaign's.
- **Against the rows' own limits.** ``swing_dc`` (DR-0013 row 1, 400-600
  mV), ``vcm_dc`` (row 2, 2.8-3.3 V) and ``itail_dc`` (row 9, 8-12 mA --
  the quantity the dominant tail-mirror mismatch sets directly) carry their
  limits in the request, and ``klt yield`` reports Cpk / sigma-to-spec
  against them. No ``target_yield`` is declared because the ratified spec
  states none; the report's ``status`` is therefore ``reported``, which is
  the honest verdict for a campaign nothing could fail.

``write`` derives the bodies and requests and commits them under
``sim/cml-driver-mismatch/yield/<ID>/``. They are built against
``harness.pdk``'s offline pinned ``Pdk``, like the item 5 envelopes and the
PEX requests: no local PDK install is looked up, and every request names
DR-0010's variant. The ``klt sim`` runs go to the batch fleet
(``--wait-for-capacity`` per the host rule) and land in their committed
paths with ``--report-out``. ``write`` prints each of those commands, and
the ``derive`` after them, with every argument quoted for a POSIX shell, so
an ID a shell would rewrite still names its own campaign when pasted.
``derive`` then runs ``klt yield-samples`` and
``klt yield`` per corner with the pinned grading build
(``klayout-tools[yield]==<pin>``, the extra ``klt yield`` needs), writes
``samples_<corner>.json`` / ``yield_<corner>.json`` beside the reports, and
refuses any report that would not grade: a JSON object repeating a key
(``harness.provenance.decode_json``, issue #2271 -- never saved, where
``json.loads`` would keep the last member), an insufficient sample, an
undetected control, an errored draw or a measurement outside its limits.
Every other report is saved as ``klt`` wrote it, grading problems or none.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SIM_DIR = REPO_ROOT / "sim"
sys.path.insert(0, str(SIM_DIR))

from harness import batch  # noqa: E402
from harness.corners import CORNER_SETS, CORNERS  # noqa: E402
from harness.pdk import GF180_NGSPICE_DESIGN_INCLUDE, PINNED_PDK  # noqa: E402
from harness.provenance import RepeatedKeyError, decode_json  # noqa: E402
from harness.report import allocate_record_id  # noqa: E402
from harness.testbench import is_finite_number  # noqa: E402

YIELD_DIRNAME = "yield"
WORK_DIR = SIM_DIR / ".work" / YIELD_DIRNAME
PROCESS_CORNERS = [CORNERS[name] for name in CORNER_SETS["mos"]]

#: Samples per corner, nominal and control alike. 183 is the zero-failure
#: 95 % Clopper-Pearson requirement for a +/-1 % half-width; 200 clears it.
DEFAULT_N = 200
TEMP_C = 27.0
#: Nominal Pelgrom-area scale of the tail-mirror device (nf*m -- see
#: cml_driver_dut_mismatch.spice's header for why this is the standard
#: multi-finger/multi-copy mismatch-averaging convention, and why it is
#: decoupled from the transistor's real electrical width/current). The
#: nominal pair and mirror scales are fixed in ``compose_body``.
PAR_TAIL_NOMINAL = 200
#: Negative control: an artificially tiny par_tail_val on the SAME unmodified
#: nfet_03v3_dss mismatch machinery (~1/2,000,000th of the nominal Pelgrom
#: area term on the tail-mirror device), at a fixed seed empirically verified
#: (see the record) to push swing_dc/vcm_dc outside DR-0002's window.
NEG_CTRL_PAR_TAIL = 1e-4
#: Deterministic base seed of the nominal draw, the one the Markdown
#: mismatch records cite; the control seeds are offset from it.
BASE_SEED = 20260814
#: gf180mcu's vendor deck is HSPICE-style; the pre-migration record ran with
#: ngspice's `hs a` compatibility mode from the host's ~/.spiceinit. Request it
#: explicitly so the run does not depend on any host's init file.
NGSPICE_INIT = ("set ngbehavior=hsa",)
#: The control's seeds sit a fixed offset from the nominal campaign's so the
#: two draws are independent (klt yield.md, "Negative control").
CONTROL_SEED_OFFSET = 500_000
#: An ``.op`` unit takes well under a second; 15 s keeps a 200-sample request
#: inside the fleet's whole-job ceiling as one job (200 x 15 s + 120 s).
TIMEOUT_S = 15

#: The campaign's DC probes over the ``.op`` result -- the statically steered
#: driver's single-ended swing, common mode and tail current -- each with the
#: spec row (DR-0013) and limits ``klt yield`` grades it against.
MEASUREMENTS = [
    {"name": "swing_dc", "expr": "v(outn)-v(outp)", "spec_row": "1", "limits": {"min": 0.4, "max": 0.6}},
    {"name": "vcm_dc", "expr": "(v(outn)+v(outp))/2", "spec_row": "2", "limits": {"min": 2.8, "max": 3.3}},
    {"name": "itail_dc", "expr": "((v(avcc)-v(outp))+(v(avcc)-v(outn)))/50", "spec_row": "9",
     "limits": {"min": 8e-3, "max": 12e-3}},
]
CONTROL_DESCRIPTION = (
    "par_tail_val=1e-4 (nominal 200): an artificially tiny Pelgrom area term on the"
    " tail-mirror device, through gf180mcu's own unmodified nfet_03v3_dss mismatch"
    " mechanism; seed independent of the nominal campaign"
)


def _campaign_occupied(directory: Path, record_id: str) -> bool:
    """An id is taken once its campaign directory exists."""
    return (directory / record_id).exists()


def _seed(index: int, control: bool) -> int:
    """First sample's seed of process corner ``index``:
    ``base + index*1000 + 1``, where ``base`` is ``BASE_SEED``, shifted by
    ``CONTROL_SEED_OFFSET`` for the control. With ``seed_mode: sequential``
    sample ``j`` (0-based) runs ``.options seed=`` that seed + j, so sample
    ``i`` (1..N) keeps the ``base + index*1000 + i`` seed the 20260815 record
    states."""
    return BASE_SEED + (CONTROL_SEED_OFFSET if control else 0) + index * 1000 + 1


def compose_body(*, sw_stat_mismatch: int, par_tail: float, dut_rel: str, fragment_rel: str) -> str:
    """One circuit body: the supply and Pelgrom-area ``.param`` lines and the
    mismatch switch, then the mismatch DUT and the static-steering fragment.
    The model sections, the PDK design include (``models.param_file``),
    ``.temp``, ``.options seed`` and the ``.op`` analysis are request fields
    ``klt sim`` writes. The switch is set here, after the request's design
    include, because gf180mcu's ``design.ngspice`` defaults
    ``sw_stat_mismatch`` to 0."""
    return "\n".join(
        [
            "* cml-driver-mismatch -- klt yield campaign body (T1 item 6, run_yield.py)",
            f"* sw_stat_mismatch={sw_stat_mismatch} par_tail_val={par_tail!r}"
            f" par_pair_val=64 par_mirror_val=10",
            ".param vdd_val=3.3",
            ".param par_pair_val=64",
            f".param par_tail_val={par_tail!r}",
            ".param par_mirror_val=10",
            f".param sw_stat_mismatch={sw_stat_mismatch}",
            f'.include "{dut_rel}"',
            f'.include "{fragment_rel}"',
            "",
        ]
    )


def _request(pdk, body_name: str, corners, *, n, seed) -> dict:
    request = batch.build_mc_request(
        pdk, corners, body_name, measurements=MEASUREMENTS, temp_c=TEMP_C,
        n=n, seed=seed, backend="batch", ngspice_init=NGSPICE_INIT, timeout_s=TIMEOUT_S,
        param_file=GF180_NGSPICE_DESIGN_INCLUDE,
    )
    batch.apply_schematic_signoff_settings(request)
    return request


def campaign_files(directory: Path, n: int, pdk) -> dict[str, str]:
    """Every file of the campaign under ``directory``: the three bodies
    (nominal, control, mismatch-off reference) and one request per
    process corner for the nominal and the control campaign, plus the
    five-corner mismatch-off reference request. ``pdk`` is what the
    requests' ``models`` block names; ``write`` passes ``PINNED_PDK``, so a
    committed campaign never depends on the writing host's PDK install."""
    root = SIM_DIR / "cml-driver-mismatch"
    dut_rel = os.path.relpath(root / "testbench" / "cml_driver_dut_mismatch.spice", directory).replace(os.sep, "/")
    fragment_rel = os.path.relpath(root / "testbench" / "cml_driver_mismatch.spice", directory).replace(os.sep, "/")
    # The sampled legs: (file prefix, tail-mirror area, draws the control seeds).
    sampled = (("mc", PAR_TAIL_NOMINAL, False), ("negctl", NEG_CTRL_PAR_TAIL, True))
    bodies = {
        prefix: compose_body(sw_stat_mismatch=1, par_tail=par_tail, dut_rel=dut_rel, fragment_rel=fragment_rel)
        for prefix, par_tail, _ in sampled
    }
    bodies["nominal"] = compose_body(
        sw_stat_mismatch=0, par_tail=PAR_TAIL_NOMINAL, dut_rel=dut_rel, fragment_rel=fragment_rel
    )
    requests = [
        (f"{prefix}_{corner.name}", prefix, [corner], n, _seed(k, control=control))
        for prefix, _, control in sampled
        for k, corner in enumerate(PROCESS_CORNERS)
    ] + [("nominal", "nominal", PROCESS_CORNERS, None, None)]
    files = {f"{name}.body.spice": body for name, body in bodies.items()}
    for name, body, corners, samples, seed in requests:
        files[f"{name}.request.json"] = json.dumps(
            _request(pdk, f"{body}.body.spice", corners, n=samples, seed=seed),
            indent=2,
        ) + "\n"
    return files


def cmd_write(record_id: str | None, n: int) -> int:
    root = SIM_DIR / "cml-driver-mismatch" / YIELD_DIRNAME
    record_id = record_id or allocate_record_id(REPO_ROOT, root, occupied=_campaign_occupied)
    directory = root / record_id
    rel = os.path.relpath(directory, REPO_ROOT)
    files = campaign_files(directory, n, PINNED_PDK)
    directory.parent.mkdir(parents=True, exist_ok=True)
    try:
        directory.mkdir()
    except FileExistsError:
        raise SystemExit(f"{rel} already exists; yield campaigns are append-only") from None
    for name, text in files.items():
        (directory / name).write_text(text)
        print(f"wrote {rel}/{name}")
    print("run each from the repo root, then `derive`:")
    for name in files:
        if not name.endswith(".request.json"):
            continue
        stem = name[: -len(".request.json")]
        command, outputs = batch.printed_sim_command(
            f"{rel}/{name}",
            f"{rel}/{stem}.json",
            os.path.relpath(WORK_DIR / record_id / stem, REPO_ROOT),
        )
        print(f"  {command} {outputs}")
    derive = batch.printed_record_command(
        "sim/cml-driver-mismatch/run_yield.py", "derive", record_id, options=("--n", str(n))
    )
    print(f"  {derive}")
    return 0


def _run(klt: str, argv: list[str]) -> str:
    """``klt``'s stdout for ``argv``, verbatim: the committed documents are
    the tool's own bytes, never a re-serialization of them."""
    proc = subprocess.run([klt, *argv], cwd=REPO_ROOT, capture_output=True, text=True, check=False)
    if proc.returncode not in (0, 3, 4) or not proc.stdout.strip():
        raise SystemExit(f"{' '.join(argv)}: exit {proc.returncode}\n{proc.stderr.strip()[-2000:]}")
    return proc.stdout


def report_problems(yield_report: dict, n: int) -> list[str]:
    """Why ``yield_report`` would not grade ``met`` for item 6 -- empty when
    it would: exactly one result per requested measurement with the declared
    limits, every measurement sized ``sufficient``, its negative control
    ``detected``, exactly ``n`` usable draws in each campaign with none errored
    or inconclusive, and the nominal span inside the row's limits."""
    problems: list[str] = []
    if yield_report.get("status") not in ("pass", "reported"):
        problems.append(f"klt yield status {yield_report.get('status')!r}")
    measurements = yield_report.get("measurements") or []
    expected = {m["name"]: m["limits"] for m in MEASUREMENTS}
    counts = Counter(m.get("name") for m in measurements)
    for name in expected:
        if counts[name] != 1:
            problems.append(f"{name}: {counts[name]} results, expected exactly 1")
    for m in measurements:
        name = m.get("name")
        if name not in expected:
            problems.append(f"unexpected measurement {name!r}")
            continue
        limits = expected[name]
        if m.get("limits") != limits:
            problems.append(f"{name}: reported limits {m.get('limits')!r}, expected {limits!r}")
        sample_size = m.get("sample_size") or {}
        if sample_size.get("verdict") != "sufficient":
            problems.append(f"{name}: sample_size.verdict {sample_size.get('verdict')!r}")
        control = m.get("negative_control") or {}
        for label, draws in ((name, m), (f"{name}.negative_control", control)):
            if not draws:
                continue  # The verdict check below reports a missing control once.
            if draws.get("n") != n:
                problems.append(f"{label}: {draws.get('n')} usable samples, expected {n}")
            errored = draws.get("errored") or 0
            inconclusive = draws.get("inconclusive") or 0
            if errored or inconclusive:
                problems.append(f"{label}: {errored} errored, {inconclusive} inconclusive draws")
        if control.get("verdict") != "detected":
            problems.append(f"{name}: negative_control.verdict {control.get('verdict')!r}")
        dist = m.get("distribution") or {}
        minimum, maximum = dist.get("min"), dist.get("max")
        if not (is_finite_number(minimum) and is_finite_number(maximum) and minimum <= maximum):
            problems.append(f"{name}: invalid range min {minimum!r}, max {maximum!r}")
            continue
        if minimum < limits["min"]:
            problems.append(f"{name}: min {minimum!r} below limit {limits['min']!r}")
        if maximum > limits["max"]:
            problems.append(f"{name}: max {maximum!r} above limit {limits['max']!r}")
    return problems


def cmd_derive(record_id: str, klt: str, n: int) -> int:
    directory = SIM_DIR / "cml-driver-mismatch" / YIELD_DIRNAME / record_id
    rel = os.path.relpath(directory, REPO_ROOT)
    failed = 0
    for corner in PROCESS_CORNERS:
        samples = directory / f"samples_{corner.name}.json"
        report = directory / f"yield_{corner.name}.json"
        derived = _run(
            klt,
            [
                "yield-samples", f"{rel}/mc_{corner.name}.json",
                "--negative-control", f"{rel}/negctl_{corner.name}.json",
                "--description", CONTROL_DESCRIPTION, "--format", "json",
            ],
        )
        samples.write_text(derived)
        text = _run(klt, ["yield", f"{rel}/{samples.name}", "--format", "json"])
        try:
            yield_report = decode_json(text)
        except RepeatedKeyError as repeat:
            print(f"{rel}/{report.name}: ambiguous klt yield report, not saved: {repeat}")
            failed += 1
            continue
        report.write_text(text)
        problems = report_problems(yield_report, n)
        print(
            f"{rel}/{report.name}: klt yield status {yield_report.get('status')},"
            f" {len(problems)} problem(s)"
        )
        for m in yield_report.get("measurements") or []:
            cap = m.get("capability") or {}
            control = m.get("negative_control") or {}
            dist = m.get("distribution") or {}
            print(
                f"  {m['name']:9s} n={m.get('n')} mean={dist.get('mean')!r} sigma={dist.get('stddev')!r}"
                f" cpk={cap.get('cpk')!r} sigma_to_spec={cap.get('sigma_to_spec')!r}"
                f" control={control.get('verdict')!r}"
                f" (control yield {((control.get('yield') or {}).get('empirical') or {}).get('estimate')!r})"
                f" sample_size={(m.get('sample_size') or {}).get('verdict')!r}"
                f" required_n={(m.get('sample_size') or {}).get('required_n')!r}"
            )
        for problem in problems:
            print(f"  PROBLEM: {problem}")
        failed += bool(problems)
    if failed:
        print(f"FAIL: {failed} report(s) would not grade; do not cite them")
        return 1
    print("PASS: every corner's klt yield report is sized, self-checked and inside its limits")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="run_yield.py",
        description="Write and derive the klt yield evidence T1 item 6 (analog) cites.",
    )
    # One definition of the count both commands take: ``write`` requests it
    # and ``derive`` requires exactly that many usable draws.
    sized = argparse.ArgumentParser(add_help=False)
    sized.add_argument(
        "--n", type=int, default=DEFAULT_N, help="samples per corner (default %(default)s)"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    write = sub.add_parser("write", parents=[sized], help="write the campaign's bodies and requests")
    write.add_argument("--record-id", default=None)
    derive = sub.add_parser("derive", parents=[sized], help="klt yield-samples + klt yield per corner")
    derive.add_argument("record_id")
    derive.add_argument("--klt", default="klt", help="klt binary with the `yield` extra")
    args = parser.parse_args(argv)
    if args.command == "write":
        return cmd_write(args.record_id, args.n)
    return cmd_derive(args.record_id, args.klt, args.n)


if __name__ == "__main__":
    raise SystemExit(main())
