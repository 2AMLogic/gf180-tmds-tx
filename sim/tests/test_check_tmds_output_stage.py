#!/usr/bin/env python3
"""Unit tests for the schematic DUT composite's freshness check. No PDK required.

    python3 -m unittest discover -s sim/tests -v

Covers `sim/check_tmds_output_stage.py` (issue #904): the `check_argv` of the
`analog.tmds_output_stage` row in signoff/derived-stamps.json, which holds
sim/dut/tmds_output_stage.spice -- the two-cell schematic DUT that
sim/tmds-final-mux-eye and sim/cml-driver-eye-realmux take through --dut --
to the schematics it claims to be a mechanical derivation of.

One `klt netlist --check` takes one schematic, and checking either schematic
against the two-cell file reports `drifted` for holding an extra cell. So the
check splits the composite into its two `.subckt` blocks and hands each to
`klt netlist --block --check --ignore-comments` on its own. The load-bearing
tests are the last two: the committed file passes against the real schematics,
and a copy whose driver block carries the port order the headers' hand recipe
produces from design/netlist/cml_driver.spice today (`INP INN OUTP OUTN`, the
swap issue #904 exists to remove) is refused. A guard that cannot fail on the
defect that motivated it is not a guard.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Sequence
from pathlib import Path

SIM_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = SIM_DIR.parent
sys.path.insert(0, str(SIM_DIR))

import check_tmds_output_stage as ctos  # noqa: E402

#: The composite's cells, in file order: (schematic, cell name).
CELLS = ctos.CELLS
CELL_NAMES = tuple(name for _, name in CELLS)

_NEEDS_KLT = "klt and xschem are needed to netlist the schematics"

_MUX_CARDS = [
    ".subckt tmds_final_mux OUTP OUTN D0P D0N D1P D1N CLKP CLKN VDD VSS",
    "XMU0P OUTP D0P SA VSS nfet_03v3 L=0.28u W=128u",
    "+ sd=0 m=1",
    ".ends",
]
_DRIVER_CARDS = [
    ".subckt cml_driver OUTP OUTN INP INN IBIAS VSS",
    "XM1 OUTP INP TAIL VSS nfet_03v3 L=0.28u W=128u",
    "+ sd=0 m=1",
    ".ends",
]


def _deck(*blocks: Sequence[str], before: str = "", between: str = "", after: str = "") -> str:
    """A composite deck: `before`, the blocks separated by `between`, then `after`."""
    body = between.join(
        block[0] + "\n*.opin OUTP\n" + "\n".join(block[1:]) + "\n" for block in blocks
    )
    return before + body + after


_GOOD = _deck(_MUX_CARDS, _DRIVER_CARDS)


class SplitCellsTest(unittest.TestCase):
    """`split_cells` returns each cell's non-comment lines, and nothing else."""

    def test_returns_each_cells_noncomment_lines_in_order(self) -> None:
        text = _deck(_MUX_CARDS, _DRIVER_CARDS, before="* header\n\n", between="\n* gap\n")
        self.assertEqual([_MUX_CARDS, _DRIVER_CARDS], ctos.split_cells(text, CELL_NAMES))

    def test_skips_indented_comments_and_whitespace_only_lines(self) -> None:
        text = _deck(
            _MUX_CARDS,
            _DRIVER_CARDS,
            before=" \t\n  * indented header\n",
            between="\t* indented gap\n   \n",
            after="  * indented trailer\n \n",
        )
        # ... and inside each cell, between a card and its continuation.
        text = text.replace("+ sd=0 m=1\n", "\t\n  * inside a cell\n+ sd=0 m=1\n")
        self.assertEqual([_MUX_CARDS, _DRIVER_CARDS], ctos.split_cells(text, CELL_NAMES))

    def test_committed_composite_splits_into_its_two_cells(self) -> None:
        text = (REPO_ROOT / ctos.COMPOSITE).read_text()
        mux, driver = ctos.split_cells(text, CELL_NAMES)
        self.assertEqual(_MUX_CARDS[0], mux[0])
        self.assertEqual(".ends", mux[-1])
        self.assertEqual(_DRIVER_CARDS[0], driver[0])
        self.assertEqual(".ends", driver[-1])
        # Every non-comment line of the file is accounted for by the two blocks.
        cards = [
            line for line in text.splitlines() if line.strip() and not line.lstrip().startswith("*")
        ]
        self.assertEqual(28, len(cards))
        self.assertEqual(cards, mux + driver)

    def test_rejects_a_stray_card_before_the_first_cell(self) -> None:
        text = _deck(_MUX_CARDS, _DRIVER_CARDS, before="VDD VDD 0 3.3\n")
        with self.assertRaisesRegex(ValueError, r"outside any \.subckt: 'VDD VDD 0 3\.3'"):
            ctos.split_cells(text, CELL_NAMES)

    def test_rejects_a_stray_card_between_the_cells(self) -> None:
        text = _deck(_MUX_CARDS, _DRIVER_CARDS, between=".end\n")
        with self.assertRaisesRegex(ValueError, r"outside any \.subckt: '\.end'"):
            ctos.split_cells(text, CELL_NAMES)

    def test_rejects_a_stray_card_after_the_last_cell(self) -> None:
        text = _deck(_MUX_CARDS, _DRIVER_CARDS, after=".temp 27\n")
        with self.assertRaisesRegex(ValueError, r"outside any \.subckt: '\.temp 27'"):
            ctos.split_cells(text, CELL_NAMES)

    def test_rejects_a_missing_cell(self) -> None:
        with self.assertRaisesRegex(ValueError, r"expected 2 cells, found 1"):
            ctos.split_cells(_deck(_MUX_CARDS), CELL_NAMES)

    def test_rejects_an_extra_cell(self) -> None:
        text = _deck(_MUX_CARDS, _DRIVER_CARDS, _DRIVER_CARDS)
        with self.assertRaisesRegex(ValueError, r"expected 2 cells, found 3"):
            ctos.split_cells(text, CELL_NAMES)

    def test_rejects_an_unterminated_cell(self) -> None:
        text = _deck(_MUX_CARDS[:-1], _DRIVER_CARDS)
        with self.assertRaisesRegex(ValueError, r"cell 1 \(\.subckt tmds_final_mux\) has no \.ends"):
            ctos.split_cells(text, CELL_NAMES)

    def test_names_an_unterminated_extra_cell_by_its_own_header(self) -> None:
        text = _deck(_MUX_CARDS, after=".SUBCKT Extra A B\n")
        with self.assertRaisesRegex(ValueError, r"cell 2 \(\.subckt Extra\) has no \.ends"):
            ctos.split_cells(text, CELL_NAMES[:1])

    def test_rejects_cells_in_the_wrong_order(self) -> None:
        text = _deck(_DRIVER_CARDS, _MUX_CARDS)
        with self.assertRaisesRegex(
            ValueError, r"expected \.subckt 'tmds_final_mux' as cell 1, found 'cml_driver'"
        ):
            ctos.split_cells(text, CELL_NAMES)

    def test_rejects_an_unexpected_cell_name(self) -> None:
        renamed = [".subckt final_mux OUTP OUTN"] + _MUX_CARDS[1:]
        with self.assertRaisesRegex(
            ValueError, r"expected \.subckt 'tmds_final_mux' as cell 1, found 'final_mux'"
        ):
            ctos.split_cells(_deck(renamed, _DRIVER_CARDS), CELL_NAMES)


