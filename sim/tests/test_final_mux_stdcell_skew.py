"""``sim/final-mux-stdcell-skew`` wiring tests -- no PDK, no ngspice (issue #2108).

    python3 -m unittest sim.tests.test_final_mux_stdcell_skew -v

The fragment declares each pair's skew case once (``skew_ck``, ``skew_d0``)
and calls it once per skew value. A call's arguments are then the only
per-case text, so they are what has to agree with ``tb.json``:

- every ``crossings.signals`` tag has one call, of its own pair's
  subcircuit, whose launch clocks are the ones the tag names, and each
  delayed clock is late by the picoseconds in its name;
- the four nodes a call exports are the ones the loaded bench reads for
  that tag, and it reads nothing inside a subcircuit;
- both subcircuits put the description's 1 pF on all four pads;
- swapping the launch, probe or pad pair of any call is caught.
"""

from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path

SIM_DIR = Path(__file__).resolve().parents[1]
if str(SIM_DIR) not in sys.path:
    sys.path.insert(0, str(SIM_DIR))

from harness.testbench import load  # noqa: E402

TESTBENCH = SIM_DIR / "final-mux-stdcell-skew" / "testbench"
#: Vectors every case reads: the supply, the two analysis gates and the UI.
SHARED = {"vdd", "gin", "gpad", "tui"}
#: Subcircuit -> the pair whose P and N nodes it exports.
PAIRS = {"skew_ck": "ck", "skew_d0": "d0"}
#: Argument positions of a call's launch clocks, probe pair and pad pair.
LAUNCH, PROBE, PAD = (4, 5), (8, 9), (10, 11)
DELAYED_RE = re.compile(r"v(clk\d+) (clk\d+) 0 PULSE\(\{vdd_val\} 0 '\{tbit_s\+(\d+)p\}' ")


def parse(text: str) -> tuple[dict[str, list[list[str]]], dict[str, list[str]], list[str]]:
    """The two skew subcircuits' cards, the calls by tag, and every other
    top-level card of the fragment."""
    bodies: dict[str, list[list[str]]] = {}
    calls: dict[str, list[str]] = {}
    top: list[str] = []
    inside = ""
    for line in text.splitlines():
        card = line.split()
        if not card or line.startswith(("*", "+")):
            continue
        if card[0].lower() == ".subckt":
            inside = card[1]
            if inside in PAIRS:
                bodies[inside] = [card[2:]]
        elif card[0].lower() == ".ends":
            inside = ""
        elif inside in PAIRS:
            bodies[inside].append(card)
        elif not inside and card[-1] in PAIRS:
            calls[card[0][1:]] = card
        elif not inside:
            top.append(line)
    return bodies, calls, top


def vectors_read(measure: dict[str, str]) -> dict[str, set[str]]:
    """Tag -> the node voltages its measurements read (``<name>_<tag>``)."""
    read: dict[str, set[str]] = {}
    for name, expr in measure.items():
        nodes = {n.strip() for args in re.findall(r"v\(([^)]*)\)", expr) for n in args.split(",")}
        read.setdefault(name.rsplit("_", 1)[1], set()).update(nodes)
    return read


def call_problems(
    calls: dict[str, list[str]], signals: dict[str, str], read: dict[str, set[str]]
) -> list[str]:
    """Every way the calls disagree with the tags the bench analyses."""
    out = [f"{tag}: no call" for tag in signals if tag not in calls]
    out += [f"{tag}: call without a crossings tag" for tag in calls if tag not in signals]
    for tag, card in calls.items():
        match = re.fullmatch(r"(ck|d0)([pm])(\d+)", tag)
        if match is None or tag not in signals:
            continue
        pair, leg, ps = match.groups()
        delayed = "clk" if ps == "0" else f"clk{ps}"
        want = ["di0", "di1", "clk", *((delayed, "clk") if leg == "p" else ("clk", delayed)),
                "vdd", "avcc", f"{pair}p_{tag}", f"{pair}n_{tag}", f"outp_{tag}", f"vd_{tag}"]
        if card[1:-1] != want or PAIRS[card[-1]] != pair:
            out.append(f"{tag}: call is {' '.join(card[1:])}")
        if signals[tag] != f"v({card[-2]})":
            out.append(f"{tag}: crossings reads {signals[tag]}")
        if read.get(tag, set()) - SHARED != set(card[8:12]):
            out.append(f"{tag}: measurements read {sorted(read.get(tag, set()) - SHARED)}")
    return out


class SkewWiring(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tb = load(TESTBENCH / "tb.json")
        manifest = json.loads((TESTBENCH / "tb.json").read_text())
        cls.signals = manifest["crossings"]["signals"]
        cls.read = vectors_read(cls.tb.measure)
        cls.bodies, cls.calls, cls.top = parse(cls.tb.netlist_text)

    def test_every_tag_has_the_call_it_names(self) -> None:
        self.assertEqual(len(self.signals), 32)
        self.assertEqual(sorted(self.read), sorted(self.signals))
        self.assertEqual(call_problems(self.calls, self.signals, self.read), [])

    def test_each_delayed_clock_is_late_by_its_name(self) -> None:
        delayed = {m.group(1): m for m in map(DELAYED_RE.match, self.top) if m}
        used = {arg for card in self.calls.values() for arg in card[4:6]} - {"clk"}
        self.assertEqual(set(delayed), used)
        for name, match in delayed.items():
            self.assertEqual((match.group(2), f"clk{match.group(3)}"), (name, name))

    def test_the_bench_reads_only_top_level_nodes(self) -> None:
        read = set().union(*self.read.values())
        nodes = {arg for line in self.top for arg in line.split()[1:]}
        nodes |= {arg for card in self.calls.values() for arg in card[1:-1]}
        self.assertEqual(sorted(read - nodes), [])
        self.assertLessEqual(SHARED, read)
        self.assertEqual(len(read), 4 * 32 + len(SHARED))

    def test_both_subcircuits_load_every_pad_with_1pf(self) -> None:
        self.assertIn("1 pF pad", self.tb.description)
        self.assertEqual(sorted(self.bodies), sorted(PAIRS))
        for name, (ports, *cards) in self.bodies.items():
            self.assertEqual(ports[-2:], ["outp", "vd"], name)
            loads = [card[1:] for card in cards if card[0].lower().startswith("c")]
            pads = {"outp", "outn", "outp_dum", "outn_dum"}
            self.assertCountEqual(loads, [[pad, "0", "1p"] for pad in pads], name)
        self.assertFalse([line for line in self.top if line.lstrip().lower().startswith("c")])

    def test_a_swapped_pair_is_caught(self) -> None:
        caught = 0
        for tag, card in self.calls.items():
            for a, b in (LAUNCH, PROBE, PAD):
                swapped = list(card)
                swapped[a], swapped[b] = card[b], card[a]
                if swapped == card:
                    continue  # the zero-skew calls launch both legs from clk
                mutant = {**self.calls, tag: swapped}
                self.assertTrue(call_problems(mutant, self.signals, self.read), (tag, a, b))
                caught += 1
        self.assertEqual(caught, 3 * 32 - 2)


if __name__ == "__main__":
    unittest.main()
