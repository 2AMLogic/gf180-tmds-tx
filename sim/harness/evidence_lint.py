#!/usr/bin/env python3
"""Format checker for the append-only evidence records under ``sim/``.

``sim/README.md`` is the authoritative convention for evidence records; this
module is its enforcement. It is deliberately independent of the code that
*writes* records (``sim/harness/report.py``) -- a checker that shared the
producer's rendering helpers could not notice the producer drifting away from
the ratified format.

    python3 sim/check_records.py                     # check the whole repo
    python3 sim/check_records.py --require-append-only

Run as step 4 of ``.github/scripts/lint.sh`` (so both ``npm run lint`` and the
CI ``lint`` job execute it). Stdlib only, no venv, matching the harness rule.

What is checked, per ``sim/<slug>/records/<record-id>.md``:

- the nine required fields from ``sim/README.md`` are present and non-empty;
- the filename is a well-formed ``<YYYYMMDD>-<HHMMSS>-<short-sha>`` and the
  **Record ID** field repeats it exactly;
- ``netlist-snapshots/<record-id>.spice`` and ``corners/<record-id>/`` exist,
  the latter holding at least one log;
- every ``corners/<record-id>/<corner-id>.log`` name parses under the
  corner-id grammar documented in ``sim/README.md`` (see ``parse_corner_id``);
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
  the manifest's entry names (``sim/<slug>/corners/<record-id>/<corner-id>.log``)
  instead, and committed files under ``corners/<record-id>/`` alongside such a
  manifest are an error. Records without a manifest keep the rules above.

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
import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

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

#: ``<YYYYMMDD>-<HHMMSS>-<short-git-sha>``.
RECORD_ID_RE = re.compile(r"^(?P<date>\d{8})-(?P<time>\d{6})-(?P<sha>[0-9a-f]{7,40})$")
#: The same shape, found inside free text (used to read a Supersedes value).
RECORD_ID_IN_TEXT_RE = re.compile(r"\d{8}-\d{6}-[0-9a-f]{7,40}")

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
_PROCESS_TOKEN_RE = re.compile(r"^[a-z][a-z0-9]*$")
#: Signed junction temperature in degrees C: `-40c`, `27c`, `125c`.
_TEMP_RE = re.compile(r"^-?\d+(?:\.\d+)?c$")
#: `2.97v`, or `nwell2p97v` when the swept rail needs naming (`p` stands in
#: for the decimal point so the field stays a single underscore-free token).
_SUPPLY_RE = re.compile(r"^(?P<node>[a-z]+)?(?P<volts>\d+(?:[.p]\d+)?)v$")
#: A testbench with no supply rail to sweep (device testbenches drive the DUT
#: from an ideal source). The record's Corner matrix run field must say why.
NO_SUPPLY = "nosupply"
#: The optional trailing bit-rate field this repo adds to the grammar --
#: `742p5mbps`, `270mbps` (`p` stands in for the decimal point, same
#: convention as `<supply>`). See `sim/harness/corners.py`'s
#: `_format_rate_token` and the module docstring above.
_RATE_RE = re.compile(r"^\d+(?:p\d+)?mbps$")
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

#: ``sim/<slug>/<evidence-dir>/<rest>``.
EVIDENCE_PATH_RE = re.compile(rf"^{EVIDENCE_DIR_PREFIX}(?P<rest>.+)$")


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
    when the field's block closes, so the required-field checks and the
    semantic checks (Record ID, Supersedes, Links) read stored text rather
    than rebuilding the same value per access.
    """

    name: str
    line: int
    value: str


@dataclass
class Experiment:
    """The evidence tree of one ``sim/<slug>/`` experiment directory."""

    slug: str
    records: dict = field(default_factory=dict)      # record-id -> repo path
    snapshots: dict = field(default_factory=dict)    # record-id -> repo path
    corner_files: dict = field(default_factory=dict)  # record-id -> [basename]
    strays: list = field(default_factory=list)       # [Problem]


@dataclass
class ParsedManifest:
    """One cited stored-evidence manifest as the lint parsed it, once per pass.

    The record that cites the manifest reports ``problems`` in its own
    ``check_record``; a head superseding that record takes ``logs`` for the
    chain-head count from here instead of parsing the manifest again.
    """

    cited: str
    logs: list = field(default_factory=list)       # [<corner-id>.log]
    problems: list = field(default_factory=list)   # [Problem]