class _Recorder:
    """A `subprocess.run` stand-in: records each call and answers from a table."""

    def __init__(self, exit_by_schematic: dict[str, int] | None = None) -> None:
        self.calls: list[tuple[list[str], Path]] = []
        self.candidates: dict[str, str] = {}
        self.exit_by_schematic = exit_by_schematic or {}

    def __call__(self, argv: Sequence[str], cwd: Path, check: bool) -> subprocess.CompletedProcess:
        assert check is False
        self.calls.append((list(argv), cwd))
        self.candidates[argv[2]] = Path(argv[argv.index("-o") + 1]).read_text()
        return subprocess.CompletedProcess(list(argv), self.exit_by_schematic.get(argv[2], 0))


class CheckTest(unittest.TestCase):
    """`check` runs one block check per cell and propagates any drift."""

    def _check(self, text: str, run: _Recorder) -> int:
        with tempfile.TemporaryDirectory() as tmp:
            composite = Path(tmp) / "tmds_output_stage.spice"
            composite.write_text(text)
            return ctos.check(composite, run)

    def test_passes_and_checks_each_cell_against_its_own_schematic(self) -> None:
        run = _Recorder()
        self.assertEqual(0, self._check(_GOOD, run))
        self.assertEqual(len(CELLS), len(run.calls))
        for (schematic, name), (argv, cwd) in zip(CELLS, run.calls):
            # One block check of the cell's own schematic against its own candidate.
            candidate = argv[4]
            self.assertEqual(f"{name}.spice", Path(candidate).name)
            self.assertEqual(
                [
                    "klt",
                    "netlist",
                    schematic,
                    "-o",
                    candidate,
                    "--rcfile",
                    "design/xschemrc",
                    "--block",
                    "--check",
                    "--ignore-comments",
                ],
                argv,
            )
            self.assertEqual(ctos.REPO_ROOT, cwd)

    def test_the_candidate_holds_only_its_cells_noncomment_lines(self) -> None:
        run = _Recorder()
        text = _deck(_MUX_CARDS, _DRIVER_CARDS, before="* header\n", between="* gap\n")
        self.assertEqual(0, self._check(text, run))
        self.assertEqual("\n".join(_MUX_CARDS) + "\n", run.candidates["design/tmds_final_mux.sch"])
        self.assertEqual("\n".join(_DRIVER_CARDS) + "\n", run.candidates["design/cml_driver.sch"])

    def test_fails_when_one_cell_drifts_and_still_checks_the_other(self) -> None:
        run = _Recorder(exit_by_schematic={"design/cml_driver.sch": 3})
        self.assertEqual(1, self._check(_GOOD, run))
        self.assertEqual(2, len(run.calls))

    def test_fails_when_every_cell_drifts(self) -> None:
        run = _Recorder(
            exit_by_schematic={"design/tmds_final_mux.sch": 3, "design/cml_driver.sch": 3}
        )
        self.assertEqual(1, self._check(_GOOD, run))

    def test_a_malformed_composite_fails_before_klt_runs(self) -> None:
        run = _Recorder()
        self.assertEqual(1, self._check(_deck(_MUX_CARDS, _DRIVER_CARDS, after=".end\n"), run))
        self.assertEqual([], run.calls)

    def test_an_absent_composite_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(1, ctos.check(Path(tmp) / "absent.spice", _Recorder()))

    def test_a_missing_klt_fails_with_a_named_cause(self) -> None:
        def run(argv: Sequence[str], cwd: Path, check: bool) -> subprocess.CompletedProcess:
            raise FileNotFoundError(2, "No such file or directory", "klt")

        self.assertEqual(1, self._check(_GOOD, run))


