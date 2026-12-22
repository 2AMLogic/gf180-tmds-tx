#!/usr/bin/env python3
"""Tests for flow/pnr_tmds_encoder.py's command help and its citations (issue #939).

Stdlib ``unittest``, no PDK, no ``klt``, no ``openroad`` -- run by
``python3 -m unittest discover -s flow/tests`` locally and by CI's PDK-free
``test`` job. ``--help`` is exercised the way a user sees it, as a subprocess
with no PDK resolvable (argparse exits before ``find_pdk`` is consulted).
``render_record`` is a pure string renderer, exercised with a stub PDK;
``main()`` and every OpenROAD-touching helper are never called.

The module docstring is the parser description, so it is also the ``--help``
text. It used to print 228 lines for a command with two flags, most of them
revision history of the timing recipe, and each reason was stated again beside
the constant it explains. The copies drifted: one comment still described the
placement estimate as having no wire load after the generated script began
configuring one, and three drivers' import comments named helpers they do not
call. The help must stay a command reference (inputs, invocation, outputs,
both flags) that keeps every heading other files send readers to, and each
measurement must stay in one place.
"""

from __future__ import annotations

import datetime
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parents[2]
FLOW = REPO_ROOT / "flow"
DRIVER = FLOW / "pnr_tmds_encoder.py"
GUIDE = FLOW / "README.md"
RECORDS = FLOW / "tmds_encoder" / "records"

sys.path.insert(0, str(FLOW))

import pnr_tmds_encoder as pnr  # noqa: E402

#: The headings other files cite, by the words they cite them with. Committed
#: evidence records are append-only, so a citation that stops resolving cannot
#: be repaired at its source: the heading has to stay.
CITED_HEADINGS = (
    # flow/tmds_encoder/records/*.md and this driver's own record template
    r"Two mechanical\b.*\bpreprocessing steps",
    r"Clock-tree synthesis",
    # this driver's record template and its `SETUP_CORNER` comment
    r"Two-corner optimization",
    # layout/README.md, layout/scripts/gen_tmds_encoder_ref.py and the records
    r"GDS streamout",
)

#: How a record cites sections of the driver's docstring: `<driver>`'s "X" [and "Y"].
CITATION = r"`flow/pnr_tmds_encoder\.py`'s ((?:\"[^\"]+\"(?: and )?)+)"

#: Cited by the first P&R record (20260816-063442-def7827), written when the
#: driver skipped clock-tree synthesis. The section was replaced by
#: "Clock-tree synthesis" when issue #100 made it run; the record cannot be
#: amended, so this one citation is known not to resolve.
SUPERSEDED_CITATIONS = {"No CTS"}

#: The three drivers that import the synthesis driver's shared helpers.
SYNTH_IMPORTERS = ("pnr_tmds_encoder.py", "sdf_tmds_encoder.py", "sta_tmds_encoder.py")

#: Each measurement and the constant it sized. A figure repeated in the help
#: is the second copy that goes stale. Committed records send readers to
#: `HOLD_MARGIN_NS` for its measured gap, so that one must stay where it is.
MEASUREMENTS = (
    ("0.2148", "CTS_ROOT_BUF"),
    ("-0.0706", "SETUP_MARGIN_NS"),
    ("-0.1401", "HOLD_MARGIN_NS"),
)

RID = "20990101-000000-0a1b2c3"
WHEN = datetime.datetime(2099, 1, 1, tzinfo=datetime.timezone.utc)
PDK = SimpleNamespace(variant="stubvariant", version="0.0.0", source="the stub PDK")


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
    """`text` with line breaks, indentation and comment markers collapsed, and
    markdown emphasis and code spans stripped -- sentences wrap across lines,
    so a phrase assertion must depend on neither where nor how it is marked up."""
    return " ".join(text.replace("#", " ").replace("*", "").replace("`", "").split())


def headings(text: str) -> list[str]:
    return [line[3:] for line in text.splitlines() if line.startswith("## ")]


def section(text: str, heading_pattern: str) -> str:
    """The body under the one heading matching `heading_pattern`."""
    lines = text.splitlines()
    starts = [
        i for i, line in enumerate(lines) if line.startswith("## ") and re.search(heading_pattern, line)
    ]
    if len(starts) != 1:
        raise AssertionError(f"expected exactly one heading matching {heading_pattern!r}, found {len(starts)}")
    body = []
    for line in lines[starts[0] + 1 :]:
        if line.startswith("## "):
            break
        body.append(line)
    return "\n".join(body)


def code_after_docstring(source: str) -> str:
    """The driver's source with its module docstring removed."""
    return source.split('"""', 2)[2]


