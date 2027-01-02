"""Threshold-crossing measurements: pad crossings and complementary input
pairs (issues #998, #2086).

Both blocks turn a manifest declaration into ordinary expression measurements
that every backend evaluates. Pad crossings count arrivals at the midpoint
from either side. Input pairs use signed steps across half the supply.

## The ``crossings`` block: count, edge displacement, shortest pulse

``sim/serializer-output-phase/diagnose.py`` computes these in Python from a
``wrdata`` trace. A harness record is built from ``measure`` entries, so a
manifest declares a ``crossings`` block and :func:`expand` turns it into
ordinary expression measurements::

    "crossings": {
      "gate": "v(gpad)",      # 0 outside the analysis window, 1 inside
      "ui": "v(tui_ns)",      # a node held at the unit interval, in ns
      "slots": 26,            # crossings walked for the shortest pulse
      "check_slots": true,    # optional: grade xn_X against slots (below)
      "signals": {"c1": "v(vd_c1)"}
    }

For every signal tag ``X`` the block expands to:

``xthr_X``
    The threshold: midway between the signal's extremes inside the window.
``xpp_X``
    The signal's peak-to-peak excursion inside the window.
``xn_X``
    The number of threshold crossings. Reaching the threshold counts once,
    even for a touch or a plateau. A crossing belongs to the window when the
    sample that completes it does.
``xoff_X``
    The first crossing's position against the bit grid ``k*UI``, in UI,
    wrapped to [-0.5, 0.5). It is the reference displacement is taken from,
    so a fixed chain delay does not wrap the figure.
``xdisp_X``
    Peak-to-peak displacement of the crossings from the bit grid, in UI.
``xt<k>_X``
    The time of crossing ``k``, linearly interpolated between its two solver
    samples; one second or more when there is no such crossing.
``xmin_X``
    The shortest interval between consecutive crossings among the first
    ``slots``, in UI (at least one second in UI when there are fewer than two).
    A signal with ``xn_X`` above ``slots`` has crossings this figure did not see.

``gate``, ``ui`` and every signal are each one probe: ``v(...)`` with no
parenthesis inside it and nothing before or after it. The expansion appends
a sample slice to the text it is given, and a slice binds to the probe it
follows: written as ``v(outn_c1)-v(outp_c1)``, the final-mux bench's 1 pF
differential had only ``v(outp_c1)`` sliced and read its 12 crossings as
4.99959 (issue #2088). A bench that needs arithmetic here drives a node with
the result, as that bench drives ``vd_c1``, and names the node.

``xoff_X`` and ``xdisp_X`` are meaningful only when ``xn_X`` is at least 2.
With no crossing in the window ``xt1_X`` is the missing-slot value and both
figures are numbers without a meaning; read ``xn_X`` first.

An extra crossing is assigned to the nearest bit boundary, not to the nearest
*ideal* transition as ``diagnose.py`` assigns it.

### Grading the search depth with ``check_slots``

``xn_X`` counts crossings over the whole window. If the count exceeds
``slots``, ``xmin_X`` can miss the shortest pulse (issue #2085). With
``"check_slots": true``, :func:`slot_checks` derives an ordinary
``xn_X: {"max": slots}`` check for each signal in block order.
``testbench.load`` keeps any other limits and description the manifest
gives that signal and rejects an explicit ``max``. Omitting the option or
setting it to ``false`` leaves the manifest's checks unchanged.

## The ``input_pairs`` block: complement skew of a P/N pair

A complementary pair's skew is a formula over both legs, and written out it
names each leg eleven times. A manifest therefore declares each pair once and
:func:`expand_input_pairs` writes the formulas, so a pair's expression cannot
read another pair's node (issue #2086)::

    "input_pairs": {
      "gate": "v(gin)",       # 0 outside the analysis window, 1 inside
      "supply": "v(vdd)",     # the rail the legs swing to
      "per_leg": true,        # optional: each leg's own figures as well
      "pairs": {"d0": {"p": "v(d0p_c1)", "n": "v(d0n_c1)"}}
    }

The threshold is half the supply's maximum. A crossing belongs to the window
when the sample that completes it does. For every pair tag ``X`` the block
expands to:

``skr_X``
    The mean time of the P leg's rising crossings minus the mean time of the
    N leg's falling ones, in seconds.
``skf_X``
    The mean time of the P leg's falling crossings minus the mean time of the
    N leg's rising ones, in seconds.

Each is a difference of two means, so it is the pair's skew only while both
legs make the same number of those crossings inside the window. If one leg
completes an edge outside it, the two means are taken over different edges
and their difference is not a skew.

With ``"per_leg": true`` each leg is also reported on its own, ahead of every
skew. A leg is named by its pair's tag followed by ``p`` or ``n``; for a leg
``L``:

``vhi_L`` / ``vlo_L``
    The leg's highest and lowest value inside the window.
``nr_L`` / ``nf_L``
    The number of rising and of falling crossings inside the window.
``tr_L`` / ``tf_L``
    The mean 10-90 % rise and fall time: the time the leg spends between
    10 % and 90 % of the supply while rising (falling) inside the window,
    over ``nr_L`` (``nf_L``).

Every probe is one node vector, and the block names each node once: the gate,
the supply and each leg of each pair are all different nodes.
"""

