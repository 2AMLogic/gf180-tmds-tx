"""``verification/_bench_runner.py`` refuses a bench run in which a test did not run (issue #2097).

    python3 -m unittest sim.tests.test_verification_bench_runner -v

cocotb's ``get_results`` counts every ``<testcase>`` and looks only for
``<failure>``, so a test skipped by ``skip=True`` or left out by
``COCOTB_TEST_FILTER`` / ``COCOTB_TESTCASE`` is counted as one that passed.
The runner printed ``PASS: real DUT passed the full bench`` and exited 0 on
such a run. No committed bench skips a test, so the CI bench jobs never reach
the refusal; these tests do.

Icarus and cocotb are replaced by a stand-in that hands the runner a results
file per leg, in the shape cocotb 2.0.1 writes, so this needs neither
installed. No PDK, no ngspice, no network.
"""

from __future__ import annotations

import contextlib
import io
import sys
import types
import unittest
from pathlib import Path
from unittest import mock
from xml.etree import ElementTree

REPO = Path(__file__).resolve().parents[2]
TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from _harness_fixtures import load_script, make_temp_dir  # noqa: E402

#: What cocotb writes inside a ``<testcase>``, per outcome letter.
OUTCOMES = {
    "p": "",
    "f": '<failure error_type="AssertionError" error_msg="mismatch" />',
    "s": "<skipped />",
}


def _get_results(results_xml: Path) -> tuple[int, int]:
    """The counts ``cocotb_tools.runner.get_results`` returns: testcases, failures."""
    cases = list(ElementTree.parse(results_xml).iter("testcase"))
    return len(cases), sum(len(list(case.iter("failure"))) for case in cases)


def _no_simulator(_sim: str) -> None:
    raise AssertionError("a test must patch get_runner")


_cocotb_runner = types.ModuleType("cocotb_tools.runner")
_cocotb_runner.get_results = _get_results
_cocotb_runner.get_runner = _no_simulator
with mock.patch.dict(
    sys.modules,
    {"cocotb_tools": types.ModuleType("cocotb_tools"), "cocotb_tools.runner": _cocotb_runner},
):
    bench = load_script(REPO / "verification" / "_bench_runner.py", "bench_runner_under_test")


class _Simulator:
    """Stands in for cocotb's Icarus runner: builds nothing and returns the next leg's results."""

    def __init__(self, results: list[Path]) -> None:
        self._results = results

    def build(self, **_kwargs: object) -> None:
        pass

    def test(self, **_kwargs: object) -> Path:
        return self._results.pop(0)


class SkippedTestsAreRefused(unittest.TestCase):
    def run_bench(self, *legs: str, flags: tuple[str, ...] = ()) -> tuple[object, str]:
        """Run the three-leg plan over one results file per leg, each a string
        of outcome letters. Returns (exit code or SystemExit payload, stdout)."""
        tmp = make_temp_dir(self)
        results = []
        for index, outcomes in enumerate(legs):
            cases = "".join(
                f'<testcase name="test_{n}" classname="test_bench">{OUTCOMES[o]}</testcase>'
                for n, o in enumerate(outcomes)
            )
            path = tmp / f"leg{index}.xml"
            path.write_text(
                f'<testsuites name="results"><testsuite name="all">{cases}</testsuite>'
                "</testsuites>",
                encoding="utf-8",
            )
            results.append(path)

        def run_leg(dut: Path, build_subdir: str) -> tuple[int, int]:
            return bench.run_icarus(
                bench_dir=tmp,
                build_subdir=build_subdir,
                verilog_sources=[dut],
                hdl_toplevel="dut",
                test_module="test_bench",
            )

        out = io.StringIO()
        with (
            mock.patch.object(bench, "get_runner", return_value=_Simulator(results)),
            mock.patch.object(sys, "argv", ["runner.py", *flags]),
            contextlib.redirect_stdout(out),
        ):
            try:
                code: object = bench.run_three_leg_bench(
                    description="",
                    test_module="test_bench",
                    good_dut=REPO / "rtl" / "dut.v",
                    broken_dut=REPO / "verification" / "dut_broken.v",
                    run_leg=run_leg,
                    good_legs=[bench.Leg(build_subdir="good")],
                )
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue()

    def assert_refused(self, code: object, stdout: str, message: str) -> None:
        # A string payload is what `sys.exit` prints to stderr before exiting 1.
        self.assertEqual(code, message)
        self.assertNotIn("PASS", stdout)

    def test_full_run_passes(self):
        code, stdout = self.run_bench("ppp", "pfp")
        self.assertEqual(code, 0)
        self.assertIn("real DUT: 3 test(s), 0 failed", stdout)
        self.assertIn("PASS: real DUT passed the full bench.", stdout)
        self.assertIn("PASS: negative control correctly failed (1/3 test(s)).", stdout)
        self.assertIn("OVERALL: PASS", stdout)

    def test_filtered_run_is_refused(self):
        # The selected test passes on the real DUT (and would fail on the
        # broken one), which used to print OVERALL: PASS.
        code, stdout = self.run_bench("sps", "sfs")
        self.assert_refused(
            code, stdout, "ERROR: 2 of 3 tests did not run in 'good' (skipped or filtered out)"
        )

    def test_one_skipped_test_is_refused(self):
        code, stdout = self.run_bench("pps", "pfs")
        self.assert_refused(
            code, stdout, "ERROR: 1 of 3 tests did not run in 'good' (skipped or filtered out)"
        )

    def test_filter_matching_nothing_is_refused(self):
        code, stdout = self.run_bench("sss", flags=("--good-only",))
        self.assert_refused(
            code, stdout, "ERROR: 3 of 3 tests did not run in 'good' (skipped or filtered out)"
        )

    def test_negative_control_is_refused_too(self):
        # A failure among the tests that did run is not "the suite failed".
        code, stdout = self.run_bench("sfs", flags=("--broken-only",))
        self.assert_refused(
            code, stdout, "ERROR: 2 of 3 tests did not run in 'broken' (skipped or filtered out)"
        )


if __name__ == "__main__":
    unittest.main()
