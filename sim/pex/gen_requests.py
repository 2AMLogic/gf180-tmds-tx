#!/usr/bin/env python3
"""Generate the ``klt pex`` testbench requests for the pad-ring assembly.

``klt pex <layout> <testbench>...`` re-runs ``klt sim`` request JSON files
unmodified on a schematic leg and an extracted leg, swapping only each
body's single DUT ``.include`` for the freshly extracted netlist (issue
#371; the testbench half of #230's T1 item 7 evidence, prepared while the
#230 -> #222 -> #299 -> klayout-tools#5593 batch chain is parked). This
generator derives those requests from the *existing* eye-bench definitions
-- ``sim/harness``'s parameter/option helpers and the two benches' manifests
and netlist fragments -- rather than hand-copying them, so a bench edit
flows into the next generation. The generated files are not committed (issue
#979): they are written when there is a run to make, by default into the
git-ignored ``sim/.work/pex/``:

    python3 sim/pex/gen_requests.py                 # write requests + bodies
    python3 sim/pex/gen_requests.py --outdir DIR    # ... under DIR instead
    python3 sim/pex/gen_requests.py --check         # offline structural check

A run whose report is to be committed generates into a fresh
``sim/pex/runs/<record-id>/`` and commits that folder beside the report:
``klt pex`` records a request left in scratch as external, with no repo path.
The generator claims that folder with one exclusive directory creation and
exits nonzero, before writing anything, when the ID already exists (issue
#2052): the run command selects its requests with a glob, so a rate file an
earlier generation left in a reused folder would join the run beside the
current set. A write that fails part-way leaves its ID reserved; retry with
a fresh one. The scratch default and any other ``--outdir`` stay reusable --
a generation there overwrites the files it names and leaves the rest alone.

``--check`` needs no PDK and no network (run by ``npm run lint`` via
``.github/scripts/lint.sh``): it generates everything in memory, asserts the
structural contracts ``klt pex`` holds, and writes nothing.

## What it emits, per source bench (sim/cml-driver-eye, sim/cml-driver-eye-mask)

One request over one body, sweeping the bench's whole mandated matrix
inside the request: its process corner set x temperature axis x a zipped
(supply, rate) ``corners.params`` axis -- 5 x 3 x (3 supplies x 2 rates) =
90 units. The body declares ``.param vdd_val=...`` / ``.param rate_val=...``
once, at the nominal supply and the first swept rate, and ``klt sim``
overrides both per unit with ``alterparam`` + ``reset``. The ``reset``
re-parses the deck, so the benches' PWL stimuli -- written in ``{tbit_s}``-
style parameter expressions -- are re-timed with the rate: the item 5
envelopes (``harness.klt_envelope``) sweep the same pairs over one body the
same way, and their ``ui_ref`` follows the rate on every corner. The axis is
that module's own (``swept_params``), supply outer and rate inner, so a
request's units expand in the harness's grid order.

A request carries one analysis, so a bench that declares per-rate transient
windows (``analyses_by_rate`` -- the mask bench) gets one request and body
per rate instead, each sweeping the three supplies at its own rate: the rule
the item 5 envelopes follow. Today that is three requests and three bodies
for 180 units (90 + 45 + 45), written to the output folder and its
``bodies/`` subfolder. (Until issue #838 the generator wrote one request and
one body per (supply, rate) point -- 12 of each -- on the mistaken ground
that an ``alterparam`` could not re-time the stimuli.)

Each body carries:

- the bench's ``.param`` block and ``.options`` (from ``sim/harness.runner``'s
  shared assembly helpers, so the pex body and the harness deck cannot drift
  into describing different circuits; the harness's per-point ``temp_c``
  param is dropped -- temperature is a request axis here, ``klt sim`` emits
  ``.temp`` per corner, and no bench fragment reads the ``temp_c`` param, so
  the requests bind no ``corners.temperature_param`` either);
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
capacity wait with the swept record leg's and the Monte Carlo requests
(issue #536) --
with ``harness.pdk``'s offline pinned ``Pdk`` stand-in (``PINNED_PDK``, no
install looked up) and PEX's three fields (``models.param_file`` for the PDK
design include, the bench's full ``temperatures_c`` list, and
``batch.max_units_per_job``), plus the swept ``corners.params`` axis, its
transient analysis and ``measure`` map translated into ``klt sim``
measurement entries and graded -- see ``_graded_measurements`` for the
dependency rules -- each entry carrying its ``checks`` entry's per-point
``min``/``max`` as ``limits`` (issue #847), so a pex leg grades the
same bounds the bench's records do. A request and its body are derived from
one resolved grid (``harness.klt_envelope.resolve_envelope_grid``, the bench's
own or one rate's slice of it), so the grid a body's header states is the one its
request sweeps.

The analysis a request sends is the one line its rates select
(``Testbench.analyses_for_rate``), split by the batch backend's parser
(``harness.request_inputs._parse_analysis``) exactly as the harness's own ``klt sim``
requests are: a bench that selects any other number of lines is refused by
name before any file is written (issue #530), where this generator used to
keep the first line and drop the rest.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SIM_DIR = REPO_ROOT / "sim"
sys.path.insert(0, str(SIM_DIR))

from harness.batch import BatchError, _parse_analysis, build_mc_request  # noqa: E402
from harness.corners import ResolvedGrid  # noqa: E402
from harness.klt_envelope import (  # noqa: E402
    EnvelopeError,
    request_rates,
    resolve_envelope_grid,
    swept_params,
)
from harness.pdk import GF180_NGSPICE_DESIGN_INCLUDE, GF180_NGSPICE_INIT, PINNED_PDK  # noqa: E402
from harness.request_inputs import request_measurements  # noqa: E402
from harness.runner import _param_lines, _prepare_options  # noqa: E402
from harness.testbench import (  # noqa: E402
    ManifestRefused,
    _option_tokens,
    directive_token,
    load_for_command as load_testbench,
    normalize_newlines,
    read_checked_netlist,
)

# The pad-ring wrapper's four cards are rendered beside the extracted-DUT
# translators, which close the standalone DUT around the same adapter.
SCRIPTS_DIR = REPO_ROOT / "layout" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from _dut_translator_cli import (  # noqa: E402
    TranslationError,
    fold_continuations,
    parse_subckt_card,
)
from pad_ring_wrapper import CORE_SUBCKT as DUT_SUBCKT, wrapper_cards  # noqa: E402

PEX_DIR = SIM_DIR / "pex"
#: Default output folder, under the git-ignored simulation scratch root.
REQUESTS_DIR = SIM_DIR / ".work" / "pex"
#: The saved runs: a run whose report is committed generates into a fresh
#: ``<record-id>/`` folder here. Each direct child is written by exactly one
#: generation (``_create_output_dirs``, issue #2052).
RUNS_DIR = PEX_DIR / "runs"
#: The subfolder of an output folder that takes the bodies.
BODIES_DIRNAME = "bodies"

#: The schematic assembly DUT (issue #371 step 1). Its ``.SUBCKT`` header
#: must declare exactly this pin list, in this order: it is the order
#: ``klt extract --pins IBIAS,INN,INP,OUTN,OUTP,VDD,VSS`` writes, and the
#: order the shared wrapper wires positionally. A same-count permutation of
#: either side is a hard ``--check`` failure (and a ``klt pex``
#: ``pin_order_mismatch`` at run time).
DUT_FILE = PEX_DIR / "gf180_tmds_pad_ring_assembly.spice"
EXPECTED_PINS = ["IBIAS", "INN", "INP", "OUTN", "OUTP", "VDD", "VSS"]

#: The benches whose rows the pex requests cover (DR-0013 rows 1, 2, 4, 5,
#: 6, 8, 9 -- see sim/pex/README.md's coverage table).
BENCHES = ("cml-driver-eye", "cml-driver-eye-mask")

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

#: A request sweeps 90 units, or 45 for one rate's slice (5 process corners
#: x 3 temperatures x its (supply, rate) rows). The batch fleet's whole-job
#: ceiling is 3600 s and a job's bound is ``options.timeout_s`` x units +
#: 120 s, so an unsplit job is over it from 12 units up (3720 s) and is
#: refused/warned (``klt pex --dry-run`` says so). 11 units x 300 s + 120 s
#: = 3420 s fits; ``klt sim`` splits the unit list into jobs of at most
#: this many units.
MAX_UNITS_PER_JOB = 11

#: Hierarchical-node translation through the shared wrapper. The eye bench's
#: device-stress probes read the ``xvhi`` copy's tail node, which the
#: schematic DUT exposes one level deeper than the old flat ``cml_driver``
#: fragment: inside the wrapper's ``xcore`` instance of the assembly. The
#: extracted leg resolves the same path -- the seven-pin extraction keeps a
#: plain ``TAIL`` star-hub node (``RTAIL_t<n> TAIL__t<n> TAIL``), so
#: ``xvhi.xcore.tail`` exists on BOTH legs and the row 8 probes survive.
NODE_REWRITES = (("xvhi.tail", "xvhi.xcore.tail"),)


def _dut_pins(dut_text: str) -> list[str]:
    """Read the first matching ``.SUBCKT`` pin list, including continuation lines."""
    try:
        cards = fold_continuations(dut_text)
    except TranslationError as exc:
        raise SystemExit(f"{DUT_FILE.name}: {exc}") from None
    for line, _ in cards:
        card = parse_subckt_card(line.strip())
        if card is None:
            continue
        name, pins = card
        if name.lower() == DUT_SUBCKT.lower():
            return pins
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


def _graded_measurements(tb) -> list[dict]:
    """The bench's measurements for a request, from the request builders'
    one measurements step (``harness.request_inputs.request_measurements``,
    issue #1960): the shared translator's ``klt sim`` measurement entries
    (``translate_measurements``: raw ``.meas`` cards, then ``PARAM`` cards
    over raw-card results, then dependency-ordered ``expr`` entries) with
    this generator's wrapper node rewrites (``NODE_REWRITES``), each entry
    then carrying the ``limits`` of its ``checks`` entry (issue #847):
    ``tag_measurements``, the same per-corner ``min``/``max`` the item 5
    envelopes and the batch record leg attach, so ``klt sim`` grades a completed
    measurement outside its window as a failed limit on every unit of each
    pex leg instead of reporting it as a pass. A 65 ohm termination drove
    ``swing_c0`` to 658 mV, above DR-0002's 600 mV ceiling, and the ungraded
    request returned exit 0.

    This is the generator's one PEX measurement helper (issue #871): the
    translation is folded in and never offered alone, so a caller reaching
    for the generator's measurement entries gets the grading by
    construction. Before #847 the translation-only wrapper was an entry
    point too, and that negative control passed. Callers and tests that
    need the translation alone use the shared translator with
    ``NODE_REWRITES``. Any step's ``EnvelopeError`` -- an un-rewritten
    node, an unknown reference, a dependency cycle, an ``expr`` entry whose
    name or line break ``klt sim`` would refuse at submission, a check
    naming no translated measurement (which would silently drop a bound
    from every request) -- is a ``SystemExit``, like every other generation
    failure here.

    Only ``min``/``max`` are carried: a grid-level ``*_spread_pct`` check
    and a diagnostic measurement (no check) take no ``limits`` and keep
    their reported-only meaning. No ``spec_row`` tags -- those grade an item
    5 envelope.
    """
    try:
        return request_measurements(tb, node_rewrites=NODE_REWRITES, check_cards=False)
    except EnvelopeError as exc:
        raise SystemExit(str(exc)) from exc


def _without_reltol(lines: tuple[str, ...]) -> tuple[str, ...]:
    """The shared option builder's ``.options`` cards with every ``reltol``
    setting removed, so ``PEX_RELTOL`` is the one tolerance a body carries.

    Each card's entry is scanned by the harness's own option scan
    (``harness.testbench._option_tokens``), so the generator and the harness
    agree on where an option ends, what a quote holds and where a comment
    starts. Only an option named exactly ``reltol`` (in any case) is
    removed: a card naming none is returned as it was given, a card naming
    one keeps its other options, each as written and in card order, and a
    card left with no option is dropped. A prefix test on the whole card
    used to stand here, which took ``method=gear`` out with a leading
    ``reltol`` and kept a trailing one as a second tolerance (issue #1939).
    """
    kept = []
    for line in lines:
        directive, _, entry = line.partition(" ")
        options = list(_option_tokens(entry))
        others = [token[0] for token in options if token["name"].lower() != "reltol"]
        if len(others) == len(options):
            kept.append(line)
        elif others:
            kept.append(" ".join((directive, *others)))
    return tuple(kept)


def _compose_body(
    tb,
    grid: ResolvedGrid,
    dut_rel: str,
    stem: str,
    option_lines: tuple[str, ...],
    wrapper_lines: tuple[str, ...],
) -> str:
    """One request's body: harness param/options, the single DUT include,
    the shared wrapper, the inlined bench fragment.

    ``grid`` is the resolved grid the companion request sweeps -- the
    bench's own, or one rate's slice of it. The header states that grid, and
    the ``.param`` block declares the two parameters the request's
    ``corners.params`` axis overrides per unit, at their defaults: the
    nominal supply and the grid's first rate. ``dut_rel`` is the include
    spelling the caller derived once per generation. The header's source
    directory is the bench's experiment directory (``tb.experiment``), the
    one the loader read; the manifest's optional ``name`` is a display
    label and appears only on the fragment marker (issue #1987). Each body
    inlines the stimulus the shared loader validated and stored in
    ``tb.netlist_text``.
    ``option_lines`` is the bench's option block as the caller
    prepared it once per bench -- the shared option builder's rendering of
    the manifest options and transient tolerances with the manifest's own
    ``reltol`` settings removed (issue #694, ``_without_reltol``) -- so the
    renderer reads no options itself and every body of a bench carries the
    same lines.
    ``wrapper_lines`` is the shared DUT adapter block as the caller prepared
    it once per generation (``_wrapper_block``), so the renderer renders no
    wrapper itself and every body carries the same lines (issue #739).
    """
    rates = grid.rates_mbps
    rate_span = (
        f" at {rates[0]:g} Mbps/lane" if len(rates) == 1 else f" x {len(rates)} rates"
    )
    lines = [
        f"* {stem} -- GENERATED by sim/pex/gen_requests.py, do not edit",
        f"* source bench : sim/{tb.experiment}/testbench (manifest + netlist fragment)",
        f"* swept grid   : {grid.pvt_dimensions}"
        f"{rate_span} = {len(grid.points)} units, in the request JSON"
        " (corners.process / temperature_c / params) over this one body",
        f"* defaults     : vdd_val={grid.nominal_supply_v:g} V  rate_val={rates[0]:g} Mbps/lane"
        " (nominal supply, first swept rate); each unit overrides both with"
        " alterparam + reset, which re-expands the bench's PWL stimuli",
        f"* DUT          : {dut_rel} (schematic leg; klt pex swaps this one"
        " include for the extracted netlist on the extracted leg)",
    ]
    lines += _param_lines(
        tb, vdd=grid.nominal_supply_v, temp_c=None, rate_mbps=rates[0], error=SystemExit
    )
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
    lines.append(tb.netlist_text.rstrip("\n"))
    return "\n".join(lines).rstrip("\n") + "\n"


def _build_request(
    tb,
    grid: ResolvedGrid,
    body_rel: str,
    measurements: list[dict],
) -> dict:
    """One request, built through the shared builder: ``grid``'s process
    corners and temperatures -- the same grid the body's header counted --
    behind the body ``body_rel`` names, plus its (supply, rate) points as
    the zipped ``corners.params`` axis the item 5 envelopes sweep
    (``harness.klt_envelope.swept_params``).

    The analysis is the one line the grid's rates select. The caller hands
    a bench with per-rate windows one rate at a time; every rate of any
    other bench selects the same default list, so the first rate's
    selection is the request's.
    """
    try:
        kind, args = _parse_analysis(tb, tb.analyses_for_rate(grid.rates_mbps[0]))
    except BatchError as exc:
        raise SystemExit(
            f"{exc} -- pex requests are batch-backend klt sim requests too:"
            " every rate must select exactly one analysis line"
        ) from exc
    request = build_mc_request(
        PINNED_PDK,
        grid.corners,
        body_rel,
        measurements=measurements,
        temperatures_c=grid.temperatures_c,
        analysis=(kind, args),
        ngspice_init=GF180_NGSPICE_INIT,
        backend="batch",
        param_file=GF180_NGSPICE_DESIGN_INCLUDE,
        max_units_per_job=MAX_UNITS_PER_JOB,
    )
    request["corners"]["params"] = swept_params(grid)
    return request


def generate_all(requests_dir: Path | None = None) -> dict[Path, str]:
    """Every generated file (path -> bytes-as-text), plus structural checks.

    ``requests_dir`` (default ``REQUESTS_DIR``) takes the requests, and its
    ``bodies/`` subfolder the bodies. Nothing is written here. Each body's
    DUT include is relative to that subfolder, so it follows the location.

    The structural checks run at generation time too, so a regeneration that
    violates a ``klt pex`` contract fails loudly instead of writing a
    request #230 cannot use.

    The eye manifests name a different DUT. Read the schematic assembly
    once under the harness's DUT rules and check its pins on that same text.
    The schematic DUT and the body directory are resolved once here, before
    the bench loop: every body carries the one include spelling derived from
    them, and the structural checker compares each body's own include
    target against that same resolved DUT.

    Each bench's fragment is the text the shared loader validated
    (``Testbench.netlist_text``), never read again here: the body contract
    checked below covers the DUT include and pin order only, so an edit that
    lands after the loader's read -- an appended ``.end`` the loader would
    have rejected -- must not be able to reach a body (issue #689).

    Each bench's measurements are translated and graded once per loaded
    bench (``_graded_measurements``): that one limited list reaches every
    request of the bench, so they carry the same ``limits`` beside the same
    node-rewritten entries.

    Each bench's option lines are prepared the same way, once per loaded
    bench: the shared option builder renders its manifest options and
    transient tolerances, the manifest's own ``reltol`` settings are removed
    (``_without_reltol``: those options alone, never the settings beside
    them on a card), and that one tuple reaches every body of the bench,
    which sets ``PEX_RELTOL`` in their place (issue #694).

    The shared DUT adapter block is prepared once per generation as well,
    after the DUT header's pin order is validated: it depends on that fixed
    order alone, never on a bench or its grid, so that one tuple
    (``_wrapper_block``) reaches every body's renderer (issue #739).

    A bench is one request over one body, unless it declares per-rate
    transient windows: a request carries one analysis, so such a bench gets
    one request and body per rate (issue #838). Each request's grid is
    resolved once and handed to both its renderers. Each request must name
    its paired body, and both are checked before serialization.

    Each pair shares a file stem built from the ``BENCHES`` slug and,
    for per-rate slices, the formatted manifest rate. The optional
    manifest ``name`` is only a display label (issue #1987). Reject
    duplicate stems so rates that format alike cannot overwrite a pair.
    """
    try:
        pins = _dut_pins(read_checked_netlist(DUT_FILE, dut=True))
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    if pins != EXPECTED_PINS:
        raise SystemExit(
            f"{DUT_FILE.name}: .SUBCKT pins {pins} != expected {EXPECTED_PINS} "
            "(klt extract --pins writes this order; the wrapper wires it "
            "positionally -- fix the DUT header, not the expectation)"
        )

    if requests_dir is None:
        requests_dir = REQUESTS_DIR
    bodies_dir = requests_dir / BODIES_DIRNAME
    dut_path = DUT_FILE.resolve()
    dut_rel = Path(os.path.relpath(dut_path, bodies_dir.resolve())).as_posix()
    wrapper_lines = tuple(_wrapper_block())
    expected_x = f"xcore {' '.join(pins)} {DUT_SUBCKT}".lower()

    files: dict[Path, str] = {}
    for slug in BENCHES:
        tb = load_testbench(SIM_DIR / slug)
        if not tb.rates_mbps:
            raise SystemExit(f"{slug}: pex requests require a rate axis")
        measurements = _graded_measurements(tb)
        # The bench's own reltol settings are removed and the body sets
        # PEX_RELTOL instead: see PEX_RELTOL above for the full convergence
        # matrix behind that.
        option_lines = _without_reltol(_prepare_options(tb).lines)
        for rate in request_rates(tb):
            stem = slug if rate is None else f"{slug}_{rate:g}mbps"
            request_path = requests_dir / f"{stem}.json"
            if request_path in files:
                raise SystemExit(
                    f"{request_path.name}: duplicate PEX output path for "
                    f"{slug} with rates_mbps={tb.rates_mbps!r}"
                )
            body_path = bodies_dir / f"{stem}.spice"
            body_rel = body_path.relative_to(request_path.parent).as_posix()
            grid = resolve_envelope_grid(tb, rate)
            request = _build_request(tb, grid, body_rel, measurements)
            netlist = request.get("netlist")
            if netlist != body_rel:
                raise SystemExit(
                    f"{request_path.name}: netlist {netlist!r}, expected {body_rel!r}"
                )
            body = _compose_body(tb, grid, dut_rel, stem, option_lines, wrapper_lines)
            _check_body(body_path, body, dut_path, expected_x)
            files[request_path] = json.dumps(request, indent=2) + "\n"
            files[body_path] = body

    return files


def _check_body(path: Path, text: str, dut_path: Path, expected_x: str) -> None:
    """Check the DUT swap point, positional wrapper pins and VDD rail source."""
    expected_vdd = "vvdd_rail vdd 0 dc {vdd_val}"
    includes = []
    has_x = False
    found = 0
    try:
        text = normalize_newlines(text, path.name)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    for lineno, line in enumerate(text.splitlines(), start=1):
        if directive_token(line) == ".include":
            includes.append((lineno, line))
        card = line.strip().lower()
        has_x = has_x or card == expected_x
        found += card == expected_vdd
    if len(includes) != 1:
        raise SystemExit(
            f"{path.name}: {len(includes)} .include/.inc lines (klt pex "
            "requires exactly one -- the DUT swap point)"
            + "".join(f"\n  line {n}: {line.strip()}" for n, line in includes)
        )
    # Count every include ngspice reads, but klt pex can only swap these two spellings.
    lineno, line = includes[0]
    fields = line.split(maxsplit=1)
    if len(fields) != 2 or fields[0].lower() not in (".include", ".inc"):
        raise SystemExit(
            f"{path.name}: expected .include or .inc followed by the DUT path"
            f"\n  line {lineno}: {line.strip()}"
        )
    target = fields[1].strip().strip('"')
    resolved = (path.parent / target).resolve()
    if resolved != dut_path:
        raise SystemExit(
            f"{path.name}: include target {target} does not resolve to "
            f"{DUT_FILE.name}\n  line {lineno}: {line.strip()}"
        )
    if not has_x:
        raise SystemExit(
            f"{path.name}: wrapper X line {expected_x!r} not found "
            "(pin order must match the DUT header positionally)"
        )
    if found != 1:
        raise SystemExit(
            f"{path.name}: {found} `vvdd_rail VDD 0 dc {{vdd_val}}` cards, "
            "expected exactly one (the wrapper's ideal source holds the "
            "assembly's VDD ring at the testbench core rail vdd_val)"
        )


def _saved_run(out_dir: Path) -> Path | None:
    """The path whose creation claims the saved run ``out_dir`` names -- a
    direct child of ``RUNS_DIR`` -- or ``None`` for the scratch default and
    every other folder.

    An entry of ``RUNS_DIR`` is itself the path, wherever it points: a
    symlink there is an ID already taken, so it must not lead on to a
    sibling that is still free. A symlink elsewhere is followed one link at
    a time, up to the first such entry. The path keeps its spelling for the
    filesystem to judge, and nothing is created here.
    """
    runs = RUNS_DIR.resolve()

    def is_entry(path: Path) -> bool:
        return path.name not in ("", "..") and path.parent.resolve() == runs

    path = out_dir
    for _ in range(40):  # Linux follows no more links than this in one path
        if is_entry(path) or not path.is_symlink():
            break
        path = path.parent / path.readlink()
    return path if is_entry(path) or path.resolve().parent == runs else None


def _create_output_dirs(out_dir: Path) -> None:
    """Create the output folder and its bodies subfolder, each once, before
    any file is written.

    A saved run (``_saved_run``) is claimed with one exclusive ``mkdir``,
    the way ``sim/cml-driver-mismatch/run_yield.py`` claims a campaign: the
    creation itself is the test, so of two generations given one ID exactly
    one writes, and an ID that already exists is refused with nothing
    written (issue #2052). Before that, a second generation into a run
    folder overwrote the names it produced and left every other pair in
    place, and the run command's ``cml-driver-eye-mask_*.json`` glob
    selected a removed rate's request beside the current ones -- 225 units
    per leg for 180. The claim goes through the path as spelled, not a
    resolved copy of it: one the files could not be written through (a
    missing folder before a ``..``) fails here, with no ID taken. The claim
    is kept when a later write fails, so a partly written ID is never
    completed by a second generation.

    Every other folder is created if missing and reused if present.
    """
    run = _saved_run(out_dir)
    if run is None:
        out_dir.mkdir(parents=True, exist_ok=True)
    else:
        RUNS_DIR.mkdir(parents=True, exist_ok=True)
        try:
            run.mkdir()
        except FileExistsError:
            raise SystemExit(
                f"{out_dir} already exists; a saved PEX run is written once --"
                " generate into a fresh sim/pex/runs/<record-id>/ (an ID that"
                " a failed write left behind stays reserved)"
            ) from None
        except (FileNotFoundError, NotADirectoryError):
            raise SystemExit(
                f"{out_dir} passes through a folder that does not exist;"
                " nothing was written and no ID was taken -- name the run"
                " sim/pex/runs/<record-id>/"
            ) from None
    (out_dir / BODIES_DIRNAME).mkdir(exist_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--check",
        action="store_true",
        help="generate in memory and run the structural checks only; write"
        " nothing (no PDK needed)",
    )
    parser.add_argument(
        "--outdir",
        type=Path,
        help="folder to write the requests into, bodies/ beneath it"
        " (default: sim/.work/pex, which git ignores); a"
        " sim/pex/runs/<record-id> folder must not exist yet",
    )
    args = parser.parse_args(argv)

    out_dir = args.outdir or REQUESTS_DIR
    try:
        files = generate_all(out_dir)
    except ManifestRefused as exc:
        # A bench manifest the shared loader refuses is a generation
        # failure like the rest: its own text, and nothing written.
        raise SystemExit(str(exc)) from None

    if args.check:
        print(
            f"PASS: {len(files)} pex request/body files generate"
            f" ({len(BENCHES)} benches, structural checks clean)."
        )
        return 0

    _create_output_dirs(out_dir)
    for path, text in sorted(files.items()):
        path.write_text(text)
    print(f"wrote {len(files)} files under {out_dir}/")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
