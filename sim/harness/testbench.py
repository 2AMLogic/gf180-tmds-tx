"""Testbench manifests.

Testbenches follow the directory convention ratified in ``sim/README.md``:
each experiment gets ``sim/<experiment-slug>/`` and its testbench lives in
that experiment's ``testbench/`` subdirectory:

    sim/<experiment-slug>/testbench/tb.json            the manifest (this module)
    sim/<experiment-slug>/testbench/<something>.spice  a *netlist fragment*

The harness owns ``.include`` (including short forms), ``.lib``, ``.temp``,
``.control``, ``.endc`` and ``.end``. Keeping them out of the fragment lets
the harness sweep one netlist across the whole PVT grid without editing.
The harness supplies these parameters to the fragment.

    vdd_val   the supply for this PVT point (nominal, +tol or -tol)
    vdd_nom   the nominal supply, for ratio-style measurements
    temp_c    the temperature for this PVT point (also set via .temp)
    rate_val  the bit rate in Mbps/lane for this point, when the manifest
              declares a ``rates_mbps`` axis (see below); undeclared
              otherwise, matching every gf180-bandgap-style DC testbench

plus anything in the manifest's ``params`` map.

A manifest may also name a **device under test**::

    sim/<experiment-slug>/testbench/tb.json   {"dut": "sim/dut/tmds_tx_top.spice"}

The DUT is a second fragment holding nothing but ``.subckt`` definitions;
the harness ``.include``s it ahead of the testbench so several testbenches
share one netlist, and so the *same* testbench can be re-run against a
different netlist (a frozen copy, or a post-layout extracted netlist) with
``--dut <path>`` and no edit to the testbench at all. Which netlist a record
was taken against is carried in its **Netlist provenance** field.

## The bit-rate axis and transient solver settings (this repo's adaptation)

Ported from `2AMLogic/gf180-bandgap` (sim/harness/testbench.py). This block's
claims are high-speed transient (eye/jitter) claims against two distinct
ratified operating points (spec/tmds-tx.md §1: 742.5 Mbps/lane target, 270
Mbps/lane fallback) rather than a DC operating point, so a testbench that
measures a transient quantity declares two additional manifest keys neither
sibling harness needs:

    "rates_mbps": [742.5, 270.0]      -- the rate axis (sim/harness/corners.py)
    "transient": {
        "tstep_s": 2e-12,             -- .tran print/plot step
        "tstop_s": 20e-9,             -- .tran stop time
        "tmax_s": 2e-12,              -- .tran internal max timestep ceiling
        "reltol": 1e-6,               -- ngspice .options RELTOL
        "abstol": 1e-9,               -- ngspice .options ABSTOL
        "vntol": 1e-6,                -- ngspice .options VNTOL
        "pattern": "worst-case-101010" -- named stimulus pattern (informative)
    }

``rates_mbps`` is a list of distinct finite numbers, run in the order written.
An omitted or empty list means the bench has no rate axis.

A testbench with a ``rates_mbps`` axis MUST declare ``transient`` (and vice
versa) -- see ``validate_transient`` below. ``sim/README.md``: an
under-resolved ``.tran`` silently flatters an eye diagram, so the solver
settings actually used are evidence, not incidental detail, and
``sim/harness/report.py``/``sim/harness/evidence_lint.py`` require them on
every record whose corner-ids carry a rate token.

## Level-relative transition times (issue #827)

A manifest may declare a ``transitions`` block: the graded edges of one or
more signals, each measured between the 10 % and 90 % points of the swing
that edge actually makes. ``load`` expands the block into ordinary
expression measurements ahead of the manifest's own ``measure`` entries
(``harness/transitions.py`` documents the block and every name it expands
to), so every backend, record and envelope sees plain ``measure`` entries.

## Pad crossings (issue #998)

A manifest may declare a ``crossings`` block: crossing count, edge
displacement and shortest pulse of one or more signals, expanded like
``transitions`` into expression measurements (``harness/crossings.py``).

With ``"check_slots": true``, ``load`` limits each signal's crossing count
to the number of crossings used to find its shortest pulse (issue #2085,
``_with_slot_checks``). By default the block adds no checks.

## Complementary input pairs (issue #2086)

A manifest may declare an ``input_pairs`` block: the complement skew of each
P/N pair it names, and on request each leg's levels, edge counts and edge
times. Each pair's two probes are declared once and ``load`` expands the
block into expression measurements ahead of the manifest's own ``measure``
entries (``harness/crossings.py``).

## One command per measurement (issue #2111)

A ``measure`` entry reaches the deck verbatim as one ``let`` or one raw
``meas`` command. A second ``tran`` behind a line break would replace the
run described by the record's transient settings. After expanding
``transitions``, ``input_pairs`` and ``crossings``, ``load`` checks every
measurement for line breaks. Only ``+`` continuations of a raw ``TRIG``
card are allowed (``_validate_measure_lines``).

## Per-rate transient windows (issue #405)

A transient bench whose operating points need different ``.tran`` windows
(``sim/cml-driver-eye-mask``: one ``tstop`` sized for the 270 Mbps fallback
simulates hundreds of ns of dead time at 742.5 Mbps, where Linux ngspice-47
aborts) may declare the window per rate instead of once::

    "analyses_by_rate": {"742.5": "tran 20e-12 205e-9 0 40e-12"},
    "transient": {
        "tstep_s": 20e-12, "tstop_s": 560e-9,
        "tstop_s_by_rate": {"742.5": 205e-9}, ...
    }

``analyses`` stays the default (used for every point whose rate is not
mapped, and for DC benches); a mapped rate gets its own line. Both keys are
cross-checked against ``transient`` exactly as the default line is
(``validate_transient``): a mapped line's ``tstop`` must equal that rate's
``tstop_s_by_rate`` entry (falling back to ``tstop_s``), so the record's
captured solver settings keep describing the deck that actually ran.

Every ``analyses`` entry and every ``analyses_by_rate`` value is one command
line (issue #2051): an entry holding a line feed or a carriage return is
refused on every bench, so a second command cannot ride behind the one the
cross-check reads. A bench running several commands lists them as separate
``analyses`` entries.
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import operator
import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from itertools import chain
from pathlib import Path

from . import REPO_ROOT
from .corners import (
    DEFAULT_CORNER_SET,
    DEFAULT_NOMINAL_SUPPLY_V,
    DEFAULT_SUPPLY_TOLERANCE,
    DEFAULT_TEMPERATURES_C,
    supply_points,
)
from .crossings import expand as expand_crossings
from .crossings import expand_input_pairs
from .crossings import slot_checks as crossing_slot_checks
from .provenance import RepeatedKeyError, decode_json, digest_and_text, unique_object
from .transitions import expand as expand_transitions

MANIFEST_NAME = "tb.json"

#: Name of the per-experiment subdirectory that holds the testbench, per
#: the directory convention in ``sim/README.md``.
TESTBENCH_DIRNAME = "testbench"

#: A DUT fragment is allowed to pull in sub-netlists of its own (an extracted
#: netlist routinely does), but it must not own the deck: a stray ``.end``
#: would truncate every generated deck at the DUT, and ``.lib`` / ``.temp``
#: would pin the corner the harness is sweeping.
FORBIDDEN_DUT_DIRECTIVES = (".control", ".endc", ".end", ".lib", ".temp")
FORBIDDEN_DIRECTIVES = (*FORBIDDEN_DUT_DIRECTIVES, ".include")

#: Recorded times in report order and their token positions in
#: ``tran tstep tstop [tstart [tmax]]``. The start time is not recorded.
TRAN_TIME_TOKENS = {"tstep_s": 1, "tstop_s": 2, "tmax_s": 4}

#: Optional transient tolerances in deck and record order.
TRAN_TOLERANCES = ("reltol", "abstol", "vntol")

#: The limits a ``checks`` entry can set, each mapped to the strict comparison
#: ``violates(observed, limit)``, in the order a failure of each is reported.
#: A point check is held against every reading of the measurement; a spread
#: check against its ``(max - min) / |mean|`` across the grid, in percent.
#: These two maps are the grading keys' one definition: ``validate_checks``
#: refuses a check carrying any other key, and the grader
#: (``report._evaluate_checks``), the record's limits column and the
#: ``klt sim`` limits projection (``request_inputs.limits_of``) iterate them,
#: so no reader can skip a key the loader accepted as a limit (issue #1980).
POINT_CHECKS: dict[str, Callable[[float, float], bool]] = {
    "min": operator.lt,
    "max": operator.gt,
}
SPREAD_CHECKS: dict[str, Callable[[float, float], bool]] = {
    "max_spread_pct": operator.gt,
    "min_spread_pct": operator.lt,
}

#: Keys a ``checks`` entry may carry that grade nothing.
CHECK_METADATA_KEYS = ("description",)


def configured_limits(spec: dict, kinds: Iterable[str]) -> dict[str, object]:
    """The limits of ``kinds`` that one ``checks`` entry sets, by key and in
    the order ``kinds`` gives them. A key the entry maps to ``null`` is an
    unset limit, like a key it leaves out.

    The one selection of a check's limits (issue #2038): ``validate_checks``
    holds every value it returns to :func:`is_finite_number`, and the grader
    and the ``klt sim`` limits projection take theirs from it too, so a
    value they compare or emit is one the loader vouched for. The grader's
    point limits, its spread limits and the projection each used to filter
    ``is not None`` for themselves, with no check on what remained: a limit
    written ``false`` passed all three, and Python compares it as zero, so
    a 50 % minimum spread held against a flat 0 % sweep read as met.
    """
    return {kind: spec[kind] for kind in kinds if spec.get(kind) is not None}


#: The ngspice transient integration methods ``--solver-method`` may select,
#: each rendered as one ``.options method=<m>`` line: the trapezoidal rule
#: (ngspice's built-in default) and Gear's method. Added for issue #796,
#: whose post-clamp assembly DUT aborts ``cml-driver-eye`` under the
#: trapezoidal rule. Gear does not cure that abort (issue #900: it is a
#: charge discontinuity in ngspice-47's diode model, see
#: ``sim/clamp-diode-charge-step/README.md``); the flag stays as a general
#: selection. A matched pre-/post-layout pair passes the same flag, so
#: their comparison isolates the DUT and leaves the schematic signoff
#: envelope untouched. A bench may
#: instead name the method in its manifest ``options`` -- the flag is for
#: one that does not (``validate_solver_method``).
SOLVER_METHODS = ("trap", "gear")


def is_raw_measure(expr: str) -> bool:
    """Is this ``measure`` entry a raw ``meas`` card (starts with ``TRIG``,
    case-insensitive) rather than a ``let`` vector expression?

    The one classification of a ``measure`` value: the loader's line rule
    (``_validate_measure_lines``), the deck (``runner._is_raw_meas_expr``)
    and the ``klt sim`` translation all read it, so an entry is judged as
    the form it is emitted in.
    """
    return expr.strip().upper().startswith("TRIG ")


def _file_sha256(path: Path) -> str:
    """SHA-256 hex digest of the file's bytes as they are on disk now (uncached)."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


