"""The rules a ``klt sim`` request reads from a testbench: its one analysis
line and its ``measure`` map as ordered ``klt sim`` measurements with their limits.

One implementation for every request builder -- the batch record leg
(:mod:`.batch`), the whole-grid signoff envelopes (:mod:`.klt_envelope`) and
``sim/pex/gen_requests.py`` -- kept below both builders so that neither has to
import the other to reach it (issue #1501).
"""

from __future__ import annotations

import functools
import re

from .runner import _is_raw_meas_expr
from .testbench import POINT_CHECKS, Testbench, configured_limits, has_line_break


class BatchError(RuntimeError):
    """The grid cannot be expressed or assembled as a batch run."""


class EnvelopeError(BatchError):
    """The bench cannot be expressed as a whole-grid ``klt sim`` request."""


def _parse_analysis(tb: Testbench, analyses: tuple[str, ...]) -> tuple[str, str]:
    """Split one analysis list into the ``(kind, args)`` of a ``klt sim``
    request, refusing every length but exactly one line.

    The one parser for both the swept request builder and the grid
    preflight (issue #504), so the ``--dry-run`` preview and the submission
    read the ``analyses`` / ``analyses_by_rate`` lines through the same rule.
    """
    if len(analyses) != 1:
        raise BatchError(
            f"{tb.name}: the batch backend supports exactly one analysis per "
            f"request (klt sim contract); this testbench declares {len(analyses)}"
        )
    parts = analyses[0].split(None, 1)
    return parts[0].lower(), parts[1] if len(parts) > 1 else ""


def analysis_of(tb, rate: float | None = None) -> tuple[str, str]:
    """``(kind, args)`` of the bench's single analysis line for the rate.

    The selected list is validated and split by the batch backend's one
    parser (:func:`_parse_analysis`), exactly as the batch record leg's
    requests and the PEX generator's are (issue #805), so the accepted
    analysis syntax is kept in one place. The selection stays the
    envelope's own: the rate's line when a rate is given, else the default
    list -- falling back to a bare ``tran`` for a measurement-only fixture
    object or an empty list, which the batch parser would refuse. Any other
    length is refused as the :class:`EnvelopeError` callers catch.
    """
    analyses = (
        tb.analyses_for_rate(rate) if rate is not None
        else getattr(tb, "analyses", ()) or ("tran",)
    )
    try:
        return _parse_analysis(tb, analyses)
    except BatchError as exc:
        raise EnvelopeError(
            f"{tb.name}: an envelope request carries exactly one analysis; this "
            f"testbench declares {len(analyses)}"
        ) from exc


#: One ``probe`` or ``name`` match. The ``probe`` branch is a SPICE probe
#: call -- ``v(node)``, ``i(src)``, ``vdb(a,b)`` ... -- whose arguments are
#: circuit node / source names, never measurement references: a node that
#: happens to be called ``m_sense`` is not the ``sense`` measurement. It is
#: matched first so its arguments are consumed untouched.
_REF_OR_PROBE_RE = re.compile(
    r"(?P<probe>(?<![\w.])(?:v|i)(?:m|p|r|i|db|ph)?\s*\([^()]*\))"
    r"|(?-i:\bm_(?P<name>[A-Za-z_][A-Za-z0-9_]*)\b)",
    re.IGNORECASE,
)


def measurement_refs(expr: str) -> set[str]:
    """Harness measurement names an expression references via ``m_<name>``."""
    if "m_" not in expr:
        return set()
    return {m["name"] for m in _REF_OR_PROBE_RE.finditer(expr) if m["name"]}