@dataclass
class ParsedSupersession:
    """One record's non-empty **Supersedes** value as the lint read it, once.

    ``references`` lists every record-id the value names, in the order it
    names them. ``predecessor`` is the first of them that names another
    record of the same experiment -- the one both the head scan
    (``_superseded_record_ids``) and ``check_record``'s log-count comparison
    act on -- or ``None`` when none does. ``none`` marks a "(none)" form,
    which names nothing and is not an error. ``_check_supersedes`` validates
    ``references`` whole, so a self-reference or a missing id is still
    reported when a valid predecessor follows it.
    """

    references: list = field(default_factory=list)
    predecessor: str | None = None
    none: bool = False


@dataclass
class ParsedRecord:
    """One ``records/<record-id>.md`` as the lint read it, once per pass.

    Exactly one half is meaningful: a record that read carries ``fields``
    and ``duplicates``; one that did not carries ``error`` and no fields.
    Every check that needs the record -- the supersession scan,
    ``check_record`` and the predecessor-log lookup inside it -- shares
    this one parse, and so does every check that needs what the record's
    fields name: a non-empty **Supersedes** value is read once into
    ``supersession`` (``None`` when the field is missing or blank), and the
    stored-evidence manifest a record cites is parsed with the record into
    ``manifest`` (``None`` when the record cites none).

    ``committed_logs`` is classified once per record too, and whether or
    not the record read: the ``<corner-id>.log`` basenames among the files
    committed under its ``corners/<record-id>/``. The record's own
    corner-id and rate checks and the log-count comparison that reads it as
    a predecessor both take them from here, so the complete listing on
    ``Experiment.corner_files`` -- sidecars included -- is screened by
    suffix once per record, and a predecessor still contributes its
    committed logs when its Markdown does not read.
    """

    fields: dict = field(default_factory=dict)       # field name -> RecordField
    duplicates: list = field(default_factory=list)   # repeated field names
    error: str | None = None                         # why the read failed
    manifest: ParsedManifest | None = None           # the cited manifest, parsed
    supersession: ParsedSupersession | None = None   # the Supersedes value, parsed
    committed_logs: list = field(default_factory=list)  # committed [<corner-id>.log]


# --- parsing ----------------------------------------------------------------


def parse_fields(text: str) -> tuple[dict, list[str]]:
    """Split a record body into its top-level fields.

    Returns ``(fields, duplicate_names)``. A field's value is its inline text
    plus every indented line up to the next top-level line, so multi-line
    fields (Corner matrix run, Result, Links) are read whole; it is
    assembled here, once, when the field's block closes. A name that repeats
    keeps its first occurrence's value and line -- the repeat's own lines
    never reach it -- and is reported in ``duplicate_names``.
    """
    fields: dict = {}
    duplicates: list[str] = []
    # The block being read: its header's name and line, whether the field is
    # its name's first occurrence, and the block's raw lines so far.
    header: tuple[str, int] | None = None
    first = False
    parts: list[str] = []

    def close_block() -> None:
        """Keep the block's field when it is its name's first occurrence."""
        nonlocal header, parts
        if header is not None and first:
            name, number = header
            kept = [stripped for stripped in map(str.strip, parts) if stripped]
            fields[name] = RecordField(name, number, "\n".join(kept))
        header, parts = None, []

    for number, line in enumerate(text.splitlines(), start=1):
        match = FIELD_RE.match(line)
        if match:
            close_block()
            name = match.group("name").strip()
            header, parts = (name, number), [match.group("value")]
            first = name not in fields
            if not first:
                duplicates.append(name)
            continue
        if header is None or not line.strip():
            continue
        if line[:1].isspace():
            parts.append(line)
        else:
            close_block()  # a heading, rule, or paragraph ends the field block
    close_block()
    return fields, duplicates


def validate_record_id(record_id: str) -> str | None:
    """``None`` if ``record_id`` is well formed, else why it is not."""
    match = RECORD_ID_RE.match(record_id)
    if not match:
        return (
            f"{record_id!r} is not a <YYYYMMDD>-<HHMMSS>-<short-git-sha> record id"
        )
    try:
        _dt.datetime.strptime(match.group("date") + match.group("time"), "%Y%m%d%H%M%S")
    except ValueError:
        return f"{record_id!r} carries an impossible date/time"
    return None


def decode_rate_token(token: str) -> float:
    """``742p5mbps`` -> ``742.5``, ``270mbps`` -> ``270.0``."""
    return float(token[: -len("mbps")].replace("p", "."))


