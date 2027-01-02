"""Deck composition and ngspice execution for one PVT point.

Ported from `2AMLogic/gf180-bandgap` (sim/harness/runner.py). ``compose_deck``
gains two adaptations for this repo's transient/rate-axis claims (see
``sim/harness/corners.py`` and ``sim/harness/testbench.py``'s module
docstrings): it emits a ``rate_val``/``rate_nom`` parameter pair when the
point carries a bit rate, and it emits ``.options reltol=/abstol=/vntol=``
from the testbench's declared ``transient`` settings so those tolerances
actually take effect in the deck rather than being decorative metadata. The
measurement regex is also widened to accept ngspice's ``meas`` command
output (``m_trise  = 1.23e-09 targ=... trig=...``), not just the harness's
own ``let``/``print`` output (``m_vout = 1.23e-09``) -- a transient testbench
uses ``meas`` for threshold-crossing measurements (rise/fall time) that a
plain vector expression cannot express.

A ``tb.measure`` manifest entry whose value starts with ``TRIG `` (see
``_is_raw_meas_expr``) is rendered as a raw ``meas tran m_<name> <value>``
control-block command instead of a ``let m_<name> = <value>`` vector
expression -- e.g. ``"trise_10_90": "TRIG v(vdiff) VAL=-0.4 RISE=1 TARG
v(vdiff) VAL=0.4 RISE=1"``. Every other ``tb.measure`` entry (the
gf180-bandgap convention) is unaffected.

A third adaptation, added for issue #154 (Epic #542 Phase 3's assembled
driver+pad-ring+ESD block PVT run): ``compose_deck`` now emits an explicit
``save`` line naming only the vectors ``tb.measure``'s expressions actually
reference, instead of relying on ngspice's
default of saving every node in the circuit. This changes no measured
result -- every ``v(...)``/``i(...)`` reference any ``measure`` expression
needs is still saved, so every ``let``/``meas`` line resolves identically --
it only stops ngspice from also storing the (unused) voltage of every other
node in the deck across every timestep. That default became a real problem
once a post-layout-extracted DUT much larger than the schematic (thousands
of internal parasitic-extraction nodes, not ~50) was swept over a multi-copy
transient testbench: ngspice's tran analysis pre-allocates storage for
*every* saved vector at *every* print step, and with no ``.save`` that is
every node in an 8-instance copy of the DUT, not just the ~29 nodes any
`measure` entry actually reads -- large enough to hit ngspice's own
"memory required ... is more than memory available" allocation guard
(confirmed while developing `sim/cml-driver-eye`'s
`gf180_tmds_pad_ring_assembly` post-layout record; the guard's own "memory
available" figure is an internal ngspice allocation-probe result, not this
machine's real free RAM, which is why the fix is fewer requested vectors,
not more memory).

A fourth adaptation, added for issue #305: both this module's
``compose_deck`` and ``batch.compose_swept_body`` render their ``.options`` block
from one shared ``_prepare_options``, which appends ``.options noinit`` so
ngspice stops printing its operating-point node table into every log. See
``_prepare_options`` for what that removes (one block, nothing else), what it
provably does not change (every ``m_*`` line the records quote), and the two
manifest escape hatches.

A fifth adaptation, added for issue #317: the log write path filters out
ngspice's `` Reference value :  <float>`` transient solver progress trace --
not suppressible by any netlist directive, so the write path is the only
lever, and it carries no measurement anyway. See
``filter_progress_trace`` for what is dropped and what provably is not
(every other byte survives unchanged), the raw-ngspice-text write site
it is applied at, and the manifest escape hatch that keeps the trace.

A sixth adaptation, added for issue #415: ``run_grid`` seeds the grid work
directory's ``.spiceinit`` from ``pdk.GF180_NGSPICE_INIT`` before any point
launches, so the local backend binds gf180mcu MOS model bins by width per
finger without depending on a host ``~/.spiceinit`` -- the same startup the
batch and PEX request builders already ship as ``options.ngspice_init``.
See ``pdk.GF180_NGSPICE_INIT`` for why the file must exist before ngspice
opens the deck (and why the deck's own ``.control`` block is too late).

A seventh adaptation, added for issue #710: ``run_grid`` and the batch
backend's ``batch.run_swept`` read and hash the DUT once per nonempty grid
and compose every deck or body from the provenance comment and include
rendered from that read (``_prepare_dut``), as they already do from the
option lines and the PDK version. The grids used to read and hash the same
DUT file for every point -- 90 reads of a post-layout extracted DUT for the
90-point eye grid. Standalone decks and bodies still prepare their own,
through the same helper. The simulators open the included file by path, so
every result carries the digest its deck cited
(``PointResult.dut_sha256``) and a publication refuses to record when the DUT
no longer hashes to it (``report.dut_digest_drift``).

An eighth adaptation, added for issue #796: ``_prepare_options`` renders the
run's ``--solver-method`` selection (``Testbench.solver_method``) as one
``.options method=<m>`` line after the DUT and testbench includes. The reported
need was the post-clamp assembly DUT, whose ``cml-driver-eye`` transient
aborts under ngspice's default trapezoidal rule; gear does not cure that
abort (issue #900, ``sim/clamp-diode-charge-step/README.md``), and the
selection stays as a general one. Because it is the shared preparation, the
local deck, the batch body and the envelope body name the same method for
every point, and a pre-/post-layout pair run with the same flag is a matched
comparison.
With no selection the options block is byte for byte what it was, so the
cited schematic envelopes need no re-run. See ``_prepare_options``.

A ninth adaptation, added for issue #2064: ``find_ngspice`` returns the
absolute executable it read the version banner from, and ``run_grid`` and
``run_point`` launch the ``ngspice`` executable they are handed. The probe
used to return the banner alone and each point launched the bare name from
the scratch directory, so a ``PATH`` entry relative to the invoking
directory selected one install for the reported version and another for the
decks.

A tenth adaptation, added for issue #2181: a standalone ``run_point`` seeds
its work directory's ``.spiceinit`` too, through the writer ``run_grid``
uses, and both prepare their directories before the one simulation they
share (``_simulate_point``). A standalone point used to launch with whatever
startup the host supplied -- 0 of the 12 clamp C-V capacitances at tt, 27 C,
3.30 V from the deck a one-point grid read all 12 from -- and every grid
point re-created its deck and log directories: 181 directory creations for
the 90-point eye grid, now one, or two when the logs are staged apart.
"""

