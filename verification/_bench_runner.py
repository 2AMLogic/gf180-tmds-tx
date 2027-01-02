#!/usr/bin/env python3
"""Shared three-leg verification runner skeleton for this directory's benches.

Each bench's `run_leg` supplies its ordered sources, top, test module and
configuration to `run_icarus`. This module handles the Icarus build and
cocotb test invocation, the `--good-only` / `--broken-only` flags, the
per-leg stdout format, and the OVERALL verdict and exit code.
The three-leg plan is documented in verification/README.md:

  - Leg 1 + Leg 2 (`--good-only` or default): the real DUT must pass
    every test with zero failures.
  - Leg 3 (`--broken-only` or default): the same test module, run against
    the bench's negative-control DUT, must FAIL -- a bench that has never
    failed is not known to be able to.

Exit status is 0 only if every leg behaves as expected; this is what CI
gates on (see .github/workflows/ci.yml). A leg in which cocotb skipped or
filtered out a test gets no verdict: the runner stops there and exits 1.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree

from cocotb_tools.runner import get_runner

#: Repository root: this module lives at `<repo>/verification/_bench_runner.py`,
#: and the runners print DUT paths relative to it.
REPO_ROOT = Path(__file__).resolve().parent.parent

#: A bench's `run_leg`: build + simulate one configuration, returning
#: (num_tests, num_failed). Called as
#: ``run_leg(dut_source, build_subdir, **run_kwargs)``.
RunLeg = Callable[..., tuple[int, int]]


@dataclass(frozen=True)
class Leg:
    """One configuration of the real DUT (Leg 1+2).

    `label` is interpolated into the leg's stdout lines (e.g.
    ``" (SEL_MODE=2)"``) so every configuration a bench runs stays named in
    its output; `run_kwargs` are forwarded verbatim to the bench's
    `run_leg` (e.g. ``sel_mode=2``).
    """

    build_subdir: str
    label: str = ""
    run_kwargs: dict[str, object] = field(default_factory=dict)


def run_icarus(
    *,
    bench_dir: Path,
    build_subdir: str,
    verilog_sources: Sequence[Path],
    hdl_toplevel: str,
    test_module: str,
    parameters: Mapping[str, int] | None = None,
    extra_env: Mapping[str, str] | None = None,
) -> tuple[int, int]:
    """Build and simulate one leg, returning (num_tests, num_failed).

    Exits with an error if any test did not run.
    """
    build_dir = bench_dir / "sim_build" / build_subdir
    runner = get_runner("icarus")
    runner.build(
        verilog_sources=verilog_sources,
        hdl_toplevel=hdl_toplevel,
        build_dir=build_dir,
        always=True,
        build_args=["-g2005"],  # Verilog-2005, no vendor extensions
        timescale=("1ns", "1ps"),
        parameters=parameters or {},
    )
    results_xml = runner.test(
        test_module=test_module,
        hdl_toplevel=hdl_toplevel,
        build_dir=build_dir,
        test_dir=bench_dir,
        extra_env=extra_env or {},
    )
    # Match cocotb_tools.check_results.get_results (2.0.1), but count skips
    # from the same tree. Recheck these rules when updating requirements.txt.
    if not results_xml.is_file():
        raise RuntimeError(
            f"ERROR: Simulation terminated abnormally. Results file {results_xml} not found."
        )

    tree = ElementTree.parse(results_xml)
    num_tests = num_failed = 0
    for suite in tree.iter("testsuite"):
        for case in suite.iter("testcase"):
            num_tests += 1
            num_failed += sum(1 for _ in case.iter("failure"))

    skipped = sum(1 for _ in tree.iter("skipped"))
    if skipped:
        raise SystemExit(
            f"ERROR: {skipped} of {num_tests} tests did not run in {build_subdir!r} "
            "(skipped or filtered out)"
        )
    return num_tests, num_failed


def run_three_leg_bench(
    *,
    description: str,
    test_module: str,
    good_dut: Path,
    broken_dut: Path,
    run_leg: RunLeg,
    good_legs: Sequence[Leg],
    broken_kwargs: Mapping[str, object] | None = None,
) -> int:
    """Run the three-leg plan. Returns the process exit code (0 = PASS)."""
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument(
        "--good-only", action="store_true", help="only run Leg 1+2 against the real DUT"
    )
    parser.add_argument(
        "--broken-only",
        action="store_true",
        help="only run Leg 3 against the negative control",
    )
    args = parser.parse_args()

    if args.good_only and args.broken_only:
        parser.error("--good-only and --broken-only are mutually exclusive")

    run_good = not args.broken_only
    run_broken = not args.good_only

    ok = True

    if run_good:
        print(f"=== Leg 1+2: {test_module} vs. {good_dut.relative_to(REPO_ROOT)} ===")
        for leg in good_legs:
            n, f = run_leg(good_dut, leg.build_subdir, **leg.run_kwargs)
            print(f"real DUT{leg.label}: {n} test(s), {f} failed")
            if f != 0:
                print(f"FAIL: the real DUT must pass every test{leg.label}.")
                ok = False
            else:
                print(f"PASS: real DUT passed the full bench{leg.label}.")

    if run_broken:
        print(
            f"=== Leg 3 (negative control): {test_module} vs. "
            f"{broken_dut.relative_to(REPO_ROOT)} ==="
        )
        n, f = run_leg(broken_dut, "broken", **(broken_kwargs or {}))
        print(f"broken DUT: {n} test(s), {f} failed")
        if f == 0:
            print(
                "FAIL: negative control did not fail -- this bench is not known to be "
                "able to fail."
            )
            ok = False
        else:
            print(f"PASS: negative control correctly failed ({f}/{n} test(s)).")

    print()
    print("OVERALL:", "PASS" if ok else "FAIL")
    return 0 if ok else 1