@dataclass(frozen=True)
class SpiceInput:
    """One SPICE input as a single publication captured it: the sha256 of the
    bytes read, and the text ``Path.read_text`` makes of those same bytes."""

    sha256: str
    text: str


@dataclass(frozen=True)
class SpiceInputs:
    """A testbench's SPICE inputs, each captured by one read: the fragment
    and, when the manifest names one, the DUT it includes."""

    netlist: SpiceInput
    dut: SpiceInput | None = None


#: What a directly included file is to its bench (``DirectInclude.role``),
#: as the envelope body's provenance lines and ``verify``'s problems name it.
DUT_ROLE = "DUT"
FRAGMENT_ROLE = "testbench"
#: The PDK's design include, which a batch body names before the bench's own
#: files. It only places them in a report's closure and is never required.
PDK_ROLE = "PDK"


@dataclass(frozen=True)
class DirectInclude:
    """A direct ``.include`` with its path resolved at capture. Looking it
    up again could redirect a reply check to a nested dependency after a
    symlink change. A batch leg also sets ``ignored`` for a file Git ignores,
    which a ``klt sim`` report may leave unnamed (``batch.include_problems``)."""

    role: str
    path: Path
    sha256: str
    ignored: bool = False

    @property
    def repo_path(self) -> str | None:
        """The file's path from the checkout root, ``/``-separated -- how a
        ``klt sim`` report names a file of the checkout -- or ``None`` for a
        file outside it, which a report can identify by digest alone."""
        try:
            return self.path.relative_to(REPO_ROOT).as_posix()
        except ValueError:
            return None


