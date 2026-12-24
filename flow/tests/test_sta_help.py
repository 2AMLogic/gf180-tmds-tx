#!/usr/bin/env python3
"""Tests for flow/sta_tmds_encoder.py's command help and Fmax scope (issue #471).

Stdlib ``unittest``, no PDK, no ``klt``, no ``openroad`` -- run by
``python3 -m unittest discover -s flow/tests`` locally and by CI's PDK-free
``test`` job. ``--help`` is exercised the way a user sees it, as a subprocess
with no PDK resolvable (argparse exits before ``find_pdk`` is consulted).
``render_record`` is a pure string renderer, exercised directly with stub
results; ``main()`` and every OpenROAD-touching helper are never called.

The module docstring is the parser description, so it is also the ``--help``
text. It used to run to 149 lines with the options buried under revision
history, to describe the serializer as "not-yet-written" after
``rtl/tmds_serializer.v`` existed, and to leave ``--no-record`` with no help.
The help must stay a short command reference (inputs, outputs, flag), keep
the boundary assumptions the generated SDC sends readers to (``build_sdc``
says "See the driver's docstring"), and the help, the record template and
the flow guide must all scope the reported Fmax to the encoder.

The record template's limitation 5 must also describe the SDF run that
exists, not the retired standalone driver (issue #923).
"""

from __future__ import annotations

import datetime
import os
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parents[2]
DRIVER = REPO_ROOT / "flow" / "sta_tmds_encoder.py"
GUIDE = REPO_ROOT / "flow" / "README.md"

sys.path.insert(0, str(REPO_ROOT / "flow"))

import sta_tmds_encoder as sta  # noqa: E402

#: ``--help`` printed 149 lines when this test was written (issue #471, on
#: 429c30d1). The budget keeps the options in view; a docstring that grows
#: past it has stopped being a command reference.
HELP_LINE_BUDGET = 70

RID = "20990101-000000-0a1b2c3"
WHEN = datetime.datetime(2099, 1, 1, tzinfo=datetime.timezone.utc)
PDK = SimpleNamespace(variant="stubvariant", version="0.0.0", source="the stub PDK")

#: Every constraint command the generated SDC applies and then sends readers
#: to the docstring for.
SDC_ASSUMPTIONS = (
    "set_input_delay",
    "set_output_delay",
    "set_driving_cell",
    "set_load",
    "set_propagated_clock",
    "set_clock_uncertainty",
)

#: The status claim that went stale: ``rtl/tmds_serializer.v`` exists.
STALE_STATUS = r"(?i)not[- ]yet[- ]written"

#: The clock-domain distinction every surface must keep in one sentence: the
#: Fmax is the pixel-clock encoder's, and the serializer is analyzed apart.
SCOPE = r"pixel-clock encoder.*?serializer.*?own (timing )?analysis"


def help_text() -> str:
    """``--help`` as a user sees it, at a fixed 80-column terminal."""
    proc = subprocess.run(
        [sys.executable, str(DRIVER), "--help"],
        capture_output=True,
        text=True,
        check=True,
        cwd=REPO_ROOT,
        env={**os.environ, "COLUMNS": "80"},
    )
    return proc.stdout


def prose(text: str) -> str:
    """`text` with line breaks and indentation collapsed, and markdown emphasis
    and code spans stripped -- the templates wrap sentences across lines, so a
    phrase assertion must depend on neither where nor how it is marked up."""
    return " ".join(text.replace("*", "").replace("`", "").split())


def stub_result(corner: str, target: str, slack: float) -> SimpleNamespace:
    """The ``Result`` attributes ``render_record`` reads, with no log to parse."""
    return SimpleNamespace(
        corner=corner,
        target=target,
        freq_mhz=74.25,
        period=sta.period_ns(74.25),
        setup_slack=slack,
        hold_slack=0.4,
        r2r_setup_slack=slack + 1.0,
        r2r_hold_slack=0.4,
        tns=0.0,
        clock_skew=0.01,
        setup_violators=0,
        hold_violators=0,
        setup_startpoint="data[0]",
        setup_endpoint="q_stage1[0]",
        setup_arrival=10.0,
        fmax_mhz=75.83,
        r2r_fmax_mhz=100.0,
        setup_pass=slack >= 0,
        hold_pass=True,
    )


def render() -> str:
    results = [
        stub_result(corner, target, 0.2799)
        for target, _freq in sta.TARGETS
        for corner, _desc in sta.CORNERS
    ]
    return sta.render_record(RID, WHEN, PDK, "v0", results, 1000, 10, 5, [], False, "0123456789")


class HelpCommandReferenceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.help = help_text()
        cls.lines = cls.help.splitlines()

    def test_help_fits_the_command_reference_budget(self):
        self.assertLessEqual(
            len(self.lines),
            HELP_LINE_BUDGET,
            f"--help prints {len(self.lines)} lines; the options are buried "
            f"below a budget of {HELP_LINE_BUDGET}",
        )

    def test_help_names_the_inputs_outputs_and_the_flag(self):
        for needle in (
            "usage:",
            "python3 flow/sta_tmds_encoder.py [--no-record]",
            "flow/tmds_encoder/netlist/tmds_encoder.synth.v",
            "flow/tmds_encoder/pnr/tmds_encoder.def",
            "flow/tmds_encoder/sta/tmds_encoder.spef",
            "flow/tmds_encoder/sta/tmds_encoder.sdc",
            "flow/tmds_encoder/reports/<record-id>.sta_<corner>_<target>",
            "flow/tmds_encoder/records/<record-id>.md",
        ):
            self.assertIn(needle, self.help)
        self.assertRegex(
            prose(self.help),
            r"--no-record\s+skip the Markdown (evidence )?record.*?still written",
        )

    def test_help_keeps_the_assumptions_the_generated_sdc_points_to(self):
        sdc = sta.build_sdc(sta.TARGETS[0][1], sta.TARGETS[0][0])
        self.assertIn("driver's docstring", sdc)
        for command in SDC_ASSUMPTIONS:
            self.assertIn(command, sdc)
            self.assertIn(command, self.help)

    def test_help_explains_how_the_boundary_assumptions_color_the_slack(self):
        text = prose(self.help)
        self.assertRegex(text, r"most optimistic legal choice")
        self.assertRegex(text, r"violation.*?under (it|them|this assumption).*?real")
        self.assertRegex(text, r"[Rr]egister-to-register.*?unconditional")
        self.assertRegex(text, r"[Ww]hole-design.*?input-port")
        self.assertRegex(text, r"hold verdict.*?post-CTS")

    def test_help_points_to_the_guide_and_the_run_record(self):
        self.assertIn("`flow/README.md`", self.help)
        self.assertIn("evidence record", self.help)

    def test_help_scopes_the_fmax_to_the_encoder(self):
        self.assertNotRegex(self.help, STALE_STATUS)
        self.assertRegex(prose(self.help), SCOPE)


class FmaxScopeTest(unittest.TestCase):
    """The record template and the flow guide state the same distinction."""

    def test_record_scopes_the_fmax_to_the_encoder(self):
        text = prose(render())
        self.assertNotRegex(text, STALE_STATUS)
        start = text.index("DR-0003's flagged intermediate rate")
        bullet = text[start : text.index("## Known limitations", start)]
        self.assertRegex(bullet, SCOPE)
        # The measurement the bullet reports is untouched.
        self.assertIn("not met by this netlist", bullet)
        self.assertIn("first measurement against DR-0003's open item", bullet)

    def test_flow_guide_scopes_the_fmax_to_the_encoder(self):
        text = prose(GUIDE.read_text())
        self.assertNotRegex(text, STALE_STATUS)
        start = text.index("DR-0003's flagged open item")
        bullet = text[start : text.index("The history is preserved", start)]
        self.assertRegex(bullet, SCOPE)
        self.assertIn("only a measurement of the encoder against it", bullet)


class PostLayoutRunReferenceTest(unittest.TestCase):
    """Limitation 5 describes the SDF run that exists (issue #923).

    The standalone driver ``flow/gate_level_sim_tmds_encoder.py`` used to carry
    is retired (issue #863). Every minted record repeats this template into
    append-only evidence, so a claim about that driver here cannot be corrected
    after the fact.
    """

    @classmethod
    def setUpClass(cls):
        cls.record = prose(render())
        start = cls.record.index("5. repair_timing -setup upsizes")
        cls.limitation = cls.record[start : cls.record.index("- Reproducibility", start)]

    def test_record_makes_no_claim_about_the_retired_driver(self):
        self.assertNotIn("gate_level_sim_tmds_encoder", self.record)
        self.assertNotIn("simulates the committed netlist's cell types", self.record)

    def test_limitation_names_the_routed_netlist_run(self):
        self.assertIn("flow/klt_fv_tmds_encoder.py --only sdf", self.limitation)
        self.assertIn(f"flow/tmds_encoder/netlist/{sta.TOP}.pnr.v", self.limitation)

    def test_limitation_keeps_the_two_checks_apart(self):
        # This driver's own check is synthesized netlist against routed DEF;
        # the functional run reads the routed netlist, and is not run here.
        self.assertRegex(self.limitation, r"synthesized netlist against the routed DEF.*?this driver's own")
        self.assertRegex(self.limitation, r"does not read the synthesized netlist")
        self.assertRegex(self.limitation, r"This driver does not run it")


if __name__ == "__main__":
    unittest.main()
