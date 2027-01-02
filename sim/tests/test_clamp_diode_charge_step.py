#!/usr/bin/env python3
"""Tests for the clamp-diode charge-continuity diagnostic (issue #900).

Stdlib ``unittest`` on synthetic sweeps, no PDK, no ``ngspice``: the
command-line cases run a shell stand-in for the engine.
"""

from __future__ import annotations

import contextlib
import io
import os
import shlex
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from _harness_fixtures import SIM_DIR, load_script, make_temp_dir  # noqa: E402

diagnose = load_script(
    SIM_DIR / "clamp-diode-charge-step" / "diagnose.py", "clamp_diode_charge_step_diagnose"
)

# A graded junction: C(v) = C0 * (1 - v/PB)^-MJ and the charge it integrates to.
C0 = 2.7e-15
PB = 0.77
MJ = 0.33


def _cap(v: float) -> float:
    return C0 * (1 - v / PB) ** -MJ


def _charge(v: float) -> float:
    return PB * C0 * (1 - (1 - v / PB) ** (1 - MJ)) / (1 - MJ)


def _sweep(offset_above: float | None = None, offset_c: float = 0.0):
    """(bias, charge, capacitance) rows on the diagnostic's own bias grid
    over the junction above, with ``offset_c`` added to the charge at every bias above ``offset_above``."""
    count = round((diagnose.V_STOP - diagnose.V_START) / diagnose.V_STEP) + 1
    bias = [diagnose.V_START + i * diagnose.V_STEP for i in range(count)]
    return [
        (
            v,
            _charge(v) + (offset_c if offset_above is not None and v > offset_above else 0.0),
            _cap(v),
        )
        for v in bias
    ]


def _step_sweep():
    """The ngspice-47 shape: the capacitance is unchanged and the charge
    carries a constant offset once the bias passes a boundary."""
    return _sweep(offset_above=0.2502, offset_c=1.5e-16)


def _wrdata(points) -> list[str]:
    """A sweep as ``wrdata`` writes it: the forced bias before each vector."""
    return [
        f"{v:.9e} {v:.9e} {v:.9e} {q:.12e} {v:.9e} {c:.12e}\n"
        for v, q, c in points
    ]


def _with_field(row: str, column: int, token: str) -> str:
    fields = row.split()
    fields[column] = token
    return " ".join(fields) + "\n"


class LargestExcessTests(unittest.TestCase):
    def test_a_charge_that_follows_its_capacitance_is_continuous(self):
        step = diagnose.largest_excess(_sweep())
        self.assertFalse(step.is_step)
        self.assertLess(step.ratio, 1e-3)

    def test_an_offset_above_one_bias_is_a_step_of_that_size_there(self):
        # The ngspice-47 shape: the capacitance is unchanged and the charge
        # carries a constant offset once the bias passes a boundary.
        step = diagnose.largest_excess(_sweep(offset_above=0.2502, offset_c=1.5e-16))
        self.assertTrue(step.is_step)
        self.assertAlmostEqual(step.bias_v, 0.2505, places=4)
        self.assertAlmostEqual(step.excess_c, 1.5e-16, delta=1e-19)

    def test_a_downward_offset_is_a_step_too(self):
        step = diagnose.largest_excess(_sweep(offset_above=0.4002, offset_c=-1.5e-16))
        self.assertTrue(step.is_step)
        self.assertLess(step.excess_c, 0.0)

    def test_a_sweep_too_short_to_compare_is_refused(self):
        for count in (0, 1):
            with self.subTest(count=count):
                with self.assertRaisesRegex(RuntimeError, "at least two"):
                    diagnose.largest_excess(_sweep()[:count])

    def test_a_value_that_is_not_finite_is_refused_wherever_it_sits(self):
        # NaN compares false with everything. In the first interval it would
        # be the ratio no later one beats; at the step it would be the
        # interval passed over. Either way the sweep read "continuous".
        for column in range(3):
            for index in (0, 250, 251, 700):
                for value in (float("nan"), float("inf"), float("-inf")):
                    with self.subTest(column=column, index=index, value=value):
                        sweep = _step_sweep()
                        point = list(sweep[index])
                        point[column] = value
                        sweep[index] = tuple(point)
                        with self.assertRaisesRegex(RuntimeError, "not finite"):
                            diagnose.largest_excess(sweep)