from __future__ import annotations

import math
import os
import re
import shutil
import subprocess
import time
from collections.abc import Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

from .corners import Corner, PvtPoint
from .pdk import Pdk, write_local_ngspice_init
from .testbench import TRAN_TOLERANCES, Testbench, is_raw_measure, validate_solver_method

NGSPICE = "ngspice"
DEFAULT_TIMEOUT_S = 300
#: Ceiling on the *default* local ngspice worker count; an explicit ``-j``
#: above it is taken as given.
MAX_DEFAULT_LOCAL_JOBS = 8

# Matches both this harness's own `let`/`print` output for a length-1 vector
# ("m_vout = 6.9043645202e-01") and ngspice's `meas` command output
# ("m_trise  = 8.00000e-10 targ=... trig=...", whitespace-separated fields
# after the value). The value is the whole field, up to whitespace or the
# end of the line, and `float()` decides whether it is a number (issue
# #1943): a complex reading ("1.36e-17,2.15e-12", an `ac` expression that
# kept both parts) has no such field, so its real part is never read as the
# value. The leading `^\s*m_` anchor keeps `meas`'s own `targ=`/`trig=`
# sub-fields out (neither starts with `m_`).
_MEAS_RE = re.compile(r"^\s*m_(\w+)\s*=\s*([0-9.eE+-]+)(?=\s|$)")
_ERROR_RE = re.compile(r"^\s*(?:Error|ERROR|Fatal|fatal error|doAnalyses:)", re.MULTILINE)

# `v(node)` / `i(vsource)` / `v(node_a,node_b)` -- every vector-reference
# form used by this repo's `measure` expressions (both `let ... = <expr>`
# and raw `TRIG ...`/`TARG ...` fragments). Deliberately case-insensitive
# and comma-tolerant so a differential two-terminal probe `v(a,b)` is
# captured whole, not split.
_VECTOR_REF_RE = re.compile(r"\b[vi]\(([^)]*)\)", re.IGNORECASE)


class NgspiceMissing(RuntimeError):
    pass


class Ngspice(NamedTuple):
    """The simulator a run selected at startup (issue #2064).

    ``executable`` is the absolute path every point of the run launches;
    ``version`` is the banner that executable printed, and the only part a
    record or receipt cites.
    """

    executable: str
    version: str


def find_ngspice() -> Ngspice:
    """Look ngspice up on PATH once and ask that executable for its version.

    A grid passes the ``executable`` to ``run_grid``, so the engine that
    answered here is the engine that runs every deck. Launching the bare name
    again would repeat the lookup from the scratch directory, where a relative
    PATH entry names a different place -- or nothing, leaving the next install
    on PATH to run under this one's banner.
    """
    exe = diagnostic_ngspice_path()
    if not exe:
        raise NgspiceMissing(
            "ngspice not found on PATH.\n"
            "  macOS:  brew install ngspice\n"
            "  Debian: apt-get install ngspice"
        )
    out = subprocess.run(
        [exe, "--version"], capture_output=True, text=True, check=False
    ).stdout
    for line in out.splitlines():
        if "ngspice-" in line:
            return Ngspice(exe, line.strip().lstrip("* ").strip())
    return Ngspice(exe, out.strip().splitlines()[0] if out.strip() else "unknown")


def diagnostic_ngspice_path(explicit: str | None = None) -> str | None:
    """``explicit``, else ngspice from PATH, made absolute; ``None`` on a miss.

    Diagnostics and grid points launch from their own work directory, so a
    relative path is anchored to the caller's here. Symlinks and ``..`` are
    left for the system to follow. An explicit path is not checked for
    existence.
    """
    path = explicit or shutil.which(NGSPICE)
    return str(Path(path).absolute()) if path else None


def fill_template(template: Path, fields: dict[str, object]) -> str:
    """Read a diagnostic deck template and fill its ``@@name@@`` markers in field order."""
    text = template.read_text()
    for key, value in fields.items():
        text = text.replace(f"@@{key}@@", str(value))
    assert "@@" not in text, "unfilled placeholder in the deck template"
    return text


def run_wrdata_deck(
    ngspice: str, deck: Path, output: Path, *, timeout_s: int | None = None
) -> tuple[int, Path]:
    """Run a diagnostic deck in its directory and return the exit status and log path."""
    # Only a wrdata file written by this launch can satisfy the caller's check.
    output.unlink(missing_ok=True)
    log = deck.parent / "ngspice.log"
    with log.open("w") as handle:
        proc = subprocess.run(
            [ngspice, "-b", deck.name],
            cwd=deck.parent,
            stdout=handle,
            stderr=subprocess.STDOUT,
            check=False,
            timeout=timeout_s,
        )
    return proc.returncode, log


