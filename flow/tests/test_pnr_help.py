#!/usr/bin/env python3
"""Tests for flow/pnr_tmds_encoder.py's command help and its citations (issue #939).

Stdlib ``unittest``, no PDK, no ``klt``, no ``openroad`` -- run by
``python3 -m unittest discover -s flow/tests`` locally and by CI's PDK-free
``test`` job. ``--help`` is exercised the way a user sees it, as a subprocess
with no PDK resolvable (argparse exits before ``find_pdk`` is consulted).
``render_record`` is a pure string renderer, exercised with a stub PDK;
``main()`` and every OpenROAD-touching helper are never called.

The module docstring is the parser description, so it is also the ``--help``
text. ``--help`` must show the invocation and both flags, and the docstring
must keep every heading other files cite and every section name the record
template, the committed records and the driver's own comments point at.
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


def code_after_docstring(source: str) -> str:
    """The driver's source with its module docstring removed."""
    return source.split('"""', 2)[2]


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

    def test_help_keeps_every_heading_other_files_cite(self):
        found = headings(self.help)
        for pattern in CITED_HEADINGS:
            matches = [h for h in found if re.search(pattern, h)]
            self.assertEqual(len(matches), 1, f"no single heading matches {pattern!r} in {found}")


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


if __name__ == "__main__":
    unittest.main()
