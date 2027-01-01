"""Zero-crossing count, edge displacement and shortest pulse (issue #998).

``sim/serializer-output-phase/diagnose.py`` computes these in Python from a
``wrdata`` trace. A harness record is built from ``measure`` entries, so a
manifest declares a ``crossings`` block and :func:`expand` turns it into
ordinary expression measurements that every backend evaluates::

    "crossings": {
      "gate": "v(gpad)",      # 0 outside the analysis window, 1 inside
      "ui": "v(tui_ns)",      # a node held at the unit interval, in ns
      "slots": 26,            # crossings walked for the shortest pulse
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
"""

from __future__ import annotations

import re

_KEYS = {"gate", "ui", "slots", "signals"}
#: One node probe and nothing else: a single parenthesised group, so no text
#: of the input lies outside the probe a slice is appended to.
_NODE_VECTOR = re.compile(r"v\([^()\r\n]+\)")
#: Seconds. A slot with no crossing reads this or more.
_MISSING = 1


def _min_of(terms: list[str]) -> str:
    """``min`` over ``terms`` as a balanced tree. ngspice's evaluation time
    for a chain of nested two-argument ``min`` calls doubles with each level,
    so the depth is kept logarithmic."""
    if len(terms) == 1:
        return terms[0]
    half = len(terms) // 2
    return f"min({_min_of(terms[:half])},{_min_of(terms[half:])})"


def expand(block: object, where: str) -> dict[str, str]:
    """The ``measure`` entries a manifest's ``crossings`` block declares, in
    evaluation order (module docstring)."""
    if not isinstance(block, dict) or set(block) != _KEYS:
        raise ValueError(f"{where}: 'crossings' needs exactly the keys {sorted(_KEYS)}")
    slots, signals = block["slots"], block["signals"]
    if type(slots) is not int or slots < 2:
        raise ValueError(f"{where}: 'crossings.slots' must be an integer of at least 2")
    if not isinstance(signals, dict) or not signals:
        raise ValueError(f"{where}: 'crossings.signals' must be a non-empty object")
    for name, expr in [("gate", block["gate"]), ("ui", block["ui"]), *signals.items()]:
        # Signals and the gate are sliced, so each must be one saved vector.
        if not isinstance(expr, str) or not _NODE_VECTOR.fullmatch(expr):
            raise ValueError(f"{where}: 'crossings' {name!r} must be a node vector v(...)")

    ui = f"(vecmax({block['ui']})*1e-9)"
    gate = block["gate"]
    head, tail = "[1,length(time)-1]", "[0,length(time)-2]"
    inside = f"({gate}{head} gt 0.5)"

    measures: dict[str, str] = {}
    for tag, sig in signals.items():
        if not tag.replace("_", "").isalnum():
            raise ValueError(f"{where}: 'crossings' tag {tag!r} must be alphanumeric/underscore")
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
