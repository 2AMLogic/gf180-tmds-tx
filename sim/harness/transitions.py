"""Level-relative 10-90 % transition measurements (issue #827).

A rise/fall time is a statement about an edge's own two levels: the 10 % and
90 % points of the swing the signal actually makes. A fixed pair of
thresholds (``VAL=-0.4`` / ``VAL=0.4``) is those points only for an edge
between -0.5 V and +0.5 V, and a driver's levels move with process, supply,
temperature and load. A manifest therefore declares its graded edges in a
``transitions`` block, and :func:`expand` turns the block into ordinary
``measure`` expressions -- the ``let``-form entries every backend already
evaluates (``runner``'s control block, ``klt sim``'s ``expr``) -- so the
levels, the thresholds derived from them and the crossing times are all
reported measurements of the same run::

    "transitions": {
      "levels":    {"b10": "v(glv10)", "b11": "v(glv11)", "b12": "v(glv12)"},
      "edges":     {"fall": {"window": "v(gfall)", "from": "b10", "to": "b11"},
                    "rise": {"window": "v(grise)", "from": "b11", "to": "b12"}},
      "reference": "v(inref)",
      "signals":   {"c0": "v(vd_c0)", "c2": "v(vd_c2)"}
    }

``levels`` and each edge's ``window`` name **gate** vectors: 0 outside a time
window and 1 inside it, driven in the netlist fragment (a control block
cannot read the rate-dependent ``.param`` a window bound is written in).

A gate, a signal and the reference are each a one-line vector expression,
and each enters every formula below as **one operand** (issue #2112). A
whole ``v(...)`` probe is used exactly as written; anything else --
``v(clkp)-v(clkn)``, ``0.37*v(y)+0.2`` -- is parenthesised first, because
the formulas multiply and compare their inputs and ``v(clkp)-v(clkn)*mask``
masks only ``v(clkn)``. An expression whose parentheses do not balance is a
load error: wrapped, it could close that group early and be two operands
again.

For every signal tag ``X`` the block expands, in this order, to:

``lv_<level>_X``
    The settled level: the signal's time-weighted mean while that level's
    gate is high.
``lvspan_X``
    Level integrity: the widest range the signal covers inside any one of
    its level windows (its maximum minus its minimum there). A level read
    while the signal is still moving is short of the level the edge is
    heading for, which pulls both thresholds in and makes a slow edge read
    faster than it is; this is the amount it was still moving by. Bound it
    in ``checks``.
``v10_<edge>_X`` / ``v90_<edge>_X``
    The thresholds, ``from + 0.1*(to - from)`` and ``from + 0.9*(to - from)``
    over the edge's two levels.
``t10_<edge>_X`` / ``t90_<edge>_X``
    When the signal crosses each threshold inside the edge's window, linearly
    interpolated between the two solver samples that bracket it (what
    ngspice's own ``meas`` does between the same two samples).
``t<edge>_X``
    The transition time, ``t90 - t10`` (``tfall_X``, ``trise_X``).
``xbrk_X``
    Bracket integrity: the largest gap between a crossing's two bracketing
    samples over the tag's crossings, with one second added for a gap that
    is not positive. A valid bracket is two adjacent samples, so the value
    is positive and no larger than the transient's maximum step; a missing
    or re-crossed threshold lands outside that range instead of producing a
    plausible number. Bound it in ``checks``.

``reference`` (optional) adds ``tref_<edge>``, the reference signal's zero
crossing inside each edge window in that edge's direction, and
``xbrk_ref``. The manifest's own ``measure`` entries are evaluated after
these and may read them as ``m_<name>`` (a UI from the two reference
crossings, a transition time normalised by it).

Everything is an expression over saved vectors, so one spelling is valid in
the harness's control block and as a ``klt sim`` ``expr`` (a ``.meas`` card
cannot take a measured threshold: its ``VAL=`` reads a literal or a
``.param``). Comparisons are spelled ``gt``/``lt``/``ge``/``le``/``eq``:
ngspice's control language reads a bare ``<`` or ``>`` as redirection.
"""

from __future__ import annotations

import re

#: The two points of the swing a transition time is measured between.
LOW_FRACTION = 0.1
HIGH_FRACTION = 0.9

#: Edge directions, in expansion order.
EDGES = ("fall", "rise")

_BLOCK_KEYS = {"levels", "edges", "reference", "signals"}
_EDGE_KEYS = {"window", "from", "to"}