@dataclass
class Testbench:
    directory: Path
    name: str
    netlist: Path
    dut: Path | None = None
    description: str = ""
    claim: str = ""
    subset_reason: str = ""
    nominal_supply_v: float = DEFAULT_NOMINAL_SUPPLY_V
    supply_tolerance: float = DEFAULT_SUPPLY_TOLERANCE
    temperatures_c: tuple[float, ...] = DEFAULT_TEMPERATURES_C
    corners: tuple[str, ...] = (DEFAULT_CORNER_SET,)
    analyses: tuple[str, ...] = ("op",)
    #: Optional per-rate override of ``analyses`` (issue #405): maps a rate
    #: from ``rates_mbps`` to the single analysis line that rate's points
    #: run instead of the default list. Keys are the parsed float rates.
    analyses_by_rate: dict[float, str] = field(default_factory=dict)
    measure: dict[str, str] = field(default_factory=dict)
    params: dict[str, str | float] = field(default_factory=dict)
    checks: dict[str, dict] = field(default_factory=dict)
    options: tuple[str, ...] = ()
    #: The ngspice integration method ``--solver-method`` selected for this
    #: run -- one of ``SOLVER_METHODS``, rendered by
    #: ``runner._prepare_options`` as the deck's one ``.options method=<m>``
    #: line on every point. ``""`` when nothing was selected, and then every
    #: deck, batch body and envelope body renders exactly as it did before
    #: the flag existed (issue #796). Set by ``load`` and held to
    #: ``validate_solver_method`` there and again where the options are
    #: prepared, so a ``Testbench`` built directly meets the same rules.
    solver_method: str = ""
    rates_mbps: tuple[float, ...] = ()
    transient: dict[str, object] = field(default_factory=dict)
    #: The netlist fragment as ``load`` read it -- the very text
    #: ``validate_netlist`` checked, kept so a caller that goes on to render
    #: the fragment uses what was validated instead of reading the file
    #: again (issue #689). Empty on a ``Testbench`` that did not come from
    #: ``load``.
    netlist_text: str = ""
    #: The SHA-256 of the manifest bytes ``load`` parsed -- the bytes the
    #: settings above were derived from -- so ``provenance`` cites that
    #: digest rather than hashing a fresh read of a file an edit may have
    #: replaced in the meantime (issue #704). Empty on a ``Testbench`` that
    #: did not come from ``load``; ``provenance`` then hashes the live file.
    manifest_digest: str = ""

    #: Additional envelope-only axes over numeric deck parameters. Single-point
    #: corner runs use the defaults in params.
    envelope_sweeps: dict[str, tuple[float, ...]] = field(default_factory=dict)

    @property
    def experiment(self) -> str:
        """The ``<experiment-slug>`` this testbench belongs to.

        ``sim/<experiment-slug>/testbench/tb.json`` -> ``<experiment-slug>``.
        """
        return self.directory.parent.name

    def analyses_for_rate(self, rate_mbps: float | None) -> tuple[str, ...]:
        """The analyses a point at ``rate_mbps`` runs (issue #405).

        ``analyses_by_rate`` maps individual declared rates to their own
        analysis line; every other point -- an unmapped rate, a DC bench's
        ``rate_mbps=None`` -- runs the default ``analyses`` list unchanged.
        The single backend composers (``runner.compose_deck``'s control
        block, ``batch.build_swept_request``'s one-analysis request contract,
        the pex request generator) all pick their line through here, so a
        per-rate window applies to every path at once.
        """
        if rate_mbps is not None:
            mapped = self.analyses_by_rate.get(rate_mbps)
            if mapped is not None:
                return (mapped,)
        return self.analyses

    @property
    def effective_solver_method(self) -> str:
        """The explicit run selection, or the method selected by the manifest options."""
        if self.solver_method:
            return self.solver_method
        _, method = _manifest_method(self.options)
        return method

    @property
    def experiment_dir(self) -> Path:
        """``sim/<experiment-slug>/`` -- where records/corners/snapshots live."""
        return self.directory.parent

    @property
    def netlist_sha256(self) -> str:
        return _file_sha256(self.netlist)

    @property
    def manifest_sha256(self) -> str:
        return _file_sha256(self.directory / MANIFEST_NAME)

    @property
    def dut_sha256(self) -> str:
        return "" if self.dut is None else _file_sha256(self.dut)

    def direct_includes(
        self, *, dut_sha256: str | None = None, netlist_sha256: str | None = None
    ) -> tuple[DirectInclude, ...]:
        """The DUT, when present, and the fragment in include order.

        Resolve and hash each file once. A batch leg supplies its already
        resolved paths and digests from the reads it made for the DUT
        provenance line and the check against the validated fragment.
        The envelope writer renders these pairs and both report readers
        check them with ``batch.include_problems`` (issues #2100, #2163).
        """
        def capture(role: str, path: Path, digest: str | None) -> DirectInclude:
            if digest is None:
                path = path.resolve()
                digest = _file_sha256(path)
            return DirectInclude(role, path, digest)

        includes = []
        if self.dut is not None:
            includes.append(capture(DUT_ROLE, self.dut, dut_sha256))
        includes.append(capture(FRAGMENT_ROLE, self.netlist, netlist_sha256))
        return tuple(includes)

    @property
    def dut_path(self) -> str:
        """The DUT netlist as a repo-relative path (absolute if outside the repo)."""
        if self.dut is None:
            return ""
        resolved = self.dut.resolve()
        try:
            return str(resolved.relative_to(REPO_ROOT))
        except ValueError:
            return str(resolved)

    def dut_identity(self) -> tuple[str, str]:
        """The reported DUT path and the provenance class of that path.

        ``sim/README.md`` requires every record to say whether it was taken
        against the schematic netlist or a post-layout extracted one. The
        classification follows the directory the DUT lives in so that a
        post-layout re-run reports itself correctly with no flag to forget:
        anything under ``layout/`` is extracted.
        """
        path = self.dut_path
        if path.startswith("layout/"):
            return path, "extracted"
        if "/frozen/" in path:
            return path, "frozen schematic"
        return path, "schematic"

    @property
    def dut_provenance_class(self) -> str:
        return self.dut_identity()[1]

    def provenance(self, *, inputs: SpiceInputs | None = None) -> dict:
        """``inputs`` is the capture a publication took of this testbench's
        SPICE inputs where it collected provenance (``report.capture_inputs``):
        given, their digests are cited as captured, so the record and the
        snapshot written from the same capture describe the same bytes (issue
        #654). The manifest digest is the one ``load`` took of the bytes it
        parsed (issue #704); on a ``Testbench`` built directly it is a read
        and hash of the live file here, as each SPICE input is when
        ``inputs`` is omitted.
        """
        if inputs is None:
            netlist_sha256, dut_sha256 = self.netlist_sha256, self.dut_sha256
        else:
            netlist_sha256 = inputs.netlist.sha256
            dut_sha256 = inputs.dut.sha256 if inputs.dut is not None else ""
        dut_path, dut_class = self.dut_identity()
        record = {
            "name": self.name,
            "description": self.description,
            "claim": self.claim,
            "experiment": self.experiment,
            "directory": self.directory.name,
            "netlist": self.netlist.name,
            "netlist_sha256": netlist_sha256,
            "manifest_sha256": self.manifest_digest or self.manifest_sha256,
            "dut": dut_path,
            "dut_sha256": dut_sha256,
            "dut_provenance_class": dut_class,
            "nominal_supply_v": self.nominal_supply_v,
            "supply_tolerance": self.supply_tolerance,
        }
        # A manifest option precedes the DUT and testbench includes. Preserve
        # that distinction from the final option emitted for a CLI selection.
        method = self.effective_solver_method
        if method and _runs_tran(self):
            record["solver_method"] = method
            if not self.solver_method:
                record["solver_method_source"] = "manifest options"
        if self.rates_mbps:
            record["rates_mbps"] = list(self.rates_mbps)
            record["transient"] = dict(self.transient)
        return record


def is_finite_number(value: object) -> bool:
    """Whether ``value`` is a number a reading or a coordinate can be: an
    ``int`` or a ``float`` that is finite.

    One rule for a manifest's sweep values here and for a ``klt sim`` report
    corner's measurements and coordinates in ``batch`` and ``klt_envelope``
    (issue #1937). A boolean is not a number although Python counts it as an
    integer, and neither is ``NaN``, an infinity -- what ``json`` decodes an
    out-of-range literal such as ``1e999`` to -- or an integer too large for
    a float.
    """
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:  # an integer too large to convert to a float
        return False


def finite_float(value: object, *, field: str = "value") -> float:
    """Read a finite number or numeric string for a supply or declared time.

    Only strings get converted before the number check. Converting a JSON
    boolean first would turn it into a valid-looking 0.0 or 1.0.
    """
    try:
        number = float(value) if isinstance(value, str) else value
    except ValueError:
        number = None
    if not is_finite_number(number):
        raise ValueError(f"{field} must be a finite number, got {value!r}")
    return float(number)


def _sweep(values: object, name: str, path: Path, *, allow_empty: bool = False) -> tuple:
    """Validate a list of distinct finite numbers, preserving order and types.

    Check the decoded JSON before conversion so a string like ``"125"``
    cannot become three points. An empty ``temperatures_c`` or
    ``envelope_sweeps`` list would leave no points to grade (issue #1993).
    Only ``rates_mbps`` allows an empty list to omit the axis.
    """
    if (
        not isinstance(values, list)
        or (not allow_empty and not values)
        or not all(is_finite_number(v) for v in values)
        or len(set(values)) != len(values)
    ):
        required = "a list" if allow_empty else "a nonempty list"
        raise ValueError(
            f"{path}: {name!r} sweep needs {required} of distinct finite numeric values"
        )
    return tuple(values)