def comment_above(code: str, constant: str) -> str:
    """The run of comment lines directly above `constant`'s assignment."""
    lines = code.splitlines()
    index = next(i for i, line in enumerate(lines) if line.startswith(f"{constant} = "))
    block = []
    for line in reversed(lines[:index]):
        if not line.startswith("#"):
            break
        block.append(line)
    return "\n".join(reversed(block))


class HelpCommandReferenceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.help = help_text()

    def test_help_shows_the_invocation_and_both_flags(self):
        self.assertIn("usage:", self.help)
        self.assertIn("python3 flow/pnr_tmds_encoder.py [--no-record] [--skip-gds]", self.help)
        text = prose(self.help)
        self.assertRegex(text, r"--no-record\s+skip the Markdown evidence record.*?still written")
        self.assertRegex(text, r"--skip-gds\s+run P&R only, skip the KLayout GDS merge step")

    def test_help_names_the_inputs_and_outputs(self):
        for needle in (
            "flow/tmds_encoder/netlist/tmds_encoder.synth.v",
            "flow/tmds_encoder/pnr/tmds_encoder.def",
            "layout/gds/tmds_encoder.gds",
            "flow/tmds_encoder/reports/<record-id>.pnr.tcl",
            ".pnr.log",
            "flow/tmds_encoder/records/<record-id>.md",
            "`flow/README.md`",
        ):
            self.assertIn(needle, self.help)

    def test_invocation_comes_before_the_reasons(self):
        # A command reference leads with how to run it; the reasons follow.
        invocation = self.help.index("## Invocation")
        for pattern in CITED_HEADINGS:
            heading = next(h for h in headings(self.help) if re.search(pattern, h))
            self.assertLess(invocation, self.help.index(f"## {heading}"))

    def test_help_keeps_every_heading_other_files_cite(self):
        found = headings(self.help)
        for pattern in CITED_HEADINGS:
            matches = [h for h in found if re.search(pattern, h)]
            self.assertEqual(len(matches), 1, f"no single heading matches {pattern!r} in {found}")

    def test_gds_streamout_states_both_database_unit_safeguards(self):
        text = prose(section(self.help, r"GDS streamout"))
        # 1. reader DBU must equal the tech LEF's, or vias are dropped
        self.assertRegex(text, r"reader's DBU must equal the tech LEF's DATABASE MICRONS, or vias are dropped")
        self.assertIn("write_dbu_corrected_lyt", text)
        # 2. the cell library must be rescaled on copy, or its dimensions are corrupted
        self.assertRegex(text, r"standard-cell GDS library must be rescaled.*?or its dimensions are corrupted")
        self.assertIn("cell_layout.dbu / main_layout.dbu", text)

    def test_help_defers_the_timing_verdict_to_sta(self):
        self.assertRegex(
            prose(self.help), r"[Nn]o timing-closure verdict is made here.*?flow/sta_tmds_encoder\.py"
        )

    def test_help_points_to_the_script_for_the_commands(self):
        # The exact commands live in one place; the help carries the reasons.
        text = prose(self.help)
        self.assertIn("build_tcl", text)
        self.assertIn(".pnr.tcl", text)
        self.assertNotRegex(text, r"(repair_timing|clock_tree_synthesis)\s+-(setup|hold|buf_list)")


class CitationsResolveTest(unittest.TestCase):
    """Every pointer at a docstring section names a heading that exists."""

    @classmethod
    def setUpClass(cls):
        cls.headings = headings(pnr.__doc__)
        cls.code = code_after_docstring(DRIVER.read_text())

    def resolves(self, cited: str) -> bool:
        # A citation may quote a heading's opening words, or elide its middle
        # with "..." the way the record template does.
        parts = [re.escape(part.strip()) for part in cited.split("...")]
        pattern = "^" + ".*".join(parts)
        return any(re.search(pattern, heading) for heading in self.headings)

    def cited_sections(self, text: str) -> list[str]:
        return [
            name
            for run in re.findall(CITATION, " ".join(text.split()))
            for name in re.findall(r'"([^"]+)"', run)
        ]

    def test_record_template_citations_resolve(self):
        record = pnr.render_record(
            RID, WHEN, PDK, {}, False, "0123456789", Path(f"flow/tmds_encoder/reports/{RID}.gds_merge.log")
        )
        cited = self.cited_sections(record)
        self.assertGreaterEqual(len(cited), 3, cited)
        for name in cited:
            self.assertTrue(self.resolves(name), f"record template cites {name!r}; headings: {self.headings}")

    def test_committed_record_citations_resolve(self):
        # Records are append-only evidence: a citation that stops resolving
        # cannot be repaired in the record, only by keeping the heading.
        cited = {
            name: path.name
            for path in sorted(RECORDS.glob("*.md"))
            for name in self.cited_sections(path.read_text())
        }
        self.assertGreaterEqual(len(cited), 4, cited)
        for name, record in cited.items():
            if name in SUPERSEDED_CITATIONS:
                continue
            self.assertTrue(self.resolves(name), f"{record} cites {name!r}; headings: {self.headings}")

    def test_in_file_section_pointers_resolve(self):
        # Comments and function docstrings below the module docstring point
        # back at it by section name ("this module's docstring, "X""). The
        # generated Tcl carries such a pointer into every saved `.pnr.tcl`.
        text = " ".join(re.sub(r"(?m)^\s*# ?", "", self.code).split())
        pointers = re.findall(r"docstring(?:'s)?,? \"([^\"]+)\"", text)
        self.assertGreaterEqual(len(pointers), 5, pointers)
        for cited in pointers:
            self.assertTrue(self.resolves(cited), f"a comment cites section {cited!r}; headings: {self.headings}")


