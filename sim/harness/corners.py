"""Process / voltage / temperature (and, for a transient bench, bit-rate)
corner definitions for gf180mcu.

Ported from `2AMLogic/gf180-bandgap` (sim/harness/corners.py). That harness is
single-supply (a bandgap has one rail), which matches this repo's own
DR-0002/DR-0003: the driver's output devices and the synthesized digital
domain both run off gf180mcu's 3.3 V core devices, on the same rail, so no
two-rail adaptation (the one `2AMLogic/gf180-gate-driver` needed) applies
here -- ``PvtPoint`` keeps the source harness's single ``vdd`` field
unchanged.

## Process corners (unchanged from gf180-bandgap)

The gf180mcu ngspice model library (``sm141064.ngspice``) does not ship a
single "ss" switch that skews every device. Each device family carries its
own ``.lib`` section:

    MOS      typical | ff | ss | fs | sf
    BJT      bjt_typical | bjt_ff | bjt_ss
    diode    diode_typical | diode_ff | diode_ss
    resistor res_typical | res_ff | res_ss
    MOS cap  moscap_typical | moscap_ff | moscap_ss
    MIM cap  mimcap_typical | mimcap_ff | mimcap_ss

A *named corner* here is therefore a bundle of sections. Section ordering
follows the PDK's own xschem testbenches (MOS first, then passives), and
``design.ngspice`` is always included ahead of them because it defines the
global switch params (``sw_stat_global``, ``mc_skew``, ...) the sections
reference.

## The bit-rate axis (this repo's adaptation)

gf180-bandgap and gf180-gate-driver are both DC/quasi-static designs with no
rate axis. This block's claims are high-speed *transient* claims against two
distinct operating points ratified in ``spec/tmds-tx.md`` §1 -- 742.5 Mbps/
lane (720p60 target) and 270 Mbps/lane (480p fallback) -- and a result taken
at one is not evidence for the other. ``sim/README.md`` documents the
decision this module implements: the bit rate is a **first-class grid axis**,
cross-producted with process x temperature x supply exactly like any other
axis (see ``build_grid``), and its value is carried in ``PvtPoint.rate_mbps``
and rendered as a trailing ``<rate>mbps`` token in ``corner_id`` -- see
``PvtPoint.corner_id`` and ``sim/harness/evidence_lint.py``'s corner-id
grammar. A testbench with no transient rate to sweep (a DC/op-point bench,
same as every gf180-bandgap/gf180-gate-driver testbench) simply declares no
rates and ``PvtPoint.rate_mbps`` is ``None`` for every point -- the corner-id
grammar is unchanged from the source harness in that case.
"""

from __future__ import annotations

import itertools
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from functools import cached_property
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .testbench import Testbench

# Default PVT axes. CLAUDE.md mandates these on every recorded result.
DEFAULT_TEMPERATURES_C: tuple[float, ...] = (-40.0, 27.0, 125.0)
DEFAULT_SUPPLY_TOLERANCE: float = 0.10  # +/-10 %
DEFAULT_NOMINAL_SUPPLY_V: float = 3.3   # gf180mcu 3.3 V flavor -- DR-0002/DR-0003

#: The two ratified operating points (spec/tmds-tx.md §1). Not a "default" in
#: the PVT-axis sense -- a testbench opts into the rate axis explicitly via
#: its manifest's ``rates_mbps`` (sim/harness/testbench.py); these are just
#: the two named values sim/README.md's grammar and lint recognize as the
#: target/fallback spec rows.
RATE_TARGET_MBPS = 742.5   # 720p60 target (10:1 TMDS of 74.25 MHz pixel clock)
RATE_FALLBACK_MBPS = 270.0  # 480p fallback (10:1 TMDS of 27.000 MHz pixel clock)

# The local, batch and Spot runners share the same filename limit.
MAX_BASENAME_BYTES = 255


@dataclass(frozen=True)
class Corner:
    """A named process corner: an ordered list of model ``.lib`` sections."""

    name: str
    sections: tuple[str, ...]
    description: str = ""


def _global_sections(suffix: str) -> tuple[str, ...]:
    """Every device family at ``suffix``, MOS first and then the passives."""
    families = ("res", "bjt", "diode", "moscap", "mimcap")
    return (suffix, *(f"{family}_{suffix}" for family in families))