def _line_list(values: object, name: str, path: Path) -> tuple[str, ...]:
    """Check the JSON shape before a bare string can turn into single characters.

    The analysis and solver validators check line boundaries on the resulting
    entries, including those of a directly constructed testbench.
    """
    if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
        raise ValueError(f"{path}: {name!r} must be a list of single-line strings")
    return tuple(values)


def _validate_one_line(tb: Testbench, name: str, key: int | str, entry: str) -> None:
    """An extra line can change the analysis or solver behind the record."""
    if not isinstance(entry, str) or not has_line_break(entry):
        return
    where = f"{name}[{key}]"
    prefix = f"{tb.directory / MANIFEST_NAME}: {where!r} entry {entry!r} holds a line break"
    if name == "options":
        raise ValueError(
            f"{prefix} -- the solver method depends on card order. "
            "Give each .options card its own 'options' entry"
        )
    raise ValueError(
        f"{prefix} -- the checks read an entry as one command line, so text after "
        "the break would reach ngspice unchecked. Give each command its own "
        "'analyses' entry; an 'analyses_by_rate' entry takes one command"
    )


def _rates(values: object, path: Path) -> tuple[float, ...]:
    """The manifest's ``rates_mbps`` axis as floats, in the order written.

    A repeated rate would count its readings twice in envelope grading
    (issue #2042). Check again after conversion because two distinct
    integers can round to the same float.
    """
    rates = _sweep(values, "rates_mbps", path, allow_empty=True)
    return _sweep([float(r) for r in rates], "rates_mbps", path, allow_empty=True)


def _rate_map(
    values: object,
    name: str,
    path: Path,
    parse_value: Callable[[str, object], object] | None = None,
) -> dict:
    """Index one window map by Mbps without changing the manifest's spelling.

    A second key such as "270.0" beside "270" would otherwise replace the
    first window before the analysis and stop time are compared.
    """
    if not isinstance(values, dict):
        raise ValueError(
            f"{path}: {name!r} must be a map keyed by rate, got {type(values).__name__}"
        )
    by_rate = {}
    for key, value in values.items():
        rate = float(key)
        if rate in by_rate:
            raise ValueError(f"{path}: {name!r} has duplicate rate {rate:g} Mbps")
        by_rate[rate] = value if parse_value is None else parse_value(key, value)
    return by_rate


def _require(manifest: dict, key: str, path: Path):
    if key not in manifest:
        raise ValueError(f"{path}: missing required key {key!r}")
    return manifest[key]


def _repeated_key(repeat: RepeatedKeyError, path: Path) -> ValueError:
    """The loader's refusal of ``repeat`` (issue #2031): the manifest at
    ``path``, the key, and what its author does about it."""
    return ValueError(f"{path}: {repeat} -- combine the entries into one")


def _decode_manifest(text: str, path: Path) -> dict:
    """The manifest at ``path`` as :func:`~.provenance.decode_json` reads
    it: a key any of its objects repeats is refused, not resolved to the
    last member as ``json.loads`` would."""
    try:
        return decode_json(text)
    except RepeatedKeyError as repeat:
        raise _repeated_key(repeat, path) from None


def _mapping(value: object, path: Path) -> dict:
    """The object a manifest field names, as the loader reads it.

    A JSON object is used as decoded, every key already distinct. A JSON
    array of pairs -- which ``dict()`` accepted for ``measure``, ``checks``
    and ``transient`` -- becomes the dictionary it stands for through the
    same rule, so a repeated name is refused there too, where ``dict()``
    silently kept its last pair. Other values fail as they did under
    ``dict()``.
    """
    if isinstance(value, dict):
        return value
    try:
        return unique_object(value)
    except RepeatedKeyError as repeat:
        raise _repeated_key(repeat, path) from None


def _measurements(manifest: dict, path: Path) -> dict[str, str]:
    """Check ngspice vector names before merging measurements in evaluation order.

    Explicit expressions can read transition and input-pair measurements.
    Crossings read only node vectors and their own entries, so they come last.
    ngspice lowercases vector names, so a later assignment can overwrite an
    earlier reading even when their JSON keys differ (#2123).
    """
    declared = _mapping(_require(manifest, "measure", path), path)
    if not declared:
        raise ValueError(f"{path}: 'measure' must define at least one measurement")

    groups = {}
    if "transitions" in manifest:
        groups["transitions"] = expand_transitions(manifest["transitions"], str(path))
    if "input_pairs" in manifest:
        groups["input_pairs"] = expand_input_pairs(manifest["input_pairs"], str(path))
    groups["measure"] = declared
    if "crossings" in manifest:
        groups["crossings"] = expand_crossings(manifest["crossings"], str(path))

    first: dict[str, str] = {}
    conflicts: set[str] = set()
    for name in chain.from_iterable(groups.values()):
        if not name.replace("_", "").isalnum():
            raise ValueError(
                f"{path}: measurement name {name!r} must be alphanumeric/underscore "
                "(it becomes an ngspice vector name)"
            )
        key = name.lower()
        if key in first:
            conflicts.update((first[key], name))
        else:
            first[key] = name
    if conflicts:
        message = f"{path}: duplicate measurement names {sorted(conflicts)} (ngspice ignores case)"
        for block, entries in groups.items():
            if block != "measure":
                generated = sorted(name for name in conflicts if name in entries)
                if generated:
                    message += f". {generated} are also expanded by the {block!r} block"
        raise ValueError(message)
    for block, entries in groups.items():
        _validate_measure_lines(path, block, entries)

    leading, *rest = groups.values()
    for group in rest:
        leading.update(group)
    return leading


def _with_slot_checks(checks: dict, derived: dict[str, dict], manifest_path: Path) -> dict:
    """The manifest's ``checks`` with the maxima its ``crossings`` block
    derives from ``slots`` (``crossings.slot_checks``, issue #2085).

    The derived checks come first, in the block's signal order, and the
    manifest's other checks follow in their own. A manifest check on a
    derived name is merged into it: its other limits (a floor that makes the
    signal a negative control) and its own description are kept, and the
    derived description is used only where it wrote none. A ``max`` there is
    refused, ``null`` included: it is a second copy of the search depth, the
    one a changed ``slots`` would leave behind, and an unset one would read
    as switching the derived limit off. Nothing derived (``check_slots``
    absent or false) returns ``checks`` itself, so a bench that does not opt
    in loads exactly as written.

    An entry that is not an object is left for ``validate_checks``, which
    refuses it by name.
    """
    if not derived:
        return checks
    merged: dict = {}
    for name, limit in derived.items():
        own = checks.get(name, {})
        if not isinstance(own, dict):
            continue
        if "max" in own:
            raise ValueError(
                f"{manifest_path}: check {name!r} sets 'max', but 'crossings.check_slots' "
                f"derives that limit from 'crossings.slots' ({limit['max']}) -- remove "
                "the 'max' (its other limits are kept), or drop 'check_slots' to write "
                "the maxima by hand"
            )
        merged[name] = {"max": limit["max"], **own}
        merged[name].setdefault("description", limit["description"])
    for name, spec in checks.items():
        merged.setdefault(name, spec)
    return merged