from __future__ import annotations

import re

_REQUIRED_KEYS = {"gate", "ui", "slots", "signals"}
_OPTIONAL_KEYS = {"check_slots"}
#: One node probe and nothing else: a single parenthesised group, so no text
#: of the input lies outside the probe a slice is appended to.
_NODE_VECTOR = re.compile(r"v\([^()\r\n]+\)")
#: Seconds. A slot with no crossing reads this or more.
_MISSING = 1

#: The description of a maximum :func:`slot_checks` derives; ``{slots}`` is
#: the block's search depth.
SLOT_CHECK_DESCRIPTION = (
    "Measurement integrity, not a design limit: the shortest-pulse figure walks "
    "{slots} crossings, so a copy with more has crossings it did not see."
)

#: Adjacent solver samples: sample ``k+1`` and sample ``k``, as two vectors
#: one entry shorter than the transient.
_HEAD, _TAIL = "[1,length(time)-1]", "[0,length(time)-2]"

_PAIR_KEYS = {"gate", "supply", "pairs"}
_PAIR_OPTIONAL_KEYS = {"per_leg"}
#: A pair's two legs, in expansion order. Each is the key a pair declares the
#: leg's probe under and the suffix that makes the leg's name from the tag.
_LEGS = ("p", "n")
#: The fractions of the supply an input edge time is measured between.
_LOW_FRACTION, _HIGH_FRACTION = 0.1, 0.9
#: What selects a rising and a falling signed step, and the slope of each.
_STEP_UP, _STEP_DOWN = "gt 0.5", "lt -0.5"
_SLOPE_UP, _SLOPE_DOWN = "gt 0", "lt 0"
#: One node's voltage: a two-node probe, an expression and a current are not.
#: Narrower than the ``crossings`` block's ``_NODE_VECTOR``, which takes any
#: single group: this block compares nodes, so a probe has to name just one.
_PAIR_NODE = re.compile(r"v\(([^\s(),]+)\)")


def _step(sig: str, thr: str) -> str:
    """The signed step of ``sig`` across ``thr`` between adjacent samples:
    +1 where the pair crosses upward, -1 downward, 0 where it does not."""
    return f"(({sig}{_HEAD} gt {thr})-({sig}{_TAIL} gt {thr}))"