_TYPICAL = _global_sections("typical")


def _single_family(name: str, family_index: int, description: str) -> Corner:
    """Use the named section for one device family and typical for the rest."""
    sections = list(_TYPICAL)
    sections[family_index] = name
    return Corner(name=name, sections=tuple(sections), description=description)


CORNERS: dict[str, Corner] = {
    "tt": Corner("tt", _TYPICAL, "all device families typical"),
    "ff": Corner("ff", _global_sections("ff"), "all device families fast"),
    "ss": Corner("ss", _global_sections("ss"), "all device families slow"),
    "fs": _single_family("fs", 0, "fast NMOS / slow PMOS, passives typical"),
    "sf": _single_family("sf", 0, "slow NMOS / fast PMOS, passives typical"),
    # Passive-dominated corners: the CML driver's output impedance (the 50 ohm
    # per-leg termination target, DR-0002) rides on resistor sheet rho.
    "res_ff": _single_family("res_ff", 1, "resistors fast (low rho), rest typical"),
    "res_ss": _single_family("res_ss", 1, "resistors slow (high rho), rest typical"),
    "bjt_ff": _single_family("bjt_ff", 2, "BJTs fast, rest typical"),
    "bjt_ss": _single_family("bjt_ss", 2, "BJTs slow, rest typical"),
}

CORNER_SETS: dict[str, tuple[str, ...]] = {
    # Minimum bar for a quick smoke run.
    "tt": ("tt",),
    # The five classic MOS corners -- the default.
    "mos": ("tt", "ff", "ss", "fs", "sf"),
    # Everything: MOS corners plus resistor / BJT skews.
    "full": ("tt", "ff", "ss", "fs", "sf", "res_ff", "res_ss", "bjt_ff", "bjt_ss"),
}
DEFAULT_CORNER_SET = "mos"


def resolve_corners(names: list[str] | tuple[str, ...] | None) -> list[Corner]:
    """Turn a list of corner *or* corner-set names into Corner objects."""
    if not names:
        names = [DEFAULT_CORNER_SET]
    resolved: dict[str, Corner] = {}
    for name in names:
        expanded = CORNER_SETS.get(name, (name,))
        for corner_name in expanded:
            if corner_name in resolved:
                continue
            if corner_name not in CORNERS:
                raise KeyError(
                    f"unknown corner {corner_name!r}; "
                    f"known corners: {', '.join(sorted(CORNERS))}; "
                    f"known sets: {', '.join(sorted(CORNER_SETS))}"
                )
            resolved[corner_name] = CORNERS[corner_name]
    return list(resolved.values())


class RequestCornerError(ValueError):
    """A ``klt sim`` request overrides its grid or has invalid processes or sweep rows."""


def request_corners(processes: object) -> list[Corner]:
    """A ``klt sim`` request's ``corners.process`` entries as the harness
    corners they send, in request order.

    ``klt sim`` loads the ``.lib`` sections an entry lists and labels every
    result of that entry with its ``name``; the report carries the name and
    none of the sections. An entry therefore stands for the named
    :data:`CORNERS` bundle only when its ``sections`` are exactly that
    corner's, in order -- the order is part of a corner (module docstring).
    Read by name alone, the typical bundle sent as ``ss`` is graded as the
    slow corner.

    The one reader of that rule, for the PEX request tests (issue #1938) and,
    through :func:`saved_request_processes`, for every reader of a saved
    request (issues #2107, #2184). It refuses, as
    :class:`RequestCornerError`, the first entry that is not a ``{"name",
    "sections"}`` object, names no harness corner, or lists any sections but
    that corner's -- another corner's, a reordered or shortened list, none,
    or a section read from its own library (``klt sim``'s ``{"lib",
    "section"}`` form). The message says what the request sends and never
    which request, so each caller prefixes the one it read.

    A corner sent twice is returned twice and one never sent is absent:
    which corners a request owes is its caller's grid to compare.
    """
    if not isinstance(processes, list):
        raise RequestCornerError(
            f"corners.process is {processes!r}, not a list of named section bundles"
        )
    sent: list[Corner] = []
    for entry in processes:
        if not isinstance(entry, dict):
            raise RequestCornerError(
                f"corners.process entry {entry!r} is not a named section bundle"
            )
        name = entry.get("name")
        corner = CORNERS.get(name) if isinstance(name, str) else None
        if corner is None:
            raise RequestCornerError(
                f"corners.process names {name!r}, which is not a harness corner"
                f" (known corners: {', '.join(sorted(CORNERS))})"
            )
        sections = entry.get("sections")
        if sections != list(corner.sections):
            raise RequestCornerError(
                f"corner {corner.name!r} sends sections {sections!r},"
                f" not the harness's {list(corner.sections)!r}"
            )
        sent.append(corner)
    return sent