@lru_cache(maxsize=1024)
def _parse_corner_id(corner_id: str) -> tuple[str | None, str | None]:
    """``(diagnostic, rate_token)`` for ``corner_id``, split into fields once.

    ``diagnostic`` is ``None`` when ``corner_id`` parses under the grammar
    ``parse_corner_id`` documents, else why it does not; ``rate_token`` is
    the trailing ``<rate>`` field of an id that parses, else ``None``.

    The id is split on its underscores a single time. Its last field is
    taken as the rate only when the three mandatory fields remain without
    it *and* it matches ``<rate>``; any other last field stays in place to
    fail a field check, in grammar order -- so a malformed trailing field
    never hides behind an accepted rate, and a three-field id's last field
    is its supply however much it looks like a rate. ``check_record``
    consumes both halves of the one result per log name: the diagnostic for
    the grammar check, the rate for the Operating point cross-check.
    """
    parts = corner_id.split("_")
    rate_token = parts.pop() if len(parts) >= 4 and _RATE_RE.match(parts[-1]) else None
    if len(parts) < 3:
        return (
            f"{corner_id!r} does not parse as <process>_<temp>c_<supply>[_<rate>] "
            "(see the corner-id grammar in sim/README.md)"
        ), None
    process, temp, supply = parts[:-2], parts[-2], parts[-1]
    if not all(_PROCESS_TOKEN_RE.match(token) for token in process):
        return (
            f"{corner_id!r}: process field {'_'.join(process)!r} is not one or more "
            "lowercase alphanumeric tokens (tt, ss, bjt_ff, res_typical, ...)"
        ), None
    if not _TEMP_RE.match(temp):
        return (
            f"{corner_id!r}: temperature field {temp!r} is not a signed number "
            "followed by 'c' (-40c, 27c, 125c)"
        ), None
    if supply != NO_SUPPLY and not _SUPPLY_RE.match(supply):
        return (
            f"{corner_id!r}: supply field {supply!r} is neither <volts>v / "
            f"<node><volts>v (2.97v, nwell2p97v) nor the literal {NO_SUPPLY!r}"
        ), None
    return None, rate_token


def parse_corner_id(corner_id: str) -> str | None:
    """``None`` if ``corner_id`` parses, else why it does not.

    The grammar is the one documented in ``sim/README.md``::

        <corner-id> ::= <process> "_" <temp> "c" "_" <supply> ("_" <rate>)?
        <process>   ::= token ("_" token)*        # tt, ss, bjt_ff, res_typical
        <temp>      ::= "-"? digits ("." digits)? # -40c, 27c, 125c
        <supply>    ::= "nosupply" | node? volts "v"   # 2.97v, nwell2p97v
        <rate>      ::= digits ("p" digits)? "mbps"    # 742p5mbps, 270mbps

    Splitting on the *last two* (or, with a rate field, three) underscores is
    what lets the process field carry a device-family prefix; neither temp,
    supply, nor rate may contain one.

    This is the diagnostic half of ``_parse_corner_id``, which also returns
    the rate an id carries, for the checks that cross-check it.
    """
    return _parse_corner_id(corner_id)[0]


# --- collection -------------------------------------------------------------


def collect_experiments(paths) -> dict:
    """Group repo-relative paths into per-experiment evidence trees."""
    experiments: dict = {}
    for path in sorted(paths):
        match = EVIDENCE_PATH_RE.match(path)
        if not match:
            continue
        slug = match.group("slug")
        experiment = experiments.get(slug)
        if experiment is None:
            experiment = experiments[slug] = Experiment(slug)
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


def list_evidence_paths(root: Path) -> tuple[list, str]:
    """Repo-relative evidence paths, plus a one-word description of the source.

    Tracked files only (``git ls-files``, same exclusions as ``collect()`` in
    ``.github/scripts/lint.sh``) so generated or ignored artefacts are never
    linted. Falls back to a filesystem walk outside a git checkout.
    """
    completed = _git(
        root,
        "ls-files",
        "-z",
        "--",
        "sim",
        ":!:.loom/**",
        ":!:.claude/**",
    )
    if completed is not None and completed.returncode == 0:
        paths = [p for p in completed.stdout.split("\0") if p]
        return paths, "tracked files"
    sim_dir = root / "sim"
    paths = [
        str(p.relative_to(root)).replace(os.sep, "/")
        for p in sorted(sim_dir.rglob("*"))
        if p.is_file()
    ]
    return paths, "filesystem walk (not a git checkout)"