def read_wrdata_rows(
    wrdata: Path, columns: int, *, exact: bool
) -> Iterator[tuple[float, ...]]:
    """Yield the first ``columns`` fields of each ``wrdata`` row as finite floats.

    ``float`` reads "nan", "inf" and an overflowing "1e999" without complaint,
    and a NaN compares false with everything: an analysis handed one does not
    fail, it miscounts (issue #2091). A field that is not a finite number is
    therefore refused here, as a ``RuntimeError`` naming the file and line.

    With ``exact``, every row that is not blank must hold exactly ``columns``
    fields. Without it, a row with fewer is skipped, and the fields after the
    first ``columns`` are neither converted nor checked: they are vectors the
    caller does not read. Skipped rows still count as lines.
    """
    with wrdata.open() as handle:
        for number, line in enumerate(handle, start=1):
            if exact:
                fields = line.split()
                if not fields:
                    continue
                if len(fields) != columns:
                    raise RuntimeError(
                        f"{wrdata}:{number}: expected {columns} columns, found {len(fields)}"
                    )
            else:
                fields = line.split(maxsplit=columns)[:columns]
                if len(fields) < columns:
                    continue
            try:
                values = tuple(float(field) for field in fields)
            except ValueError:
                raise RuntimeError(
                    f"{wrdata}:{number}: a value is not a number: {line.strip()}"
                ) from None
            if not all(math.isfinite(value) for value in values):
                raise RuntimeError(f"{wrdata}:{number}: a value is not finite: {line.strip()}")
            yield values


# ---- shared netlist-assembly groups ---------------------------------------
#
# ``compose_deck`` (local backend, full deck) and ``batch.compose_swept_body``
# (batch backend, circuit body for a ``klt sim`` request) must describe the
# same circuit. A divergence between them would not announce itself: both
# paths would still run, still measure, and still write a well-formed record
# -- of a *different* circuit (issue #308). Every directive the two composers
# share therefore lives in exactly one of the helpers below, and each composer
# adds only what is genuinely its own (the deck banners, ``.lib``, ``.temp``
# and the ``.control`` block for the full deck; the request fields for the
# batch body).
#
# Only the local deck requests section banners between groups of directives.


#: Harness parameters a ``klt sim`` request sweeps per corner
#: (``corners.params`` / ``corners.temperature_param``). Defined beside the
#: emitter so the ``.param`` names a deck declares and the request and report
#: keys that bind to them share one spelling. ``SWEPT_PARAMS`` is the same
#: three in the order a conflict with a manifest's own ``params`` is reported.
SUPPLY_PARAM = "vdd_val"
RATE_PARAM = "rate_val"
TEMP_PARAM = "temp_c"
SWEPT_PARAMS = (SUPPLY_PARAM, RATE_PARAM, TEMP_PARAM)

#: The nominal-supply reference every deck declares from the manifest's
#: ``nominal_supply_v``. No request sweeps it, so it is not one of
#: ``SWEPT_PARAMS`` (which also name a report's corner coordinates), but a
#: manifest's ``params`` may not assign it either: ngspice keeps the last
#: assignment, so ``vdd_val/vdd_nom`` would read 1.0 at a rail 10 % low
#: (issue #2106). ``_RESERVED_PARAMS`` is every name the emitter declares
#: itself, in the order a conflict with a manifest is reported.
NOMINAL_PARAM = "vdd_nom"
_RESERVED_PARAMS = (*SWEPT_PARAMS, NOMINAL_PARAM)

# ngspice can stop reading a name at punctuation (vdd_val-extra sets
# vdd_val), and a .param line can assign several names. Allow '=' in a
# value only as part of a comparison operator (==, !=, <=, >=).
_PARAM_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_PARAM_VALUE = re.compile(r"(?:[^\s=]|[ \t]|[!<>=]=)+")


def _checked_manifest_params(
    tb: Testbench, error: type[BaseException], *, omit_temp: bool = False
) -> Iterable[tuple[str, str | float]]:
    """Return one assignment per manifest entry, preserving spelling and order.

    SPICE ignores case and surrounding whitespace, so two entries whose names
    differ only that way are one parameter assigned twice and the deck would
    keep whichever came last: refuse the pair, naming both spellings. The
    three swept names are reserved even on rateless grids and are reported
    as swept, not as repeats, in supply, rate, temperature order. The
    nominal reference is reserved the same way and reported after them:
    its one value is ``nominal_supply_v``. PEX omits the temperature
    parameter entirely, so a repeated ``temp_c`` is skipped before any
    comparison.
    """
    entries: dict[str, tuple[str, str | float]] = {}
    for key, value in tb.params.items():
        name = key.strip(" \t")
        if not _PARAM_NAME.fullmatch(name):
            raise error(f"{tb.name}: manifest 'params' key {key!r} must be a single SPICE identifier")
        name = name.lower()
        if omit_temp and name == TEMP_PARAM:
            continue
        if type(value) not in (int, float) and (
            not isinstance(value, str) or not _PARAM_VALUE.fullmatch(value.strip(" \t"))
        ):
            raise error(
                f"{tb.name}: manifest 'params' entry {key!r} must contain one assignment on one line"
            )
        if name in entries and name not in _RESERVED_PARAMS:
            raise error(
                f"{tb.name}: manifest 'params' assigns {name!r} twice: "
                f"{entries[name][0]!r} and {key!r} (SPICE ignores case and surrounding whitespace)"
            )
        entries[name] = (key, value)
    for name in _RESERVED_PARAMS:
        if name in entries:
            if name == NOMINAL_PARAM:
                raise error(
                    f"{tb.name}: manifest 'params' already defines the nominal supply parameter "
                    f"{name!r} (set 'nominal_supply_v', or use another name for a separate reference)"
                )
            raise error(
                f"{tb.name}: manifest 'params' already defines the swept parameter {name!r}"
            )
    return entries.values()


