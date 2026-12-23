"""The pad-clamp-sink-powered bench contract, read from the committed deck.

No PDK and no ngspice: these read the netlist fragment and its manifest as
text and hold them to what the bench says it measures (issues #848, #894),
then hold the current record to that manifest.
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
#: The record of the bench as it stands: the grid re-run on the extraction
#: PR #889 regenerated, with the 3.135 V sink and both pads driven high
#: (issue #894).
CURRENT_RECORD = "20261222-134452-bd7da55"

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

DRIVING = [f"{prefix}_{rail}" for prefix in STEERING for rail in SINK_RAILS]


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


class PadClampSinkPoweredBenchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tb = load(EXPERIMENT)
        cls.cards, cls.params = _parse(cls.tb.netlist.read_text())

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

    def test_one_assembly_copy_per_state(self):
        copies = sorted(
            name for name, rest in self.cards.items() if rest[-1] == ASSEMBLY
        )
        self.assertEqual(
            copies, sorted(f"xasm_{state}" for state in [*RESTING, *DRIVING])
        )
        self.assertEqual(len(copies), 13)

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
                for node, source in (("inp", "vinp"), ("inn", "vinn"), ("ib", "vbias")):
                    self.assertEqual(
                        self._source(f"{source}_{state}"),
                        (f"{node}_{state}", "0", "0"),
                    )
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
                for leg in ("p", "n"):
                    self.assertEqual(
                        self.tb.measure[f"vdrop_{state}_{leg}"],
                        f"v(avcc_{state})-v(out{leg}_{state})",
                    )
        self.assertEqual(
            self.tb.measure["vrail_railopen"],
            "v(avcc_railopen)-v(dvdd_railopen)",
        )

    def test_measurements_are_exactly_the_declared_readings(self):
        expected = {"vrail_railopen"}
        for state in RESTING:
            expected |= {f"vdrop_{state}_p", f"vdrop_{state}_n", f"ivdd_{state}"}
        for state in DRIVING:
            expected |= {f"vdrop_{state}_hi", f"ivdd_{state}"}
        self.assertEqual(set(self.tb.measure), expected)
        self.assertEqual(len(self.tb.measure), 30)

    def test_first_record_names_are_still_measured(self):
        names, _, _ = parse_results(
            load_record(EXPERIMENT / "records" / f"{FIRST_RECORD}.md")
        )
        self.assertEqual(len(names), 18)
        self.assertEqual(sorted(set(names) - set(self.tb.measure)), [])

    def test_only_the_dead_probe_band_is_graded(self):
        self.assertEqual(list(self.tb.checks), ["ivdd_rail0"])
        band = self.tb.checks["ivdd_rail0"]
        self.assertEqual((band["min"], band["max"]), (0.001, 0.2))


class PadClampSinkPoweredRecordTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tb = load(EXPERIMENT)
        cls.record = load_record(EXPERIMENT / "records" / f"{CURRENT_RECORD}.md")
        cls.names, cls.rows, cls.verdicts = parse_results(cls.record)

    def test_record_reports_every_measurement_at_every_grid_point(self):
        self.assertEqual(self.names, list(self.tb.measure))
        grid = [point.corner_id for point in resolve_grid(self.tb).points]
        self.assertEqual(len(grid), 45)
        self.assertEqual(sorted(self.rows), sorted(grid))
        for corner in grid:
            with self.subTest(corner=corner):
                self.assertEqual(self.verdicts[corner], "PASS")
                self.assertEqual(sorted(self.rows[corner]), sorted(self.names))
                for name, value in self.rows[corner].items():
                    self.assertTrue(math.isfinite(value), name)

    def test_record_supersedes_the_first_record(self):
        self.assertIn(f"- **Supersedes**: {FIRST_RECORD}\n", self.record.text)


if __name__ == "__main__":
    unittest.main()