def saved_request_processes(request: object) -> list[str]:
    """Read process names in order after checking the saved envelope grid.

    Both ``verify`` and the duty comparator cross process, temperature and
    aligned parameter rows. Refuse fields that let ``klt sim`` replace,
    filter or expand that product. Each row must also bind the current
    temperature to the same deck parameter as the writer.

    A report gives only the process names. Check their model sections here
    and leave the counts to the caller, since a nominal duty run can send
    just one corner. The verifier prefixes errors with the record ID.
    """
    # The deck emitter imports Corner and PvtPoint from this module.
    from .runner import TEMP_PARAM

    if not isinstance(request, dict):
        request = {}
    if request.get("_explicit_points") is not None:
        raise RequestCornerError(
            "the saved request overrides corners.process with _explicit_points"
        )
    if request.get("exclude") not in (None, []):
        raise RequestCornerError("the saved request's exclude list must be empty")
    for field in ("_regrade", "monte_carlo"):
        if request.get(field) is not None:
            raise RequestCornerError(f"the saved request changes the grid with {field}")

    block = request.get("corners")
    if not isinstance(block, dict):
        block = {}
    for field in block:
        if field not in ("process", "temperature_c", "params", "temperature_param"):
            raise RequestCornerError(f"the saved request has unsupported grid field corners.{field}")
    try:
        sent = request_corners(block.get("process"))
    except RequestCornerError as exc:
        raise RequestCornerError(f"the saved request's {exc}") from exc
    binding = block.get("temperature_param")
    if binding != TEMP_PARAM:
        raise RequestCornerError(
            f"the saved request's corners.temperature_param is {binding!r}, expected {TEMP_PARAM!r}"
        )
    return [corner.name for corner in sent]


_TEMPERATURE_TOKEN = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", re.ASCII)


def request_temperatures(values: object) -> tuple[float, ...]:
    """Read the temperatures before a set of points can hide a repeat.

    klt writes the original string into the ngspice deck. Check the whole
    token before float() can accept whitespace, underscores or non-ASCII digits.
    Compare numeric values so that 27 and "27" describe one coordinate.
    For integral temperatures, klt 0.10.0 builds the corner ID by calling
    int() on the original value, which accepts "27" but fails on "27.0".
    """
    from .testbench import finite_float

    field = "the saved request's corners.temperature_c"
    if not isinstance(values, list) or not values:
        raise RequestCornerError(f"{field} must be a nonempty list")
    temperatures = []
    for value in values:
        if isinstance(value, str) and not _TEMPERATURE_TOKEN.fullmatch(value):
            raise RequestCornerError(f"{field} contains {value!r}, expected a single ASCII decimal")
        try:
            temperature = finite_float(value, field=field)
        except ValueError as exc:
            raise RequestCornerError(str(exc)) from exc
        if isinstance(value, str) and temperature.is_integer():
            try:
                int(value)
            except ValueError as exc:
                raise RequestCornerError(
                    f"{field} contains an invalid integer string {value!r} (use {int(temperature)})"
                ) from exc
        temperatures.append(temperature)
    if len(set(temperatures)) != len(temperatures):
        raise RequestCornerError(f"{field} contains repeated temperatures: {values!r}")
    return tuple(temperatures)