def _rate_note(rate_mbps: float | None) -> str:
    """The ``rate=`` field of a composer's header comment."""
    return "n/a" if rate_mbps is None else f"{rate_mbps:g} Mbps/lane"


def _param_lines(
    tb: Testbench,
    *,
    vdd: float,
    temp_c: float | None,
    rate_mbps: float | None,
    error: type[BaseException] = ValueError,
) -> list[str]:
    """The ``.param`` block: the nominal reference, the supply and temperature
    values, the optional rate parameter, then the testbench's own declared
    params.

    ``temp_c=None`` declares no temperature parameter at all, including one
    the testbench's own params would declare.
    """
    lines = [
        f".param {NOMINAL_PARAM}={tb.nominal_supply_v!r}",
        f".param {SUPPLY_PARAM}={vdd!r}",
    ]
    if temp_c is not None:
        lines.append(f".param {TEMP_PARAM}={temp_c!r}")
    if rate_mbps is not None:
        # rate_nom is the nearest of the testbench's declared rates_mbps to
        # this point's own rate -- for the un-adapted single-rate case
        # (rates_mbps has one entry) it is simply that entry; a testbench
        # sweeping both spec rows (as sim/smoke-cml-pair does) gets a
        # ratio-style reference matching whichever row this point belongs to.
        lines.append(f".param {RATE_PARAM}={rate_mbps!r}")
    for key, value in _checked_manifest_params(tb, error, omit_temp=temp_c is None):
        lines.append(f".param {key}={value}")
    return lines


def _pdk_include_line(pdk: Pdk) -> str:
    """The PDK design include (model definitions both backends need)."""
    return f'.include "{pdk.design_include}"'


def local_model_lines(pdk: Pdk, corner: Corner) -> list[str]:
    """Define the PDK switches before the ordered model sections that use them."""
    lib_prefix = f'.lib "{pdk.model_lib}"'
    return [_pdk_include_line(pdk), *(f"{lib_prefix} {section}" for section in corner.sections)]


#: A manifest ``options`` entry of this spelling (whitespace- and
#: case-insensitive) means "keep ngspice's operating-point node table in this
#: bench's logs". It is a *harness-level* instruction, not an ngspice
#: directive, so it is consumed rather than emitted: ngspice treats ``noinit``
#: as a presence-only flag, and ``.options noinit=0`` suppresses the table
#: exactly as ``.options noinit`` does (verified on ngspice-47 on the dispatch
#: host), so the only way to keep the table is for no ``noinit`` to reach the
#: deck at all.
KEEP_OP_POINT_TABLE_OPTION = "noinit=0"

#: Suppresses ngspice's "Initial Transient Solution" node table -- one line
#: per node in the circuit, printed into every transient log by default.
NOINIT_OPTION = "noinit"

#: A manifest ``options`` entry of this spelling (whitespace- and
#: case-insensitive) means "keep ngspice's ``Reference value :`` transient
#: solver progress trace in this bench's logs" -- verbatim output, for a
#: debug bench reading the solver's step values out of the log. Like
#: ``KEEP_OP_POINT_TABLE_OPTION`` it is a *harness-level* instruction,
#: consumed rather than emitted: the trace is not controllable by any
#: ngspice directive (issue #317 -- on ngspice-47, ``noinit`` is
#: presence-only and touches only the node table), so emitting the entry
#: verbatim would only make ngspice reject the deck as an unknown option.
KEEP_PROGRESS_TRACE_OPTION = "reftrace=1"


def _normalized_option(option: str) -> str:
    """``" noinit = 0 "`` -> ``"noinit=0"`` -- for comparing a manifest
    ``options`` entry against a known spelling without caring about the
    spacing or case the manifest happened to use."""
    return "".join(str(option).split()).lower()


@dataclass(frozen=True)
class PreparedOptions:
    """Netlist directives and the local log policy shared by all grid points."""

    lines: tuple[str, ...]
    keep_progress_trace: bool
    after_includes: tuple[str, ...]


