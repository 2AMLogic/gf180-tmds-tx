"""The pad-clamp-sink-powered bench contract, read from the committed deck.

No PDK and no ngspice: these read the netlist fragment and its manifest as
text and hold them to what the bench says it measures (issues #848, #894,
#893), then hold the current record to that manifest.
"""

import math
import re
import sys
import unittest
from pathlib import Path

SIM_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SIM_DIR))

from compare_records import load_record, parse_results  # noqa: E402
from harness.corners import resolve_grid  # noqa: E402
from harness.testbench import load  # noqa: E402

EXPERIMENT = SIM_DIR / "pad-clamp-sink-powered"
ASSEMBLY = "gf180_tmds_pad_ring_assembly"
#: The bench's first record (issue #848). Every later record re-runs the
#: same copies, so the names it reports must stay readable by name.
FIRST_RECORD = "20261221-171645-098b891"
#: The grid re-run on the extraction PR #889 regenerated, with the 3.135 V
#: sink and both pads driven high (issue #894). Its thirteen copies keep
#: their measurement names in every later record.
PREVIOUS_RECORD = "20261222-134452-bd7da55"
#: The record of the bench as it stands (issue #893): those thirteen copies
#: re-run beside the skewed-standby and rail-transition copies.
CURRENT_RECORD = "20261224-022738-3a5c979"

#: Sink rail of each driving configuration, in volts. ``None`` is the
#: control: the sink tracks the block rail. The fixed ones are DVI 1.0
#: Table 4-2's 3.3 V +/- 5 % window and nominal, plus DR-0013's +10 %.
SINK_RAILS = {
    "eq": None,
    "avcc3135": 3.135,
    "avcc330": 3.30,
    "avcc3465": 3.465,
    "avcc363": 3.63,
}
#: State prefix -> (the pad driven high, the INP level, the INN level).
#: ``drv`` is issue #848's steering; ``drvp`` reverses it.
STEERING = {
    "drv": ("outn", "vih", "vil"),
    "drvp": ("outp", "vil", "vih"),
}
#: The copies that do not drive: block rail at vdd_val with the bias off,
#: held at 0 V, and open.
RESTING = {"biasoff": "{vdd_val}", "rail0": "0", "railopen": None}

#: The standby copies with the rails skewed (issue #893): the bias off and
#: the block rail at vdd_val, the sink at the same four fixed rails as the
#: driving copies.
SKEWED = [f"biasoff_{rail}" for rail in SINK_RAILS if rail != "eq"]

#: The rail-transition copies (issue #893): the block rail at this fraction
#: of vdd_val, the sink at vdd_val, the bias off. With ``rail0`` (0) and
#: ``biasoff`` (1) they are nine points at eighths of the block rail.
TRANSITIONS = {
    "rail12p5": 0.125,
    "rail25": 0.25,
    "rail37p5": 0.375,
    "rail50": 0.5,
    "rail62p5": 0.625,
    "rail75": 0.75,
    "rail87p5": 0.875,
}

DRIVING = [f"{prefix}_{rail}" for prefix in STEERING for rail in SINK_RAILS]

#: DR-0027's permitted skew, in volts: the sink's rail may sit this far above
#: the block's. It is the most two in-spec rails differ by, DVI 1.0
#: Table 4-2's 3.465 V against DR-0013's 2.97 V.
PERMITTED_SKEW_V = 0.495
#: The continuous current the 40 anode contacts of one lane allow at
#: 125 °C: 40 x 0.18 mA (GF180 design manual, Table 14.4).
CONTACT_ALLOWANCE_A = 0.0072
#: DVI 1.0 Table 4-3's standby output figure, ``AVcc +/- 10 mV``. Not a
#: ratified row of this spec (DR-0023 row 13 proposes it): the contract's
#: evidence is read against it here, not graded by it.
STANDBY_TOLERANCE_V = 0.010
#: The three supply rails of the record's grid, in volts: the nominal
#: 3.3 V and its +/- 10 % rails. A corner-id rounds its supply to two
#: decimals, so the grid the manifest resolves to is held to these rather
#: than the voltages being read back out of the ids (issue #1929).
RECORD_SUPPLIES_V = (2.97, 3.30, 3.63)