def request_param_rows(params: object, *names: str) -> list[tuple[float, ...]]:
    """Read aligned ``corners.params`` rows in the caller's column order.

    All columns must align, even when a caller reads only some of them.
    Check uniqueness on the requested coordinates (all columns by default)
    before expanding into a set, which would hide a duplicate (#2187).
    Individual values can repeat. Rows count from one.
    """
    # testbench imports the default axes from this module.
    from .testbench import is_finite_number

    if not isinstance(params, dict) or not params:
        raise RequestCornerError("corners.params must contain sweep columns")
    for name, column in params.items():
        if not isinstance(column, list):
            raise RequestCornerError(f"corners.params.{name} must be a list")
    if len({len(column) for column in params.values()}) != 1:
        sizes = ", ".join(f"{name}={len(column)}" for name, column in params.items())
        raise RequestCornerError(f"corners.params columns have different lengths: {sizes}")
    names = names or tuple(params)
    try:
        columns = [params[name] for name in names]
    except KeyError as exc:
        raise RequestCornerError(f"corners.params is missing {exc}") from exc
    if not columns[0]:
        raise RequestCornerError("corners.params contains no rows")

    first: dict[tuple[float, ...], int] = {}
    for index, row in enumerate(zip(*columns), start=1):
        if not all(is_finite_number(value) for value in row):
            raise RequestCornerError(f"corners.params row {index} must contain finite numbers")
        if row in first:
            values = ", ".join(f"{name}={value}" for name, value in zip(names, row))
            raise RequestCornerError(
                f"corners.params row {index} repeats row {first[row]} ({values})"
            )
        first[row] = index
    return list(first)


def supply_points(
    nominal_v: float = DEFAULT_NOMINAL_SUPPLY_V,
    tolerance: float = DEFAULT_SUPPLY_TOLERANCE,
) -> list[float]:
    """Nominal supply and its +/- tolerance rails, low to high.

    Two finite inputs can still overflow when multiplied. Check the
    actual voltages before rounding, including on a preview.
    """
    rails = (nominal_v,) if tolerance <= 0 else (
        nominal_v * (1.0 - tolerance), nominal_v, nominal_v * (1.0 + tolerance)
    )
    if not math.isfinite(tolerance) or not all(map(math.isfinite, rails)):
        raise ValueError(
            f"'nominal_supply_v'={nominal_v!r} and 'supply_tolerance'={tolerance!r} "
            "must produce finite supply rails"
        )
    return [round(v, 6) for v in rails]


def format_axis_label(value: float) -> str:
    """Print temperature and rate labels with ``:g`` precision and no exponent.

    Expand only the rounded text so the corner id and record keep the same
    six significant digits even when ``:g`` switches to scientific notation.
    """
    text = f"{value:g}"
    return format(Decimal(text), "f") if "e" in text else text


def format_corner_id(process: str, temp_c: float, vdd: float) -> str:
    """The rateless ``<process>_<temp>c_<supply>v`` corner id from
    ``sim/README.md``: ``("tt", 27.0, 3.3)`` -> ``tt_27c_3.30v``.

    The one rule for these three fields: every writer of a corner id over a
    numeric supply rail calls it, so the temperature and supply fields
    cannot drift between writers. ``process`` is the id's whole process
    field, underscore-separated tokens included (a Monte Carlo sample label
    rides there: ``tt_mc001``). ``PvtPoint.corner_id`` builds on it and
    appends the optional ``<rate>`` field.
    """
    return f"{process}_{format_axis_label(temp_c)}c_{vdd:.2f}v"