def _prepare_options(tb: Testbench) -> PreparedOptions:
    """Render the testbench's options and transient tolerances and select
    whether the local log keeps the solver progress trace.

    Shared by ``compose_deck`` (local backend) and ``batch.compose_swept_body``
    (batch backend) so the two netlist-assembly paths cannot drift apart on
    what a deck asks ngspice for.

    ``.options noinit`` (issue #305) suppresses ngspice's operating-point
    node table. On a post-layout-extracted DUT that table is one line per
    parasitic node and almost the whole log -- 76.8 MB of the 92.7 MB this
    repo's 1211 committed logs hold, ~83% -- while nothing in the tree reads
    it: every value the records quote is parsed off the ``m_*`` lines
    (``_MEASURE_RE``). Suppressing it changes no measured result. It is the
    one block the directive removes, verified on ngspice-47: the title,
    ``.temp`` line, solver line, ``No. of Data Rows``, every ngspice warning
    and every ``m_*`` value are identical with and without it, and an ``op``
    or ``dc`` deck's output is byte-identical either way.

    Three escape hatches, all at the testbench's discretion; the first two
    keep the node table, the third keeps the solver progress trace:

    * ``"options": ["noinit=0"]`` -- keep the table (a debug bench reading
      node voltages out of the log rather than out of a ``measure`` entry).
      See ``KEEP_OP_POINT_TABLE_OPTION``.
    * any other ``options`` entry mentioning ``noinit`` -- the testbench is
      wording the directive itself, so the harness emits its entry verbatim
      and does not add a second one.
    * ``"options": ["reftrace=1"]`` -- keep the ``Reference value :``
      transient solver progress trace, which the log write path otherwise
      drops (see ``filter_progress_trace``). Consumed for the same reason
      as ``KEEP_OP_POINT_TABLE_OPTION``: there is no ngspice directive to
      word. See ``KEEP_PROGRESS_TRACE_OPTION``.

    ``.options method=<m>`` (issue #796) is the run's ``--solver-method``
    selection (``Testbench.solver_method``). Its line belongs after both
    includes: ngspice applies a later options card over an earlier one.
    It exists for a DUT whose transient aborts under the default trapezoidal
    rule, and a pre-/post-layout pair that passes the same flag is a matched
    comparison -- same integration method either side -- with the schematic
    signoff envelope untouched. With no selection nothing is emitted and the
    block is byte for byte what it was. A manifest ``options`` entry that
    already names ``method`` makes the selection a conflict, refused here by
    ``validate_solver_method`` as it is at load -- so a ``Testbench`` built
    directly meets the same rule before any deck, body or point is produced
    -- because the deck would otherwise carry two ``method=`` lines.
    """
    validate_solver_method(tb)
    lines: list[str] = []
    add_default_noinit = True
    keep_progress_trace = False
    for option in tb.options:
        normalized = _normalized_option(option)
        if normalized == KEEP_OP_POINT_TABLE_OPTION:
            add_default_noinit = False
            continue
        if normalized == KEEP_PROGRESS_TRACE_OPTION:
            keep_progress_trace = True
            continue
        lines.append(f".options {option}")
        if NOINIT_OPTION in normalized:
            add_default_noinit = False
    for key in TRAN_TOLERANCES:
        if key in tb.transient:
            lines.append(f".options {key}={tb.transient[key]!r}")
    if add_default_noinit:
        lines.append(f".options {NOINIT_OPTION}")
    after_includes = (f".options method={tb.solver_method}",) if tb.solver_method else ()
    return PreparedOptions(tuple(lines), keep_progress_trace, after_includes)


@dataclass(frozen=True)
class PreparedDut:
    """The DUT provenance comment and include every point of a grid shares,
    with the digest they cite: ``lines`` is what the composers emit above the
    testbench include and ``sha256`` the digest the comment names -- both
    empty (``()`` and ``""``) for a testbench with no DUT. Frozen and made
    of a tuple: the workers that share one preparation cannot mutate it."""

    lines: tuple[str, ...]
    sha256: str


def _prepare_dut(tb: Testbench) -> PreparedDut:
    """Read and hash the DUT once and render its comment and include from
    that digest.

    ``run_grid`` and the batch backend's ``batch.run_swept`` call this once
    per nonempty grid, before any deck or body is composed, and share the
    result across the grid (issue #710), the way they share the option lines
    and the PDK version. ``compose_deck`` and ``batch.compose_swept_body`` called
    standalone, handed no preparation, call it for their one deck or body --
    the same ``PreparedDut`` the grid composes from, so there is one
    rendering of the comment and include, not a second path to it.
    Nothing caches it beyond the grid, so a later grid reads the current
    DUT again. ``sha256`` is the digest the simulators are expected to have
    opened: they read the included file by path, so a publication compares
    it with its own capture of the DUT (``report.dut_digest_drift``).
    """
    if tb.dut is None:
        return PreparedDut((), "")
    digest = tb.dut_sha256
    return PreparedDut(
        (
            f"* provenance: {tb.dut_provenance_class}  sha256 {digest}",
            f'.include "{tb.dut}"',
        ),
        digest,
    )


def _options_and_include_lines(
    options: PreparedOptions,
    dut_lines: tuple[str, ...],
    bench_path: Path | str,
    *,
    section_banners: bool = False,
) -> list[str]:
    """Emit the solver override last so it takes precedence over either include."""
    lines = list(options.lines)
    if section_banners and dut_lines:
        lines += ["", "* ---- device under test ----------------------------------------------"]
    lines.extend(dut_lines)
    if section_banners:
        lines += ["", "* ---- testbench ------------------------------------------------------"]
    lines.append(f'.include "{bench_path}"')
    lines.extend(options.after_includes)
    return lines


# --------------------------------------------------------------------------
# The log write path's filter (issue #317)
#
# ngspice's transient solver prints its progress as `` Reference value :
#  <float>`` lines into stdout -- one per accepted internal step, on every
# tran analysis, at a rate nothing in the deck asked for. Across this repo's
# 407,901 committed occurrences (13.05 MB of the 91.9 MB the committed logs
# hold, issue #317) the shape has zero variance beyond the digits: two
# spaces after the colon, a positive mantissa, nothing else on the line.
# The lines carry no measurement -- a bare step value whose time axis is
# already pinned by ``No. of Data Rows`` and the ``targ=``/``trig=`` times
# on the ``m_*`` lines -- and nothing in the tree reads them (``git grep
# "Reference value" -- ':!*.log'``: no matches), so the write site through
# which raw ngspice text reaches a log -- ``_simulate_point`` below -- drops
# them through ``filter_progress_trace``. The batch backend is deliberately not
# covered: its log is a klt CLI wrapper around klt's own JSON report, and
# raw ngspice text never reaches that write.
# --------------------------------------------------------------------------

#: Matches one progress-trace line *and its newline*, anchored on both ends:
#: the phrase must be the whole line for the match to fire, so a line that
#: merely contains it (a warning quoting the phrase, or any spacing
#: variation) survives untouched. The mantissa carries no sign -- the
#: committed corpus has no negative reference value, and a hypothetical one
#: would simply be preserved: the filter errs narrow, never wide.
_REFERENCE_VALUE_LINE_RE = re.compile(
    r"(?m)^ Reference value :  \d+\.\d+e[+-]\d+(?:\n|$)"
)


