#!/usr/bin/env python3
"""Generate the ``klt pex`` testbench requests under ``sim/pex/requests/``.

``klt pex <layout> <testbench>...`` re-runs ``klt sim`` request JSON files
unmodified on a schematic leg and an extracted leg, swapping only each
body's single DUT ``.include`` for the freshly extracted netlist (issue
#371; the testbench half of #230's T1 item 7 evidence, prepared while the
#230 -> #222 -> #299 -> klayout-tools#5593 batch chain is parked). This
generator derives those requests from the *existing* eye-bench definitions
-- ``sim/harness``'s parameter/option helpers and the two benches' manifests
and netlist fragments -- rather than hand-copying them, so a bench edit
flows into the pex requests with one regen:

    python3 sim/pex/gen_requests.py            # (re)write requests + bodies
    python3 sim/pex/gen_requests.py --check    # offline freshness check

``--check`` needs no PDK and no network (run by ``npm run lint`` via
``.github/scripts/lint.sh``, beside the assembly-DUT freshness check): it
regenerates everything in memory, diffs it byte-for-byte against what is
committed, and re-asserts the structural contracts ``klt pex`` holds.

## What it emits, per source bench (sim/cml-driver-eye, sim/cml-driver-eye-mask)

One request per (supply, rate) pair of the bench's mandated axes -- 3
supplies x 2 rates = 6 requests per bench, 12 total, each sweeping the
bench's own process corner set x temperature axis inside the request
(5 x 3 = 15 units; 90 units per bench, the full mandated matrix). The
supply and rate are *baked into the body* as ``.param vdd_val=...`` /
``.param rate_val=...`` -- exactly what ``sim/harness/batch.compose_body``
does per PVT point -- rather than swept with ``corners.params``/
``alterparam``, because these benches' PWL stimuli expand ``{tbit_s}``-
style parameter expressions at deck-parse time: an ``alterparam``+``reset``
cannot re-time them. One body per request, committed beside the requests
under ``requests/bodies/``.

Each body carries:

- the bench's ``.param`` block and ``.options`` (from ``sim/harness.runner``'s
  shared assembly helpers, so the pex body and the harness deck cannot drift
  into describing different circuits; the harness's per-point ``temp_c``
  param is dropped -- temperature is a request axis here, ``klt sim`` emits
  ``.temp`` per corner, and no bench fragment reads the ``temp_c`` param);
- **exactly one** ``.include``/``.inc`` line -- the schematic assembly DUT
  ``sim/pex/gf180_tmds_pad_ring_assembly.spice`` (``klt pex``'s hard rule:
  the PDK parameter file must NOT be a second include; it moves to the
  request's ``models.param_file``). The path is relative to the body's own
  directory, which is how ngspice and every ``klt sim`` backend resolve a
  relative include;
- the shared six-pin ``cml_driver`` adapter (ideal ``vvdd_rail`` on the
  assembly's VDD ring), rendered by ``layout/scripts/pad_ring_wrapper.py``
  -- the same four cards ``layout/sim/gf180_tmds_pad_ring_assembly_dut.spice``
  closes around the extracted assembly -- in the *body* because ``klt pex``
  swaps only the DUT include: both legs must share the wrapper. It wires the
  assembly in the DUT's declared seven-pin order, positionally;
- the bench's netlist fragment, inlined verbatim.

And each request is built through ``harness.batch.build_mc_request`` --
sharing engine, common options, process-corner serialization and batch
capacity wait with the per-point PVT and Monte Carlo paths (issue #536) --
with a pinned offline ``Pdk`` stand-in and PEX's three fields
(``models.param_file`` for the PDK design include, the bench's full
``temperatures_c`` list, and ``batch.max_units_per_job``), plus its
transient analysis and ``measure`` map translated into ``klt sim``
measurement entries -- see ``_translate_measurements`` for the dependency
rules. The envelope is built once per bench and rate (issue #642): every
field is fixed by the bench, the rate's analysis and the batch defaults, so
within a rate the three supply points differ in ``netlist`` alone -- the
path of the supply's own body, bound when that point is serialized.

The analysis a request sends is the one line its rate selects
(``Testbench.analyses_for_rate``), split by the batch backend's parser
(``harness.batch._parse_analysis``) exactly as the harness's own ``klt sim``
requests are: a bench that selects any other number of lines is refused by
name before any file is written (issue #530), where this generator used to
keep the first line and drop the rest.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SIM_DIR = REPO_ROOT / "sim"
sys.path.insert(0, str(SIM_DIR))

from harness.batch import BatchError, _parse_analysis, build_mc_request  # noqa: E402
from harness.corners import (  # noqa: E402
    CORNER_SETS,
    CORNERS,
    Corner,
    PvtPoint,
    resolve_corners,
    supply_points,
)
from harness.pdk import GF180_NGSPICE_INIT, Pdk  # noqa: E402
from harness.runner import _is_raw_meas_expr, _param_lines, _prepare_options  # noqa: E402
from harness.testbench import load as load_testbench  # noqa: E402

# The pad-ring wrapper's four cards are rendered beside the extracted-DUT
# translators, which close the standalone DUT around the same adapter.
SCRIPTS_DIR = REPO_ROOT / "layout" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from pad_ring_wrapper import wrapper_cards  # noqa: E402

PEX_DIR = SIM_DIR / "pex"
REQUESTS_DIR = PEX_DIR / "requests"
BODIES_DIR = REQUESTS_DIR / "bodies"

#: The schematic assembly DUT (issue #371 step 1). Its ``.SUBCKT`` header
#: must declare exactly this pin list, in this order: it is the order
#: ``klt extract --pins IBIAS,INN,INP,OUTN,OUTP,VDD,VSS`` writes, and the
#: order the shared wrapper wires positionally. A same-count permutation of
#: either side is a hard ``--check`` failure (and a ``klt pex``
#: ``pin_order_mismatch`` at run time).
DUT_FILE = PEX_DIR / "gf180_tmds_pad_ring_assembly.spice"
EXPECTED_PINS = ["IBIAS", "INN", "INP", "OUTN", "OUTP", "VDD", "VSS"]
DUT_SUBCKT = "gf180_tmds_pad_ring_assembly"

#: The benches whose rows the pex requests cover (DR-0013 rows 1, 2, 4, 5,
#: 6, 8, 9 -- see sim/pex/README.md's coverage table).
BENCHES = ("cml-driver-eye", "cml-driver-eye-mask")

#: DR-0010 pins the PDK variant for this block; committed requests must not
#: depend on which PDK install happened to generate them.
PDK_VARIANT = "gf180mcuD"
MODELS_PARAM_FILE = "libs.tech/ngspice/design.ngspice"

#: The bench manifests declare ``reltol=1e-06`` for the harness's own
#: records. The pex bodies deliberately override it with ngspice's own
#: default (1e-3): with 1e-6, every Linux ngspice build tested (42 apt,
#: 47 -- both this host's and the batch fleet's) collapses the transient
#: at the bench's FIRST stimulus edge (t = 9*tbit_s, "timestep too small"
#: on an ideal-source branch of one of the static DC copies) once the DUT
#: is the assembly -- the extra wrapper hierarchy is the trigger; the same
#: deck with the original flat 6-pin DUT converges at 1e-6, and macOS
#: builds converged the extracted assembly at 1e-6 (the 2026-09-05 eye
#: records). 1e-4 and 1e-5 still collapse; 1e-3 completes on ngspice 42
#: and 47. Both pex legs share this body byte-identically, so the
#: schematic-vs-extracted delta is unaffected, and the numbers stay sane:
#: swing_c0 = 0.5065 V at 1e-3 vs 0.5066 V at 1e-6 (flat DUT). The
#: harness's 1e-6 remains authoritative for its own records.
PEX_RELTOL = "1e-3"

#: Each request sweeps 15 units (5 process corners x 3 temperatures). The
#: batch fleet's whole-job ceiling is 3600 s and a job's bound is
#: ``options.timeout_s`` x units + 120 s, so an unsplit 15-unit job bounds
#: at 4620 s and is refused/warned (``klt pex --dry-run`` says so). 11
#: units x 300 s + 120 s = 3420 s fits; ``klt sim`` splits the unit list
#: into jobs of at most this many units.
MAX_UNITS_PER_JOB = 11

#: Hierarchical-node translation through the shared wrapper. The eye bench's
#: device-stress probes read the ``xvhi`` copy's tail node, which the
#: schematic DUT exposes one level deeper than the old flat ``cml_driver``
#: fragment: inside the wrapper's ``xcore`` instance of the assembly. The
#: extracted leg resolves the same path -- the seven-pin extraction keeps a
#: plain ``TAIL`` star-hub node (``RTAIL_t<n> TAIL__t<n> TAIL``), so
#: ``xvhi.xcore.tail`` exists on BOTH legs and the row 8 probes survive.
NODE_REWRITES = (("xvhi.tail", "xvhi.xcore.tail"),)

_M_REF_RE = re.compile(r"\bm_([A-Za-z_][A-Za-z0-9_]*)\b")


def _node_re(node: str) -> re.Pattern[str]:
    """Match ``node`` as a complete SPICE node name: case-insensitive (SPICE
    node names are), and not embedded in a longer hierarchical name -- so
    ``xvhi.tail`` matches ``XVHI.TAIL`` but not ``xxvhi.tail`` (a separate
    instance's probe) or ``xvhi.tail2``."""
    return re.compile(rf"(?<![\w.]){re.escape(node)}(?![\w.])", re.IGNORECASE)


_NODE_REWRITE_RES = tuple((_node_re(old), old, new) for old, new in NODE_REWRITES)
_INCLUDE_RE = re.compile(r"^\s*\.inc(lude)?\b", re.IGNORECASE)
_SUBCKT_RE = re.compile(r"^\.subckt\s+(\S+)\s+(.*)$", re.IGNORECASE)


def _dut_pins(dut_text: str) -> list[str]:
    """Parse the DUT's ``.SUBCKT <name> <pins...>`` header pin list."""
    for line in dut_text.splitlines():
        match = _SUBCKT_RE.match(line.strip())
        if match:
            if match.group(1).lower() != DUT_SUBCKT.lower():
                continue
            return match.group(2).split()
    raise SystemExit(f"{DUT_FILE.name}: no .SUBCKT {DUT_SUBCKT} header found")


def _wrapper_block() -> list[str]:
    """The shared six-pin adapter, wiring the assembly in pin order.

    The four active cards are ``pad_ring_wrapper.wrapper_cards`` on the DUT's
    fixed seven-pin order -- the same cards the standalone DUT carries --
    under the comments that explain them here. Emitted into every body
    (``klt pex`` swaps only the DUT include, so the wrapper must live where
    both legs share it byte-identically). The block depends on nothing but
    that fixed pin order, so ``generate_all`` prepares it once per
    generation, after validating the DUT header, and hands the same lines to
    every body's renderer (issue #739).
    """
    return [
        "* ---- shared DUT adapter (identical on both pex legs) ---------------",
        "* The assembly's seven-pin boundary adapted to the six-pin `cml_driver`",
        "* interface the eye benches instantiate. The X line below wires the",
        f"* assembly POSITIONALLY in the DUT's declared pin order ({' '.join(EXPECTED_PINS)})",
        "* -- sim/pex/gen_requests.py --check asserts that order against the",
        "* DUT header, so a same-count permutation fails the lint, and klt pex",
        "* itself refuses a pin-order mismatch against the extraction.",
        "* The assembly's VDD ring net (VDD-side clamp cathodes + Nwell tap) is",
        "* held at the testbench core rail vdd_val by an ideal source inside the",
        "* wrapper, since the six-pin boundary has no VDD pin -- the same adapter",
        "* layout/sim/gf180_tmds_pad_ring_assembly_dut.spice documents.",
        *wrapper_cards(EXPECTED_PINS),
    ]


def _m_refs(expr: str) -> set[str]:
    """Harness measurement names an expression references via ``m_<name>``."""
    return set(_M_REF_RE.findall(expr))


def _rewrite_expr(expr: str) -> str:
    """One harness ``measure`` expression -> a ``klt sim`` expression.

    Two mechanical translations, both dictated by how ``klt sim`` evaluates
    measurements (the fixture results recorded on issue #371):

    - ``m_<name>`` -> ``<name>``: the harness prefixes every measurement
      vector with ``m_``; a ``klt sim`` measurement is declared under its
      bare name, and both a later ``.meas ... PARAM`` card and a later
      ``expr`` reference results by that bare name (``m_<name>`` errors as
      an unknown vector);
    - the wrapper node translation (:data:`NODE_REWRITES`).
    """
    for pattern, _old, new in _NODE_REWRITE_RES:
        expr = pattern.sub(new, expr)
    return _M_REF_RE.sub(r"\1", expr)


def _translate_measurements(tb) -> list[dict]:
    """The bench's ``measure`` map as an ordered ``klt sim`` measurements list.

    Three forms, in emission order (order is load-bearing):

    1. Raw ``TRIG ... TARG ...`` entries become verbatim top-level
       ``.meas tran <name> <expr>`` cards (``spice`` form) -- the same
       translation ``sim/harness/batch._measurements`` performs.
    2. An expression whose ``m_`` references are ALL raw-card results (the
       row 4 ``dj_ui_*`` determinstic-jitter formulas over ``spa_*``/
       ``spb_*``/``ui_ref``) cannot be a control-block ``expr`` -- a later
       expression cannot read a ``.meas`` card's result under either
       spelling -- so it is emitted as a FOLLOWING ``.meas tran <name>
       PARAM='<formula>'`` card, which does read earlier card results by
       bare name. Both behaviours are the fixture-verified patterns recorded
       on issue #371.
    3. Everything else (vector expressions, and expressions over OTHER
       expression results -- the row 6 ``height_*`` -> ``eyeh_max_*``/
       ``eyemask_margin_*`` chain) becomes an ``expr`` entry; ``klt sim``
       evaluates ``expr`` entries in declared order inside one control
       block, so a dependency-respecting order (topological, stable) lets
       each formula reference its inputs by name.

    Malformed shapes fail at generation time instead of emitting an entry
    that evaluates against an unknown vector at run time: an unknown ``m_``
    reference, a dependency cycle, an expression left in ``expr`` form
    whose dependencies reach a ``.meas`` card result -- raw or PARAM form
    (readable in neither form; the issue #371 fixture finding: a later
    control-block expression could read neither spelling of a card
    result) -- and an un-rewritten wrapper node reference, asserted over
    every emitted form.

    Measurement names and dependency structure are preserved from the bench
    manifest; nothing is renamed except the ``m_`` prefix removal.
    """
    raw: dict[str, str] = {}
    exprs: dict[str, str] = {}
    for name, expr in tb.measure.items():
        (raw if _is_raw_meas_expr(expr) else exprs)[name] = expr

    entries: list[dict] = [
        {"name": name, "spice": f".meas tran {name} {raw[name]}"} for name in raw
    ]

    # Each non-raw measurement's m_ references, parsed once: PARAM
    # selection, the unreadable-result check and the topological pass all
    # read this one map rather than re-scanning the formula.
    dep_map: dict[str, set[str]] = {
        name: _m_refs(expr) for name, expr in exprs.items()
    }

    param_form: dict[str, str] = {}
    for name, deps in dep_map.items():
        unknown = deps - raw.keys() - exprs.keys()
        if unknown:
            raise SystemExit(
                f"{tb.name}: measurement {name!r} references unknown "
                f"measurement(s) {sorted(unknown)}"
            )
        if deps and deps <= raw.keys():
            param_form[name] = _rewrite_expr(exprs[name])
    for name, rewritten in param_form.items():
        entries.append({"name": name, "spice": f".meas tran {name} PARAM='{rewritten}'"})
        del exprs[name]

    # An expression left in expr form must depend only on OTHER expr-form
    # names: a control-block expression reads a .meas card's result under
    # neither spelling, raw card or PARAM card (the issue #371 fixture
    # finding), so a dependency reaching either cannot be expressed in
    # either klt sim form. Without this guard such an entry passes
    # silently -- raw names never enter the topological pass below, and
    # the PARAM names have just been removed from it -- and evaluates
    # against an unknown vector at run time.
    for name in exprs:
        deps = dep_map[name]
        unreadable = sorted((deps & raw.keys()) | (deps & param_form.keys()))
        if unreadable:
            raise SystemExit(
                f"{tb.name}: measurement {name!r} depends on {unreadable} "
                "(.meas card results, raw or PARAM form), which a "
                "control-block expression cannot read (issue #371 fixture "
                "finding) -- the dependency cannot be expressed in either "
                "klt sim form"
            )

    # Topological order over remaining exprs (deps on other exprs), stable:
    # declared order wherever it already satisfies the dependencies. The
    # two checks above leave every reference of a name still in exprs
    # pointing at another name still in exprs, so the parsed references
    # are the dependency set as they stand.
    ordered: list[str] = []
    emitted: set[str] = set()
    deferred = list(exprs)
    while deferred:
        waiting: list[str] = []
        for name in deferred:
            if dep_map[name] <= emitted:
                ordered.append(name)
                emitted.add(name)
            else:
                waiting.append(name)
        if len(waiting) == len(deferred):
            raise SystemExit(
                f"{tb.name}: cyclic measurement dependencies among {waiting}"
            )
        deferred = waiting
    for name in ordered:
        entries.append({"name": name, "expr": _rewrite_expr(exprs[name])})

    # The wrapper node rewrite must hold for every emitted form that can
    # carry a node reference, not only expr entries: raw cards are emitted
    # verbatim, so a card probing a wrapper-hidden node fails HERE instead
    # of dying on an unknown node at run time, and a residual in a
    # rewritten (PARAM or expr) entry means the NODE_REWRITES table did
    # not cover it.
    for entry in entries:
        text = entry["spice"] if "spice" in entry else entry["expr"]
        for pattern, old, _new in _NODE_REWRITE_RES:
            if pattern.search(text):
                raise SystemExit(
                    f"{tb.name}: node rewrite for {old!r} incomplete in "
                    f"{entry['name']!r}"
                )

    names = [entry["name"] for entry in entries]
    if len(names) != len(set(names)):
        raise SystemExit(f"{tb.name}: duplicate measurement name after translation")
    return entries


def _compose_body(
    tb,
    vdd: float,
    rate: float,
    corners: list[Corner],
    dut_rel: str,
    stem: str,
    fragment: str,
    option_lines: tuple[str, ...],
    wrapper_lines: tuple[str, ...],
) -> str:
    """One request body for (bench, supply, rate): harness param/options,
    the single DUT include, the shared wrapper, the inlined bench fragment.

    ``dut_rel`` is the include spelling the caller derived once per
    generation. ``fragment`` is the bench's netlist text as the shared
    loader validated it, handed down by the caller so every supply/rate
    point of a bench is assembled from the same stimulus text. ``corners``
    is the bench's process-corner list, resolved once per bench by the
    caller: the header states its length, which is therefore the length of
    the very list the companion request serializes. ``option_lines`` is the
    bench's option block as the caller prepared it once per bench -- the
    shared option builder's rendering of the manifest options and transient
    tolerances with the manifest's own ``reltol`` line filtered out
    (issue #694) -- so the renderer reads no options itself and every point
    of a bench carries the same lines. ``wrapper_lines`` is the shared DUT
    adapter block as the caller prepared it once per generation
    (``_wrapper_block``), so the renderer renders no wrapper itself and
    every body carries the same lines (issue #739).
    """
    point = PvtPoint(corner=CORNERS["tt"], temp_c=27.0, vdd=vdd, rate_mbps=rate)
    lines = [
        f"* {stem} -- GENERATED by sim/pex/gen_requests.py, do not edit",
        f"* source bench : sim/{tb.name}/testbench (manifest + netlist fragment)",
        f"* baked point  : vdd_val={vdd:g} V  rate_val={rate:g} Mbps/lane",
        f"* corner grid  : {len(corners)} process corners x"
        f" {len(tb.temperatures_c)} temperatures in the request JSON (supply and"
        " rate are baked here: the bench's PWL stimuli expand parameter"
        " expressions at deck-parse time, so they cannot be alterparam-swept)",
        f"* DUT          : {dut_rel} (schematic leg; klt pex swaps this one"
        " include for the extracted netlist on the extracted leg)",
    ]
    lines += [
        line
        for line in _param_lines(tb, point)
        if not line.startswith(".param temp_c=")
    ]
    lines += option_lines
    lines += [
        "* reltol: ngspice's default 1e-3, not this bench's 1e-6. With 1e-6 every",
        "* tested Linux ngspice build collapses the transient at the FIRST stimulus",
        "* edge (t = 9*tbit_s) once the DUT is this assembly (wrapper hierarchy);",
        "* 1e-4 and 1e-5 collapse too, 1e-3 completes (ngspice 42 and 47, local and",
        "* batch). Both pex legs share this body, so the schematic-vs-extracted",
        "* delta is unaffected; the harness's own 1e-6 records stay authoritative.",
        f".options reltol={PEX_RELTOL}",
    ]
    lines.append(f'.include "{dut_rel}"')
    lines += wrapper_lines
    lines.append("")
    lines.append(f"* ---- {tb.name} netlist fragment, inlined verbatim --------------")
    lines.append(fragment.rstrip("\n"))
    return "\n".join(lines).rstrip("\n") + "\n"


def _build_request(
    tb,
    rate: float,
    corners: list[Corner],
    measurements: list[dict],
) -> dict:
    """The request envelope one (bench, rate) shares across its supply
    points, built through the shared builder once: ``corners`` is the same
    per-bench resolved list the body's header counted, and the analysis is
    the one line ``rate`` selects.

    Supply and rate are baked into the body, so nothing else in the envelope
    varies between a rate's supply points. It carries no ``netlist``: that
    names each supply's own body, and the caller binds it when it serializes
    the point (``_bind_netlist``).
    """
    try:
        kind, args = _parse_analysis(tb, tb.analyses_for_rate(rate))
    except BatchError as exc:
        raise SystemExit(
            f"{exc} -- pex requests are batch-backend klt sim requests too:"
            " every rate must select exactly one analysis line"
        ) from exc
    pdk = Pdk(
        path=Path("/nonexistent") / PDK_VARIANT,
        variant=PDK_VARIANT,
        source="pinned",
    )
    request = build_mc_request(
        pdk,
        corners,
        "",
        measurements=measurements,
        temperatures_c=tb.temperatures_c,
        analysis=(kind, args),
        ngspice_init=GF180_NGSPICE_INIT,
        backend="batch",
        param_file=MODELS_PARAM_FILE,
        max_units_per_job=MAX_UNITS_PER_JOB,
    )
    del request["netlist"]
    return request


def _bind_netlist(envelope: dict, body_rel: str) -> dict:
    """The request of one supply point: the (bench, rate) envelope behind
    that supply's own body path, ``netlist`` first as every committed
    request has it."""
    return {"netlist": body_rel, **envelope}


def generate_all() -> dict[Path, str]:
    """Every generated file (path -> bytes-as-text), plus structural checks.

    The structural checks run at generation time too, so a regeneration that
    violates a ``klt pex`` contract fails loudly instead of committing a
    request #230 cannot use.

    The schematic DUT and the body directory are resolved once here, before
    the supply/rate loop: every body carries the one include spelling derived
    from them, and the structural checker compares each body's own include
    target against that same resolved DUT.

    Each bench's fragment is the text the shared loader validated
    (``Testbench.netlist_text``), never read again here: the body contract
    checked below covers the DUT include and pin order only, so an edit that
    lands after the loader's read -- an appended ``.end`` the loader would
    have rejected -- must not be able to reach a body (issue #689).

    Each bench's option lines are prepared the same way, once per loaded
    bench: the shared option builder renders its manifest options and
    transient tolerances, the manifest's own ``reltol`` line is filtered
    out, and that one tuple reaches every supply/rate point's body, which
    overrides it with ``PEX_RELTOL`` (issue #694).

    The shared DUT adapter block is prepared once per generation as well,
    after the DUT header's pin order is validated: it depends on that fixed
    order alone, never on a supply/rate point or a bench, so that one tuple
    (``_wrapper_block``) reaches every body's renderer (issue #739).
    """
    dut_text = DUT_FILE.read_text()
    pins = _dut_pins(dut_text)
    if pins != EXPECTED_PINS:
        raise SystemExit(
            f"{DUT_FILE.name}: .SUBCKT pins {pins} != expected {EXPECTED_PINS} "
            "(klt extract --pins writes this order; the wrapper wires it "
            "positionally -- fix the DUT header, not the expectation)"
        )

    dut_path = DUT_FILE.resolve()
    dut_rel = Path(os.path.relpath(dut_path, BODIES_DIR.resolve())).as_posix()
    wrapper_lines = tuple(_wrapper_block())

    files: dict[Path, str] = {}
    for slug in BENCHES:
        tb = load_testbench(SIM_DIR / slug)
        if not tb.rates_mbps:
            raise SystemExit(f"{slug}: pex requests require a rate axis")
        measurements = _translate_measurements(tb)
        fragment = tb.netlist_text
        corners = resolve_corners(list(tb.corners))
        # The bench's own reltol line is dropped and overridden in the body
        # with PEX_RELTOL: see PEX_RELTOL above for the full convergence
        # matrix behind that.
        option_lines = tuple(
            line
            for line in _prepare_options(tb).lines
            if not line.lower().startswith(".options reltol")
        )
        envelopes = {
            rate: _build_request(tb, rate, corners, measurements)
            for rate in tb.rates_mbps
        }
        for vdd in supply_points(tb.nominal_supply_v, tb.supply_tolerance):
            for rate in tb.rates_mbps:
                stem = f"{tb.name}_{vdd:g}v_{rate:g}mbps"
                body_rel = f"bodies/{stem}.spice"
                body = _compose_body(
                    tb,
                    vdd,
                    rate,
                    corners,
                    dut_rel,
                    stem,
                    fragment,
                    option_lines,
                    wrapper_lines,
                )
                files[REQUESTS_DIR / f"{stem}.json"] = (
                    json.dumps(_bind_netlist(envelopes[rate], body_rel), indent=2)
                    + "\n"
                )
                files[BODIES_DIR / f"{stem}.spice"] = body

    _structural_checks(files, pins, dut_path)
    return files


def _structural_checks(
    files: dict[Path, str],
    pins: list[str],
    dut_path: Path,
) -> None:
    """The ``klt pex`` body contract, asserted on the generated set.

    ``dut_path`` is the once-resolved schematic DUT ``generate_all`` derived
    the include spelling from.

    - exactly one ``.include``/``.inc`` line per body, naming the schematic
      assembly DUT (each body's target is resolved beside the body and
      compared against ``dut_path``);
    - the wrapper's ``xcore`` X line wires the assembly positionally in the
      DUT's declared pin order -- the same-count-permutation guard;
    - the wrapper's ``vvdd_rail`` source is present exactly once per body:
      without it the assembly's VDD ring floats on both legs, and the deck
      still parses (issue #695);
    - every request names its own body, which exists in the generated set.
    """
    expected_x = f"xcore {' '.join(pins)} {DUT_SUBCKT}".lower()
    expected_vdd = "vvdd_rail vdd 0 dc {vdd_val}"
    for path, text in files.items():
        if path.suffix != ".spice":
            continue
        includes = [
            line for line in text.splitlines() if _INCLUDE_RE.match(line)
        ]
        if len(includes) != 1:
            raise SystemExit(
                f"{path.name}: {len(includes)} .include/.inc lines (klt pex "
                "requires exactly one -- the DUT swap point)"
            )
        target = includes[0].split(None, 1)[1].strip().strip('"')
        resolved = (path.parent / target).resolve()
        if resolved != dut_path:
            raise SystemExit(
                f"{path.name}: include target {target} does not resolve to "
                f"{DUT_FILE.name}"
            )
        cards = [line.strip().lower() for line in text.splitlines()]
        if expected_x not in cards:
            raise SystemExit(
                f"{path.name}: wrapper X line {expected_x!r} not found "
                "(pin order must match the DUT header positionally)"
            )
        found = cards.count(expected_vdd)
        if found != 1:
            raise SystemExit(
                f"{path.name}: {found} `vvdd_rail VDD 0 dc {{vdd_val}}` cards, "
                "expected exactly one (the wrapper's ideal source holds the "
                "assembly's VDD ring at the testbench core rail vdd_val)"
            )
    for path, text in files.items():
        if path.suffix != ".json":
            continue
        request = json.loads(text)
        body = REQUESTS_DIR / request["netlist"]
        if body not in files:
            raise SystemExit(
                f"{path.name}: netlist {request['netlist']} has no generated body"
            )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--check",
        action="store_true",
        help="verify the committed files are current and structurally valid;"
        " change nothing (no PDK needed)",
    )
    args = parser.parse_args(argv)

    files = generate_all()

    if args.check:
        stale = 0
        for path, text in sorted(files.items()):
            rel = path.relative_to(REPO_ROOT)
            if not path.is_file():
                print(f"MISSING: {rel}")
                stale += 1
            elif path.read_text() != text:
                print(f"STALE:   {rel}")
                stale += 1
        for path in sorted(set(REQUESTS_DIR.glob("**/*")) - set(files)):
            if path.is_file():
                print(f"EXTRA:   {path.relative_to(REPO_ROOT)}")
                stale += 1
        if stale:
            print(
                f"FAIL: {stale} file(s) missing/stale/extra -- regenerate with:"
                " python3 sim/pex/gen_requests.py"
            )
            return 1
        print(
            f"PASS: {len(files)} generated pex request/body files current"
            f" ({len(BENCHES)} benches, structural checks clean)."
        )
        return 0

    for path, text in sorted(files.items()):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    print(f"wrote {len(files)} files under {REQUESTS_DIR.relative_to(REPO_ROOT)}/")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