@dataclass(frozen=True)
class PvtPoint:
    """One point in the PVT (or PVT x rate) grid -- exactly one ngspice
    invocation."""

    corner: Corner
    temp_c: float
    vdd: float
    rate_mbps: float | None = None

    @cached_property
    def corner_id(self) -> str:
        """The ``<process>_<temp>c_<supply>v[_<rate>mbps]`` id from
        ``sim/README.md``.

        This is the ratified corner naming for evidence records: the raw log
        for this point is ``<corner-id>.log`` -- for manifest-forward runs as
        the manifest entry name
        ``sim/<experiment-slug>/corners/<record-id>/<corner-id>.log``, for
        legacy records as the committed
        ``corners/<record-id>/<corner-id>.log`` (e.g.
        ``ss_-40c_2.97v.log`` for a DC/op-point bench,
        ``tt_27c_3.30v_742p5mbps.log`` for a transient bench swept over the
        rate axis). The trailing ``<rate>`` field is present only when
        ``rate_mbps`` is set -- omitting it for every non-transient testbench
        keeps this identical to the un-adapted gf180-bandgap grammar.

        A point and its :class:`Corner` are frozen, so the id cannot change
        over the point's lifetime: the string is formatted once on first
        access and reused by every later consumer of the same point (the
        runner's deck and log names, the batch backend's file and request
        names, the report's checks and Markdown). A replacement point
        (:func:`dataclasses.replace`) is a new instance and formats its own.
        """
        base = format_corner_id(self.corner.name, self.temp_c, self.vdd)
        if self.rate_mbps is None:
            return base
        rate = format_axis_label(self.rate_mbps).replace(".", "p")
        return f"{base}_{rate}mbps"

    @property
    def deck_name(self) -> str:
        """The local deck's basename, also used to check the grid before dispatch."""
        return f"{self.corner_id}.spice"

    @property
    def log_name(self) -> str:
        """``<corner-id>.log``: the one name of this point's raw log.

        Every writer of a point's log name calls this -- the local runner's
        log path, the batch backend's results and transcripts, and the
        evidence store's log inventory (which a Spot campaign shares) -- so
        none can spell it differently from the others. The name carries the
        corner id's precision, not the point's: two points whose axes differ
        only where the id rounds (3.2967 V and 3.3 V both print ``3.30v``)
        share a name, which is what
        :meth:`ResolvedGrid.points_with_distinct_logs` refuses.
        """
        return f"{self.corner_id}.log"

    def as_dict(self) -> dict:
        record = {
            "corner": self.corner.name,
            "corner_sections": list(self.corner.sections),
            "temp_c": self.temp_c,
            "vdd": self.vdd,
            "corner_id": self.corner_id,
        }
        if self.rate_mbps is not None:
            record["rate_mbps"] = self.rate_mbps
        return record


def build_grid(
    corners: list[Corner],
    temperatures: list[float] | tuple[float, ...],
    supplies: list[float],
    rates_mbps: list[float] | tuple[float, ...] | None = None,
) -> list[PvtPoint]:
    """Full factorial P x V x T (x rate, when given) grid, in a stable,
    reproducible order.

    ``rates_mbps`` is ``None`` (not an empty list) for a testbench with no
    rate axis -- every :class:`PvtPoint` then carries ``rate_mbps=None`` and
    ``corner_id`` renders exactly as the un-adapted source harness would.
    Passing ``rates_mbps=()`` is rejected rather than silently producing zero
    points, since that is almost always a caller bug (an empty override list)
    rather than an intentional "no rate axis".
    """
    if rates_mbps is not None and len(rates_mbps) == 0:
        raise ValueError(
            "rates_mbps must be None (no rate axis) or a non-empty sequence, not []"
        )
    rate_values: list[float | None] = list(rates_mbps) if rates_mbps is not None else [None]
    points = [
        PvtPoint(
            corner=corner,
            temp_c=float(temp),
            vdd=float(vdd),
            rate_mbps=(None if rate is None else float(rate)),
        )
        for corner, temp, vdd, rate in itertools.product(
            corners, temperatures, supplies, rate_values
        )
    ]
    return points


class PointNameError(ValueError):
    """The grid cannot give each point a usable deck and log name."""


class LogNameCollision(PointNameError):
    """Two or more points of one grid would write the same raw log."""


def _describe_point(point: PvtPoint) -> str:
    """A point's axes as asked, to every digit the user gave them -- ``tt
    27.00001c 3.3v`` -- so two points whose ids agree show where they differ
    (or that they are the same point twice)."""
    text = f"{point.corner.name} {point.temp_c!r}c {point.vdd!r}v"
    if point.rate_mbps is not None:
        text += f" {point.rate_mbps!r}mbps"
    return text


