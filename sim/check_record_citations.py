#!/usr/bin/env python3
"""Characterization-report coverage checker for gf180-tmds-tx (issue #142).

    python3 sim/check_record_citations.py
    python3 sim/check_record_citations.py --list

Stdlib only, no PDK, no ngspice, no virtualenv -- so it runs in the same
PDK-free CI job as the rest of ``.github/scripts/lint.sh`` (step 7/7).

Why this exists
---------------
``measurements/characterization.md`` opens by describing itself as *"the
single aggregated, current summary of what this block's recorded evidence
actually substantiates"* -- *"one artifact, citing every evidence record
against the specific spec row it verifies"*. That is the T1 evidence
ladder's "characterization report" item, and the whole value of the artifact
is that a reader can trust it to be complete: a spec row absent from it is
supposed to mean *no evidence exists*, not *nobody updated the rollup*.

Issue #142 is what happens when that promise is kept by convention alone.
``sim/cml-driver-mismatch/records/20260815-044555-9e8a33a.md`` -- the Monte
Carlo device-mismatch record, T1 checklist item 6, landed 2026-08-15 by
issue #23 -- was never added to the rollup. Worse, the rollup's own
"what is not yet covered" section went on asserting, for ten days and
across five subsequent revisions of the file, that *"no record in sim/ today
carries a Statistical convention field with a seed, sample count, and a
deterministic negative control"* and that issue #23 *"has not landed as of
this document"*. Both statements were false the day they were written. The
report did not merely omit the evidence; it affirmatively denied it existed,
and every subsequent revision read past it.

Nothing could have caught that, because "the rollup cites every record" was
a sentence in a document rather than a check. So it is enforced here
instead: **a tracked evidence record that the characterization report does
not cite fails the build.**

This is the same move the neighbouring lint steps already make -- step 4
(generated DUT freshness), step 5 (evidence-record schema + append-only) and
step 6 (LVS negative-control verdicts) each exist because a documented rule
drifted silently at least once.

What is checked
---------------
1. **Coverage.** Every tracked ``sim/<slug>/records/<record-id>.md`` appears
   somewhere in ``measurements/characterization.md``. Tracked-only, matching
   ``collect()`` in ``.github/scripts/lint.sh``, so an untracked scratch
   record never gates the build.
2. **No dangling citations.** Every ``sim/<slug>/records/<record-id>.md``
   path the report cites resolves to a record in that same tracked
   inventory whose file is also on disk. A record is append-only
   (``sim/README.md``) so it should never vanish, but a typo in a
   hand-written citation is silent otherwise -- the link renders, and only
   a reader who clicks it finds out. A file on disk that Git does not track
   is just as silent and does not survive a checkout: a report committed
   while the record it cites was never staged passes on the author's
   machine alone (issue #1983).

In both directions a citation is the record's whole path.
``<record>.md.bak``, ``<record>.md~`` and ``<record>.md/notes`` name other
files, so a record the report mentions only that way is reported as uncited
(issue #2124).

What is deliberately NOT checked
--------------------------------
- **Whether the citation is in the right place, or says the right thing.**
  This is a presence check. It cannot tell a record cited against the spec
  row it substantiates from one name-dropped in a footnote, and it makes no
  attempt to. Judging whether the rollup characterizes a record *correctly*
  is a reviewer's job; noticing that the rollup forgot a record entirely is
  not, and that is the half automated here.
- **`flow/` and `verification/` records.** The digital partition's evidence
  trail uses its own conventions (``flow/README.md``,
  ``verification/README.md``) and is indexed by §2 of the report in prose
  rather than by per-record path. Extending this check to cover it would
  need that convention pinned down first; asserting a path format that
  ``flow/`` does not promise would be a false invariant.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

sys.path.insert(0, str(REPO_ROOT / "scripts"))
from git_tracked import tracked_files  # noqa: E402

# The aggregated rollup this check enforces the completeness of.
REPORT = Path("measurements/characterization.md")

# Records live at sim/<slug>/records/<record-id>.md (sim/README.md). The
# ``:(glob)`` magic makes each ``*`` stop at a directory separator. In a
# plain pathspec ``*`` spans one, so ``sim/*/records/*.md`` also selected
# ``sim/<bench>/notes/records/<note>.md`` -- a tracked reference note, not a
# record. CITATION_RE below accepts only the flat shape, so such a file
# could never be cited and the check could never pass; the format lint's
# inventory (``EVIDENCE_PATH_RE``) is flat too. Use the Git index so an
# untracked record from a local experiment does not gate the build.
RECORD_GLOB = ":(glob)sim/*/records/*.md"

# The same shape, as it appears inside the report: as a Markdown link target
# (``../sim/...``), inside inline code, or in running prose. A path component
# stops at ``/``, at whitespace and at the punctuation those forms wrap a path
# in, so a link's trailing ``)``, a code span's backtick, a table's ``|`` or
# an HTML tag's ``<`` is not swallowed into the path. ``*`` is excluded so
# that prose naming the *glob* -- ``sim/*/records/*.md``, which this file's
# own docstring and the report both do -- is not mistaken for a citation of a
# literal file named ``*.md``.
_DELIMITERS = r"""\s`'"()\[\]*<>|"""
_PART = rf"[^/{_DELIMITERS}]+"

# Legal inside a filename, but directly after ``.md`` read as what follows a
# path: an anchor, a query string, a ``:line`` suffix or sentence punctuation
# (the last three are an ellipsis, an en dash and an em dash).
_TRAILERS = "#?,:;!…–—"

# The filename has to end where ``.md`` does. Without this the match stopped
# at the ``.md`` inside ``<record>.md.bak`` and the inventory lookup then saw
# a valid record, so a link to a backup that was never committed counted as
# that record's citation (issue #2124). A sentence's closing full stops are
# allowed for; any other continuation makes it a different, longer path.
_END = rf"(?=\.*(?:[{_DELIMITERS}{_TRAILERS}]|\Z))"

# The filename is matched lazily so that it ends at the first such boundary:
# an anchor or query that itself ends in ``.md`` is not part of the path.
CITATION_RE = re.compile(rf"sim/{_PART}/records/{_PART}?\.md{_END}")


def cited_records(report_text: str) -> set[str]:
    """Every ``sim/<slug>/records/<id>.md`` path the report mentions.

    Matched as plain text rather than by parsing Markdown links: the report
    cites records as links (``../sim/...``), as inline code, and in running
    prose, and a citation is a citation in all three forms. In each the path
    has to end at the record's ``.md``; a longer path that merely starts with
    a record's does not cite it.
    """
    return set(CITATION_RE.findall(report_text))


def check(repo_root: Path) -> tuple[list[str], list[str], list[str]]:
    """Return (records, uncited, dangling)."""
    report_path = repo_root / REPORT
    if not report_path.is_file():
        raise FileNotFoundError(f"{REPORT} not found under {repo_root}")
    report_text = report_path.read_text(encoding="utf-8")

    records = tracked_files(repo_root, RECORD_GLOB)
    cited = cited_records(report_text)

    uncited = [r for r in records if r not in cited]
    # Resolve citations against the inventory coverage uses, not the working
    # tree: an untracked file satisfies a link only on this machine. Disk is
    # still consulted because a locally deleted record stays in the index.
    present = (r for r in records if (repo_root / r).is_file())
    return records, uncited, sorted(cited.difference(present))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Check that measurements/characterization.md cites every tracked "
            "sim/*/records/*.md evidence record."
        )
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help="print every record and whether the report cites it",
    )
    args = parser.parse_args(argv)

    records, uncited, dangling = check(REPO_ROOT)

    if args.list and records:
        width = max(len(r) for r in records)
        missing = set(uncited)
        for record in records:
            verdict = "MISSING" if record in missing else "cited"
            print(f"{record:<{width}}  {verdict}")
        print()

    if uncited or dangling:
        for record in uncited:
            print(f"  not cited by {REPORT}: {record}")
        for path in dangling:
            print(
                f"  {REPORT} cites a record that is untracked or missing "
                f"on disk: {path}"
            )
        print(
            f"FAIL: {len(uncited)} uncited record(s), {len(dangling)} dangling "
            f"citation(s) across {len(records)} tracked record(s)"
        )
        print(
            f"  {REPORT} is this block's single aggregated characterization "
            "report; add the record above to it (or, if the record is not "
            "evidence for any spec row, say so there explicitly)."
        )
        return 1

    if not records:
        print("no tracked evidence records under sim/*/records/")
        return 0

    print(
        f"PASS: {REPORT} cites all {len(records)} tracked evidence record(s)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
