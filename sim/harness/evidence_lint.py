#!/usr/bin/env python3
"""Format checker for the append-only evidence records under ``sim/``.

``sim/README.md`` is the authoritative convention for evidence records; this
module is its enforcement. It is deliberately independent of the code that
*writes* records (``sim/harness/report.py``) -- a checker that shared the
producer's rendering helpers could not notice the producer drifting away from
the ratified format.

    python3 sim/check_records.py                     # check the whole repo
    python3 sim/check_records.py --require-append-only

Run as step 5 of ``.github/scripts/lint.sh`` (so both ``npm run lint`` and the
CI ``lint`` job execute it). Stdlib only, no venv, matching the harness rule.

What is checked, per ``sim/<slug>/records/<record-id>.md``:

- the nine required fields from ``sim/README.md`` are present and non-empty;
- the filename is a well-formed ``<YYYYMMDD>-<HHMMSS>-<short-sha>`` and the
  **Record ID** field repeats it exactly;
- ``netlist-snapshots/<record-id>.spice`` and ``corners/<record-id>/`` exist,
  the latter holding at least one log;
- every ``corners/<record-id>/<corner-id>.log`` name parses under the
  corner-id grammar documented in ``sim/README.md``;
- a record whose per-corner logs carry a bit-rate token (a transient/eye
  measurement run against one of spec/tmds-tx.md §1's two operating points)
  has non-empty **Operating point** and **Transient settings** fields, and
  the rate(s) declared in **Operating point** match every log's rate token
  exactly -- this is what makes a record covering only the 480p fallback
  unable to pass while its **Operating point** field claims the 720p60
  target row (see ``_check_operating_point``);
- a **Supersedes** value that is not a "(none)" form names a record that
  exists in the same experiment directory;
- a record that is the *current head* of its supersession chain (nothing
  else in the experiment names it in a **Supersedes** field) carries at
  least as many ``corners/<record-id>/*.log`` files as the predecessor its
  own **Supersedes** field names -- a head record with fewer raw logs than
  the evidence it supersedes is not hand-checkable on its own terms, even
  though the directory itself is non-empty. A record that has since been
  superseded by a later head is not re-checked against this rule: once a
  fresh head exists, that is where a reader is directed for current,
  self-supporting evidence, and evidence is append-only (a defect in an
  already-committed, already-superseded record is fixed by minting a new
  head, not by editing the old one);
- nothing under ``records/``, ``netlist-snapshots/`` or ``corners/``, and no
  ``manifests/artifacts/*.manifest.json``, has been modified or deleted
  relative to the merge base -- evidence is append-only;
- a record that cites a stored-evidence manifest (``manifests/artifacts/
  <slug>-<record-id>.manifest.json`` in **Links**) needs no committed logs:
  the corner-id grammar, the rate cross-check and the log-count rule run over
  distinct paths in the manifest (``sim/<slug>/corners/<record-id>/<corner-id>.log``).
  A checkout must list a nonempty regular file in the index. Outside git,
  the file must be present on disk. An unlisted manifest or one reached
  through a symlink is never opened and contributes no logs. Repeated
  paths and committed files under ``corners/<record-id>/`` alongside such a
  manifest are errors. Records without a manifest keep the rules above.

Inside a git checkout a failed ``git ls-files`` ends the run with an error
before any record is read. Only a tree with neither ``.git`` nor an explicit
``GIT_DIR`` is walked instead.

What is deliberately *not* checked: the prose inside a field beyond the
mechanical checks listed above (a record is a human/agent-written argument,
not a form), and files under ``corners/<id>/`` that are not ``*.log`` (the
layout in ``sim/README.md`` names the logs; it does not forbid a future
sidecar artefact, and a checker that guessed here would block legitimate
evidence).

Ported from `2AMLogic/gf180-bandgap` (sim/harness/evidence_lint.py). The
corner-id grammar gains an optional trailing ``<rate>`` field (this repo's
transient/bit-rate axis, see ``sim/harness/corners.py``'s module docstring)
and the two-field cross-check in ``_check_operating_point``; nothing else
changes.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import importlib.util
import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from . import REPO_ROOT

# Loaded by file path, not by putting scripts/ on sys.path: this module is
# imported as a library (the flow/ drivers reach it), and a path entry added
# here would change which modules the importer resolves afterwards.
_git_tracked_spec = importlib.util.spec_from_file_location(
    "_git_tracked", REPO_ROOT / "scripts" / "git_tracked.py"
)
_git_tracked = importlib.util.module_from_spec(_git_tracked_spec)
_git_tracked_spec.loader.exec_module(_git_tracked)
tracked_files = _git_tracked.tracked_files
through_symlink = _git_tracked.through_symlink

# Layout constants -- the one definition of the sim/ evidence layout (the
# layout diagram in sim/README.md documents it). sim/harness/report.py and
# sim/harness/evidence_store.py write into these directories and import
# these names rather than repeating them, so the writer cannot emit a path
# this checker skips or rejects.
RECORDS_DIR = "records"
SNAPSHOT_DIR = "netlist-snapshots"
CORNERS_DIR = "corners"

RECORD_SUFFIX = ".md"
SNAPSHOT_SUFFIX = ".spice"
LOG_SUFFIX = ".log"

#: The nine fields of the summary record format, in ``sim/README.md`` order.
#: **Operating point** / **Transient settings** are a conditionally-required
#: tenth/eleventh field (only for a rate-bearing record) and are therefore
#: checked separately by ``_check_operating_point``, not listed here.
REQUIRED_FIELDS: tuple[str, ...] = (
    "Record ID",
    "Claim",
    "Netlist provenance",
    "Corner matrix run",
    "Statistical convention",
    "Result",
    "Links",
    "Timestamp / author",
    "Supersedes",
)

#: ``<YYYYMMDD>-<HHMMSS>-<short-git-sha>``, ungrouped and unanchored.
_RECORD_ID_PATTERN = r"\d{8}-\d{6}-[0-9a-f]{7,40}"
#: A whole string of that shape (a record filename, a CLI argument).
RECORD_ID_RE = re.compile(rf"^{_RECORD_ID_PATTERN}$")
#: The same shape, found inside free text (used to read a Supersedes value).
RECORD_ID_IN_TEXT_RE = re.compile(_RECORD_ID_PATTERN)

#: A top-level record field: ``- **Name**: value``. Nested bullets (two-space
#: indented) are continuation of the field above, not new fields.
FIELD_RE = re.compile(r"^- \*\*(?P<name>[^*]+?)\*\*:(?P<value>.*)$")

#: Values that mean "this record supersedes nothing".
_NO_SUPERSESSION_RE = re.compile(r"^\(?\s*(none|n/?a)\b", re.IGNORECASE)

# --- corner-id grammar (sim/README.md) --------------------------------------
#
# `<process>_<temp>c_<supply>[_<rate>]`, split on the *last two or three*
# underscores so the process field may itself carry a device-family prefix
# (`bjt_ff`, `res_typical`). The process vocabulary is deliberately open:
# gf180mcu names a model section per device family, so a device-level
# testbench selects `typical` / `bjt_ff` / `res_ss` rather than one of the
# harness's five MOS corner names.
_PROCESS_TOKEN_RE = re.compile(r"[a-z][a-z0-9]*")
#: Signed junction temperature in degrees C: `-40c`, `27c`, `125c`.
_TEMP_RE = re.compile(r"-?\d+(?:\.\d+)?c")
#: `2.97v`, or `nwell2p97v` when the swept rail needs naming (`p` stands in
#: for the decimal point so the field stays a single underscore-free token).
_SUPPLY_RE = re.compile(r"(?P<node>[a-z]+)?(?P<volts>\d+(?:[.p]\d+)?)v")
#: A testbench with no supply rail to sweep (device testbenches drive the DUT
#: from an ideal source). The record's Corner matrix run field must say why.
NO_SUPPLY = "nosupply"
#: The optional trailing bit-rate field this repo adds to the grammar --
#: `742p5mbps`, `270mbps` (`p` stands in for the decimal point, same
#: convention as `<supply>`). See `sim/harness/corners.py`'s
#: `_format_rate_token` and the module docstring above.
_RATE_RE = re.compile(r"\d+(?:p\d+)?mbps")
#: `742.5 Mbps` / `270Mbps` inside a free-text **Operating point** value --
#: used to cross-check the declared rate(s) against the per-corner logs'
#: rate tokens. See `_check_operating_point`.
_OPERATING_POINT_RATE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*Mbps", re.IGNORECASE)

#: Stored-evidence manifests (``manifests/artifacts/``): the committed half of
#: a record whose raw logs live in the artifact store, not in git. A record
#: cites its manifest in **Links**; the name is ``<slug>-<record-id>``.
MANIFEST_DIR = "manifests/artifacts"
MANIFEST_SUFFIX = ".manifest.json"
MANIFEST_PATH_RE = re.compile(
    rf"^{re.escape(MANIFEST_DIR)}/[^/]+{re.escape(MANIFEST_SUFFIX)}$"
)
#: The same flat directory as a glob, for the two evidence listings.
MANIFEST_GLOB = f"{MANIFEST_DIR}/*{MANIFEST_SUFFIX}"
_CITED_MANIFEST_RE = re.compile(rf"{re.escape(MANIFEST_DIR)}/[^\s`'\")]+")


def manifest_rel_path(slug: str, record_id: str) -> str:
    """Repo-relative stored-evidence manifest path for one record."""
    return f"{MANIFEST_DIR}/{slug}-{record_id}{MANIFEST_SUFFIX}"


def stored_log_prefix(slug: str, record_id: str) -> str:
    """Repo-relative corner-log prefix shared by committed and stored evidence."""
    return f"sim/{slug}/{CORNERS_DIR}/{record_id}/"

#: Regex source for the leading ``sim/<slug>/<evidence-dir>/`` of every
#: evidence path, carrying the ``slug`` and ``kind`` groups. The one prefix
#: both evidence-path patterns are built from: :data:`EVIDENCE_PATH_RE` here
#: appends ``(?P<rest>.+)`` because the checks validate the path *below* the
#: directory, and ``sim/harness/report.py``'s provenance pattern appends
#: nothing because ``git status --porcelain`` reports an entirely untracked
#: directory as that bare prefix (trailing slash, no filename).
EVIDENCE_DIR_PREFIX = r"sim/(?P<slug>[^/]+)/(?P<kind>%s)/" % "|".join(
    re.escape(d) for d in (RECORDS_DIR, SNAPSHOT_DIR, CORNERS_DIR)
)

#: ``sim/<slug>/<evidence-dir>/<rest>``. ``rest`` runs to the true end of the
#: path, newlines included: ``$`` would stop short of a trailing one and file
#: two different paths under one record-id.
EVIDENCE_PATH_RE = re.compile(
    rf"^{EVIDENCE_DIR_PREFIX}(?P<rest>.+)\Z", re.DOTALL
)


@dataclass(frozen=True)
class Problem:
    """One failure, reported as ``<path>: <message>``."""

    path: str
    message: str

    def __str__(self) -> str:
        return f"{self.path}: {self.message}" if self.path else self.message


@dataclass(frozen=True)
class RecordField:
    """One ``- **Name**: value`` field: its name, the record line it starts
    on, and its normalized value.

    ``value`` is the inline text plus every indented continuation line up to
    the next top-level line -- so multi-line fields (Corner matrix run,
    Result, Links) are read whole -- each line stripped and joined with
    newlines, the blank ones dropped. ``parse_fields`` assembles it once,
    from the block ``field_blocks`` found, so the required-field checks and
    the semantic checks (Record ID, Supersedes, Links) read stored text
    rather than rebuilding the same value per access.
    """

    name: str
    line: int
    value: str


@dataclass
class Experiment:
    """The evidence tree of one ``sim/<slug>/`` experiment directory.

    ``manifests`` is not this experiment's alone: ``manifests/artifacts/`` is
    one flat directory, so ``collect_experiments`` gives every experiment the
    same set, holding each stored-evidence manifest path in the inventory.
    """

    slug: str
    records: dict = field(default_factory=dict)      # record-id -> repo path
    snapshots: dict = field(default_factory=dict)    # record-id -> repo path
    corner_files: dict = field(default_factory=dict)  # record-id -> [basename]
    strays: list = field(default_factory=list)       # [Problem]
    manifests: set = field(default_factory=set)      # {repo path}, shared


@dataclass
class ParsedManifest:
    """One cited stored-evidence manifest as the lint parsed it, once per pass.

    The record that cites the manifest reports ``problems`` in its own
    ``_check_record``, which also counts ``logs`` into the record's
    :class:`CheckedRecord` -- for the citing record's own checks and, when
    it has no committed logs, for the head that supersedes it -- and then
    lets this go with everything else the checks read.
    """

    logs: list = field(default_factory=list)       # [<corner-id>.log]
    problems: list = field(default_factory=list)   # [Problem]


@dataclass
class CheckedRecord:
    """What the lint keeps of one ``records/<record-id>.md`` once validated.

    ``_check_record`` reads a record and runs every check that needs that
    record alone -- its filename, fields, **Supersedes** value, the manifest
    it cites and its own corner logs -- and returns this in place of what
    those checks read: the diagnostics in check order, the first valid
    predecessor its **Supersedes** value names (``None`` for a missing field,
    blank value or explicit no-predecessor marker, a value naming nothing
    valid, or an unreadable record), and the two log counts the chain-head
    comparison in ``_check_records`` reads. The fields and log names are
    released with the call, so no results table outlives its own record's
    validation.

    The two counts can differ. ``own_log_count`` is the logs this record's
    corner-id and rate checks ran over: a record citing a stored-evidence
    manifest counts the manifest's distinct entry names, any other record its
    committed ``<corner-id>.log`` files. ``head_log_count`` is what a head
    superseding this record is counted against: its committed logs when it
    has any -- classified from the directory listing whether or not the
    Markdown read -- otherwise the manifest's entry names, otherwise nothing.
    """

    problems: list = field(default_factory=list)  # [Problem], in check order
    predecessor: str | None = None                # first valid **Supersedes** id
    own_log_count: int = 0                        # logs behind its own checks
    head_log_count: int = 0                       # logs a head superseding it is held to


# --- parsing ----------------------------------------------------------------


def field_blocks(text: str) -> tuple[dict[str, tuple[int, list[str]]], list[str]]:
    """Find the block of lines each top-level field of a record body owns.

    Returns ``(blocks, duplicate_names)``. ``blocks`` maps a field's name to
    ``(line, lines)``: the record line its ``- **Name**:`` header is on, and
    the block's lines, each stripped -- the header's inline text first, then
    every line up to the next top-level line. A blank line keeps its place as
    ``""``, so a reader that needs the block's layout still has it (a
    Markdown table ends at a blank line). A name that repeats keeps its first
    occurrence -- the repeat's own lines never reach it, and belong to no
    block -- and is reported in ``duplicate_names``.

    This is the one definition of where a field starts and ends.
    ``parse_fields`` builds the lint's values from it and
    ``sim/compare_records.py`` reads a record's measurements from it, so
    text outside a field -- a free-text note after the record, say -- is
    outside that field for both readers.
    """
    blocks: dict[str, tuple[int, list[str]]] = {}
    duplicates: list[str] = []
    block: list[str] | None = None  # the open field's lines; None outside a field

    for number, line in enumerate(text.splitlines(), start=1):
        match = FIELD_RE.match(line)
        if match:
            name = match.group("name").strip()
            if name in blocks:
                duplicates.append(name)
                block = None
                continue
            block = []
            blocks[name] = (number, block)
            line = match.group("value")
        elif block is None:
            continue
        elif line and not line[0].isspace():
            block = None  # a heading, rule, or paragraph ends the field block
            continue
        block.append(line.strip())
    return blocks, duplicates


def parse_fields(text: str) -> tuple[dict, list[str]]:
    """Split a record body into its top-level fields.

    Returns ``(fields, duplicate_names)``. A field's value is its inline text
    plus every indented line up to the next top-level line, so multi-line
    fields (Corner matrix run, Result, Links) are read whole; it is
    assembled here, once, from the block ``field_blocks`` found for it. A
    name that repeats keeps its first occurrence's value and line -- the
    repeat's own lines never reach it -- and is reported in
    ``duplicate_names``.
    """
    blocks, duplicates = field_blocks(text)
    fields = {
        name: RecordField(name, number, "\n".join(filter(None, lines)))
        for name, (number, lines) in blocks.items()
    }
    return fields, duplicates


def validate_record_id(record_id: str) -> str | None:
    """``None`` if ``record_id`` is well formed, else why it is not."""
    if not RECORD_ID_RE.match(record_id):
        return (
            f"{record_id!r} is not a <YYYYMMDD>-<HHMMSS>-<short-git-sha> record id"
        )
    date, time, _sha = record_id.split("-")
    try:
        _dt.datetime.strptime(date + time, "%Y%m%d%H%M%S")
    except ValueError:
        return f"{record_id!r} carries an impossible date/time"
    return None


def decode_rate_token(token: str) -> float:
    """``742p5mbps`` -> ``742.5``, ``270mbps`` -> ``270.0``."""
    return float(token[: -len("mbps")].replace("p", "."))


@lru_cache(maxsize=1024)
def _parse_corner_id(corner_id: str) -> tuple[str | None, str | None]:
    """``(diagnostic, rate_token)`` for ``corner_id``, split into fields once.

    The corner-id grammar is documented in ``sim/README.md``. On success,
    the diagnostic is ``None`` and the rate token is the optional trailing
    ``<rate>`` field. On failure, return the diagnostic and ``None``.

    The id is split on its underscores a single time. Its last field is
    taken as the rate only when the three mandatory fields remain without
    it *and* it matches ``<rate>``; any other last field stays in place to
    fail a field check, in grammar order -- so a malformed trailing field
    never hides behind an accepted rate, and a three-field id's last field
    is its supply however much it looks like a rate. ``_check_record``
    consumes both halves of the one result per log name: the diagnostic for
    the grammar check, the rate for the Operating point cross-check.
    """
    parts = corner_id.split("_")
    rate_token = parts.pop() if len(parts) >= 4 and _RATE_RE.fullmatch(parts[-1]) else None
    if len(parts) < 3:
        return (
            f"{corner_id!r} does not parse as <process>_<temp>c_<supply>[_<rate>] "
            "(see the corner-id grammar in sim/README.md)"
        ), None
    process, temp, supply = parts[:-2], parts[-2], parts[-1]
    if not all(_PROCESS_TOKEN_RE.fullmatch(token) for token in process):
        return (
            f"{corner_id!r}: process field {'_'.join(process)!r} is not one or more "
            "lowercase alphanumeric tokens (tt, ss, bjt_ff, res_typical, ...)"
        ), None
    if not _TEMP_RE.fullmatch(temp):
        return (
            f"{corner_id!r}: temperature field {temp!r} is not a signed number "
            "followed by 'c' (-40c, 27c, 125c)"
        ), None
    if supply != NO_SUPPLY and not _SUPPLY_RE.fullmatch(supply):
        return (
            f"{corner_id!r}: supply field {supply!r} is neither <volts>v / "
            f"<node><volts>v (2.97v, nwell2p97v) nor the literal {NO_SUPPLY!r}"
        ), None
    return None, rate_token


# --- collection -------------------------------------------------------------


def collect_experiments(paths) -> dict:
    """Group repo-relative paths into per-experiment evidence trees.

    Paths are grouped in the order given; ``check_experiments`` orders what
    it reports, so the inventory as a whole is never sorted here. The
    stored-evidence manifests among them collect into one set every
    experiment shares, so a manifest counts wherever it falls in the order.
    """
    experiments: dict = {}
    manifests: set = set()
    for path in paths:
        match = EVIDENCE_PATH_RE.match(path)
        if not match:
            if MANIFEST_PATH_RE.match(path):
                manifests.add(path)
            continue
        slug = match.group("slug")
        experiment = experiments.get(slug)
        if experiment is None:
            experiment = experiments[slug] = Experiment(slug, manifests=manifests)
        kind, rest = match.group("kind"), match.group("rest")
        if kind == RECORDS_DIR:
            if "/" in rest:
                experiment.strays.append(
                    Problem(path, f"{RECORDS_DIR}/ holds one flat <record-id>.md per run")
                )
            elif rest.endswith(RECORD_SUFFIX):
                experiment.records[rest[: -len(RECORD_SUFFIX)]] = path
        elif kind == SNAPSHOT_DIR:
            if "/" in rest:
                experiment.strays.append(
                    Problem(
                        path,
                        f"{SNAPSHOT_DIR}/ holds one flat <record-id>{SNAPSHOT_SUFFIX} per run",
                    )
                )
            elif rest.endswith(SNAPSHOT_SUFFIX):
                experiment.snapshots[rest[: -len(SNAPSHOT_SUFFIX)]] = path
        else:
            parts = rest.split("/")
            if len(parts) != 2:
                experiment.strays.append(
                    Problem(
                        path,
                        f"{CORNERS_DIR}/ holds one <record-id>/ directory of logs per run",
                    )
                )
            else:
                experiment.corner_files.setdefault(parts[0], []).append(parts[1])
    return experiments


class EvidenceListingError(RuntimeError):
    """Git could not list the evidence of a tree that is a git checkout."""


def _in_git_checkout(root: Path) -> bool:
    """Whether Git has an explicit directory or can discover a ``.git`` entry.

    Check the environment and filesystem directly. A missing Git binary,
    a refused directory owner or a damaged repository can make both
    ``ls-files`` and ``rev-parse`` fail.
    """
    if "GIT_DIR" in os.environ:
        return True
    root = root.resolve()
    return any(os.path.lexists(d / ".git") for d in (root, *root.parents))


def list_evidence_paths(root: Path) -> tuple[list, str]:
    """Repo-relative evidence paths, plus a one-word description of the source.

    Everything under ``sim/`` plus the flat ``manifests/artifacts/`` manifests
    the records there cite. Tracked files only (``git ls-files``, same
    exclusions as ``collect()`` in ``.github/scripts/lint.sh``). Only manifests
    need index metadata, since a name alone can be a link or a placeholder.
    If either listing fails in a checkout, raise ``EvidenceListingError``.
    The files on disk there may be untracked.

    Falls back to a filesystem walk outside a git checkout, whose paths come
    in traversal order: ``check_experiments`` and the CLI listing order what
    they print, so the walk is not sorted here.
    """
    try:
        paths = tracked_files(root, "sim", ":!:.loom/**", ":!:.claude/**")
        paths.extend(tracked_files(root, f":(glob){MANIFEST_GLOB}", require_content=True))
        return paths, "tracked files"
    except (OSError, subprocess.CalledProcessError) as exc:
        if _in_git_checkout(root):
            stderr = os.fsdecode(getattr(exc, "stderr", None) or b"").strip()
            raise EvidenceListingError(
                f"cannot list tracked files under {root}: {stderr or exc}"
            ) from exc

    paths = [
        str(p.relative_to(root)).replace(os.sep, "/")
        for walk in ((root / "sim").rglob("*"), root.glob(MANIFEST_GLOB))
        for p in walk
        if p.is_file()
    ]
    return paths, "filesystem walk (not a git checkout)"


# --- record checks ----------------------------------------------------------


def _check_supersedes(
    checked: CheckedRecord, record_id: str, experiment: Experiment, fields: dict
) -> None:
    """Resolve **Supersedes** into ``checked``, the record's own result.

    Every reference gets its diagnostic, appended in reference order, and the
    first valid one becomes ``checked.predecessor``; the scan carries on past
    it, so a later bad reference -- a repeated missing id included -- is
    still reported. A missing or blank field is left to the required-field
    check and an explicit no-predecessor marker names nothing: none of the
    three scans the value or touches ``checked``.
    """
    supersedes = fields.get("Supersedes")
    if supersedes is None or not supersedes.value:
        return
    if _NO_SUPERSESSION_RE.match(supersedes.value):
        return

    path = experiment.records[record_id]
    problems = checked.problems
    references = RECORD_ID_IN_TEXT_RE.findall(supersedes.value)
    if not references:
        problems.append(
            Problem(
                path,
                "**Supersedes** names no <record-id>; say '(none)' when this "
                "record supersedes nothing",
            )
        )
    for other in references:
        if other == record_id:
            problems.append(Problem(path, "**Supersedes** points at this record itself"))
        elif other not in experiment.records:
            problems.append(
                Problem(
                    path,
                    f"**Supersedes** names {other}, which has no record at "
                    f"sim/{experiment.slug}/{RECORDS_DIR}/{other}{RECORD_SUFFIX}",
                )
            )
        elif checked.predecessor is None:
            checked.predecessor = other


def _check_operating_point(
    path: str, fields: dict, rate_tokens: set[str]
) -> list:
    """**Operating point** / **Transient settings** for a rate-bearing record.

    ``rate_tokens`` is the set of trailing ``<rate>`` tokens actually found on
    this record's ``corners/<record-id>/*.log`` names (empty for a DC/
    op-point record, which skips this check entirely -- the two fields do not
    exist in that case, same as the un-adapted source harness's records).
    """
    if not rate_tokens:
        return []
    problems: list = []
    op_field = fields.get("Operating point")
    if op_field is None or not op_field.value:
        problems.append(
            Problem(
                path,
                "corner logs carry a rate (Mbps/lane) token but the record has no "
                "non-empty **Operating point** field declaring which spec row "
                "(target 742.5 Mbps/720p60 or fallback 270 Mbps/480p, "
                "spec/tmds-tx.md §1) this record substantiates",
            )
        )
    else:
        declared = {
            round(float(m), 6) for m in _OPERATING_POINT_RATE_RE.findall(op_field.value)
        }
        if not declared:
            problems.append(
                Problem(
                    path,
                    f"**Operating point** value {op_field.value!r} names no numeric "
                    "Mbps/lane rate",
                )
            )
        else:
            observed = {round(decode_rate_token(t), 6) for t in rate_tokens}
            if observed != declared:
                problems.append(
                    Problem(
                        path,
                        f"**Operating point** declares {sorted(declared)} Mbps/lane but "
                        f"corner logs carry rate(s) {sorted(observed)} Mbps/lane -- a "
                        "record covering only the fallback rate cannot claim the target "
                        "row (or vice versa); every rate actually run must be declared "
                        "and every declared rate must actually have been run",
                    )
                )
    ts_field = fields.get("Transient settings")
    if ts_field is None or not ts_field.value:
        problems.append(
            Problem(
                path,
                "corner logs carry a rate (Mbps/lane) token (a transient/eye "
                "measurement run) but the record has no non-empty **Transient "
                "settings** field (max timestep, .tran step/stop, "
                "reltol/abstol/vntol -- see sim/README.md)",
            )
        )
    return problems


def _cited_manifest(fields: dict) -> str | None:
    """The ``manifests/artifacts/...`` path a record's **Links** cites, if any."""
    links = fields.get("Links")
    if links is None:
        return None
    found = _CITED_MANIFEST_RE.search(links.value)
    return found.group(0) if found else None