#: Added to a bracket gap that is not positive, so an invalid bracket cannot
#: fall inside any bound a transient's step size would pass.
INVALID_GAP_S = 1


def _name_ok(name: object) -> bool:
    return isinstance(name, str) and bool(name) and name.replace("_", "").isalnum()


#: A whole probe of one vector -- ``v(node)``, ``v(a,b)`` -- and nothing else.
_PROBE = re.compile(r"[vV]\([^()]+\)")


def _balanced(expr: str) -> bool:
    depth = 0
    for char in expr:
        depth += (char == "(") - (char == ")")
        if depth < 0:
            return False
    return depth == 0


def _operand(expr: object, field: str, where: str) -> str:
    """``expr``, validated, as a single operand: text that can be multiplied,
    compared or subtracted in a formula and still be taken whole.

    A whole ``v(...)`` probe already is one and is returned exactly as
    written, so a block of probes expands to the same bytes it always has
    (an archived ``klt sim`` request is regenerated from them). Any other
    expression is parenthesised, once, here: the formulas below are written
    over what this returns and never group an input themselves. ``field`` is
    the manifest key the expression was read from, for the error message.
    """
    if not (
        isinstance(expr, str)
        and bool(expr.strip())
        and "\n" not in expr
        and "<" not in expr
        and ">" not in expr
    ):
        raise ValueError(
            f"{where}: 'transitions.{field}' must be a one-line vector "
            "expression with no '<' or '>'"
        )
    if not _balanced(expr):
        raise ValueError(
            f"{where}: 'transitions.{field}' has unbalanced parentheses, so it "
            "cannot be grouped as one operand"
        )
    return expr if _PROBE.fullmatch(expr) else f"({expr})"


def _mask(gate: str) -> str:
    """The gate as an exact 0/1 vector (a solved source node is 1 only to
    rounding, and the masks below are multiplied into sample times)."""
    return f"({gate} gt 0.5)"


def _level(signal: str, gate: str) -> str:
    """The signal's time-weighted mean while the gate is high: the integral
    of the masked signal over the integral of the mask, each read at the
    last sample. A plain mean of the samples would weight the level by where
    the solver happened to step -- it takes a burst of short steps after the
    gate source's own breakpoint, at the least settled end of the window."""
    mask = _mask(gate)
    last = "[length(time)-1]"
    return f"integ({signal}*{mask}){last}/integ({mask}){last}"


def _span(signal: str, gate: str, level: str) -> str:
    """How far the signal ranges while the gate is high: its largest
    excursion above ``level`` minus its largest below. ``level`` is the mean
    over the same window, so it lies between the two and a sample outside
    the mask, which contributes ``0`` to both, is never the one selected."""
    deviation = f"({signal}-{level})*{_mask(gate)}"
    return f"(vecmax({deviation})-vecmin({deviation}))"


def _bracket(signal: str, gate: str, threshold: str, edge: str) -> tuple[str, str]:
    """``(last sample time before, first sample time at/after)`` the
    signal's crossing of ``threshold`` inside the gate's window. Before a
    falling crossing the signal is above the threshold, before a rising one
    below it. A sample outside the mask contributes ``0`` to the maximum and
    ``time + 1`` to the minimum, so neither is selected while one inside
    exists."""
    before, after = ("gt", "le") if edge == "fall" else ("lt", "ge")
    mask = _mask(gate)
    return (
        f"vecmax(time*{mask}*({signal} {before} {threshold}))",
        f"vecmin(time+(1-{mask}*({signal} {after} {threshold})))",
    )


def _sample_at(signal: str, when: str) -> str:
    """The signal's sample at the saved time ``when``: every other sample is
    masked to zero, so the maximum and the minimum are that sample and 0 in
    one order or the other, whatever its sign."""
    pick = f"{signal}*(time eq {when})"
    return f"(vecmax({pick})+vecmin({pick}))"


def _crossing(signal: str, gate: str, threshold: str, edge: str) -> tuple[str, str]:
    """The interpolated crossing time and guarded gap for the same bracket."""
    before, after = _bracket(signal, gate, threshold, edge)
    y_before, y_after = _sample_at(signal, before), _sample_at(signal, after)
    gap = f"({after}-{before})"
    return (
        f"{before}+({threshold}-{y_before})*{gap}/({y_after}-{y_before})",
        f"({gap}+{INVALID_GAP_S}*({gap} le 0))",
    )