def filter_progress_trace(text: str, *, keep: bool = False) -> str:
    """Drop ngspice's `` Reference value :  <float>`` solver progress lines.

    These are not suppressible by any netlist directive -- ``.options
    noinit`` touches only the operating-point node table (issue #305/#317,
    verified on ngspice-47) -- so the write path is the only lever.

    The text returned here is also the text ``_simulate_point`` parses (issue
    #1723): its measurement read and its ngspice-error extraction scan the
    log text, not the raw output, so neither allocates or scans a line the
    log does not hold. That is sound only because a dropped line can be
    neither a reading nor a diagnostic -- the anchored pattern cannot match
    an ``m_*`` line (``_MEAS_RE``) or any prefix ``_ERROR_RE`` accepts --
    and because removing whole newline-terminated lines leaves every other
    line, and their order, exactly as ``str.splitlines`` saw them in the
    raw text. A change that widens this filter must keep both true.

    Only whole matching lines are removed -- matching line plus its
    newline -- so every other byte is preserved exactly: an output with no
    match comes back identical, and the file's trailing newline (or absence
    of one) is whatever ngspice produced.

    ``keep=True`` returns the text verbatim: the escape hatch for a debug
    bench that wants the trace back, driven by the manifest ``options``
    entry ``KEEP_PROGRESS_TRACE_OPTION`` (see ``_prepare_options``, which
    consumes it the way it consumes ``KEEP_OP_POINT_TABLE_OPTION``).

    Degenerate inputs pass through as themselves. Empty text in, empty text
    out -- the same empty log the unfiltered write path would have written.
    A log consisting solely of trace lines filters to an empty string,
    which the evidence store's non-empty guard rejects loudly at ingest
    (``evidence_store.store_run``); ngspice's banner makes that case
    unreachable in practice, and a degenerate run has always been the
    store's business to reject, not the filter's to paper over.
    """
    if keep:
        return text
    return _REFERENCE_VALUE_LINE_RE.sub("", text)


@dataclass(frozen=True)
class ControlCommands:
    """The ``.control`` commands that depend on the loaded testbench alone,
    prepared once per grid and handed read-only to every point's deck:
    ``save`` names the vectors ``tb.measure`` reads (empty when it references
    none) and ``measure`` is every measurement declaration followed by every
    ``print`` it needs. The analysis lines that sit between the two sections
    are selected per point, by its rate, and stay in :func:`compose_deck`.
    """

    save: tuple[str, ...]
    measure: tuple[str, ...]


def _control_commands(tb: Testbench) -> ControlCommands:
    """Prepare the testbench-only ``.control`` sections of a deck.

    The save line and the measurement commands are the same for every point
    of a grid, so :func:`run_grid` calls this once and shares the result
    across its points (issue #656); :func:`compose_deck` calls it itself for
    a standalone deck. Tuples throughout: the workers that share one
    preparation cannot mutate it.
    """
    save_targets: dict[str, None] = {}
    measure: list[str] = []
    # One pass classifies each entry: a raw `meas` prints its own result, a
    # `let` needs a `print`, collected here and emitted once every
    # declaration is in place (issue #609).
    print_lines: list[str] = []
    for name, expr in tb.measure.items():
        for match in _VECTOR_REF_RE.finditer(expr):
            save_targets[match.group(0)] = None
        if _is_raw_meas_expr(expr):
            # A raw ngspice `meas` fragment (threshold-crossing measurements
            # -- rise/fall time -- that a `let` vector expression cannot
            # express). `meas` prints "m_<name> = <value> ..." itself, so no
            # separate `print` line is collected for it.
            measure.append(f"  meas tran m_{name} {expr}")
        else:
            measure.append(f"  let m_{name} = {expr}")
            print_lines.append(f"  print m_{name}")
    measure += print_lines
    return ControlCommands(
        save=("  save " + " ".join(save_targets),) if save_targets else (),
        measure=tuple(measure),
    )


def compose_deck(
    tb: Testbench,
    pdk: Pdk,
    point: PvtPoint,
    commands: ControlCommands | None = None,
    pdk_version: str | None = None,
    options: PreparedOptions | None = None,
    dut: PreparedDut | None = None,
) -> str:
    """Build the complete, self-contained ngspice deck for one PVT point.

    This deck and the batch backend's ``compose_swept_body`` use the helpers
    above for their shared directives.

    A standalone deck derives its control commands, options and DUT
    preparation from the testbench and reads the current PDK version for its
    annotation. Grid callers supply all four values.
    """
    if commands is None:
        commands = _control_commands(tb)
    if options is None:
        options = _prepare_options(tb)
    if dut is None:
        dut = _prepare_dut(tb)
    if pdk_version is None:
        pdk_version = pdk.version
    lines: list[str] = [
        f"* {tb.name} @ {point.corner_id} -- GENERATED by sim/harness, do not edit",
        f"* corner={point.corner.name} ({point.corner.description})",
        f"* temp={point.temp_c} C  vdd={point.vdd} V  rate={_rate_note(point.rate_mbps)}  "
        f"pdk={pdk.variant}@{pdk_version}",
        "",
        "* ---- PVT parameters -------------------------------------------------",
    ]
    lines += _param_lines(
        tb, vdd=point.vdd, temp_c=point.temp_c, rate_mbps=point.rate_mbps
    )

    lines += [
        "",
        "* ---- gf180mcu models ------------------------------------------------",
    ]
    lines += local_model_lines(pdk, point.corner)

    lines += [
        "",
        f".temp {point.temp_c!r}",
    ]
    lines += _options_and_include_lines(
        options, dut.lines, tb.netlist, section_banners=True
    )
    lines += [
        "",
        "* ---- measurement ----------------------------------------------------",
        ".control",
        "set numdgt=10",
        "set noaskquit",
    ]
    lines += commands.save
    # Per-rate transient windows (issue #405): a bench may map individual
    # rates to their own 'tran' line; unmapped rates and DC benches run the
    # default `analyses` list unchanged.
    lines += [f"  {analysis}" for analysis in tb.analyses_for_rate(point.rate_mbps)]
    lines += commands.measure
    lines += [".endc", ".end", ""]
    return "\n".join(lines)


