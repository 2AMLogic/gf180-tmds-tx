"""Zero-crossing count, edge displacement and shortest pulse (issue #998).

``sim/serializer-output-phase/diagnose.py`` computes these in Python from a
``wrdata`` trace. A harness record is built from ``measure`` entries, so a
manifest declares a ``crossings`` block and :func:`expand` turns it into
ordinary expression measurements that every backend evaluates::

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
    The number of threshold crossings. A crossing belongs to the window when
    the sample that completes it does.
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
    ``slots``, in UI (at least 1e9 when there are fewer than two). A signal
    with ``xn_X`` above ``slots`` has crossings this figure did not see.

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

## Grading the search depth: ``check_slots``

``xn_X`` counts over the whole window while ``xmin_X`` reads only the first
``slots`` crossings, so a signal with more crossings than slots reports a
shortest pulse taken from part of its window, and nothing in the figure says
so. A ``max`` on ``xn_X`` equal to ``slots`` turns that into a failed check.
Written by hand in ``checks`` it is a second copy of the depth, one per
signal, that a changed ``slots`` leaves behind: issue #2085 shortened a
26-slot search to 2 and the bench still passed, on a 2.958 UI "shortest
pulse" that was its first interval, because its four maxima still read 26.

``"check_slots": true`` makes the block the one place the depth is written.
:func:`slot_checks` then derives, for every signal in block order, the
ordinary check ``xn_X: {"max": slots}``, and the loader merges those into
the manifest's ``checks`` (``testbench.load``), where the grader, the record
and the ``klt sim`` limits projection read them like any other. A manifest
``checks`` entry for the same ``xn_X`` keeps its other limits and its own
description (a floor that makes the signal a negative control, say), and is
refused if it sets ``max`` itself. The key is optional and off unless it is
``true``: a block without it grades nothing on its own, and a bench whose
counts are reported and not graded leaves it out.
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
    head, tail = "[1,length(time)-1]", "[0,length(time)-2]"
    inside = f"({gate}{head} gt 0.5)"

    measures: dict[str, str] = {}
    for tag, sig in signals.items():
        hi = f"vecmax({sig}*({gate} gt 0.5)-100*({gate} le 0.5))"
        lo = f"vecmin({sig}*({gate} gt 0.5)+100*({gate} le 0.5))"
        thr = f"m_xthr_{tag}"
        step = f"(({sig}{head} gt {thr})-({sig}{tail} gt {thr}))"
        mask = f"(abs({step})*{inside})"
        span = f"({sig}{head}-{sig}{tail})"
        # Guarded denominator: 1 wherever there is no crossing to divide for.
        when = (
            f"(time{tail}+({thr}-{sig}{tail})*(time{head}-time{tail})"
            f"/({span}*abs({step})+(1-abs({step}))))"
        )
        measures[f"xthr_{tag}"] = f"0.5*({hi}+{lo})"
        measures[f"xpp_{tag}"] = f"{hi}-{lo}"
        measures[f"xn_{tag}"] = f"mean({mask})*(length(time)-1)"
        for k in range(1, slots + 1):
            after = f"(1*({when} gt m_xt{k - 1}_{tag}))" if k > 1 else "1"
            measures[f"xt{k}_{tag}"] = (
                f"vecmin({when}+{_MISSING}*(1-{mask}*{after}))"
            )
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