def _parse(text):
    """Return ({designator: tokens after it}, {param: value}) for the fragment."""
    cards = {}
    params = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("*"):
            continue
        if line.lower().startswith(".param"):
            name, _, value = line[len(".param"):].partition("=")
            params[name.strip()] = value.strip()
            continue
        designator, *rest = line.split()
        assert designator.lower() not in cards, designator
        cards[designator.lower()] = rest
    return cards, params


def _skew_v(supply, state):
    """Sink rail minus block rail, in volts, of one copy at one grid point.

    ``supply`` is the grid point's resolved block rail. A skewed standby
    copy holds the block rail at the grid's supply and the sink at its fixed
    rail; a transition copy holds the sink at the grid's supply and the
    block rail at a fraction of it. ``biasoff`` tracks.
    """
    if state == "biasoff":
        return 0.0
    if state in SKEWED:
        return SINK_RAILS[state.removeprefix("biasoff_")] - supply
    return supply * (1.0 - TRANSITIONS[state])


class PadClampSinkPoweredBenchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tb = load(EXPERIMENT)
        cls.cards, cls.params = _parse(cls.tb.netlist_text)

    def _source(self, name):
        """(positive node, negative node, value) of one DC source card."""
        self.assertIn(name, self.cards)
        plus, minus, kind, value = self.cards[name]
        self.assertEqual(kind, "dc", name)
        return plus, minus, value

    def _assert_copy(self, state):
        """The wiring every copy shares: sink, terminations, sense, pin order."""
        self.assertEqual(
            self.cards.get(f"xasm_{state}"),
            [
                f"ib_{state}",
                f"inn_{state}",
                f"inp_{state}",
                f"outn_{state}",
                f"outp_{state}",
                f"tail_{state}",
                f"dvdd_{state}",
                "0",
                ASSEMBLY,
            ],
        )
        for leg in ("p", "n"):
            self.assertEqual(
                self.cards.get(f"r{leg}_{state}"),
                [f"avcc_{state}", f"out{leg}_{state}", "{rterm}"],
            )
        self.assertEqual(
            self._source(f"vsense_{state}"),
            (f"dvdd_{state}", f"rail_{state}", "0"),
        )
        self.assertEqual(self.tb.measure[f"ivdd_{state}"], f"i(vsense_{state})")

    def _assert_unbiased(self, state):
        """Inputs and bias at 0: nothing is steered, both pads rest high."""
        for node, source in (("inp", "vinp"), ("inn", "vinn"), ("ib", "vbias")):
            self.assertEqual(
                self._source(f"{source}_{state}"),
                (f"{node}_{state}", "0", "0"),
            )
        for leg in ("p", "n"):
            self.assertEqual(
                self.tb.measure[f"vdrop_{state}_{leg}"],
                f"v(avcc_{state})-v(out{leg}_{state})",
            )

    def test_one_assembly_copy_per_state(self):
        copies = sorted(
            name for name, rest in self.cards.items() if rest[-1] == ASSEMBLY
        )
        self.assertEqual(
            copies,
            sorted(f"xasm_{state}" for state in [*RESTING, *DRIVING, *SKEWED, *TRANSITIONS]),
        )
        self.assertEqual(len(copies), 24)

    def test_each_sink_rail_is_driven_with_each_pad_high_in_turn(self):
        levels = {}
        for name in ("vih", "vil"):
            scaled = re.fullmatch(r"'([0-9.]+)\*vdd_val'", self.params[name])
            self.assertIsNotNone(scaled, name)
            levels[name] = float(scaled.group(1))
        self.assertGreater(levels["vih"], levels["vil"])

        for prefix, (high_pad, inp, inn) in STEERING.items():
            for rail, volts in SINK_RAILS.items():
                state = f"{prefix}_{rail}"
                with self.subTest(state=state):
                    self._assert_copy(state)
                    self.assertEqual(
                        self._source(f"vinp_{state}"),
                        (f"inp_{state}", "0", f"{{{inp}}}"),
                    )
                    self.assertEqual(
                        self._source(f"vinn_{state}"),
                        (f"inn_{state}", "0", f"{{{inn}}}"),
                    )
                    self.assertEqual(
                        self._source(f"ibsrc_{state}"),
                        ("0", f"ib_{state}", "{iref}"),
                    )
                    # The block rail takes the harness supply axis.
                    self.assertEqual(
                        self._source(f"vrail_{state}"),
                        (f"rail_{state}", "0", "{vdd_val}"),
                    )
                    # The sink follows it only in the control; a fixed sink
                    # is a constant the supply axis cannot move.
                    _, _, sink = self._source(f"vavcc_{state}")
                    if volts is None:
                        self.assertEqual(sink, "{vdd_val}")
                    else:
                        self.assertEqual(sink, f"{{{rail}}}")
                        self.assertEqual(float(self.params[rail]), volts)
                    self.assertEqual(
                        self.tb.measure[f"vdrop_{state}_hi"],
                        f"v(avcc_{state})-v({high_pad}_{state})",
                    )

    def test_resting_copies_hold_inputs_and_bias_at_zero(self):
        for state, rail in RESTING.items():
            with self.subTest(state=state):
                self._assert_copy(state)
                self._assert_unbiased(state)
                self.assertEqual(
                    self._source(f"vavcc_{state}"),
                    (f"avcc_{state}", "0", "{vdd_val}"),
                )
                if rail is None:
                    self.assertNotIn(f"vrail_{state}", self.cards)
                else:
                    self.assertEqual(
                        self._source(f"vrail_{state}"), (f"rail_{state}", "0", rail)
                    )
        self.assertEqual(
            self.tb.measure["vrail_railopen"],
            "v(avcc_railopen)-v(dvdd_railopen)",
        )

    def test_skewed_standby_copies_hold_the_block_rail_and_fix_the_sink(self):
        for rail, volts in SINK_RAILS.items():
            if rail == "eq":
                continue
            state = f"biasoff_{rail}"
            with self.subTest(state=state):
                self._assert_copy(state)
                self._assert_unbiased(state)
                # The block rail takes the harness supply axis and the sink
                # is a constant, as under a driving copy at the same rail.
                self.assertEqual(
                    self._source(f"vrail_{state}"), (f"rail_{state}", "0", "{vdd_val}")
                )
                self.assertEqual(
                    self._source(f"vavcc_{state}"),
                    (f"avcc_{state}", "0", f"{{{rail}}}"),
                )
                self.assertEqual(float(self.params[rail]), volts)

    def test_transition_copies_hold_the_rail_at_eighths_of_its_supply(self):
        for state, fraction in TRANSITIONS.items():
            with self.subTest(state=state):
                self._assert_copy(state)
                self._assert_unbiased(state)
                # Wired as rail0 is: the sink takes the harness supply axis
                # and the block rail sits at a fraction of it.
                self.assertEqual(
                    self._source(f"vavcc_{state}"),
                    (f"avcc_{state}", "0", "{vdd_val}"),
                )
                self.assertEqual(
                    self._source(f"vrail_{state}"),
                    (f"rail_{state}", "0", "{%r*vdd_val}" % fraction),
                )

    def test_measurements_are_exactly_the_declared_readings(self):
        expected = {"vrail_railopen"}
        for state in RESTING:
            expected |= {f"vdrop_{state}_p", f"vdrop_{state}_n", f"ivdd_{state}"}
        for state in DRIVING:
            expected |= {f"vdrop_{state}_hi", f"ivdd_{state}"}
        for state in [*SKEWED, *TRANSITIONS]:
            expected |= {f"vdrop_{state}_p", f"vdrop_{state}_n", f"ivdd_{state}"}
        self.assertEqual(set(self.tb.measure), expected)
        self.assertEqual(len(self.tb.measure), 63)

    def test_only_the_dead_probe_bands_are_graded(self):
        self.assertEqual(list(self.tb.checks), ["ivdd_rail0", "ivdd_rail25"])
        for band in self.tb.checks.values():
            self.assertEqual((band["min"], band["max"]), (0.001, 0.2))


class PadClampSinkPoweredRecordTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tb = load(EXPERIMENT)
        cls.record = load_record(EXPERIMENT / "records" / f"{CURRENT_RECORD}.md")
        cls.names, cls.rows, cls.verdicts = parse_results(cls.record)
        cls.grid = resolve_grid(cls.tb)

    def test_record_reports_every_measurement_at_every_grid_point(self):
        self.assertEqual(self.names, list(self.tb.measure))
        # The ids round the supply, so the rails are held on the grid.
        self.assertEqual(self.grid.supplies, RECORD_SUPPLIES_V)
        grid = [point.corner_id for point in self.grid.points]
        self.assertEqual(len(grid), 45)
        self.assertEqual(sorted(self.rows), sorted(grid))
        for corner in grid:
            with self.subTest(corner=corner):
                self.assertEqual(self.verdicts[corner], "PASS")
                self.assertEqual(sorted(self.rows[corner]), sorted(self.names))
                for name, value in self.rows[corner].items():
                    self.assertTrue(math.isfinite(value), f"{name} at {corner}")

    def test_earlier_record_names_are_still_measured(self):
        for record_id, count in ((FIRST_RECORD, 18), (PREVIOUS_RECORD, 30)):
            names, _, _ = parse_results(
                load_record(EXPERIMENT / "records" / f"{record_id}.md")
            )
            self.assertEqual(len(names), count)
            self.assertEqual(sorted(set(names) - set(self.tb.measure)), [])

    def test_record_supersedes_the_previous_record(self):
        self.assertIn(f"- **Supersedes**: {PREVIOUS_RECORD}\n", self.record.text)

    def test_the_tracking_sink_copy_duplicates_biasoff(self):
        """``biasoff_avcc330`` is ``biasoff`` with its sink at 3.30 V: the
        same operating point wherever the supply axis is 3.30 V."""
        checked = 0
        for point in self.grid.points:
            if point.vdd != 3.30:
                continue
            corner = point.corner_id
            row = self.rows[corner]
            checked += 1
            for leg in ("p", "n"):
                self.assertAlmostEqual(
                    row[f"vdrop_biasoff_avcc330_{leg}"],
                    row[f"vdrop_biasoff_{leg}"],
                    delta=1e-9,
                    msg=corner,
                )
            self.assertAlmostEqual(
                row["ivdd_biasoff_avcc330"], row["ivdd_biasoff"], delta=1e-12, msg=corner
            )
        self.assertEqual(checked, 15)

    def test_the_lane_current_falls_as_the_block_rail_rises(self):
        """Nine points at eighths of the block rail, the sink up throughout:
        every step up the rail lowers both the current into the ring and the
        drop of each pad below the sink rail."""
        ladder = ["rail0", *TRANSITIONS, "biasoff"]
        for corner, row in self.rows.items():
            for reading in ("ivdd", "vdrop"):
                values = [
                    row[f"ivdd_{state}"] if reading == "ivdd" else row[f"vdrop_{state}_p"]
                    for state in ladder
                ]
                self.assertEqual(values, sorted(values, reverse=True), (corner, reading))

    def test_standby_within_the_permitted_skew_rests_on_the_termination(self):
        """DR-0027 permits the sink's rail up to ``PERMITTED_SKEW_V`` above
        the block's with the bias off. At every measured point inside that
        bound each pad sits within the DVI standby figure of the sink rail,
        and the lane puts less current into the ring than the anode contacts
        allow. The states beyond the bound are the record's to report."""
        states = ["biasoff", *SKEWED, *TRANSITIONS]
        checked = 0
        for point in self.grid.points:
            corner = point.corner_id
            row = self.rows[corner]
            for state in states:
                skew = _skew_v(point.vdd, state)
                if skew > PERMITTED_SKEW_V + 1e-9:
                    continue
                checked += 1
                for leg in ("p", "n"):
                    name = f"vdrop_{state}_{leg}"
                    self.assertLessEqual(
                        row[name], STANDBY_TOLERANCE_V, f"{name} at {corner} (skew {skew:.3f} V)"
                    )
                self.assertLessEqual(
                    row[f"ivdd_{state}"],
                    CONTACT_ALLOWANCE_A,
                    f"ivdd_{state} at {corner} (skew {skew:.3f} V)",
                )
        # 45 points x (biasoff, four skewed copies, seven transition copies),
        # less the 3.63 V sink over a 2.97 V block rail (15) and the six
        # transition copies from an eighth to three quarters of the rail
        # (270): 255.
        self.assertEqual(checked, 45 * 12 - 15 - 6 * 45)


if __name__ == "__main__":
    unittest.main()