def _is_raw_meas_expr(expr: str) -> bool:
    """Is this ``measure`` manifest entry a raw ``meas`` fragment (starts
    with ``TRIG``, case-insensitive) rather than a ``let`` vector expression?

    See ``sim/harness/testbench.py``'s module docstring and
    ``sim/README.md``'s measurement-convention section. The rule is
    ``testbench.is_raw_measure``, which the loader's line-break check reads
    too (issue #2111): an entry is judged as the form it is emitted in here.
    """
    return is_raw_measure(expr)


@dataclass
class PointResult:
    point: PvtPoint
    status: str                                   # "ok" | "failed" | "error"
    measurements: dict[str, float] = field(default_factory=dict)
    missing: list[str] = field(default_factory=list)
    seconds: float = 0.0
    deck: str = ""
    log: str = ""
    message: str = ""
    # Batch backend only (sim/harness/batch.py); empty for a local run.
    backend: str = "local"
    job_id: str = ""
    engine_version: str = ""
    # What the batch worker reported about its model inputs (receipt field
    # ``environment.remote.worker_environment.pdk.models_staged``): True = it
    # ran the submitted model closure, False = it ran its own image PDK, None =
    # unknown (receipt omits it). Always None for a local run.
    models_staged: bool | None = None
    # The DUT digest this point's deck (local) or body (batch) cited in its
    # provenance comment -- "" for a testbench with no DUT. Both backends
    # stamp it from the DUT preparation their grid shared (issue
    # #710), and a publication compares it with its own capture of the DUT
    # (``report.dut_digest_drift``): the simulators open the included file
    # by path, so a digest that no longer matches names a run whose decks
    # do not describe the bytes that were simulated. Not written into the
    # record -- the testbench provenance carries the DUT digest once.
    dut_sha256: str = ""

    def as_dict(self) -> dict:
        record = self.point.as_dict()
        record.update(
            {
                "status": self.status,
                "measurements": self.measurements,
                "seconds": round(self.seconds, 3),
                "deck": self.deck,
                "log": self.log,
            }
        )
        if self.missing:
            record["missing_measurements"] = self.missing
        if self.message:
            record["message"] = self.message
        if self.backend != "local":
            record["backend"] = self.backend
            record["batch_job_id"] = self.job_id
            record["models_staged"] = self.models_staged
        return record


def _measurements_from_lines(lines: Iterable[str]) -> dict[str, float]:
    """The ``m_*`` values in an ngspice transcript already split into lines
    (``str.splitlines``), for readers that share one split of a transcript.

    A reading is a whole value field that is one finite number. A line whose
    field is anything else -- a truncated exponent, an overflow to infinity
    -- is not a reading: the name keeps its last valid one, or stays absent.
    """
    found: dict[str, float] = {}
    for line in lines:
        match = _MEAS_RE.match(line)
        if match:
            try:
                value = float(match.group(2))
            except ValueError:
                continue
            if math.isfinite(value):
                found[match.group(1)] = value
    return found


def parse_measurements(text: str) -> dict[str, float]:
    return _measurements_from_lines(text.splitlines())


def run_point(
    tb: Testbench,
    pdk: Pdk,
    point: PvtPoint,
    workdir: Path,
    timeout_s: int = DEFAULT_TIMEOUT_S,
    log_dir: Path | None = None,
    commands: ControlCommands | None = None,
    pdk_version: str | None = None,
    options: PreparedOptions | None = None,
    dut: PreparedDut | None = None,
    ngspice: str = NGSPICE,
) -> PointResult:
    """Simulate one PVT point. Never raises for simulation failure.

    ``workdir`` holds the generated deck (scratch, disposable). ``log_dir``
    -- when given -- is where the ngspice output lands as
    ``<corner-id>.log``; callers pass the git-ignored stage directory from
    ``evidence_store.stage_dir`` -- raw logs are stored via the artifact
    broker, never committed (see ``sim/README.md``'s "Stored evidence
    (manifest-forward)" block). It defaults to ``workdir`` so a throwaway
    run does not touch the evidence tree. The log is ngspice's
    output with the ``Reference value :`` solver progress trace dropped
    (see ``filter_progress_trace``; a manifest ``options`` entry
    ``"reftrace=1"`` keeps it), and that log text is the one transcript
    the deck's measurements and the error extraction are read from (issue
    #1723): a log holds every line its point's result was parsed from.

    A caller running several points may hand each the control commands,
    options, PDK version and DUT preparation it made once, as ``run_grid``
    hands its workers. A standalone point prepares its own. The result's
    ``dut_sha256`` is the digest the deck cited, whatever the point's
    outcome.

    ``ngspice`` is the executable to launch. A run that reports an engine
    version passes the absolute path ``find_ngspice`` returned with it. The
    default is the bare name, which the launch looks up on PATH from
    ``workdir``.

    ``workdir`` and ``log_dir`` are created here. A ``workdir`` with no
    ``.spiceinit`` is given the PDK's (``pdk.GF180_NGSPICE_INIT``), as
    ``run_grid`` gives its own, so the point binds gf180mcu model bins on any
    host (issue #2181). ngspice reads the first startup file it finds, so
    the point then runs on those settings alone: a ``~/.spiceinit`` is not
    read. A ``.spiceinit`` already in ``workdir`` is left as it is and is
    the startup the point runs on.
    """
    write_local_ngspice_init(workdir, keep_existing=True)
    log_dir = _prepare_log_dir(workdir, log_dir)
    if options is None:
        options = _prepare_options(tb)
    if dut is None:
        dut = _prepare_dut(tb)
    return _simulate_point(
        tb, pdk, point, workdir, log_dir, timeout_s=timeout_s, commands=commands,
        pdk_version=pdk_version, options=options, dut=dut, ngspice=ngspice,
    )