# --- record checks ----------------------------------------------------------


def _parsed_supersession(
    record_id: str, experiment: Experiment, fields: dict
) -> ParsedSupersession | None:
    """The record's **Supersedes** value, parsed once.

    ``None`` when the field is missing or blank -- the required-field checks
    in ``check_record`` report both. A "(none)" form parses to an empty
    ``ParsedSupersession`` that flags itself ``none``. Any other value is
    scanned for record ids exactly once, here: ``references`` keeps every
    id in the order written, and ``predecessor`` is the first that names
    another record of this experiment. A self-reference, prose with no id
    or a reference to a record outside this experiment leaves ``predecessor``
    ``None`` -- ``_check_supersedes`` reports each; the log-count comparison
    only needs the happy path.
    """
    supersedes = fields.get("Supersedes")
    if supersedes is None or not supersedes.value:
        return None
    if _NO_SUPERSESSION_RE.match(supersedes.value):
        return ParsedSupersession(none=True)
    references = RECORD_ID_IN_TEXT_RE.findall(supersedes.value)
    predecessor = next(
        (
            other
            for other in references
            if other != record_id and other in experiment.records
        ),
        None,
    )
    return ParsedSupersession(references=references, predecessor=predecessor)


def _read_records(root: Path, experiment: Experiment) -> dict:
    """Every record in ``experiment``, each read and parsed exactly once.

    Returns ``record-id -> ParsedRecord``. A record with a non-empty
    **Supersedes** value carries that value's parse too
    (``ParsedRecord.supersession``), and a record citing a stored-evidence
    manifest carries that manifest's parse too (``ParsedRecord.manifest``),
    so neither is read more than once per pass. The ``<corner-id>.log``
    basenames among a record's committed corner files are classified once
    here as well, into ``ParsedRecord.committed_logs``, before the record
    is read: the listing is the directory's, so it holds for a predecessor
    whatever became of its Markdown.

    An unreadable record maps to a ``ParsedRecord`` carrying ``error`` and
    no fields, so each consumer keeps its own policy for that case:
    ``check_record`` reports it and the supersession scan treats it as
    naming nothing, while the predecessor-log lookup still counts the
    committed logs classified here.
    """
    parsed: dict = {}
    for record_id, path in experiment.records.items():
        names = experiment.corner_files.get(record_id, [])
        committed_logs = [name for name in names if name.endswith(LOG_SUFFIX)]
        try:
            text = (root / path).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            parsed[record_id] = ParsedRecord(committed_logs=committed_logs, error=str(exc))
            continue
        fields, duplicates = parse_fields(text)
        parsed[record_id] = ParsedRecord(
            fields=fields,
            duplicates=duplicates,
            committed_logs=committed_logs,
            manifest=_parsed_manifest(root, experiment.slug, record_id, fields),
            supersession=_parsed_supersession(record_id, experiment, fields),
        )
    return parsed


def _superseded_record_ids(records: dict) -> set[str]:
    """Record ids named in some *other* record's **Supersedes** field.

    A record in this set is no longer the head of its supersession chain --
    a later record has already taken over as the current, citable evidence
    for the claim, so the log-count-vs-predecessor check in ``check_record``
    does not re-litigate it (see that check's docstring note on why).
    ``records`` is ``_read_records``' mapping for ``experiment``; the
    predecessor each record resolved there is the id added.
    """
    superseded: set[str] = set()
    for record in records.values():
        supersession = record.supersession
        if supersession is not None and supersession.predecessor is not None:
            superseded.add(supersession.predecessor)
    return superseded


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