def _when(sig: str, thr: str) -> str:
    """When ``sig`` crosses ``thr`` between adjacent samples, linearly
    interpolated. The denominator is guarded: it is 1 wherever there is no
    crossing to divide for, and the value there is not a crossing time."""
    step = _step(sig, thr)
    span = f"({sig}{_HEAD}-{sig}{_TAIL})"
    return (
        f"(time{_TAIL}+({thr}-{sig}{_TAIL})*(time{_HEAD}-time{_TAIL})"
        f"/({span}*abs({step})+(1-abs({step}))))"
    )


def _pad_crossings(sig: str, thr: str) -> tuple[str, str]:
    """The arrival indicator and interpolated time for each sample pair."""
    a, b = f"{sig}{_TAIL}", f"{sig}{_HEAD}"
    # Only the completing sample can equal the threshold. Leaving it never
    # counts, whichever side the signal returns to (issue #2143).
    rising = f"({a} lt {thr})*({b} ge {thr})"
    falling = f"({a} gt {thr})*({b} le {thr})"
    arrival = f"({rising}+{falling})"
    span = f"({b}-{a})"
    # Keep every time in its own pair. A non-arrival takes the left endpoint,
    # including on a flat segment where the divisor would otherwise be zero.
    when = (
        f"(time{_TAIL}+({thr}-{a})*(time{_HEAD}-time{_TAIL})*{arrival}"
        f"/({span}+({span} eq 0)))"
    )
    return arrival, when


def _min_of(terms: list[str]) -> str:
    """``min`` over ``terms`` as a balanced tree. ngspice's evaluation time
    for a chain of nested two-argument ``min`` calls doubles with each level,
    so the depth is kept logarithmic."""
    if len(terms) == 1:
        return terms[0]
    half = len(terms) // 2
    return f"min({_min_of(terms[:half])},{_min_of(terms[half:])})"


def _validated(block: object, where: str) -> tuple[int, dict[str, str], bool]:
    """``(slots, signals, check_slots)`` of a well-formed block. A malformed
    one is a load error naming the manifest, for :func:`expand` and
    :func:`slot_checks` alike."""
    if (
        not isinstance(block, dict)
        or not _REQUIRED_KEYS <= set(block)
        or not set(block) <= _REQUIRED_KEYS | _OPTIONAL_KEYS
    ):
        raise ValueError(
            f"{where}: 'crossings' needs the keys {sorted(_REQUIRED_KEYS)} and may "
            f"add only {sorted(_OPTIONAL_KEYS)}"
        )
    slots, signals = block["slots"], block["signals"]
    if type(slots) is not int or slots < 2:
        raise ValueError(f"{where}: 'crossings.slots' must be an integer of at least 2")
    if not isinstance(signals, dict) or not signals:
        raise ValueError(f"{where}: 'crossings.signals' must be a non-empty object")
    for name, expr in [("gate", block["gate"]), ("ui", block["ui"]), *signals.items()]:
        # Signals and the gate are sliced, so each must be one saved vector.
        if not isinstance(expr, str) or not _NODE_VECTOR.fullmatch(expr):
            raise ValueError(f"{where}: 'crossings' {name!r} must be a node vector v(...)")
    for tag in signals:
        if not tag.replace("_", "").isalnum():
            raise ValueError(f"{where}: 'crossings' tag {tag!r} must be alphanumeric/underscore")
    check_slots = block.get("check_slots", False)
    if type(check_slots) is not bool:
        # A truthy string or a 1 would switch the grading on, and a null or
        # a 0 off, without the manifest saying which it meant.
        raise ValueError(f"{where}: 'crossings.check_slots' must be true or false")
    return slots, signals, check_slots


def slot_checks(block: object, where: str) -> dict[str, dict]:
    """The ``checks`` entries a manifest's ``crossings`` block declares: with
    ``check_slots`` true, ``xn_<tag>: {"max": slots}`` for every signal, in
    block order, each carrying :data:`SLOT_CHECK_DESCRIPTION`; otherwise
    none (module docstring, "Grading the search depth"). The limit is the
    ``slots`` :func:`expand` walks, read from the same validated block, so
    the two cannot disagree."""
    slots, signals, check_slots = _validated(block, where)
    if not check_slots:
        return {}
    description = SLOT_CHECK_DESCRIPTION.format(slots=slots)
    return {f"xn_{tag}": {"max": slots, "description": description} for tag in signals}