def resolve_dut(value: str | Path, manifest_dir: Path) -> Path:
    """Locate a DUT netlist named by a manifest or by ``--dut``.

    Repo-relative first (how manifests are written, so they read the same
    from any working directory), then relative to the manifest, then as
    given -- which covers an absolute path to a netlist outside the repo.
    """
    candidate = Path(value)
    tried: list[Path] = []
    for option in (REPO_ROOT / candidate, manifest_dir / candidate, candidate):
        if option.is_file():
            return option.resolve()
        tried.append(option)
    raise FileNotFoundError(
        f"DUT netlist {str(value)!r} does not exist; tried: "
        + ", ".join(str(t) for t in tried)
    )


def locate_manifest(path: str | Path, *, prefer_nested: bool = True) -> Path | None:
    """The ``tb.json`` that ``path`` names, or ``None`` when it names none.

    The one place the directory convention is spelled out for the loader and
    the CLI alike, so neither can accept a layout the other rejects.
    ``path`` may be the manifest itself, its ``testbench/`` directory, or the
    experiment directory above it. By default, a manifest nested in
    ``testbench/`` wins over one placed directly in the directory.

    The CLI sets ``prefer_nested=False`` to accept an explicit manifest or a
    direct layout before probing for a nested one. The loader resolves the
    selected path and then locates its manifest with nested precedence.
    """
    path = Path(path)
    if path.is_file() and path.name == MANIFEST_NAME:
        if not prefer_nested:
            return path
        path = path.parent
    direct = path / MANIFEST_NAME
    nested = path / TESTBENCH_DIRNAME / MANIFEST_NAME
    candidates = (nested, direct) if prefer_nested else (direct, nested)
    for manifest in candidates:
        if manifest.is_file():
            return manifest
    return None


# Read raw .options as separate flags or name=value pairs. Quoted values can
# contain spaces, commas and comment markers. Outside quotes ngspice starts a
# comment at ``;`` or ``//`` anywhere, but at ``$`` only when it opens the
# entry or follows whitespace or a comma: an attached ``$`` is part of its
# word. One attached to a closing quote stays in the option's text, so writing
# the next option after a space cannot turn it into a comment.
_OPTION_COMMENT = r"(?:;|//|(?<![^\s,])\$)"
_OPTION_WORD = rf"""(?:"[^"]*"|'[^']*'|(?:(?!{_OPTION_COMMENT})[^\s,="'])+)"""
_OPTION = re.compile(
    rf"(?P<comment>{_OPTION_COMMENT})"
    rf"|(?P<name>{_OPTION_WORD})(?:\s*=\s*(?P<value>{_OPTION_WORD}))?\$*"
)


def _option_tokens(entry: str) -> Iterator[re.Match[str]]:
    """Each option a raw ``.options`` entry sets, in card order.

    A token's ``name`` and ``value`` groups are as written (``value`` is
    ``None`` for a bare flag) and its whole match is the option's own text.
    The scan ends at the entry's first comment marker. Every reader of a
    manifest ``options`` entry scans it here, so quotes, comments and option
    boundaries have one interpretation.
    """
    for token in _OPTION.finditer(entry):
        if token["comment"]:
            return
        yield token


def _manifest_method(options: Iterable[str]) -> tuple[str | None, str]:
    """Return the raw entry naming method (for diagnostics) and its selection.

    ngspice applies successive .options cards in deck order. Within a single
    card the first valid assignment to a repeated option wins.
    """
    entry = None
    method = ""
    for line in options:
        for token in _option_tokens(line):
            if token["name"].lower() != "method":
                continue
            entry = line
            value = (token["value"] or "").strip('"').lower()
            if value == "gear" or value.startswith("trap"):
                method = "gear" if value == "gear" else "trap"
                break
    return entry, method


def _tran_lines(analyses: Iterable[str]) -> Iterator[tuple[str, list[str]]]:
    """Yield each transient command with its tokens, keeping the line for diagnostics."""
    for line in analyses:
        tokens = line.split()
        if tokens and tokens[0].lower() == "tran":
            yield line, tokens


def _runs_tran(tb: Testbench) -> bool:
    """Does any analysis line this testbench declares run ``tran`` -- the
    default list or a per-rate window? Only a transient deck has an
    integration method for ``--solver-method`` to select."""
    return any(_tran_lines((*tb.analyses, *tb.analyses_by_rate.values())))


def validate_solver_method(tb: Testbench) -> None:
    """Check option card boundaries and any ``--solver-method`` selection.

    ``load`` calls this, and so does ``runner._prepare_options`` -- the one
    place every deck, batch body and envelope body's option lines come from
    -- so a ``Testbench`` built directly meets the same refusals, before any
    point runs or any byte is written. Each entry must be a single card
    for ``_manifest_method`` to apply ngspice's precedence rules. When the
    flag is given:

    * the value is one of ``SOLVER_METHODS``;
    * the flag and the manifest never both select the method;
    * the testbench runs a ``tran`` analysis to which the selection applies.
    """
    for index, entry in enumerate(tb.options):
        _validate_one_line(tb, "options", index, entry)
    if not tb.solver_method:
        return
    manifest_path = tb.directory / MANIFEST_NAME
    method = tb.solver_method
    if method not in SOLVER_METHODS:
        raise ValueError(
            f"{manifest_path}: --solver-method {method!r} is not an ngspice integration "
            f"method; expected one of {', '.join(SOLVER_METHODS)}"
        )
    named, _ = _manifest_method(tb.options)
    if named is not None:
        raise ValueError(
            f"{manifest_path}: --solver-method {method!r} conflicts with the manifest's own "
            f"'options' entry {named!r}: the deck would carry two .options method= lines. "
            "Omit the flag or remove the method from the manifest options"
        )
    if not _runs_tran(tb):
        raise ValueError(
            f"{manifest_path}: --solver-method {method!r} selects a transient integration "
            "method, but this testbench has no 'tran' analysis to apply it to"
        )