def _manifest_log_names(
    root: Path, slug: str, record_id: str, cited: str
) -> tuple[list, list]:
    """``(log basenames, problems)`` from a cited stored-evidence manifest.

    Entry names must be ``sim/<slug>/corners/<record-id>/<corner-id>.log`` --
    the path the logs would have had on disk -- so the corner-id grammar and
    the Operating point cross-check apply to them unchanged.
    """
    problems: list = []
    expected = manifest_rel_path(slug, record_id)
    if cited != expected:
        problems.append(Problem(cited, f"record must cite {expected}"))
    try:
        manifest = json.loads((root / cited).read_text(encoding="utf-8"))
        entries = manifest["entries"]
        names = [entry["name"] for entry in entries]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return [], problems + [Problem(cited, f"unreadable stored-evidence manifest: {exc}")]
    prefix = stored_log_prefix(slug, record_id)
    logs: list = []
    for name in names:
        if not isinstance(name, str) or not name.startswith(prefix) or "/" in name[len(prefix):]:
            problems.append(Problem(cited, f"entry name {name!r} is not {prefix}<corner-id>{LOG_SUFFIX}"))
        elif not name.endswith(LOG_SUFFIX):
            problems.append(Problem(cited, f"entry name {name!r} is not a {LOG_SUFFIX} file"))
        else:
            logs.append(name[len(prefix):])
    if not logs:
        problems.append(Problem(cited, f"manifest names no {prefix}<corner-id>{LOG_SUFFIX} entry"))
    return logs, problems


def _parsed_manifest(
    root: Path, slug: str, record_id: str, fields: dict
) -> ParsedManifest | None:
    """The manifest a record's **Links** cites, parsed; ``None`` if it cites none.

    Entry names are validated here, once, for both consumers: the record's
    own ``check_record`` reports ``problems`` and runs the corner-id and
    rate checks over ``logs``; a head that supersedes the record counts the
    same ``logs``.
    """
    cited = _cited_manifest(fields)
    if cited is None:
        return None
    logs, problems = _manifest_log_names(root, slug, record_id, cited)
    return ParsedManifest(cited=cited, logs=logs, problems=problems)


def _log_names(records: dict, record_id: str) -> list:
    """Log basenames of a record in either form (committed logs or manifest).

    Committed logs are preferred when the record has any; otherwise a record
    citing a stored-evidence manifest contributes the manifest's entry names.
    Both come from what the lint already holds -- the ``records`` mapping
    ``_read_records`` returned, each record's committed log basenames
    classified once into ``ParsedRecord.committed_logs`` and the cited
    manifest's parse included -- so nothing is read or screened here, and
    the parse's diagnostics stay with the citing record's own check.
    """
    record = records.get(record_id)
    if record is None:
        return []
    if record.committed_logs:
        return record.committed_logs
    manifest = record.manifest
    return manifest.logs if manifest is not None else []


def check_record(
    root: Path,
    experiment: Experiment,
    record_id: str,
    records: dict,
    superseded_ids: frozenset = frozenset(),
) -> list:
    """Every problem with one ``records/<record-id>.md`` and its siblings.

    ``records`` is ``_read_records``' mapping for ``experiment``: this
    record's entry supplies its fields, duplicate names, read error and the
    parse of the **Supersedes** value and the manifest it cites, and its
    predecessor's entry supplies the committed or stored logs behind the
    log-count comparison below.
    """
    path = experiment.records[record_id]
    record = records[record_id]
    problems: list = []

    reason = validate_record_id(record_id)
    if reason:
        problems.append(Problem(path, f"filename: {reason}"))

    if record.error is not None:
        return problems + [Problem(path, f"unreadable: {record.error}")]

    fields, duplicates = record.fields, record.duplicates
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

    supersedes = record.supersession
    if supersedes is not None:
        problems += _check_supersedes(path, experiment, record_id, supersedes)

    if record_id not in experiment.snapshots:
        problems.append(
            Problem(
                path,
                f"no frozen netlist at sim/{experiment.slug}/{SNAPSHOT_DIR}/"
                f"{record_id}{SNAPSHOT_SUFFIX}",
            )
        )

    corner_dir = stored_log_prefix(experiment.slug, record_id)
    names = experiment.corner_files.get(record_id, [])
    manifest = record.manifest
    if manifest is not None:
        # Stored-evidence form: bytes live in the artifact store; the corner-id
        # and rate checks below run over the manifest's entry names instead.
        if names:
            problems.append(
                Problem(
                    path,
                    f"cites {manifest.cited} but {corner_dir} also holds committed files -- "
                    "stored evidence must not be committed alongside its manifest",
                )
            )
        logs, problem_path = manifest.logs, manifest.cited
        problems += manifest.problems
    else:
        logs = record.committed_logs
        if not names:
            problems.append(Problem(path, f"no raw per-corner logs at {corner_dir}"))
        elif not logs:
            problems.append(
                Problem(path, f"{corner_dir} holds no <corner-id>{LOG_SUFFIX} file")
            )
        problem_path = corner_dir
    rate_tokens: set[str] = set()
    for name in sorted(logs):
        corner_id = name[: -len(LOG_SUFFIX)]
        reason, rate_token = _parse_corner_id(corner_id)
        if reason:
            problems.append(Problem(problem_path + ("" if manifest is not None else name), reason))
            continue
        if rate_token is not None:
            rate_tokens.add(rate_token)
    problems += _check_operating_point(path, fields, rate_tokens)

    if record_id not in superseded_ids and supersedes is not None:
        predecessor = supersedes.predecessor
        if predecessor is not None:
            predecessor_logs = _log_names(records, predecessor)
            if len(logs) < len(predecessor_logs):
                problems.append(
                    Problem(
                        path,
                        f"{corner_dir} holds {len(logs)} log(s), fewer than its "
                        f"Supersedes predecessor {predecessor} "
                        f"({len(predecessor_logs)} log(s)) -- the current head "
                        "of a supersession chain must carry at least as many "
                        "raw per-corner logs as the record it supersedes, so it "
                        "stays hand-checkable on its own (sim/README.md); mint "
                        "a fresh record with the missing logs rather than "
                        "editing this one (evidence is append-only)",
                    )
                )

    return problems