def expand(block: object, where: str) -> dict[str, str]:
    """The ``measure`` entries a manifest's ``crossings`` block declares, in
    evaluation order (module docstring). ``check_slots`` changes none of
    them: it only adds checks (:func:`slot_checks`)."""
    slots, signals, _ = _validated(block, where)

    ui = f"(vecmax({block['ui']})*1e-9)"
    gate = block["gate"]
    inside = f"({gate}{_HEAD} gt 0.5)"

    measures: dict[str, str] = {}
    for tag, sig in signals.items():
        hi = f"vecmax({sig}*({gate} gt 0.5)-100*({gate} le 0.5))"
        lo = f"vecmin({sig}*({gate} gt 0.5)+100*({gate} le 0.5))"
        thr = f"m_xthr_{tag}"
        arrival, when = _pad_crossings(sig, thr)
        mask = f"({arrival}*{inside})"
        measures[f"xthr_{tag}"] = f"0.5*({hi}+{lo})"
        measures[f"xpp_{tag}"] = f"{hi}-{lo}"
        measures[f"xn_{tag}"] = f"mean({mask})*(length(time)-1)"
        # ngspice avg is a running mean. Multiply by the number of pairs so
        # far to count arrivals, allowing half a step for roundoff. Once the
        # count reaches k, no later pair can have an earlier time.
        count = f"(avg({mask})*(vector(length(time)-1)+1))"
        for k in range(1, slots + 1):
            measures[f"xt{k}_{tag}"] = f"vecmin({when}+{_MISSING}*({count} lt {k - 0.5}))"
        grid = f"m_xt1_{tag}/{ui}"
        measures[f"xoff_{tag}"] = f"{grid}-floor({grid}+0.5)"
        rel = f"({when}/{ui}-m_xoff_{tag})"
        error = f"({rel}-floor({rel}+0.5))"
        measures[f"xdisp_{tag}"] = (
            f"vecmax({error}*{mask}-10*(1-{mask}))-vecmin({error}*{mask}+10*(1-{mask}))"
        )
        pulses = [
            # A missing crossing adds a second, so its "pulse" never wins.
            f"(m_xt{k}_{tag}-m_xt{k - 1}_{tag}+{_MISSING}*(m_xt{k}_{tag} ge 0.5))"
            for k in range(2, slots + 1)
        ]
        measures[f"xmin_{tag}"] = f"{_min_of(pulses)}/{ui}"
    return measures


def _mean_crossing(sig: str, thr: str, gate: str, stepped: str) -> str:
    """The mean time of ``sig``'s crossings of ``thr`` in the direction
    ``stepped`` selects, inside the gate's window: the interpolated times
    weighted by a 0/1 selection of those crossings, over the selection's
    own mean."""
    selected = f"({_step(sig, thr)} {stepped})*({gate}{_HEAD} gt 0.5)"
    return f"mean({_when(sig, thr)}*({selected}))/mean(({selected}))"


def _leg_measures(leg: str, sig: str, gate: str, supply: str) -> dict[str, str]:
    """One leg's own figures, in evaluation order: each edge time reads the
    crossing count above it."""
    window = f"({gate} gt 0.5)"
    rail = f"vecmax({supply})"
    step = _step(sig, f"(0.5*{rail})")
    between = f"({sig} gt {_LOW_FRACTION}*{rail})*({sig} lt {_HIGH_FRACTION}*{rail})"
    measures = {
        f"vhi_{leg}": f"vecmax({sig}*{window}-100*(1-{window}))",
        f"vlo_{leg}": f"vecmin({sig}*{window}+100*(1-{window}))",
    }
    for edge, stepped in (("r", _STEP_UP), ("f", _STEP_DOWN)):
        measures[f"n{edge}_{leg}"] = (
            f"mean(({step} {stepped})*({gate}{_HEAD} gt 0.5))*(length(time)-1)"
        )
    for edge, slope in (("r", _SLOPE_UP), ("f", _SLOPE_DOWN)):
        measures[f"t{edge}_{leg}"] = (
            f"integ({between}*{window}*(deriv({sig}) {slope}))[length(time)-1]"
            f"/m_n{edge}_{leg}"
        )
    return measures


