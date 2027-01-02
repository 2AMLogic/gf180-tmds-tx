"""Check how ``verification/_bench_runner.py`` reads each leg's results (#2097, #2256).

    python3 -m unittest sim.tests.test_verification_bench_runner -v

cocotb's ``get_results`` counts cases and failures but ignores skips. Before
#2097, the runner could print ``PASS: real DUT passed the full bench`` when
``skip=True``, ``COCOTB_TEST_FILTER`` or ``COCOTB_TESTCASE`` excluded tests.
No committed bench skips a test, so these fixtures exercise the refusal.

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


def _no_simulator(_sim: str) -> None:
    raise AssertionError("a test must patch get_runner")


_cocotb_runner = types.ModuleType("cocotb_tools.runner")
_cocotb_runner.get_runner = _no_simulator
with mock.patch.dict(
    sys.modules,
    {"cocotb_tools": types.ModuleType("cocotb_tools"), "cocotb_tools.runner": _cocotb_runner},
):
    bench = load_script(REPO / "verification" / "_bench_runner.py", "bench_runner_under_test")


class BenchRunnerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = make_temp_dir(self)
        get_runner = mock.patch.object(bench, "get_runner")
        self.simulator = get_runner.start().return_value
        self.addCleanup(get_runner.stop)

    def run_leg(self, dut: Path, build_subdir: str) -> tuple[int, int]:
        return bench.run_icarus(
            bench_dir=self.tmp,
            build_subdir=build_subdir,
            verilog_sources=[dut],
            hdl_toplevel="dut",
            test_module="test_bench",
        )

    def run_bench(self, *legs: str, flags: tuple[str, ...] = ()) -> tuple[object, str]:
        """Run the three-leg plan over one results file per leg, each a string
        of outcome letters. Returns (exit code or SystemExit payload, stdout)."""
        results = []
        for index, outcomes in enumerate(legs):
            cases = "".join(
                f'<testcase name="test_{n}" classname="test_bench">{OUTCOMES[o]}</testcase>'
                for n, o in enumerate(outcomes)
            )
            path = self.tmp / f"leg{index}.xml"
            path.write_text(
                f'<testsuites name="results"><testsuite name="all">{cases}</testsuite>'
                "</testsuites>",
                encoding="utf-8",
            )
            results.append(path)

        self.simulator.test.side_effect = results

        out = io.StringIO()
        with (
            mock.patch.object(sys, "argv", ["runner.py", *flags]),
            contextlib.redirect_stdout(out),
        ):
            try:
                code: object = bench.run_three_leg_bench(
                    description="",
                    test_module="test_bench",
                    good_dut=REPO / "rtl" / "dut.v",
                    broken_dut=REPO / "verification" / "dut_broken.v",
                    run_leg=self.run_leg,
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
        with mock.patch.object(ElementTree, "parse", wraps=ElementTree.parse) as parse:
            code, stdout = self.run_bench("ppp", "pfp")
        self.assertEqual(
            parse.call_args_list,
            [mock.call(self.tmp / "leg0.xml"), mock.call(self.tmp / "leg1.xml")],
        )
        self.assertEqual(code, 0)
        self.assertIn("real DUT: 3 test(s), 0 failed", stdout)
        self.assertIn("PASS: real DUT passed the full bench.", stdout)
        self.assertIn("PASS: negative control correctly failed (1/3 test(s)).", stdout)
        self.assertIn("OVERALL: PASS", stdout)

    def test_counts_match_cocotb(self):
        results = self.tmp / "results.xml"
        results.write_text(
            """<testsuites>
                <testcase><failure/></testcase>
                <testsuite>
                    <failure/>
                    <testcase/>
                    <testcase><failure/><failure/></testcase>
                </testsuite>
                <testsuite>
                    <testcase/>
                    <testcase><failure/></testcase>
                </testsuite>
            </testsuites>""",
            encoding="utf-8",
        )
        self.simulator.test.return_value = results
        # cocotb 2.0.1 counts only cases in suites and every failure in a case.
        self.assertEqual(self.run_leg(Path("dut.v"), "good"), (4, 3))

    def test_skips_are_counted_across_the_whole_tree(self):
        results = self.tmp / "results.xml"
        results.write_text(
            "<testsuites><testsuite><testcase/></testsuite><skipped/></testsuites>",
            encoding="utf-8",
        )
        self.simulator.test.return_value = results
        with self.assertRaises(SystemExit) as error:
            self.run_leg(Path("dut.v"), "good")
        self.assertEqual(
            error.exception.code,
            "ERROR: 1 of 1 tests did not run in 'good' (skipped or filtered out)",
        )

    def test_missing_results(self):
        missing = self.tmp / "missing.xml"
        self.simulator.test.return_value = missing
        with self.assertRaises(RuntimeError) as error:
            self.run_leg(Path("dut.v"), "good")
        self.assertEqual(
            str(error.exception),
            f"ERROR: Simulation terminated abnormally. Results file {missing} not found.",
        )

    def test_filtered_run_is_refused(self):
        # The selected test passes on the real DUT (and would fail on the
        # broken one), which used to print OVERALL: PASS.
        code, stdout = self.run_bench("sps", "sfs")
        self.simulator.test.assert_called_once()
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