def _fold_max(terms: list[str]) -> str:
    folded = terms[0]
    for term in terms[1:]:
        folded = f"max({folded},{term})"
    return folded


def expand(block: object, where: str) -> dict[str, str]:
    """The ``measure`` entries a manifest's ``transitions`` block declares,
    in evaluation order (module docstring). ``where`` names the manifest in
    error messages. A malformed block is a load error, not a measurement
    that fails at run time on every corner.
    """
    if not isinstance(block, dict):
        raise ValueError(f"{where}: 'transitions' must be an object")
    unknown = sorted(block.keys() - _BLOCK_KEYS)
    if unknown:
        raise ValueError(f"{where}: 'transitions' has unknown key(s) {unknown}")

    for key in ("levels", "edges", "signals"):
        if not isinstance(block.get(key), dict) or not block[key]:
            raise ValueError(f"{where}: 'transitions.{key}' must be a non-empty object")
    # Every expression the formulas read is validated and made one operand
    # here (``_operand``), in the order the block declares it. The results
    # are kept beside the block, which is left as it was given.
    levels: dict[str, str] = {}
    signals: dict[str, str] = {}
    for key, operands in (("levels", levels), ("signals", signals)):
        for name, expr in block[key].items():
            if not _name_ok(name):
                raise ValueError(
                    f"{where}: 'transitions.{key}' name {name!r} must be "
                    "alphanumeric/underscore (it becomes part of a measurement name)"
                )
            operands[name] = _operand(expr, f"{key}.{name}", where)
    reference = block.get("reference")
    if reference is not None:
        reference = _operand(reference, "reference", where)
    edges = block["edges"]
    stray = sorted(edges.keys() - EDGES)
    if stray:
        raise ValueError(
            f"{where}: 'transitions.edges' has unknown edge(s) {stray}; "
            f"an edge is one of {list(EDGES)}"
        )
    windows: dict[str, str] = {}
    for edge, spec in edges.items():
        if not isinstance(spec, dict) or spec.keys() != _EDGE_KEYS:
            raise ValueError(
                f"{where}: 'transitions.edges.{edge}' needs exactly the keys "
                f"{sorted(_EDGE_KEYS)}"
            )
        windows[edge] = _operand(spec["window"], f"edges.{edge}.window", where)
        for end in ("from", "to"):
            if spec[end] not in levels:
                raise ValueError(
                    f"{where}: 'transitions.edges.{edge}.{end}' names level "
                    f"{spec[end]!r}, which 'transitions.levels' does not declare"
                )
        if spec["from"] == spec["to"]:
            raise ValueError(
                f"{where}: 'transitions.edges.{edge}' runs from level "
                f"{spec['from']!r} to itself"
            )
    declared = [edge for edge in EDGES if edge in edges]

    measures: dict[str, str] = {}

    def emit(name: str, expr: str) -> None:
        if name in measures:
            raise ValueError(f"{where}: 'transitions' expands {name!r} twice")
        measures[name] = expr

    if reference is not None:
        reference_gaps: list[str] = []
        for edge in declared:
            time, gap = _crossing(reference, windows[edge], "0", edge)
            emit(f"tref_{edge}", time)
            reference_gaps.append(gap)
        emit("xbrk_ref", _fold_max(reference_gaps))
    for tag, signal in signals.items():
        for level, gate in levels.items():
            emit(f"lv_{level}_{tag}", _level(signal, gate))
        emit(
            f"lvspan_{tag}",
            _fold_max(
                [_span(signal, gate, f"m_lv_{level}_{tag}") for level, gate in levels.items()]
            ),
        )
        gaps: list[str] = []
        for edge in declared:
            spec = edges[edge]
            start, end = f"m_lv_{spec['from']}_{tag}", f"m_lv_{spec['to']}_{tag}"
            for label, fraction in (("10", LOW_FRACTION), ("90", HIGH_FRACTION)):
                threshold = f"v{label}_{edge}_{tag}"
                emit(threshold, f"{start}+{fraction}*({end}-{start})")
                time, gap = _crossing(signal, windows[edge], f"m_{threshold}", edge)
                emit(f"t{label}_{edge}_{tag}", time)
                gaps.append(gap)
            emit(f"t{edge}_{tag}", f"m_t90_{edge}_{tag}-m_t10_{edge}_{tag}")
        emit(f"xbrk_{tag}", _fold_max(gaps))
    return measures