def translate_measurements(
    tb,
    *,
    node_rewrites: tuple[tuple[str, str], ...] = (),
    kind: str | None = None,
) -> list[dict]:
    """The bench's ``measure`` map as an ordered ``klt sim`` measurements list.

    Three forms, in emission order (order is load-bearing):

    1. Raw ``TRIG ... TARG ...`` entries become verbatim top-level
       ``.meas <kind> <name> <expr>`` cards (``spice`` form).
    2. An expression whose ``m_`` references are ALL raw-card results (the
       row-4 ``dj_ui_*`` and row-5 ``trise_ui_*`` formulas over
       ``spa_*``/``spb_*``/``trise_*``/``ui_ref``) cannot be a control-block
       ``expr`` -- a later expression cannot read a ``.meas`` card's result
       under either spelling -- so it is emitted as a FOLLOWING
       ``.meas <kind> <name> PARAM='<formula>'`` card, which does read
       earlier card results by bare name. Both behaviours are the
       fixture-verified patterns recorded on klayout-tools#371.
    3. Everything else (vector expressions, and expressions over OTHER
       expression results -- the row-6 ``height_*`` -> ``eyeh_max_*``/
       ``eyemask_margin_*`` chain) becomes an ``expr`` entry; ``klt sim``
       evaluates ``expr`` entries in declared order inside one control
       block, so a dependency-respecting order (topological, stable) lets
       each formula reference its inputs by name.

    Malformed shapes fail at generation time instead of emitting an entry
    that evaluates against an unknown vector at run time: an unknown ``m_``
    reference, a dependency cycle, an expression left in ``expr`` form
    whose dependencies reach a ``.meas`` card result -- raw or PARAM form
    (readable in neither form) -- and an un-rewritten node reference,
    asserted over every emitted form.

    Measurement names and dependency structure are preserved from the bench
    manifest; nothing is renamed except the ``m_`` prefix removal. Shared
    with ``sim/pex/gen_requests.py``, which passes its wrapper node
    rewrites.

    ``kind`` is the analysis kind every ``.meas`` card is emitted for.
    Omitted, it is the bench's own default analysis (:func:`analysis_of`),
    as the PEX caller wants. The batch record leg and the signoff envelope
    (``klt_envelope.build_request``, issue #1720) have already selected
    the kind their request runs -- a per-rate override may differ from the
    default -- and pass that, so the cards and the request's ``analysis``
    cannot disagree. All three reach this through
    :func:`request_measurements`.
    """
    if kind is None:
        kind, _args = analysis_of(tb)

    # The caller's node rewrites, compiled once per translation: the one
    # ordered set both substitution (rewrite) and the residual
    # assertion at the end read. Each pattern matches ``old`` as a complete
    # SPICE node name -- case-insensitive (SPICE node names are), and not
    # embedded in a longer hierarchical name -- so ``xvhi.tail`` matches
    # ``XVHI.TAIL`` but not ``xxvhi.tail`` (a separate instance's probe) or
    # ``xvhi.tail2``.
    patterns = tuple(
        (re.compile(rf"(?<![\w.]){re.escape(old)}(?![\w.])", re.IGNORECASE), old, new)
        for old, new in node_rewrites
    )

    def rewrite(expr: str) -> tuple[str, set[str]]:
        """Apply node rewrites in order, then strip the harness prefix.

        Both PARAM cards and control-block expressions read earlier results
        by bare name. Collect those names as we substitute them.
        """
        mapped = expr
        for pattern, _old, new in patterns:
            mapped = pattern.sub(new, mapped)

        deps: set[str] = set()

        def bare_name(match: re.Match[str]) -> str:
            name = match["name"]
            if name is None:
                return match[0]  # Keep the whole probe, including any m_ nodes.
            deps.add(name)
            return name

        rewritten = _REF_OR_PROBE_RE.sub(bare_name, mapped) if "m_" in mapped else mapped
        # A PEX rewrite can introduce or hide an m_ reference. Dependencies
        # always come from the original formula.
        if mapped != expr:
            deps = measurement_refs(expr)
        return rewritten, deps

    entries: list[dict] = []
    raw_names: set[str] = set()
    for name, expr in tb.measure.items():
        if _is_raw_meas_expr(expr):
            entries.append({"name": name, "spice": f".meas {kind} {name} {expr}"})
            raw_names.add(name)

    # Only control-block expressions enter this map, in declared order.
    # Once PARAM selection is done we only iterate the dependencies, so
    # keep a compact tuple beside each rewritten formula until emission.
    pending: dict[str, tuple[str, tuple[str, ...]]] = {}
    for name, expr in tb.measure.items():
        if name in raw_names:
            continue
        rewritten, deps = rewrite(expr)
        unknown = [dep for dep in deps if dep not in tb.measure]
        if unknown:
            raise EnvelopeError(
                f"{tb.name}: measurement {name!r} references unknown "
                f"measurement(s) {sorted(unknown)}"
            )
        if deps and deps <= raw_names:
            entries.append({"name": name, "spice": f".meas {kind} {name} PARAM='{rewritten}'"})
        else:
            pending[name] = rewritten, tuple(deps)

    # All references are known, so a dependency outside pending is a raw or
    # PARAM card result. A control-block expression cannot read either.
    for name, (_rewritten, refs) in pending.items():
        unreadable = sorted(dep for dep in refs if dep not in pending)
        if unreadable:
            raise EnvelopeError(
                f"{tb.name}: measurement {name!r} depends on {unreadable} "
                "(.meas card results, raw or PARAM form), which a "
                "control-block expression cannot read (klayout-tools#371 fixture "
                "finding) -- the dependency cannot be expressed in either "
                "klt sim form"
            )

    # Topological order over the pending expressions, stable: declared order
    # wherever it already satisfies the dependencies. The two checks above
    # leave every pending reference pointing at another pending name. An
    # expression is ready as soon as none of its dependencies remain in
    # the map, including those emitted earlier in the same round.
    while pending:
        names = list(pending)
        for name in names:
            rewritten, refs = pending[name]
            if pending.keys().isdisjoint(refs):
                entries.append({"name": name, "expr": rewritten})
                del pending[name]
        if len(pending) == len(names):
            raise EnvelopeError(
                f"{tb.name}: cyclic measurement dependencies among {names}"
            )

    # A node rewrite must hold for every emitted form that can carry a node
    # reference, not only expr entries: raw cards are emitted verbatim, so a
    # card probing a rewritten-away node fails HERE instead of dying on an
    # unknown node at run time, and a residual in a rewritten (PARAM or
    # expr) entry means the rewrite table did not cover it.
    for entry in entries if patterns else ():
        text = entry["spice"] if "spice" in entry else entry["expr"]
        for pattern, old, _new in patterns:
            if pattern.search(text):
                raise EnvelopeError(
                    f"{tb.name}: node rewrite for {old!r} incomplete in "
                    f"{entry['name']!r}"
                )
    return entries