def _check_supersedes(
    path: str, experiment: Experiment, record_id: str, supersedes: ParsedSupersession
) -> list:
    """Reference diagnostics for one parsed **Supersedes** value.

    Runs over the whole ordered ``references`` list, not just the
    predecessor, so a self-reference or a missing id is reported even when
    a valid predecessor follows it.
    """
    if supersedes.none:
        return []
    if not supersedes.references:
        return [
            Problem(
                path,
                "**Supersedes** names no <record-id>; say '(none)' when this "
                "record supersedes nothing",
            )
        ]
    problems = []
    for other in supersedes.references:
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
    return problems


def check_experiments(root: Path, experiments: dict) -> list:
    """Every problem across every experiment, in a stable order."""
    problems: list = []
    for slug in sorted(experiments):
        experiment = experiments[slug]
        problems += experiment.strays
        records = _read_records(root, experiment)
        superseded_ids = _superseded_record_ids(records)
        for record_id in sorted(experiment.records):
            problems += check_record(root, experiment, record_id, records, superseded_ids)
        # Orphans: evidence with no record is evidence nobody can cite.
        for record_id in sorted(experiment.snapshots):
            if record_id not in experiment.records:
                problems.append(
                    Problem(
                        experiment.snapshots[record_id],
                        f"orphan: no summary record at sim/{slug}/{RECORDS_DIR}/"
                        f"{record_id}{RECORD_SUFFIX}",
                    )
                )
        for record_id in sorted(experiment.corner_files):
            if record_id not in experiment.records:
                problems.append(
                    Problem(
                        stored_log_prefix(slug, record_id),
                        f"orphan: no summary record at sim/{slug}/{RECORDS_DIR}/"
                        f"{record_id}{RECORD_SUFFIX}",
                    )
                )
    return problems


# --- append-only check ------------------------------------------------------


def _git(root: Path, *args: str):
    try:
        return subprocess.run(
            ("git", *args),
            cwd=str(root),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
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

    # --no-renames so a rename surfaces as delete+add and trips the D filter;
    # git's rename detection would otherwise hide it behind an R status.
    diff = _git(
        root,
        "diff",
        "--name-status",
        "--no-renames",
        "--diff-filter=MD",
        base_sha,
        "--",
        "sim",
        MANIFEST_DIR,
    )
    if diff is None or diff.returncode != 0:
        return [], "git diff against the merge base failed"

    verb = {"M": "modified", "D": "deleted"}
    problems = []
    for line in diff.stdout.splitlines():
        status, _, path = line.partition("\t")
        path = path.strip()
        if not path or not (EVIDENCE_PATH_RE.match(path) or MANIFEST_PATH_RE.match(path)):
            continue
        problems.append(
            Problem(
                path,
                f"{verb.get(status[:1], status)} since {base_sha[:7]} -- sim/ evidence "
                "is append-only: mint a new <record-id> and reference the old one "
                "via **Supersedes** (sim/README.md)",
            )
        )
    return problems, None


# --- CLI --------------------------------------------------------------------


def default_root() -> Path:
    return Path(__file__).resolve().parents[2]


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

    root = Path(args.root).resolve() if args.root else default_root()
    paths, source = list_evidence_paths(root)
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