class FlowGuideTest(unittest.TestCase):
    """The flow guide sends readers to the script for the recipe and to the
    docstring for the reasons -- not to the docstring for both."""

    #: The guide's two passages about this driver: its entry in the file
    #: list, and how to run it. Each ends where the SDF driver's begins.
    PASSAGES = (
        ("pnr_tmds_encoder.py -- OpenROAD place-and-route driver", "sdf_tmds_encoder.py -- OpenSTA"),
        ("Place-and-route (requires OpenROAD on PATH", "Back-annotated SDF extraction"),
    )

    def test_guide_points_at_the_script_for_the_recipe(self):
        text = prose(GUIDE.read_text())
        for start, end in self.PASSAGES:
            begin = text.index(start)
            passage = text[begin : text.index(end, begin)]
            self.assertNotIn("full recipe", passage)
            self.assertRegex(passage, r"recipe is (that|the) module's build_tcl")
            self.assertIn("tmds_encoder/reports/<record-id>.pnr.tcl", passage)
            self.assertRegex(passage, r"docstring\b.{0,90}?reason behind each decision")


class StatedOnceTest(unittest.TestCase):
    """A measurement lives beside the constant it sized, and nowhere else."""

    def test_each_measurement_is_stated_once_beside_its_constant(self):
        source = DRIVER.read_text()
        code = code_after_docstring(source)
        for figure, constant in MEASUREMENTS:
            self.assertNotIn(figure, pnr.__doc__, f"{figure} ns is restated in the help")
            self.assertEqual(source.count(figure), 1, f"{figure} ns should be stated exactly once")
            self.assertIn(figure, comment_above(code, constant), f"{figure} ns is not in the comment above {constant}")


class StaleStatementTest(unittest.TestCase):
    """The three statements issue #939 found false stay corrected."""

    def test_no_driver_describes_the_placement_estimate_as_unconfigured(self):
        # `build_tcl` emits `set_wire_rc`, so no present-tense statement may
        # say none is configured.
        self.assertRegex(pnr.build_tcl(*(Path("/nonexistent") / n for n in "abcde")), r"(?m)^set_wire_rc -signal ")
        for path in sorted(FLOW.glob("*.py")):
            text = prose(path.read_text())
            self.assertNotRegex(text, r"no set_wire_rc(/set_layer_rc)? is configured", path.name)
            self.assertNotRegex(text, r"estimate is effectively zero-wire-load", path.name)

    def test_import_comments_name_only_helpers_the_driver_uses(self):
        for name in SYNTH_IMPORTERS:
            source = (FLOW / name).read_text()
            match = re.search(r"(?m)^import synth_tmds_encoder as synth\b.*?\(reuses ([^)]+)\)", source)
            self.assertIsNotNone(match, f"{name}: no '(reuses ...)' comment on the synth import")
            for helper in re.split(r"[,/]\s*", match.group(1)):
                self.assertRegex(
                    source, rf"\bsynth\.{re.escape(helper.strip())}\b", f"{name} says it reuses synth.{helper}"
                )

    def test_no_driver_claims_helpers_only_the_record_writer_calls(self):
        # `_git` and `working_tree_dirty` are called by `write_flow_record`
        # inside the synthesis driver; no other driver calls or reuses them.
        for path in sorted(FLOW.glob("*.py")):
            if path.name == "synth_tmds_encoder.py":
                continue
            source = path.read_text()
            self.assertNotRegex(source, r"\b_git\b", path.name)
            self.assertNotIn("working_tree_dirty", source, path.name)

    def test_the_unread_def2stream_constant_is_gone(self):
        # Spelled in two halves so this file does not itself keep the name alive.
        name = "ORFS_" + "DEF2STREAM"
        self.assertFalse(hasattr(pnr, name))
        for path in sorted(FLOW.glob("*.py")):
            self.assertNotIn(name, path.read_text(), path.name)


if __name__ == "__main__":
    unittest.main()