def limits_of(check: dict) -> dict | None:
    """The per-corner ``limits`` of one harness ``checks`` entry -- its
    ``min``/``max`` only. The grid-level ``max_spread_pct``/``min_spread_pct``
    keys compare corners with each other and have no per-corner meaning, so
    ``klt sim`` cannot grade them (``grid_problems`` re-applies them to the
    collected report). ``None`` when the entry carries neither bound."""
    return configured_limits(check, POINT_CHECKS) or None


def tag_measurements(
    entries: list[dict], tb: Testbench, spec_rows: dict[str, str] | None = None
) -> list[dict]:
    """``entries`` with each measurement's harness ``limits`` and ``spec_row``.

    ``tb.checks`` supplies ``limits`` (see :func:`limits_of`); ``spec_rows``
    maps a measurement name to the spec row it grades and is emitted as the
    measurement's ``spec_row``, from which ``klt signoff`` derives which
    rows a passing envelope covers. A check or a row tag naming no translated
    measurement, and a row tag naming an unchecked measurement (a tag
    without ``limits`` grades nothing), are refused here: each would
    silently drop a row from the envelope's coverage.
    """
    spec_rows = spec_rows or {}
    known = {entry["name"] for entry in entries}
    # Every check name is validated before any check is projected: a
    # malformed (non-mapping) check must not mask an unknown name.
    for name in tb.checks:
        if name not in known:
            raise EnvelopeError(f"{tb.name}: check {name!r} names no measurement")

    @functools.cache
    def bounds_of(name: str) -> dict | None:
        check = tb.checks.get(name)
        return limits_of(check) if check else None

    for name in spec_rows:
        if name not in known:
            raise EnvelopeError(
                f"{tb.name}: spec row tag names no measurement: {name!r}"
            )
        if bounds_of(name) is None:
            raise EnvelopeError(
                f"{tb.name}: spec row tag on unchecked measurement {name!r} "
                "(a tag without limits grades nothing)"
            )
    out = []
    for entry in entries:
        tagged = dict(entry)
        limits = bounds_of(entry["name"])
        if limits is not None:
            tagged["limits"] = limits
        if entry["name"] in spec_rows:
            tagged["spec_row"] = spec_rows[entry["name"]]
        out.append(tagged)
    return out