def _read_manifest(
    root: Path, experiment: Experiment, record_id: str, cited: str
) -> ParsedManifest:
    """Read a cited stored-evidence manifest and validate its log entries.

    Require the manifest in the inventory (``experiment.manifests``) and
    check the path on disk before opening it. Even a regular index entry
    can have been replaced by a symlink in the working tree.

    Entry names must be ``sim/<slug>/corners/<record-id>/<corner-id>.log`` --
    the path the logs would have had on disk -- so the corner-id grammar and
    the Operating point cross-check apply to them unchanged. Each path
    contributes one log in first-seen order, even if an entry repeats.
    """
    parsed = ParsedManifest()
    slug = experiment.slug
    expected = manifest_rel_path(slug, record_id)
    if cited != expected:
        parsed.problems.append(Problem(cited, f"record must cite {expected}"))
    prefix = stored_log_prefix(slug, record_id)
    logs_by_path: dict[str, str] = {}
    entry_problems = []
    try:
        if cited not in experiment.manifests:
            raise ValueError(
                "not a listed evidence file -- stage a nonempty regular file "
                "with the record (no symlinks or git add -N placeholders)"
            )
        path = root / cited
        if through_symlink(path, root):
            raise ValueError("manifest path goes through a symlink")
        manifest = json.loads(path.read_text(encoding="utf-8"))
        for entry in manifest["entries"]:
            name = entry["name"]
            if (
                not isinstance(name, str)
                or not name.startswith(prefix)
                or "/" in name[len(prefix):]
            ):
                entry_problems.append(
                    Problem(cited, f"entry name {name!r} is not {prefix}<corner-id>{LOG_SUFFIX}")
                )
            elif not name.endswith(LOG_SUFFIX):
                entry_problems.append(
                    Problem(cited, f"entry name {name!r} is not a {LOG_SUFFIX} file")
                )
            elif name in logs_by_path:
                entry_problems.append(Problem(cited, f"duplicate entry name {name!r}"))
            else:
                logs_by_path[name] = name[len(prefix):]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parsed.problems.append(Problem(cited, f"unreadable stored-evidence manifest: {exc}"))
        return parsed
    parsed.problems += entry_problems
    parsed.logs = list(logs_by_path.values())
    if not parsed.logs:
        parsed.problems.append(Problem(cited, f"manifest names no {prefix}<corner-id>{LOG_SUFFIX} entry"))
    return parsed