class ReadSweepTests(unittest.TestCase):
    def _write(self, rows) -> Path:
        handle = tempfile.NamedTemporaryFile("w", suffix=".dat", delete=False)
        self.addCleanup(Path(handle.name).unlink)
        with handle:
            handle.writelines(rows)
        return Path(handle.name)

    def test_a_full_sweep_round_trips(self):
        points = _sweep()
        path = self._write(f" {v:.9e}  {v:.9e}  {v:.9e}  {q:.12e}  {v:.9e}  {c:.12e} \n" for v, q, c in points)
        read = diagnose.read_sweep(path)
        self.assertEqual(len(read), len(points))
        self.assertAlmostEqual(read[-1][1], points[-1][1], delta=1e-24)
        self.assertAlmostEqual(read[0][2], points[0][2], delta=1e-24)

    def test_an_interrupted_sweep_is_refused(self):
        rows = _wrdata(_sweep())
        with self.assertRaisesRegex(RuntimeError, "sweep points"):
            diagnose.read_sweep(self._write(rows[: len(rows) // 2]))

    def test_a_row_missing_a_column_is_refused(self):
        with self.assertRaisesRegex(RuntimeError, "6 columns"):
            diagnose.read_sweep(self._write(["0.0 0.0 0.0 1e-16 0.0\n"]))

    def test_a_value_that_is_not_finite_is_refused(self):
        # `float` reads "nan" and "inf" without complaint.
        rows = _wrdata(_step_sweep())
        for number in (1, 251, len(rows)):
            for column in range(6):
                for token in ("nan", "inf", "-inf"):
                    with self.subTest(row=number, column=column, token=token):
                        edited = list(rows)
                        edited[number - 1] = _with_field(rows[number - 1], column, token)
                        with self.assertRaisesRegex(RuntimeError, rf":{number}: .*not finite"):
                            diagnose.read_sweep(self._write(edited))

    def test_a_value_that_is_not_a_number_is_refused_with_its_line(self):
        rows = _wrdata(_sweep())
        for column in range(6):
            with self.subTest(column=column):
                edited = list(rows)
                edited[250] = _with_field(rows[250], column, "bad")
                with self.assertRaisesRegex(RuntimeError, r":251: .*not a number"):
                    diagnose.read_sweep(self._write(edited))

    def test_the_junction_voltage_is_the_abscissa(self):
        # Forced bias 0..0.7 V, junction voltage compressed to three quarters
        # of it by a series drop: the charge follows the junction.
        bias = [v for v, _, _ in _sweep()]
        rows = [
            f"{v:.9e} {0.75 * v:.12e} {v:.9e} {_charge(0.75 * v):.15e} {v:.9e} {_cap(0.75 * v):.15e}\n"
            for v in bias
        ]
        read = diagnose.read_sweep(self._write(rows))
        self.assertAlmostEqual(read[-1][0], 0.75 * bias[-1], places=12)
        self.assertFalse(diagnose.largest_excess(read).is_step)


class ComposeDeckTests(unittest.TestCase):
    def test_every_field_is_filled_for_each_clamp_model(self):
        pdk = SimpleNamespace(
            design_include="/test pdk/design.ngspice", model_lib="/test pdk/models.ngspice"
        )
        for model in diagnose.MODELS:
            deck = diagnose.compose_deck(pdk, model, -40.0, "qv.dat")
            self.assertNotIn("@@", deck)
            self.assertIn(f"d1 a 0 {model} area={diagnose.AREA} pj={diagnose.PJ}", deck)
            self.assertIn(".temp -40", deck)
            self.assertIn(
                f'\n.include "{pdk.design_include}"\n.lib "{pdk.model_lib}" typical\n', deck
            )
            self.assertIn(f'.lib "{pdk.model_lib}" diode_typical', deck)
            self.assertIn("wrdata qv.dat @d1[vd] @d1[charge] @d1[cd]", deck)

    def test_the_sweep_reaches_the_eye_benchs_worst_forward_bias(self):
        # avcc +10 % on a pad against the core rail -10 % on the VDD ring.
        self.assertGreaterEqual(diagnose.V_STOP, 3.63 - 2.97)


#: Stands in for ngspice. `-v` names a version; `-b deck.spice` records the
#: directory it ran from and leaves the canned sweep where the deck's
#: `wrdata` would.
FAKE_NGSPICE = """\
#!/bin/sh
if [ "$1" = -v ]; then echo "ngspice-47 : a stand-in"; exit 0; fi
pwd -P >> {ran}
cp .spiceinit spiceinit.at-launch
cp {sweep} qv.dat
"""

CASE = ("--models", "diode_pd2nw_06v0", "--temps", "27")
CASE_DIR = "diode_pd2nw_06v0_27c"


class CommandLineTests(unittest.TestCase):
    """``main()`` against a stand-in engine: what the exit status says."""

    def setUp(self):
        self.root = make_temp_dir(self)
        self.work = self.root / "sim" / ".work" / "clamp-diode-charge-step"
        pdk = SimpleNamespace(
            design_include="/pdk/design.ngspice",
            model_lib="/pdk/models.ngspice",
            variant="gf180mcuD",
            version="0" * 40,
        )
        # REPO_ROOT moves with WORK_ROOT: the help text names one relative
        # to the other.
        for name, value in (
            ("find_pdk", lambda: pdk),
            ("REPO_ROOT", self.root),
            ("WORK_ROOT", self.work),
        ):
            patcher = mock.patch.object(diagnose, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root)

    def _engine(self, path: Path, sweep) -> Path:
        """A stand-in engine at ``path`` whose sweep is ``sweep``'s rows."""
        path.parent.mkdir(parents=True, exist_ok=True)
        canned = path.with_name(path.name + ".sweep")
        canned.write_text("".join(sweep))
        path.write_text(
            FAKE_NGSPICE.format(
                ran=shlex.quote(str(self._ran_log(path))), sweep=shlex.quote(str(canned))
            )
        )
        path.chmod(0o755)
        if not os.access(path, os.X_OK):
            self.fail(
                f"the stand-in engine at {path} cannot be executed from its temp "
                "directory (a noexec mount keeps the execute bit but cannot run the "
                "file). Set TMPDIR to a directory on an executable filesystem and rerun."
            )
        return path

    @staticmethod
    def _ran_log(engine: Path) -> Path:
        return engine.with_name(engine.name + ".ran")

    def _ran_from(self, engine: Path) -> list[str]:
        """The directory of each sweep ``engine`` ran, in order."""
        log = self._ran_log(engine)
        return log.read_text().splitlines() if log.exists() else []

    def _unlaunchable(self) -> Path:
        """An executable file that cannot be started: its interpreter is missing."""
        path = self.root / "ngspice-unlaunchable"
        path.write_text("#!/nonexistent/interpreter\n")
        path.chmod(0o755)
        return path

    def _main(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(sys, "argv", ["diagnose.py", *argv]),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            status = diagnose.main()
        return status, out.getvalue(), err.getvalue()

    def test_a_step_is_exit_1_and_a_continuous_charge_exit_0(self):
        stepping = self._engine(self.root / "stepping" / "ngspice", _wrdata(_step_sweep()))
        status, out, err = self._main("--ngspice", str(stepping), *CASE)
        self.assertEqual((status, err), (1, ""))
        self.assertIn("| 0.2505 |", out)
        self.assertIn("| STEP |", out)

        # No --models and no --temps: the default sweep is both clamp
        # families at each of DR-0013's three temperatures. Every other
        # case here names one, so only this one reads the defaults.
        continuous = self._engine(self.root / "continuous" / "ngspice", _wrdata(_sweep()))
        status, out, err = self._main("--ngspice", str(continuous))
        self.assertEqual((status, err), (0, ""))
        self.assertIn("| continuous |", out)
        self.assertEqual(
            self._ran_from(continuous),
            [
                str(self.work / f"{model}_{temp}c")
                for model in ("diode_pd2nw_06v0", "diode_nd2ps_06v0")
                for temp in ("-40", "27", "125")
            ],
        )

    def test_every_run_launches_with_the_pdk_startup_file_in_its_cwd(self):
        engine = self._engine(self.root / "ngspice", _wrdata(_sweep()))
        seen = self.work / CASE_DIR / "spiceinit.at-launch"
        for run in ("first", "rerun"):
            with self.subTest(run=run):
                seen.unlink(missing_ok=True)
                status, _, err = self._main("--ngspice", str(engine), *CASE)
                self.assertEqual((status, err), (0, ""))
                self.assertEqual(seen.read_bytes(), b"set wnflag=1\nset num_threads=1\n")
                # The diagnostic owns its case directory: the rerun replaces
                # what is left there (issue #2181).
                seen.with_name(".spiceinit").write_bytes(b"set num_threads=4\n")

    def test_a_zero_exit_rerun_without_a_fresh_sweep_is_exit_3(self):
        engine = self._engine(self.root / "ngspice", _wrdata(_sweep()))
        args = ("--ngspice", str(engine), *CASE)
        status, _, err = self._main(*args)
        self.assertEqual((status, err), (0, ""))

        engine.write_text("#!/bin/sh\necho 'no sweep written' >&2\n")
        status, out, err = self._main(*args)
        self.assertEqual((status, out), (3, ""))
        self.assertEqual(
            err, "ERROR: ngspice failed for diode_pd2nw_06v0 at 27 C (exit 0):\nno sweep written\n"
        )

    def test_a_sweep_holding_a_nan_is_exit_3_not_a_pass(self):
        # The stepping sweep with only its first row's charge unreadable. The
        # step is still in the file, so "continuous" and exit 0 would certify
        # an engine that has the defect.
        rows = _wrdata(_step_sweep())
        rows[0] = _with_field(rows[0], 3, "nan")
        engine = self._engine(self.root / "ngspice", rows)
        status, out, err = self._main("--ngspice", str(engine), *CASE)
        self.assertEqual(status, 3)
        self.assertEqual(out, "")
        self.assertRegex(err, r"ERROR: .*qv\.dat:1: .*not finite")

    def test_a_relative_engine_path_runs_that_binary(self):
        # Every case runs from its own work directory, where a path left
        # relative to the caller's names nothing.
        engine = self._engine(self.root / "build" / "ngspice", _wrdata(_sweep()))
        status, out, err = self._main("--ngspice", "build/ngspice", *CASE)
        self.assertEqual((status, err), (0, ""))
        self.assertEqual(self._ran_from(engine), [str(self.work / CASE_DIR)])
        self.assertIn(f"ngspice-47 ({engine})", out)

    def test_a_bare_engine_name_is_the_file_here_not_a_path_lookup(self):
        # `--ngspice ngspice` names ./ngspice. Handed to exec as it stands, a
        # name with no directory is searched on PATH: the engine that was
        # checked and the engine that was read would be two different files.
        named = self._engine(self.root / "ngspice", _wrdata(_sweep()))
        on_path = self._engine(self.root / "on-path" / "ngspice", _wrdata(_step_sweep()))
        search = f"{on_path.parent}{os.pathsep}{os.environ['PATH']}"
        with mock.patch.dict(os.environ, {"PATH": search}):
            status, out, err = self._main("--ngspice", "ngspice", *CASE)
        self.assertEqual((status, err), (0, ""))
        self.assertEqual(self._ran_from(named), [str(self.work / CASE_DIR)])
        self.assertEqual(self._ran_from(on_path), [])
        self.assertIn(f"ngspice-47 ({named})", out)

    def test_a_parent_step_through_a_symlink_is_followed_not_folded(self):
        # `link/..` is the parent of the directory `link` points at, not the
        # directory holding `link`. Folding it away textually would read
        # ./ngspice in place of the file the path names.
        named = self._engine(self.root / "elsewhere" / "ngspice", _wrdata(_sweep()))
        folded = self._engine(self.root / "ngspice", _wrdata(_step_sweep()))
        (self.root / "elsewhere" / "dir").mkdir()
        (self.root / "link").symlink_to(self.root / "elsewhere" / "dir")
        status, _, err = self._main("--ngspice", "link/../ngspice", *CASE)
        self.assertEqual((status, err), (0, ""))
        self.assertEqual(self._ran_from(named), [str(self.work / CASE_DIR)])
        self.assertEqual(self._ran_from(folded), [])

    def test_an_engine_that_cannot_be_launched_is_exit_3(self):
        # Exit 1 is a measured step. An engine that never ran measured nothing.
        status, out, err = self._main("--ngspice", str(self._unlaunchable()), *CASE)
        self.assertEqual(status, 3)
        self.assertEqual(out, "")
        self.assertIn("ERROR: ", err)

    def test_a_sweep_that_cannot_be_launched_is_exit_3(self):
        # The same failure met at the sweep's own launch, with the version
        # read out of the way.
        with mock.patch.object(diagnose, "engine_banner", lambda ngspice: "ngspice-47"):
            status, out, err = self._main("--ngspice", str(self._unlaunchable()), *CASE)
        self.assertEqual(status, 3)
        self.assertEqual(out, "")
        self.assertIn("ERROR: ", err)

    def test_a_path_that_is_not_an_executable_file_is_exit_3(self):
        (self.root / "a-directory").mkdir()
        plain = self.root / "not-executable"
        plain.write_text("#!/bin/sh\n")
        plain.chmod(0o644)
        for path in ("a-directory", "not-executable", "missing"):
            with self.subTest(path=path):
                status, out, err = self._main("--ngspice", path, *CASE)
                self.assertEqual(status, 3)
                self.assertEqual(out, "")
                self.assertIn(str(self.root / path), err)


if __name__ == "__main__":
    unittest.main()