def load(
    directory: str | Path, dut: str | Path | None = None, solver_method: str | None = None
) -> Testbench:
    """Load a testbench manifest into a :class:`Testbench`.

    Accepts the experiment directory (``sim/<slug>/``), its ``testbench/``
    subdirectory, or the ``tb.json`` path itself (see ``locate_manifest``).
    ``dut`` overrides the manifest's own ``dut`` key -- the swap point that
    lets one testbench run unedited against a frozen or post-layout
    extracted netlist. ``solver_method`` is ``--solver-method``'s value: the
    ngspice integration method (``SOLVER_METHODS``) every deck of the run
    names (issue #796); ``None`` selects none, and every deck renders as it
    did before the flag existed. A selection the bench cannot honour is a
    load error (``validate_solver_method``).

    A key any object of the manifest repeats is a load error as well,
    raised while the file is decoded: ``json`` would otherwise keep only the
    last member (``provenance.unique_object``, issue #2031).
    """
    directory = Path(directory).resolve()
    manifest_path = locate_manifest(directory)
    if manifest_path is None:
        raise FileNotFoundError(f"no {MANIFEST_NAME} in {directory}")
    directory = manifest_path.parent

    # One read for both the parsed settings and the digest ``provenance``
    # cites (issue #704), so they always describe the same bytes.
    manifest_digest, manifest_text = digest_and_text(manifest_path)
    manifest = _decode_manifest(manifest_text, manifest_path)

    netlist = directory / _require(manifest, "netlist", manifest_path)
    if not netlist.is_file():
        raise FileNotFoundError(f"{manifest_path}: netlist {netlist} does not exist")

    measure = _measurements(manifest, manifest_path)
    slot_checks: dict[str, dict] = {}
    if "crossings" in manifest:
        slot_checks = crossing_slot_checks(manifest["crossings"], str(manifest_path))

    dut_value = dut if dut is not None else manifest.get("dut")
    dut_path = resolve_dut(dut_value, directory) if dut_value else None

    params = manifest.get("params", {})
    if not isinstance(params, dict):
        raise ValueError(
            f"{manifest_path}: 'params' must be a map of parameter -> value, not "
            f"{type(params).__name__}"
        )

    supply = {
        key: finite_float(manifest[key], field=f"{manifest_path}: {key!r}")
        for key in ("nominal_supply_v", "supply_tolerance") if key in manifest
    }
    tb = Testbench(
        directory=directory,
        name=manifest.get("name", directory.parent.name),
        netlist=netlist,
        dut=dut_path,
        description=manifest.get("description", ""),
        claim=manifest.get("claim", ""),
        # A manifest may pre-declare why its grid is a deliberate subset of
        # the mandated PVT matrix (e.g. an axis the testbench sweeps
        # internally). --subset-reason still overrides, and either way the
        # text is copied verbatim into the record: sim/README.md wants the
        # justification *on the record*, not merely in a shell history.
        subset_reason=manifest.get("subset_reason", ""),
        corners=tuple(manifest.get("corners", (DEFAULT_CORNER_SET,))),
        analyses_by_rate=_rate_map(
            manifest.get("analyses_by_rate", {}), "analyses_by_rate", manifest_path
        ),
        measure=measure,
        params=params,
        checks=_with_slot_checks(
            _mapping(manifest.get("checks", {}), manifest_path), slot_checks, manifest_path
        ),
        solver_method=solver_method or "",
        rates_mbps=_rates(manifest.get("rates_mbps", []), manifest_path),
        transient=_mapping(manifest.get("transient", {}), manifest_path),
        manifest_digest=manifest_digest,
        **supply,
    )
    # Check explicit settings with the bench's defaults even when a later
    # CLI override would mask a rail that overflows (issue #2145).
    if supply:
        try:
            supply_points(tb.nominal_supply_v, tb.supply_tolerance)
        except ValueError as exc:
            raise ValueError(f"{manifest_path}: {exc}") from exc
    # Omitted lists keep their dataclass defaults.
    if "analyses" in manifest:
        tb.analyses = _line_list(manifest["analyses"], "analyses", manifest_path)
    if "options" in manifest:
        tb.options = _line_list(manifest["options"], "options", manifest_path)
    if "temperatures_c" in manifest:
        tb.temperatures_c = tuple(
            float(t) for t in _sweep(manifest["temperatures_c"], "temperatures_c", manifest_path)
        )
    for name, values in manifest.get("envelope_sweeps", {}).items():
        if name not in tb.params:
            raise ValueError(f"{manifest_path}: swept parameter {name!r} needs a default in params")
        tb.envelope_sweeps[name] = _sweep(values, name, manifest_path)
    validate_checks(tb)
    tb.netlist_text = validate_netlist(tb)
    validate_dut(tb)
    validate_transient(tb)
    validate_solver_method(tb)
    return tb


class ManifestRefused(ValueError):
    """A testbench :func:`load` refused, as :func:`load_for_command` raises
    it. The text is the loader's own, which names the manifest."""


def load_for_command(
    directory: str | Path, dut: str | Path | None = None, solver_method: str | None = None
) -> Testbench:
    """:func:`load` for a command that reports a refused manifest as one
    line instead of a traceback (``sim/run_envelope.py``,
    ``sim/pex/gen_requests.py``).

    The loader's ``ValueError`` is re-raised as :class:`ManifestRefused`
    with the same text, so the command's boundary can catch the refusal
    alone: any other ``ValueError`` it meets is a defect and keeps its
    traceback. It is still a ``ValueError`` to a caller below the boundary.
    """
    try:
        return load(directory, dut=dut, solver_method=solver_method)
    except ValueError as exc:
        raise ManifestRefused(str(exc)) from exc


#: How a ``measure`` entry may be written, as every refusal of
#: ``_validate_measure_lines`` ends.
_MEASURE_LINE_RULE = (
    "A measurement is one command: write an expression on one line, and continue "
    "a raw 'TRIG' card only with a line feed followed by '+'"
)


def _measure_line_problem(expr: str) -> str | None:
    """Why ``expr`` would not reach ngspice as one command, or ``None`` when
    it would. The text completes "<entry> ..." and is itself one line.

    What ngspice-47 does with each refused form was measured on issue #2111:
    it ends a command at a line feed, joins a following line that starts
    with ``+`` (dropping the ``+``) and drops a carriage return wherever it
    stands. A command of its own is reported ahead of a carriage return.
    """
    if not has_line_break(expr):
        return None
    if not is_raw_measure(expr):
        if "\n" in expr:
            return (
                "is an expression holding a line break, and ngspice would read the "
                "text after it as a separate command or, behind a '+', as a "
                "continuation that drops the '+'"
            )
    else:
        for number, line in enumerate(expr.split("\n")[1:], start=2):
            if not line.lstrip(" \t").startswith("+"):
                return (
                    f"is a raw 'TRIG' card whose line {number} {line!r} does not "
                    "start with '+' and so is not part of the card: ngspice would "
                    "run a command there separately"
                )
    if "\r" in expr:
        return (
            "holds a carriage return, which ngspice drops, joining the text on "
            "either side of it"
        )
    return None


def _validate_measure_lines(path: Path, block: str, entries: dict[str, str]) -> None:
    """Refuse a ``measure`` entry that would reach the deck as more than the
    one command it is emitted as (issue #2111).

    ``runner._control_commands`` puts each value verbatim behind ``let
    m_<name> =`` or ``meas tran m_<name>``, after the analysis. A line break
    inside one therefore started a command of its own there: a second
    ``tran`` with a finer maximum step than ``transient`` declares ran
    unchecked by ``validate_transient``, every later measurement read it,
    and a check the declared run failed was graded as passed against a
    record showing the declared settings.

    One form of line break is one command and stays: a raw ``TRIG`` card
    continued by a line feed and a ``+`` (spaces or tabs may precede the
    ``+``), which ngspice joins into the card. Every line after the first
    must be such a continuation -- a command behind a valid one is refused
    too -- and an expression takes none, because ngspice drops the ``+``
    and evaluates something other than the sum the entry reads as.

    ``block`` is the manifest block ``entries`` come from: ``measure`` itself,
    or one that expands to measurements, which the one-line diagnostic shown
    by ``--list`` then names. Only strings can carry a line break.
    """
    origin = "" if block == "measure" else f" (expanded from the {block!r} block)"
    for key, expr in entries.items():
        problem = _measure_line_problem(expr) if isinstance(expr, str) else None
        if problem is None:
            continue
        raise ValueError(
            f"{path}: 'measure' entry {key!r}{origin} {problem}. "
            f"{_MEASURE_LINE_RULE}"
        )