def _check_record(root: Path, experiment: Experiment, record_id: str) -> CheckedRecord:
    """Read and validate one ``records/<record-id>.md`` and its siblings.

    Every check that needs this record alone runs here: the Markdown is
    read once, its fields parsed once, the committed corner files
    classified once and the cited manifest parsed once. The classification
    comes before the read because the listing is the directory's: a
    predecessor is counted by it whatever became of its Markdown. Nothing of
    what the checks read leaves the call -- the result is the record's
    :class:`CheckedRecord`. The one check that needs another record, the
    chain-head log count, waits in ``_check_records`` until every record is
    validated, so it is not among ``problems``.
    """
    path = experiment.records[record_id]
    checked = CheckedRecord()
    problems = checked.problems

    reason = validate_record_id(record_id)
    if reason:
        problems.append(Problem(path, f"filename: {reason}"))

    names = experiment.corner_files.get(record_id, [])
    committed_logs = [name for name in names if name.endswith(LOG_SUFFIX)]
    checked.head_log_count = len(committed_logs)
    try:
        text = (root / path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        problems.append(Problem(path, f"unreadable: {exc}"))
        return checked

    fields, duplicates = parse_fields(text)
    for name in duplicates:
        problems.append(Problem(path, f"field **{name}** appears more than once"))
    for name in REQUIRED_FIELDS:
        found = fields.get(name)
        if found is None:
            problems.append(
                Problem(path, f"missing required field **{name}** (see sim/README.md)")
            )
        elif not found.value:
            problems.append(
                Problem(path, f"required field **{name}** is empty (line {found.line})")
            )

    declared = fields.get("Record ID")
    if declared is not None and declared.value and declared.value != record_id:
        problems.append(
            Problem(
                path,
                f"**Record ID** is {declared.value!r} but the filename says {record_id!r}",
            )
        )

    _check_supersedes(checked, record_id, experiment, fields)

    if record_id not in experiment.snapshots:
        problems.append(
            Problem(
                path,
                f"no frozen netlist at sim/{experiment.slug}/{SNAPSHOT_DIR}/"
                f"{record_id}{SNAPSHOT_SUFFIX}",
            )
        )

    corner_dir = stored_log_prefix(experiment.slug, record_id)
    cited = _cited_manifest(fields)
    if cited is not None:
        # Stored-evidence form: bytes live in the artifact store; the corner-id
        # and rate checks below run over the manifest's entry names instead.
        manifest = _read_manifest(root, experiment, record_id, cited)
        if names:
            problems.append(
                Problem(
                    path,
                    f"cites {cited} but {corner_dir} also holds committed files -- "
                    "stored evidence must not be committed alongside its manifest",
                )
            )
        logs, problem_path = manifest.logs, cited
        problems += manifest.problems
    else:
        logs = committed_logs
        if not names:
            problems.append(Problem(path, f"no raw per-corner logs at {corner_dir}"))
        elif not logs:
            problems.append(
                Problem(path, f"{corner_dir} holds no <corner-id>{LOG_SUFFIX} file")
            )
        problem_path = corner_dir
    rate_tokens: set[str] = set()
    malformed: list[tuple[str, str]] = []
    for name in logs:
        corner_id = name[: -len(LOG_SUFFIX)]
        reason, rate_token = _parse_corner_id(corner_id)
        if reason:
            malformed.append((name, reason))
            continue
        if rate_token is not None:
            rate_tokens.add(rate_token)
    for name, reason in sorted(malformed):
        problems.append(Problem(problem_path + ("" if cited is not None else name), reason))
    problems += _check_operating_point(path, fields, rate_tokens)

    checked.own_log_count = len(logs)
    if not committed_logs:
        checked.head_log_count = checked.own_log_count
    return checked


def _head_log_deficit(
    experiment: Experiment,
    record_id: str,
    record: CheckedRecord,
    predecessor_id: str,
    predecessor: CheckedRecord,
) -> list:
    """The chain-head log-count problem for head ``record_id``, if it has one.

    A head record with fewer logs than the evidence it supersedes is not
    hand-checkable on its own terms. The head is counted by the logs its own
    checks ran over and the predecessor by what a head takes from it; see
    :class:`CheckedRecord` for both counts.
    """
    if record.own_log_count >= predecessor.head_log_count:
        return []
    return [
        Problem(
            experiment.records[record_id],
            f"{stored_log_prefix(experiment.slug, record_id)} holds "
            f"{record.own_log_count} log(s), fewer than its "
            f"Supersedes predecessor {predecessor_id} "
            f"({predecessor.head_log_count} log(s)) -- the current head "
            "of a supersession chain must carry at least as many "
            "raw per-corner logs as the record it supersedes, so it "
            "stays hand-checkable on its own (sim/README.md); mint "
            "a fresh record with the missing logs rather than "
            "editing this one (evidence is append-only)",
        )
    ]


def _check_records(root: Path, experiment: Experiment) -> list:
    """Every problem with one experiment's records, in record-id order.

    Each record is read and validated on its own, in id order, and only its
    :class:`CheckedRecord` is kept (``_check_record``) -- a record-id to
    summary mapping -- so the fields and log names the checks read are
    released as soon as the record is validated. The predecessors named
    along the way collect into the superseded set during the same pass: a
    record in it is no longer the head of its chain, and the log-count rule
    does not re-litigate it.

    That rule needs the predecessor's log count, which may belong to a record
    validated after the head -- a head's id need not sort after its
    predecessor's -- so it waits until every record is validated. Each
    record's diagnostics are then emitted in order, the deficit of a head,
    when it has one, immediately after its own checks.
    """
    checked: dict = {}
    superseded: set[str] = set()
    for record_id in sorted(experiment.records):
        checked[record_id] = _check_record(root, experiment, record_id)
        predecessor_id = checked[record_id].predecessor
        if predecessor_id is not None:
            superseded.add(predecessor_id)
    problems: list = []
    for record_id, record in checked.items():
        problems += record.problems
        predecessor_id = record.predecessor
        if predecessor_id is not None and record_id not in superseded:
            problems += _head_log_deficit(
                experiment, record_id, record, predecessor_id, checked[predecessor_id]
            )
    return problems


def check_experiments(root: Path, experiments: dict) -> list:
    """Every problem across every experiment, in a stable order."""
    problems: list = []
    for slug in sorted(experiments):
        experiment = experiments[slug]
        problems += sorted(experiment.strays, key=lambda stray: stray.path)
        problems += _check_records(root, experiment)
        # Orphans: evidence with no record is evidence nobody can cite.
        for record_id in sorted(experiment.snapshots.keys() - experiment.records.keys()):
            problems.append(
                Problem(
                    experiment.snapshots[record_id],
                    f"orphan: no summary record at sim/{slug}/{RECORDS_DIR}/"
                    f"{record_id}{RECORD_SUFFIX}",
                )
            )
        for record_id in sorted(experiment.corner_files.keys() - experiment.records.keys()):
            problems.append(
                Problem(
                    stored_log_prefix(slug, record_id),
                    f"orphan: no summary record at sim/{slug}/{RECORDS_DIR}/"
                    f"{record_id}{RECORD_SUFFIX}",
                )
                )
    return problems


# --- append-only check ------------------------------------------------------


def _git(root: Path, *args: str, text: bool = True):
    try:
        return subprocess.run(
            ("git", *args),
            cwd=str(root),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=text,
            check=False,
        )
    except OSError:
        return None


def merge_group_event() -> bool:
    """Whether this run is a merge-queue trial merge (GITHUB_EVENT_NAME)."""
    return os.environ.get("GITHUB_EVENT_NAME", "").strip() == "merge_group"


class MergeGroupBaseError(ValueError):
    """A merge_group event without a usable base commit (issue #355)."""


def default_base_ref() -> str:
    """The ref a PR is diffed against: the PR base branch, else origin/main.

    On a merge_group event ``GITHUB_BASE_REF`` is empty, and ``origin/main``
    at checkout is *not* the base the queue merges onto -- the queue's
    recorded base is ``github.event.merge_group.base_sha``, which ci.yml
    plumbs in as ``$MERGE_GROUP_BASE_SHA``. A missing base raises
    ``MergeGroupBaseError`` there instead of falling back: silently diffing
    against checkout-time ``origin/main`` would verify the wrong base
    (issue #355). A base that does not resolve fails the same way in
    ``main()`` -- on merge_group an append-only SKIP is a failure, never a
    pass.
    """
    if merge_group_event():
        sha = os.environ.get("MERGE_GROUP_BASE_SHA", "").strip()
        if not sha:
            raise MergeGroupBaseError(
                "merge_group event but $MERGE_GROUP_BASE_SHA is empty "
                "(github.event.merge_group.base_sha missing?) -- refusing to "
                "fall back to origin/main"
            )
        return sha
    base = os.environ.get("GITHUB_BASE_REF", "").strip()
    return f"origin/{base}" if base else "origin/main"


def _append_only_skip_reason(root: Path, base_ref: str) -> str:
    """Why ``git merge-base`` could not name a base for ``check_append_only``.

    The probes run in the order that keeps each skip reason's precedence:
    a directory outside git and an unborn HEAD are reported before anything
    is said about ``base_ref``, and unrelated histories only once every ref
    resolves.
    """
    inside = _git(root, "rev-parse", "--is-inside-work-tree")
    if inside is None:
        return "git is not available"
    if inside.returncode != 0:
        return f"{root} is not a git checkout"
    head = _git(root, "rev-parse", "--verify", "--quiet", "HEAD^{commit}")
    if head is None or head.returncode != 0:
        return "no commits to compare (unborn HEAD)"
    resolved = _git(root, "rev-parse", "--verify", "--quiet", f"{base_ref}^{{commit}}")
    if resolved is None or resolved.returncode != 0:
        return (
            f"{base_ref} does not resolve here (shallow clone, or no such remote "
            "branch) -- run `git fetch origin main` for the full check"
        )
    return f"no merge base between HEAD and {base_ref}"


def check_append_only(root: Path, base_ref: str) -> tuple[list, str | None]:
    """Evidence modified or deleted since the merge base with ``base_ref``.

    Returns ``(problems, skip_reason)``; ``skip_reason`` is set when the check
    could not run at all (no git, no such ref, unrelated histories) so the
    caller can decide between SKIP and failing.

    The comparison is merge-base vs the *working tree*, not vs ``base_ref``
    itself: unrelated commits landing on main after this branch's point must
    not read as this branch modifying evidence, and an uncommitted edit to a
    committed record is exactly the mistake this check exists to catch.

    ``git merge-base`` runs first: when it names a base the diff follows at
    once, two Git processes in all. The checkout, HEAD and base-ref probes
    run only when it cannot, to say which skip reason applies (issue #743).
    """
    merge_base = _git(
        root,
        "merge-base",
        "--",
        f"{base_ref}^{{commit}}",
        "HEAD^{commit}",
    )
    if merge_base is None:
        return [], "git is not available"
    if merge_base.returncode != 0:
        return [], _append_only_skip_reason(root, base_ref)
    base_sha = merge_base.stdout.strip()

    # --diff-filter=a drops additions and nothing else: every other status is
    # a change to a committed path, a type change (T: a log replaced by a
    # symlink to another) as much as an M or a D. --no-renames so a rename
    # surfaces as delete+add and its D is kept; git's rename detection would
    # otherwise report only the new path, behind an R status.
    diff = _git(
        root,
        "diff",
        "--name-status",
        "-z",
        "--no-renames",
        "--diff-filter=a",
        base_sha,
        "--",
        "sim",
        MANIFEST_DIR,
        text=False,
    )
    if diff is None or diff.returncode != 0:
        return [], "git diff against the merge base failed"

    problems = []
    # With renames disabled, each -z entry is a status followed by one literal path.
    fields = iter(diff.stdout.split(b"\0"))
    for status, raw_path in zip(fields, fields):
        path = os.fsdecode(raw_path)
        if not (EVIDENCE_PATH_RE.match(path) or MANIFEST_PATH_RE.match(path)):
            continue
        verb = "deleted" if status == b"D" else "modified"
        problems.append(
            Problem(
                path,
                f"{verb} since {base_sha[:7]} -- sim/ evidence "
                "is append-only: mint a new <record-id> and reference the old one "
                "via **Supersedes** (sim/README.md)",
            )
        )
    return problems, None


# --- CLI --------------------------------------------------------------------


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="check_records.py",
        description="Check sim/ evidence records against sim/README.md.",
    )
    parser.add_argument(
        "--root", default=None, help="repo root to check (default: this checkout)"
    )
    parser.add_argument(
        "--base-ref",
        default=None,
        help="ref the append-only check diffs against (default: $GITHUB_BASE_REF, "
        "else origin/main; on merge_group events $MERGE_GROUP_BASE_SHA, which is "
        "required there)",
    )
    parser.add_argument(
        "--require-append-only",
        action="store_true",
        help="fail, instead of skipping, when the append-only check cannot run",
    )
    parser.add_argument(
        "--quiet", action="store_true", help="do not list the records that were checked"
    )
    args = parser.parse_args(argv)

    root = Path(args.root).resolve() if args.root else REPO_ROOT
    try:
        paths, source = list_evidence_paths(root)
    except EvidenceListingError as exc:
        print(f"error: {exc}")
        return 1
    experiments = collect_experiments(paths)
    record_count = sum(len(e.records) for e in experiments.values())
    print(
        f"{record_count} record(s) across {len(experiments)} experiment(s) "
        f"[{source}]"
    )
    if not args.quiet:
        for slug in sorted(experiments):
            for record_id in sorted(experiments[slug].records):
                print(f"  {experiments[slug].records[record_id]}")

    problems = check_experiments(root, experiments)

    try:
        base_ref = args.base_ref or default_base_ref()
    except MergeGroupBaseError as exc:
        problems.append(Problem("", f"append-only base: {exc}"))
    else:
        append_only_problems, skip_reason = check_append_only(root, base_ref)
        if skip_reason is None:
            if not append_only_problems:
                print(f"append-only: clean against the merge base with {base_ref}")
        elif args.require_append_only or merge_group_event():
            problems.append(
                Problem("", f"append-only check could not run: {skip_reason}")
            )
        else:
            print(f"SKIP: append-only check -- {skip_reason}")
        problems += append_only_problems

    for problem in problems:
        print(problem)
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
