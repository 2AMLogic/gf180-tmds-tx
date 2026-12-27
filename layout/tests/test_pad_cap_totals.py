#!/usr/bin/env python3
"""Tests for layout/scripts/pad_cap_totals.py (issue #859).

Stdlib ``unittest``, no PDK, no ``klt``, no KLayout. The script reads two
kinds of committed evidence -- the issue #850 C-V records under
``sim/esd-diode-clamp-cv/records/`` and the 222-finger candidate's
``klt extract --parasitics`` report -- and writes the per-PVT-point pad
totals ``design/esd-capacitance-budget.md`` Sec.10.5c cites. Those tests pin
the arithmetic against numbers independently stated in the budget document
(Sec.10.5b's junction table), so a drift in the equations, the farads-to-fF
conversion or the record merge cannot pass silently.
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "layout" / "scripts"))

import pad_cap_totals as totals  # noqa: E402

LAYOUT = REPO_ROOT / "layout"
RECORDS = REPO_ROOT / "sim" / "esd-diode-clamp-cv" / "records"
CANDIDATE = LAYOUT / "drc_reports" / "gf180_tmds_pad_ring_assembly_n222.parasitics.json"
BINDING = "ss_125c_2.97v"


class RecordMergeTest(unittest.TestCase):
    def test_the_three_records_cover_the_whole_grid(self):
        points = totals.read_points(RECORDS)
        self.assertEqual(sorted(points), sorted(totals.grid()))
        self.assertEqual(len(totals.grid()), 45)
        for corner, measures in points.items():
            for name in ("cap_f222_opv", "cap_pd2nw_f222_padopv", "cap_pd2nw_f222_padnom"):
                self.assertIn(name, measures, corner)

    def test_the_grid_record_alone_leaves_nine_points_unmeasured(self):
        # The fleet refused these for capacity; the two re-run records are
        # what complete the grid, so dropping either is a KeyError, not a
        # silently thinner table.
        (grid_only,) = totals.RECORD_IDS[:1]
        points = totals.read_points(RECORDS, (grid_only,))
        self.assertEqual(len(points), 36)
        self.assertNotIn(BINDING, points)
        with self.assertRaises(KeyError):
            totals.two_leg_junction_ff(points, BINDING, 222)

    def test_each_row_names_the_records_it_reads(self):
        _, sources = totals.read_points_with_sources(RECORDS)
        grid, ss, fs = totals.RECORD_IDS
        self.assertEqual(totals.record_sources(sources, "tt_27c_2.97v", 222), [grid])
        # Both of the binding corner's points are in the ss re-run.
        self.assertEqual(totals.record_sources(sources, BINDING, 222), [ss])
        # The fs re-run measured the 2.97 V point; the grid measured the
        # 3.30 V one its pad-at-3.3 V VSS-side leg is read from.
        self.assertEqual(totals.record_sources(sources, "fs_27c_2.97v", 222), [grid, fs])


class JunctionEquationsTest(unittest.TestCase):
    def setUp(self):
        self.points = totals.read_points(RECORDS)

    def test_binding_corner_reproduces_section_10_5b(self):
        # design/esd-capacitance-budget.md Sec.10.5b, 444 um row: both legs
        # 1218.7 fF with the pad at vdd_val, 1386.5 fF with it at 3.3 V.
        junction = totals.two_leg_junction_ff(self.points, BINDING, 222)
        self.assertAlmostEqual(junction["pad_vdd"], 499.837 + 718.830, places=2)
        self.assertAlmostEqual(junction["pad_3v3"], 492.187 + 894.359, places=2)

    def test_binding_corner_is_the_maximum_at_both_pad_voltages(self):
        every = {c: totals.two_leg_junction_ff(self.points, c, 222) for c in totals.grid()}
        for bias in ("pad_vdd", "pad_3v3"):
            worst = max(every, key=lambda c: every[c][bias])
            self.assertEqual(worst, BINDING, bias)

    def test_pad_at_3v3_takes_the_vss_leg_from_the_nominal_supply_point(self):
        # Note a of the Sec.10.5b table: the nd2ps leg sees only the pad, so
        # its pad-at-3.3 V reading is the 3.30 V point of the same process
        # and temperature; the pd2nw leg still uses the point's own supply.
        here = self.points["ff_27c_2.97v"]
        nominal = self.points["ff_27c_3.30v"]
        self.assertNotAlmostEqual(
            here["cap_f222_opv"] * totals.FF_PER_FARAD, nominal["cap_f222_opv"] * totals.FF_PER_FARAD, places=3
        )
        junction = totals.two_leg_junction_ff(self.points, "ff_27c_2.97v", 222)
        self.assertAlmostEqual(
            junction["pad_3v3"],
            totals.FF_PER_FARAD * (nominal["cap_f222_opv"] + here["cap_pd2nw_f222_padnom"]),
            places=6,
        )


class CandidateTotalsTest(unittest.TestCase):
    def setUp(self):
        self.metals = totals.metal_ff(CANDIDATE)
        self.table = totals.totals_ff(totals.read_points(RECORDS), self.metals, 222)

    def test_metal_is_the_two_output_nets_own_parasitic_capacitance(self):
        report = json.loads(CANDIDATE.read_text())
        nets = {n["net"]: n for n in report["parasitics"]["nets"]}
        for net, value in self.metals.items():
            self.assertEqual(value, nets[net]["capacitance_ff"])
        # Distinct, and larger than the 20-finger assembly's 56.893 / 35.595 fF.
        self.assertAlmostEqual(self.metals["OUTP"], 164.027, places=3)
        self.assertAlmostEqual(self.metals["OUTN"], 142.728, places=3)

    def test_metal_carries_no_junction_term(self):
        # `by_layer` is indexed over the deck's metals (Metal1..Metal5);
        # there is no diffusion entry, so the junction is counted once, from
        # the records.
        report = json.loads(CANDIDATE.read_text())
        for net in report["parasitics"]["nets"]:
            if net["net"] in self.metals:
                self.assertEqual(len(net["by_layer"]), 5)
                self.assertAlmostEqual(sum(l["capacitance_ff"] for l in net["by_layer"]), net["capacitance_ff"], places=4)

    def test_totals_add_the_metal_once_to_each_pad_voltage(self):
        points = totals.read_points(RECORDS)
        junction = totals.two_leg_junction_ff(points, BINDING, 222)
        row = self.table[BINDING]
        for net in ("OUTP", "OUTN"):
            for bias in ("pad_vdd", "pad_3v3"):
                self.assertAlmostEqual(row[f"{net}_{bias}"], junction[bias] + self.metals[net], places=6)

    def test_every_point_fits_the_budget_and_the_binding_corner_is_the_worst(self):
        columns = [f"{net}_{bias}" for net in ("OUTP", "OUTN") for bias in ("pad_vdd", "pad_3v3")]
        expected = {
            "OUTP_pad_vdd": 1382.695,
            "OUTN_pad_vdd": 1361.396,
            "OUTP_pad_3v3": 1550.573,
            "OUTN_pad_3v3": 1529.275,
        }
        for column in columns:
            corner, worst = totals.binding(self.table, column)
            self.assertEqual(corner, BINDING, column)
            self.assertAlmostEqual(worst, expected[column], places=3)
            self.assertLess(worst, totals.BUDGET_FF)
        for row in self.table.values():
            for column in columns:
                self.assertLessEqual(row[column], totals.BUDGET_FF, column)
        # The 2 pF limit's tightest margin: 449.4 fF on OUTP at the receiver rail.
        self.assertAlmostEqual(totals.BUDGET_FF - self.table[BINDING]["OUTP_pad_3v3"], 449.427, places=3)


class BudgetSectionTableTest(unittest.TestCase):
    def test_section_10_5c_table_is_the_scripts_output_row_for_row(self):
        points, sources = totals.read_points_with_sources(
            REPO_ROOT / "sim" / totals.EXPERIMENT / "records"
        )
        metals = totals.metal_ff(
            REPO_ROOT / "layout" / "drc_reports" / "gf180_tmds_pad_ring_assembly_n222.parasitics.json"
        )
        output = totals.render(totals.totals_ff(points, metals, 222), metals, 222, sources)
        document = (REPO_ROOT / "design" / "esd-capacitance-budget.md").read_text()
        section = document.split("\n### 10.5c.", 1)[1].split("\n### ", 1)[0]

        def rows(text):
            # the document bolds the binding corner's figures
            prefixes = tuple(f"| `{process}_" for process in totals.PROCESSES)
            return [line.replace("**", "") for line in text.splitlines() if line.startswith(prefixes)]

        self.assertEqual(rows(section), rows(output))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