def validate_checks(tb: Testbench) -> None:
    """Refuse a ``checks`` entry holding a key nothing grades, or a limit
    that is not a number.

    Every reader takes a check's limits by key (``POINT_CHECKS``,
    ``SPREAD_CHECKS``), so a misspelled one -- ``"max "``,
    ``"min_spread_pc"`` -- would load as a field nothing reads: that limit
    would be missing from the verdict, the record and the ``klt sim``
    request alike, and a reading beyond it would pass (issue #1980). Prose
    goes in a ``CHECK_METADATA_KEYS`` field. A key mapped to ``null`` stays
    an unset limit.

    Every limit a check does set (:func:`configured_limits`) is a finite
    number (:func:`is_finite_number`), zero and the smallest subnormal
    included, and stays the ``int`` or ``float`` the manifest wrote. A
    boolean would be compared as 0 or 1 -- ``"min_spread_pct": false`` let a
    flat sweep pass, and ``"max": true`` is a ceiling of 1 -- a quoted
    number would raise inside the grader after the grid had run, and an
    out-of-range literal would reach a ``klt sim`` request as ``Infinity``
    (issue #2038).
    """
    manifest_path = tb.directory / MANIFEST_NAME
    limit_keys = (*POINT_CHECKS, *SPREAD_CHECKS)
    allowed = (*limit_keys, *CHECK_METADATA_KEYS)
    for name, spec in tb.checks.items():
        if not isinstance(spec, dict):
            raise ValueError(
                f"{manifest_path}: check {name!r} must be a map of "
                f"limits, not {type(spec).__name__}"
            )
        unknown = [key for key in spec if key not in allowed]
        if unknown:
            raise ValueError(
                f"{manifest_path}: check {name!r} has unknown key(s) "
                f"{', '.join(map(repr, unknown))} -- a check holds only "
                f"{', '.join(allowed)}, and a misspelled limit would grade nothing"
            )
        for key, limit in configured_limits(spec, limit_keys).items():
            if not is_finite_number(limit):
                raise ValueError(
                    f"{manifest_path}: check {name!r} limit {key!r} must be a finite "
                    f"number, or null to leave it unset, not {_read_as(limit)}"
                )


def _read_as(value: object) -> str:
    """What a decoded manifest value that is not a finite number was read
    as, for a refusal. ``json`` decodes an out-of-range literal such as
    ``1e999`` to an infinity, so that is what the author is shown; an
    integer too large for a float is named rather than quoted, because its
    literal runs to hundreds of digits."""
    if isinstance(value, bool):
        return f"the boolean {json.dumps(value)}"
    if isinstance(value, float):
        return repr(value)  # inf, -inf or nan
    if isinstance(value, int):
        return "an integer too large for a float"
    kinds = {str: "a string", list: "an array", dict: "an object"}
    return kinds.get(type(value), type(value).__name__)


def has_line_break(text: str) -> bool:
    """Whether ``text`` holds a line feed or a carriage return.

    ngspice starts a new line at a line feed and drops a carriage return.
    Either can change what runs for an analysis command, an option card,
    a ``measure`` entry or a ``klt sim`` expression measurement. The one
    break any of them may hold is a raw ``TRIG`` card's ``+`` continuation
    in ``measure`` (``_validate_measure_lines``).
    """
    return "\n" in text or "\r" in text


def normalize_newlines(text: str, source: str | Path) -> str:
    """Return ``text`` with CRLF as LF, refusing any other carriage return.

    ngspice drops every carriage return, so it reads ``.in<CR>c`` as ``.inc``.
    Python ends a line there, which would hide that include from a line scan
    and freeze different text from what ran. ``text`` must be read without
    newline translation, or the carriage returns are gone before this check.
    """
    text = text.replace("\r\n", "\n")
    bare = [
        f"  line {lineno}: {line!r}"
        for lineno, line in enumerate(text.split("\n"), start=1)
        if "\r" in line
    ]
    if bare:
        raise ValueError(
            f"{source}: carriage return outside a CRLF line ending -- ngspice "
            "drops it and joins the text on either side:\n" + "\n".join(bare)
        )
    return text


def digest_and_netlist(path: Path) -> tuple[str, str]:
    """``(sha256, text)`` of ``path``, both from one read: the digest of its
    bytes and the lines ngspice will see."""
    data = path.read_bytes()
    with io.TextIOWrapper(io.BytesIO(data), newline="") as stream:
        return hashlib.sha256(data).hexdigest(), normalize_newlines(stream.read(), path)


def directive_token(line: str) -> str | None:
    """Return the leading SPICE directive, if any, in lowercase.

    ngspice recognizes includes and libraries by their ``.inc`` and ``.lib``
    prefixes. Other directives match whole tokens so ``.ends`` stays distinct
    from ``.end``.
    """
    # A fragment's UTF-8 BOM can land mid-body when PEX inlines it.
    # Ignore it only for recognition, leaving the original card intact.
    line = line.lstrip().removeprefix("\ufeff").lstrip()
    if not line.startswith("."):
        return None
    token = line.split(maxsplit=1)[0].lower()
    if token.startswith(".inc"):
        return ".include"
    if token.startswith(".lib"):
        return ".lib"
    return token


def _offending_directives(text: str, forbidden: tuple[str, ...]) -> list[str]:
    problems: list[str] = []
    for lineno, raw in enumerate(text.splitlines(), start=1):
        if directive_token(raw) in forbidden:
            problems.append(f"  line {lineno}: {raw.strip()}")
    return problems


def _checked_netlist(path: Path, *, dut: bool) -> tuple[str, str]:
    """Return the digest of the raw bytes and the text checked, from one read.

    Only a DUT may include subordinate netlists. Both kinds must use LF or
    CRLF so the scan sees the same cards as ngspice.
    """
    digest, text = digest_and_netlist(path)
    if dut:
        forbidden = FORBIDDEN_DUT_DIRECTIVES
        rule = "a DUT netlist must hold subcircuit definitions only, no"
    else:
        forbidden = FORBIDDEN_DIRECTIVES
        rule = "netlist fragments must not contain"
    problems = _offending_directives(text, forbidden)
    if problems:
        raise ValueError(
            f"{path}: {rule} {', '.join(forbidden)} -- the harness supplies the "
            "models, corner libs, temperature and control block:\n" + "\n".join(problems)
        )
    return digest, text


def read_checked_netlist(path: Path, *, dut: bool) -> str:
    """Read and validate one netlist, returning the text that passed the scan."""
    _, text = _checked_netlist(path, dut=dut)
    return text


def validate_dut(tb: Testbench) -> str | None:
    """Return the SHA-256 of the checked DUT bytes, or ``None`` for a bench without a DUT.

    An xschem export ends in ``.end``; ``.include``-ing that verbatim would
    truncate every generated deck right after the DUT, and the missing
    measurements would look like a convergence failure rather than the
    packaging mistake it is. ``.include`` *is* allowed here -- an extracted
    netlist legitimately pulls in sub-netlists.
    """
    if tb.dut is None:
        return None
    digest, _ = _checked_netlist(tb.dut, dut=True)
    return digest


def validate_netlist(tb: Testbench) -> str:
    """Reject fragments that try to own what the harness owns.

    Catching this here is much friendlier than debugging a duplicated
    ``.end`` or a hardcoded ``.temp 27`` that silently pins every corner to
    room temperature.

    Returns the fragment text that was checked: a caller that renders the
    fragment afterwards uses this text rather than reading the file again,
    so an edit landing between the two reads cannot hand the renderer a
    directive this check never saw (issue #689).
    """
    return read_checked_netlist(tb.netlist, dut=False)