#: The name ``klt sim`` accepts for an ``expr`` measurement. It is emitted
#: as an ngspice vector name (``let <name> = ...``) and read back from the
#: log under it, so no dots and no leading digit.
_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _check_shape(tb, name: str, expr: str) -> None:
    """Refuse a measurement ``klt sim`` cannot take as an ``expr`` entry: a
    name that is not an ngspice vector name, or an expression holding a line
    feed or a carriage return, either of which would split its one ``let``
    line into a second control command."""
    if not _NAME_RE.fullmatch(name):
        raise EnvelopeError(
            f"{tb.name}: measurement name {name!r} is not a valid klt sim name"
        )
    if has_line_break(expr):
        raise EnvelopeError(f"{tb.name}: measurement {name!r}: expression must be one line")


def request_measurements(
    tb: Testbench,
    kind: str | None = None,
    *,
    node_rewrites: tuple[tuple[str, str], ...] = (),
    spec_rows: dict[str, str] | None = None,
    check_cards: bool = True,
) -> list[dict]:
    """``tb``'s ``measure`` map as the graded ``measurements`` of a ``klt
    sim`` request: translated (:func:`translate_measurements`, for ``kind``
    and through ``node_rewrites``), held to the name and one-line rules
    (:func:`_check_shape`), then tagged with each entry's ``limits`` and
    ``spec_rows`` (:func:`tag_measurements`).

    The one measurements step of every request builder (issue #1960), so a
    name or an expression ``klt sim`` would refuse at submission is refused
    here, before a request is written or submitted. The PEX generator and
    the item 5 envelope writer used to call the translator and the tagger
    themselves and wrote such a request.

    With ``check_cards=True`` (the batch default), check every ``measure``
    entry before translation, including raw cards and ``PARAM`` formulas.
    Recheck emitted ``expr`` entries only when node rewrites could introduce
    a line break. The envelope and PEX writers pass ``False`` to check only
    emitted ``expr`` entries because the pinned ``klt sim`` (0.10.0) accepts
    continued raw cards and digit-leading ``.meas`` names.

    Every refusal -- these and the translator's and tagger's own -- is an
    :class:`EnvelopeError`, the :class:`BatchError` the batch leg catches.
    """
    if check_cards:
        for name, expr in tb.measure.items():
            _check_shape(tb, name, expr)
    entries = translate_measurements(tb, node_rewrites=node_rewrites, kind=kind)
    # Without node rewrites, translation preserves names and only strips
    # m_ prefixes from references. The captured identifier cannot add CR or LF.
    if not check_cards or node_rewrites:
        for entry in entries:
            if "expr" in entry:
                _check_shape(tb, entry["name"], entry["expr"])
    if not tb.checks and not spec_rows:
        # Translation already produced fresh entries for this request.
        return entries
    return tag_measurements(entries, tb, spec_rows)