@unittest.skipUnless(shutil.which("klt") and shutil.which("xschem"), _NEEDS_KLT)
class CheckAgainstSchematicsTest(unittest.TestCase):
    """The real check, against the real schematics."""

    def test_committed_composite_matches_its_schematics(self) -> None:
        self.assertEqual(0, ctos.check())

    def test_a_port_swapped_driver_block_is_refused(self) -> None:
        """The card the old hand recipe produces from design/netlist/cml_driver.spice.

        `check` returns 1 for any nonzero `klt` exit, and `klt netlist --check`
        exits 3 on `drifted` but 1 on an error such as a timeout. So the
        refusal has to be the driver's drift verdict: a tool failure must not
        pass for a detected swap.
        """
        committed = (REPO_ROOT / ctos.COMPOSITE).read_text()
        swapped = committed.replace(
            ".subckt cml_driver OUTP OUTN INP INN IBIAS VSS",
            ".subckt cml_driver INP INN OUTP OUTN IBIAS VSS",
        )
        self.assertNotEqual(committed, swapped)
        driver_exits: list[int] = []

        def run(argv: Sequence[str], cwd: Path, check: bool) -> subprocess.CompletedProcess:
            # The mux block is the committed one, which the test above already netlists.
            if argv[2] == "design/tmds_final_mux.sch":
                return subprocess.CompletedProcess(list(argv), 0)
            result = subprocess.run(argv, cwd=cwd, check=check)
            driver_exits.append(result.returncode)
            return result

        with tempfile.TemporaryDirectory() as tmp:
            composite = Path(tmp) / "tmds_output_stage.spice"
            composite.write_text(swapped)
            self.assertEqual(1, ctos.check(composite, run))
        self.assertEqual([3], driver_exits)


if __name__ == "__main__":
    unittest.main()