def expand_input_pairs(block: object, where: str) -> dict[str, str]:
    """The ``measure`` entries a manifest's ``input_pairs`` block declares,
    in evaluation order (module docstring). ``where`` names the manifest in
    error messages. A malformed block is a load error."""
    if not isinstance(block, dict):
        raise ValueError(f"{where}: 'input_pairs' must be an object")
    missing = sorted(_PAIR_KEYS - block.keys())
    if missing:
        raise ValueError(f"{where}: 'input_pairs' needs the key(s) {missing}")
    unknown = sorted(block.keys() - _PAIR_KEYS - _PAIR_OPTIONAL_KEYS)
    if unknown:
        raise ValueError(f"{where}: 'input_pairs' has unknown key(s) {unknown}")
    per_leg = block.get("per_leg", False)
    if type(per_leg) is not bool:
        raise ValueError(f"{where}: 'input_pairs.per_leg' must be true or false")
    pairs = block["pairs"]
    if not isinstance(pairs, dict) or not pairs:
        raise ValueError(f"{where}: 'input_pairs.pairs' must be a non-empty object")

    # Every probe is sliced or read as one saved vector, and no node is named
    # twice: a leg that reads another pair's node is the copying mistake the
    # block exists to rule out.
    owner: dict[str, str] = {}

    def claim(role: str, probe: object) -> str:
        match = _PAIR_NODE.fullmatch(probe) if isinstance(probe, str) else None
        if match is None:
            raise ValueError(
                f"{where}: 'input_pairs.{role}' must be one node vector v(<node>), "
                f"not {probe!r}"
            )
        node = match[1].lower()  # ngspice node names are case-insensitive
        if node in owner:
            raise ValueError(
                f"{where}: 'input_pairs.{role}' and 'input_pairs.{owner[node]}' both "
                f"name {probe}; each probe belongs to one leg of one pair"
            )
        owner[node] = role
        return probe

    gate = claim("gate", block["gate"])
    supply = claim("supply", block["supply"])
    legs: dict[str, dict[str, str]] = {}
    for tag, pair in pairs.items():
        if not tag.replace("_", "").isalnum():
            raise ValueError(
                f"{where}: 'input_pairs.pairs' tag {tag!r} must be alphanumeric/underscore"
            )
        if not isinstance(pair, dict) or set(pair) != set(_LEGS):
            raise ValueError(
                f"{where}: 'input_pairs.pairs.{tag}' needs exactly the keys {list(_LEGS)}"
            )
        legs[tag] = {leg: claim(f"pairs.{tag}.{leg}", pair[leg]) for leg in _LEGS}

    measures: dict[str, str] = {}
    if per_leg:
        for tag, pair in legs.items():
            for leg in _LEGS:
                measures.update(_leg_measures(f"{tag}{leg}", pair[leg], gate, supply))
    thr = f"(0.5*vecmax({supply}))"
    for tag, pair in legs.items():
        p, n = pair["p"], pair["n"]
        measures[f"skr_{tag}"] = (
            f"{_mean_crossing(p, thr, gate, _STEP_UP)}-{_mean_crossing(n, thr, gate, _STEP_DOWN)}"
        )
        measures[f"skf_{tag}"] = (
            f"{_mean_crossing(p, thr, gate, _STEP_DOWN)}-{_mean_crossing(n, thr, gate, _STEP_UP)}"
        )
    return measures