def validate_transient(tb: Testbench) -> None:
    """Enforce the ``rates_mbps`` <-> ``transient`` pairing (module docstring).

    A rate axis with no declared solver settings would let a transient
    record slip through with no timestep/tolerance provenance (exactly what
    ``sim/README.md`` requires be captured); a ``transient`` block with no
    rate axis is a manifest that forgot to say *which* spec operating point
    (742.5 or 270 Mbps/lane) it measures. Every ``tran`` in ``analyses``
    must match ``tstep_s``, ``tstop_s`` and, when declared, ``tmax_s``.
    Per-rate lines (``analyses_by_rate``, issue #405) get the same
    cross-check against that rate's ``transient.tstop_s_by_rate`` entry
    (falling back to ``tstop_s``), and every mapped rate must be one the
    manifest actually declares -- an orphaned or mistyped rate key would
    otherwise silently fall back to the default window at run time.

    Each entry is one command line, with or without ``transient`` settings
    (``_validate_one_line``): the cross-check reads an entry as one command.
    """
    if tb.analyses_by_rate and not tb.rates_mbps:
        raise ValueError(
            f"{tb.directory / MANIFEST_NAME}: 'analyses_by_rate' requires a "
            "'rates_mbps' axis to map rates onto -- got "
            f"{ {f'{r:g}': a for r, a in tb.analyses_by_rate.items()} !r} with "
            f"rates_mbps={list(tb.rates_mbps)!r}"
        )
    if bool(tb.rates_mbps) != bool(tb.transient):
        raise ValueError(
            f"{tb.directory / MANIFEST_NAME}: 'rates_mbps' and 'transient' must be "
            "declared together (a rate axis with no solver-settings provenance, or "
            "solver settings with no declared operating point, are both errors) -- "
            f"got rates_mbps={list(tb.rates_mbps)!r} transient={tb.transient!r}"
        )
    for index, entry in enumerate(tb.analyses):
        _validate_one_line(tb, "analyses", index, entry)
    for rate, entry in tb.analyses_by_rate.items():
        _validate_one_line(tb, "analyses_by_rate", f"{rate:g}", entry)
    if not tb.transient:
        return
    missing = [key for key in TRAN_TIME_TOKENS if key != "tmax_s" and key not in tb.transient]
    if missing:
        raise ValueError(
            f"{tb.directory / MANIFEST_NAME}: 'transient' is missing required key(s) "
            f"{missing} (see sim/harness/testbench.py's module docstring)"
        )

    # ngspice can ignore a boolean option and still exit successfully (#2040).
    for key in TRAN_TOLERANCES:
        if key not in tb.transient:
            continue
        value = tb.transient[key]
        if not isinstance(value, str) and not is_finite_number(value):
            raise ValueError(
                f"{tb.directory / MANIFEST_NAME}: 'transient.{key}' must be a finite "
                f"number or SPICE string, got {value!r}"
            )

    def declared_seconds(key: str, value: object) -> float:
        # Keep numeric strings and the original rate keys intact for provenance.
        return finite_float(value, field=f"{tb.directory / MANIFEST_NAME}: 'transient.{key}'")

    times = {
        key: declared_seconds(key, tb.transient[key])
        for key in TRAN_TIME_TOKENS if key in tb.transient
    }
    _validate_tran_lines(tb, tb.analyses, "analyses", times)
    tstop_by_rate = _rate_map(
        tb.transient.get("tstop_s_by_rate", {}),
        "transient.tstop_s_by_rate",
        tb.directory / MANIFEST_NAME,
        parse_value=lambda key, value: declared_seconds(f"tstop_s_by_rate[{key}]", value),
    )
    for rate in sorted(tb.analyses_by_rate.keys() | tstop_by_rate.keys()):
        _validate_rate_declared(tb, rate)
        line = tb.analyses_by_rate.get(rate)
        if line is None:
            raise ValueError(
                f"{tb.directory / MANIFEST_NAME}: 'transient.tstop_s_by_rate' names "
                f"{rate:g} Mbps but 'analyses_by_rate' has no window for it -- a "
                "declared per-rate tstop nothing runs is exactly the drift this "
                "cross-check exists to catch"
            )
        _validate_tran_lines(
            tb,
            (line,),
            f"analyses_by_rate[{rate:g}]",
            dict(times, tstop_s=tstop_by_rate.get(rate, times["tstop_s"])),
        )


def _validate_rate_declared(tb: Testbench, rate: float) -> None:
    if rate not in tb.rates_mbps:
        raise ValueError(
            f"{tb.directory / MANIFEST_NAME}: per-rate transient window for "
            f"{rate:g} Mbps is not in 'rates_mbps' {list(tb.rates_mbps)!r} -- a "
            "mistyped rate would silently fall back to the default window"
        )


_SPICE_SCALES = {
    "": 1, "t": 1e12, "g": 1e9, "meg": 1e6, "k": 1e3, "m": 1e-3, "mil": 25.4e-6,
    "u": 1e-6, "µ": 1e-6, "n": 1e-9, "p": 1e-12, "f": 1e-15, "a": 1e-18,
}


def _tran_seconds(token: str) -> float:
    """Read a literal time on a ``tran`` line, e.g. 20e-12, 20p or 20ps."""
    match = re.fullmatch(
        r"([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?)"
        r"([a-zµ]*?)(?:s|sec|seconds?)?",
        token.lower(), re.ASCII,
    )
    if not match or match[2] not in _SPICE_SCALES:
        raise ValueError(f"invalid SPICE time {token!r}")
    seconds = float(match[1]) * _SPICE_SCALES[match[2]]
    if not math.isfinite(seconds):
        raise ValueError(f"non-finite SPICE time {token!r}")
    return seconds


def _validate_tran_lines(
    tb: Testbench, analyses: tuple[str, ...], where: str, times: dict[str, float]
) -> None:
    """Require a transient analysis and check every one against this window."""
    manifest_path = tb.directory / MANIFEST_NAME
    tran_lines = list(_tran_lines(analyses))
    if not tran_lines:
        raise ValueError(
            f"{manifest_path}: declares 'transient' settings but {where!r} contains "
            "no 'tran ...' line to apply them to"
        )
    for line, tokens in tran_lines:
        # The line's arguments as seconds, each converted once, in order.
        seconds: list[float] = []
        for key, expected in times.items():
            index = TRAN_TIME_TOKENS[key]
            try:
                # Earlier arguments must be times too: ngspice ignores all after a ';'.
                seconds += map(_tran_seconds, tokens[len(seconds) + 1 : index + 1])
                actual = seconds[index - 1]
            except (IndexError, ValueError) as exc:
                raise ValueError(
                    f"{manifest_path}: 'transient.{key}' requires finite times through "
                    f"argument {index} of {where} line {line!r}"
                ) from exc
            if abs(actual - expected) > 1e-15 + 1e-9 * abs(expected):
                raise ValueError(
                    f"{manifest_path}: 'transient.{key}'={expected!r} does not match "
                    f"the 'tran' line's value {actual!r} in {where} line {line!r}"
                )


def discover(root: str | Path) -> list[Path]:
    """Every experiment directory under ``root`` that owns a testbench.

    Looks for ``<root>/<experiment-slug>/testbench/tb.json`` and returns the
    ``<experiment-slug>`` directories, sorted.
    """
    root = Path(root)
    return sorted(
        p.parent.parent for p in root.glob(f"*/{TESTBENCH_DIRNAME}/{MANIFEST_NAME}")
    )