def _prepare_log_dir(workdir: Path, log_dir: Path | None) -> Path:
    """The directory the logs land in, created unless it is ``workdir``.

    ``workdir`` is the default. The startup writer has created it by the
    time either caller gets here.
    """
    if log_dir is None:
        return workdir
    if log_dir != workdir:
        log_dir.mkdir(parents=True, exist_ok=True)
    return log_dir


def _simulate_point(
    tb: Testbench,
    pdk: Pdk,
    point: PvtPoint,
    workdir: Path,
    log_dir: Path,
    *,
    timeout_s: int,
    commands: ControlCommands | None,
    pdk_version: str | None,
    options: PreparedOptions,
    dut: PreparedDut,
    ngspice: str,
) -> PointResult:
    """Compose one point's deck, launch ngspice on it and read the result.

    The simulation ``run_point`` and every ``run_grid`` worker share (see
    ``run_point`` for the deck, the log and the result). It creates no
    directory and writes no startup file: the caller has prepared
    ``workdir``, its ``.spiceinit`` and ``log_dir`` -- a grid once, before
    its first worker starts.
    """
    deck_path = workdir / f"{point.corner_id}.spice"
    log_path = log_dir / point.log_name
    deck_path.write_text(
        compose_deck(tb, pdk, point, commands, pdk_version, options=options, dut=dut)
    )

    started = time.monotonic()
    try:
        proc = subprocess.run(
            [ngspice, "-b", deck_path.name],
            capture_output=True,
            text=True,
            timeout=timeout_s,
            cwd=workdir,
            check=False,
        )
        output = proc.stdout + "\n" + proc.stderr
        returncode = proc.returncode
    except FileNotFoundError as exc:
        raise NgspiceMissing(str(exc)) from exc
    except subprocess.TimeoutExpired:
        elapsed = time.monotonic() - started
        log_path.write_text(f"TIMEOUT after {timeout_s}s\n")
        return PointResult(
            point=point,
            status="error",
            seconds=elapsed,
            deck=deck_path.name,
            log=log_path.name,
            message=f"ngspice timed out after {timeout_s}s",
            dut_sha256=dut.sha256,
        )
    elapsed = time.monotonic() - started
    # One transcript from here on (issue #1723): what the log holds is what
    # the measurement and error scans below read.
    transcript = filter_progress_trace(output, keep=options.keep_progress_trace)
    log_path.write_text(transcript)

    lines = transcript.splitlines()
    measurements = _measurements_from_lines(lines)
    missing = [name for name in tb.measure if name not in measurements]
    message = ""
    if missing:
        first_error = next(
            (line.strip() for line in lines if _ERROR_RE.match(line)), ""
        )
        message = first_error or f"ngspice exit {returncode}, no measurements parsed"

    return PointResult(
        point=point,
        status="failed" if missing else "ok",
        measurements=measurements,
        missing=missing,
        seconds=elapsed,
        deck=deck_path.name,
        log=log_path.name,
        message=message,
        dut_sha256=dut.sha256,
    )


def default_local_jobs() -> int:
    """The worker count for local ngspice runs when no ``-j`` is given."""
    return min(MAX_DEFAULT_LOCAL_JOBS, os.cpu_count() or 2)


def run_grid(
    tb: Testbench,
    pdk: Pdk,
    points: list[PvtPoint],
    workdir: Path,
    jobs: int = 1,
    timeout_s: int = DEFAULT_TIMEOUT_S,
    on_result=None,
    log_dir: Path | None = None,
    pdk_version: str | None = None,
    ngspice: str = NGSPICE,
) -> list[PointResult]:
    """Run every PVT point and return the results in grid order.

    Seed the work directory's ``.spiceinit``, replacing one already there;
    an empty grid stops there. Otherwise prepare the shared deck inputs, then
    ``log_dir`` when it is not the work directory, before launching workers.
    Each worker calls ``on_result``, if supplied, as soon as its point
    finishes.
    A caller that also publishes the PDK revision passes the ``pdk_version``
    it captured; otherwise it is read here. One that publishes the engine
    version passes the ``ngspice`` executable it read that version from, and
    every point launches it (see ``run_point``).
    """
    # Once, before the pool: no concurrent child ever sees a truncated file.
    write_local_ngspice_init(workdir)
    if not points:
        return []
    commands = _control_commands(tb)
    options = _prepare_options(tb)
    dut = _prepare_dut(tb)
    if pdk_version is None:
        pdk_version = pdk.version
    # Once as well: the workers create no directory (issue #2181).
    log_dir = _prepare_log_dir(workdir, log_dir)

    def run_one(point: PvtPoint) -> PointResult:
        result = _simulate_point(
            tb, pdk, point, workdir, log_dir, timeout_s=timeout_s,
            commands=commands, pdk_version=pdk_version, options=options, dut=dut,
            ngspice=ngspice,
        )
        if on_result is not None:
            on_result(result)
        return result

    if jobs <= 1:
        return [run_one(point) for point in points]
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        return list(pool.map(run_one, points))