@dataclass(frozen=True)
class ResolvedGrid:
    """Resolved manifest-plus-override PVT (x rate) axes and ordered points."""

    corners: tuple[Corner, ...]
    temperatures_c: tuple[float, ...]
    nominal_supply_v: float
    supply_tolerance: float
    supplies: tuple[float, ...]
    rates_mbps: tuple[float, ...] | None
    points: tuple[PvtPoint, ...]

    @property
    def pvt_dimensions(self) -> str:
        """The P x T x V axis counts, as worded in generated body headers."""
        return (
            f"{len(self.corners)} process corners x"
            f" {len(self.temperatures_c)} temperatures x {len(self.supplies)} supplies"
        )

    def points_with_distinct_logs(self) -> list[PvtPoint]:
        """The grid's points in order, once their filenames fit and are distinct.

        Runners write one log per corner id. A repeated id could overwrite
        a log or let envelope verification count one result twice. Even
        distinct values can share an id under a tight ``--supply-tol``
        (3.2967, 3.3 and 3.3033 V all print as ``3.30v``).

        Report the first log name to repeat in grid order and every point
        that shares it. Envelope and PEX generation use the full grid
        without this check.
        """
        # log_name adds a fixed suffix, so compare the cached ids directly.
        seen: set[str] = set()
        for point in self.points:
            # The .spice suffix is longer than .log. Check the full basename
            # here because expanding an exponent can add hundreds of digits.
            size = len(point.deck_name.encode())
            if size > MAX_BASENAME_BYTES:
                raise PointNameError(
                    f"{_describe_point(point)} needs a {size}-byte .spice filename"
                    f" after decimal expansion, exceeding the {MAX_BASENAME_BYTES}-byte limit"
                )
            cid = point.corner_id
            if cid in seen:
                sharing = [p for p in self.points if p.corner_id == cid]
                raise LogNameCollision(
                    f"{len(sharing)} grid points would write one log, {point.log_name}: "
                    + ", ".join(_describe_point(p) for p in sharing)
                    + ". A corner id prints each axis at a fixed precision, so"
                    " give these points values that spell distinct corner ids."
                )
            seen.add(cid)
        return list(self.points)


def resolve_grid(
    tb: Testbench,
    *,
    corners: Sequence[str] | None = None,
    corner_set: str | None = None,
    temperatures_c: Sequence[float] | None = None,
    nominal_supply_v: float | None = None,
    supply_tolerance: float | None = None,
    rates_mbps: Sequence[float] | None = None,
) -> ResolvedGrid:
    """Resolve a testbench manifest's PVT (x rate) axes with optional overrides.

    Shared by ``cli.run`` and ``spot_campaign.default_grid`` so both runners
    interpret manifest defaults identically and build the same stable Cartesian
    grid via :func:`build_grid`.

    ``rates_mbps`` overrides a rate axis the manifest declares; it cannot add
    one. A bench with no ``rates_mbps`` runs the same analysis whatever rate a
    point is labelled with, so an override there would repeat one measurement
    under each label and is refused (issue #1984) -- the opt-in the loader
    enforces on the manifest (``testbench.validate_transient``), held here on
    the grid as well.
    """
    corner_names = (
        list(corners)
        if corners
        else ([corner_set] if corner_set else list(tb.corners))
    )
    resolved_corners = resolve_corners(corner_names)
    resolved_temps = (
        tb.temperatures_c
        if temperatures_c is None
        else tuple(float(t) for t in temperatures_c)
    )
    nominal = float(
        tb.nominal_supply_v if nominal_supply_v is None else nominal_supply_v
    )
    tolerance = float(
        tb.supply_tolerance if supply_tolerance is None else supply_tolerance
    )
    supplies = supply_points(nominal, tolerance)
    resolved_rates: tuple[float, ...] | None = tb.rates_mbps or None
    if rates_mbps is not None:
        if resolved_rates is None:
            raise ValueError(
                f"{tb.name}: --rates overrides a 'rates_mbps' axis, and this "
                "testbench's manifest declares none -- its analyses do not depend "
                "on a bit rate, so each rate would repeat the same measurement "
                "under another label; drop --rates"
            )
        resolved_rates = tuple(float(r) for r in rates_mbps)
    points = build_grid(resolved_corners, resolved_temps, supplies, resolved_rates)
    return ResolvedGrid(
        corners=tuple(resolved_corners),
        temperatures_c=resolved_temps,
        nominal_supply_v=nominal,
        supply_tolerance=tolerance,
        supplies=tuple(supplies),
        rates_mbps=resolved_rates,
        points=tuple(points),
    )
