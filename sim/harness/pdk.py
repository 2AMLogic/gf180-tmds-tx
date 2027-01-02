"""gf180mcu PDK discovery.

No PDK path is ever hardcoded into a netlist or a testbench. Everything
resolves through this module so that the harness runs unchanged on a
developer box, a CI runner, or a fresh agent container.

Resolution order (first hit wins):

1. ``GF180_PDK_PATH``   -- absolute path to the *variant* directory
                           (the one containing ``libs.tech/``), e.g.
                           ``~/.volare/gf180mcuD``.
2. ``PDK_ROOT`` (+ ``PDK``, default ``gf180mcuD``) -- the conventional
                           open_pdks / volare / OpenLane environment.
3. ``sim/pdk.local.json`` -- machine-local override, git-ignored.
4. ``sim/pdk.json``      -- committed defaults: variant + search roots.
5. Built-in search roots -- ``~/.ciel``, ``~/.volare``, ``/usr/share/pdk``,
                           ``/usr/local/share/pdk``, ``~/share/pdk``,
                           ``/opt/pdk``: the ciel store, then the volare
                           store, then the open_pdks install prefixes.

``~/.ciel`` is searched ahead of ``~/.volare`` because that is the order
``klt pdk find`` uses: on a host that holds both, the harness and klt read
the same install (issue #906). Every other install of the variant that the
order above would have reached after the chosen one is *shadowed*, and
resolution says so on stderr, naming the chosen install and each shadowed
one with its path and open_pdks revision -- for an install named through
``GF180_PDK_PATH`` or ``PDK_ROOT`` too, as klt does. Installs are compared
by resolved path, so one install reached twice (a root named twice, or two
symlinks into one versions directory) is not shadowed.

Two ways in, one resolver. ``find_pdk`` is ordinary discovery: the variant
is ``PDK``, else the config files', else the default.
``find_pinned_pdk`` is what a Spot campaign uses: the variant is the
committed ``sim/pdk.json``'s alone -- whatever the image exports as ``PDK``
-- and that one read of the file also supplies the search roots, over which
``sim/pdk.local.json`` is overlaid. A missing or malformed committed config
is refused there; it never falls through to the built-in default.
:data:`PINNED_PDK` is neither: it is the offline stand-in a *committed*
``klt sim`` request is written against (the item 5 envelope, the PEX
generator and the item 6 yield writer), pinned to ``DEFAULT_VARIANT`` and
naming no install, so what a signoff campaign names in its ``models`` block
never depends on the host that wrote it.

Ported from `2AMLogic/gf180-bandgap` (sim/harness/pdk.py) via
`2AMLogic/gf180-gate-driver`: PDK resolution has nothing to do with supply
rails or transient stimulus, so neither sibling's adaptation touches this
module's *logic*, and this repo's own transient/rate-axis adaptation
(sim/harness/corners.py, sim/harness/testbench.py) does not need to either.
The one deviation from "unchanged" is ``DEFAULT_VARIANT`` itself, below --
this repo's own DR-0010 (`spec/decisions/0010-pdk-variant.md`, issue #9)
pins `gf180mcuD` for this block specifically (per the operator's amendment
ruling, 2026-08-19T04:35:28Z -- every observed tape-out path for these
canaries runs through wafer.space's `gf180mcuD` shuttle stack), distinct
from whatever default either sibling repo carries for its own.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import chain
from pathlib import Path

from . import REPO_ROOT, SIM_DIR  # noqa: F401 -- REPO_ROOT stays a module attribute
from .provenance import decode_json

DEFAULT_VARIANT = "gf180mcuD"

COMMITTED_CONFIG = "pdk.json"
LOCAL_CONFIG = "pdk.local.json"

#: gf180mcu's MOS models select bins by per-finger width (W/NF), so ngspice
#: must start with ``wnflag`` set, and the solver is pinned single-threaded
#: for reproducible point-to-point runs. ngspice reads these interactive
#: ``set`` commands from a ``.spiceinit`` in the working directory (then
#: ``~/.spiceinit``) *before* it opens the deck -- a ``set`` inside the
#: deck's own ``.control`` block runs only after model binding has already
#: failed (measured on ngspice-47, issue #415: 0/31 measurements with no
#: startup file and 0/31 with the setting first in ``.control``, 31/31 with
#: it in the working directory's ``.spiceinit``). Every path that starts
#: ngspice therefore seeds its startup from this one tuple instead of
#: relying on the host: the batch and PEX request builders ship it as
#: ``options.ngspice_init``, and the local launchers (the grid runner, a
#: standalone ``runner.run_point`` and the diagnostics) write it into
#: ngspice's working directory as ``.spiceinit`` through
#: :func:`write_local_ngspice_init`. ngspice reads the first startup file it
#: finds, so a working directory that holds one never reaches
#: ``~/.spiceinit`` (measured on ngspice-47, issue #2181).
GF180_NGSPICE_INIT = ("set wnflag=1", "set num_threads=1")


def write_local_ngspice_init(workdir: Path, *, keep_existing: bool = False) -> None:
    """Create ``workdir`` and write ``GF180_NGSPICE_INIT`` as its ``.spiceinit``.

    Call before launching ngspice with ``workdir`` as its working directory.
    It rewrites the file, so launchers that share a directory call it once,
    before any of them starts.

    ``keep_existing`` is for a launcher that does not own the directory (a
    standalone ``runner.run_point``, issue #2181): the file is created only
    where there is none, and whatever is already at that name is left as the
    caller put it. A later call then never rewrites a file a running ngspice
    may be reading. The creation itself is not atomic, so a caller that
    starts several launches at once in a fresh directory still seeds it
    first.
    """
    workdir.mkdir(parents=True, exist_ok=True)
    startup = workdir / ".spiceinit"
    text = "\n".join(GF180_NGSPICE_INIT) + "\n"
    if not keep_existing:
        startup.write_text(text)
        return
    try:
        with startup.open("x") as created:
            created.write(text)
    except FileExistsError:
        pass

#: The device model library and the design include that precedes it, each
#: PDK-relative (under the variant directory) so a ``klt sim`` request field
#: carries it verbatim. The ``Pdk`` properties, the install probe and its
#: diagnostic, and the PEX and signoff request writers all name these two.
GF180_NGSPICE_MODEL_LIB = "libs.tech/ngspice/sm141064.ngspice"
GF180_NGSPICE_DESIGN_INCLUDE = "libs.tech/ngspice/design.ngspice"

# Search roots used when nothing else pins the PDK down, in the order they
# are searched. Each is a directory that is expected to *contain* variant
# directories (gf180mcuA..D). ``~/.ciel`` comes before ``~/.volare`` so that a
# host holding both resolves the install ``klt pdk find`` resolves (issue
# #906). The order is written down in the module docstring, INSTALL_HINT,
# sim/harness/README.md and sim/pdk.json's _comment; sim/tests holds them to
# this tuple.
BUILTIN_SEARCH_ROOTS = (
    "~/.ciel",
    "~/.volare",
    "/usr/share/pdk",
    "/usr/local/share/pdk",
    "~/share/pdk",
    "/opt/pdk",
)

INSTALL_HINT = """\
gf180mcu PDK not found.

Install it with volare (recommended, ~5 GB):

    pip install volare
    volare enable --pdk gf180mcu <version-hash>     # see: volare ls-remote --pdk gf180mcu

volare installs into ~/.volare/<variant> and this harness finds it there
automatically. The built-in search roots, in the order they are searched:

    %s

If your PDK lives somewhere else, point the harness at it:

    export GF180_PDK_PATH=/path/to/gf180mcuD        # variant dir, contains libs.tech/
    # or the conventional pair:
    export PDK_ROOT=/path/to/pdk-root
    export PDK=gf180mcuD

...or commit-free machine-local config in sim/pdk.local.json:

    {"variant": "gf180mcuD", "search_roots": ["/my/pdks"]}
""" % ", ".join(BUILTIN_SEARCH_ROOTS)


class PdkNotFound(RuntimeError):
    """Raised when no usable gf180mcu install can be located."""


class PdkConfigError(RuntimeError):
    """Raised for a missing required config or an unreadable or malformed one."""


@dataclass(frozen=True)
class Pdk:
    """A located gf180mcu install."""

    path: Path          # .../gf180mcuD
    variant: str        # gf180mcuD
    source: str         # how we found it (for provenance in results)

    @property
    def ngspice_dir(self) -> Path:
        return self.model_lib.parent

    @property
    def xschem_dir(self) -> Path:
        return self.path / "libs.tech" / "xschem"

    @property
    def design_include(self) -> Path:
        """Global switches / corner params. Must be included before models."""
        return self.path / GF180_NGSPICE_DESIGN_INCLUDE

    @property
    def model_lib(self) -> Path:
        """Main device model library (``.lib <section>`` sections)."""
        return self.path / GF180_NGSPICE_MODEL_LIB

    @property
    def version(self) -> str:
        """open_pdks commit recorded by volare, or 'unknown'.

        ``SOURCES`` is read once: its named ``open_pdks`` entry wins, and the
        same text supplies the legacy first-line form when there is none.
        """
        sources = self.path / "SOURCES"
        if sources.is_file():
            text = sources.read_text()
            for line in text.splitlines():
                parts = line.split()
                if len(parts) >= 2 and parts[0] == "open_pdks":
                    return parts[1]
            stripped = text.strip()
            if stripped:
                return stripped.splitlines()[0].strip()
        return "unknown"

    def provenance(self) -> dict:
        return {
            "path": str(self.path),
            "variant": self.variant,
            "open_pdks_version": self.version,
            "discovered_via": self.source,
        }


#: The offline stand-in a committed ``klt sim`` request is written against
#: (``harness.klt_envelope``, ``sim/pex/gen_requests.py`` and
#: ``sim/cml-driver-mismatch/run_yield.py``): no install is looked up, so the
#: request's ``models`` block names ``DEFAULT_VARIANT`` (DR-0010's) and the
#: two PDK-relative paths above whatever the host has installed or exports.
#: Its ``path`` exists on no host; a request is *run* against an install that
#: ``find_pdk`` or ``find_pinned_pdk`` resolved.
PINNED_PDK = Pdk(path=Path("/nonexistent") / DEFAULT_VARIANT, variant=DEFAULT_VARIANT, source="pinned")


def _is_valid_variant_dir(path: Path) -> bool:
    return (path / GF180_NGSPICE_MODEL_LIB).is_file()


def _read_config(path: Path, *, required: bool = False) -> dict:
    """Read one JSON object with unique keys. Only Spot requires the committed file."""
    try:
        config = decode_json(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        if required:
            raise PdkConfigError(
                f"{path} is missing: the committed config pins the PDK variant"
            ) from exc
        return {}
    except OSError as exc:
        raise PdkConfigError(f"cannot read {path}: {exc}") from exc
    except ValueError as exc:
        raise PdkConfigError(f"{path} is not valid JSON: {exc}") from exc
    if not isinstance(config, dict):
        raise PdkConfigError(f"{path} is not a JSON object")
    return config


def _merge_local(config: dict, sim_dir: Path) -> dict:
    """Overlay ``sim/pdk.local.json`` on ``config`` (local wins)."""
    return {**config, **_read_config(sim_dir / LOCAL_CONFIG)}


def _expand(path: str) -> Path:
    return Path(os.path.expandvars(os.path.expanduser(path)))


def _candidates(variant: str, config: dict) -> list[tuple[Path, str]]:
    """Where the resolution order looks for ``variant`` once
    ``GF180_PDK_PATH`` is out of the way, in order, each as ``(path,
    source)``: ``PDK_ROOT``, then ``config``'s ``search_roots``, then the
    built-in ones."""
    candidates = []
    pdk_root = os.environ.get("PDK_ROOT")
    if pdk_root:
        candidates.append((_expand(pdk_root) / variant, "PDK_ROOT"))
    for root in chain(config.get("search_roots") or (), BUILTIN_SEARCH_ROOTS):
        candidates.append((_expand(root) / variant, f"search_root:{root}"))
    return candidates


def _shadowed(chosen: Pdk, later: Iterable[tuple[Path, str]]) -> list[Pdk]:
    """The installs of ``chosen``'s variant among ``later`` that are not
    ``chosen`` itself, each once, in order.

    Installs are told apart by resolved path: the same directory reached
    through another root or another symlink is the same install. Looking
    past the chosen install is advisory, so a place that cannot be probed is
    passed by instead of failing a resolution that has already succeeded.
    """
    seen = {chosen.path.resolve()}
    shadowed = []
    for path, source in later:
        try:
            if not _is_valid_variant_dir(path):
                continue
            resolved = path.resolve()
        except OSError:
            continue
        if resolved not in seen:
            seen.add(resolved)
            shadowed.append(Pdk(path=path, variant=chosen.variant, source=source))
    return shadowed


def _describe(pdk: Pdk) -> str:
    """One install as the shadow warning names it: path, open_pdks revision
    and how it was reached. An unreadable ``SOURCES`` is an unknown revision
    here; it stays an error for a caller that asks for ``version``."""
    try:
        revision = pdk.version
    except (OSError, ValueError):
        revision = "unknown"
    return f"{pdk.path} (open_pdks {revision}, via {pdk.source})"


def _warn_shadowed(chosen: Pdk, later: Iterable[tuple[Path, str]]) -> None:
    """Say on stderr which installs of ``chosen``'s variant ``later`` -- the
    rest of the resolution order -- would have reached. Silent when there
    are none."""
    shadowed = _shadowed(chosen, later)
    if not shadowed:
        return
    print(
        f"warning: found {1 + len(shadowed)} installs of {chosen.variant}; "
        f"using {_describe(chosen)}",
        file=sys.stderr,
    )
    for other in shadowed:
        print(f"warning: shadowed same-variant install: {_describe(other)}", file=sys.stderr)


def _resolve(variant: str, config: dict) -> Pdk:
    """Locate ``variant`` by the resolution order above, over ``config``'s
    ``search_roots``, or raise :class:`PdkNotFound`. Installs the order
    would have reached after the one returned are reported on stderr."""
    direct = os.environ.get("GF180_PDK_PATH")
    if direct:
        path = _expand(direct)
        if not _is_valid_variant_dir(path):
            raise PdkNotFound(
                f"GF180_PDK_PATH={direct} does not look like a gf180mcu variant "
                f"directory (expected {path}/{GF180_NGSPICE_MODEL_LIB}).\n\n"
                + INSTALL_HINT
            )
        pdk = Pdk(path=path, variant=path.name, source="GF180_PDK_PATH")
        _warn_shadowed(pdk, _candidates(pdk.variant, config))
        return pdk

    candidates = _candidates(variant, config)
    remaining = iter(candidates)
    for path, source in remaining:
        if _is_valid_variant_dir(path):
            pdk = Pdk(path=path, variant=variant, source=source)
            _warn_shadowed(pdk, remaining)
            return pdk

    raise PdkNotFound(
        "Looked for gf180mcu variant %r in:\n  %s\n\n%s"
        % (variant, "\n  ".join(str(path) for path, _ in candidates), INSTALL_HINT)
    )


def find_pdk() -> Pdk:
    """Locate a gf180mcu install, or raise :class:`PdkNotFound`.

    The variant is ``PDK``, else the config files' ``variant``, else
    :data:`DEFAULT_VARIANT`; the search roots come from ``sim/pdk.json``
    with ``sim/pdk.local.json`` overlaid. An unreadable or malformed config
    raises :class:`PdkConfigError`.
    """
    config = _merge_local(_read_config(SIM_DIR / COMMITTED_CONFIG), SIM_DIR)
    variant = os.environ.get("PDK") or config.get("variant") or DEFAULT_VARIANT
    return _resolve(variant, config)


def find_pinned_pdk(sim_dir: Path | None = None) -> Pdk:
    """The PDK the committed ``sim/pdk.json`` pins, whatever the host exports.

    A fleet image bakes several variants and its runner may export any of
    them as ``PDK``, which :func:`find_pdk` honours. Here the variant is the
    committed file's, and that one read also supplies its ``search_roots``
    for :func:`find_pdk`'s resolution order (``GF180_PDK_PATH``,
    ``PDK_ROOT``, then the roots); ``sim/pdk.local.json`` is overlaid on the
    roots, and its ``variant`` does not move the pin. A ``GF180_PDK_PATH``
    naming another variant is refused, not silently used.

    Raises :class:`PdkConfigError` when the committed config is missing or
    either file is unreadable or malformed, :class:`PdkNotFound` when no
    install of the pinned variant can be located.
    """
    sim_dir = SIM_DIR if sim_dir is None else sim_dir
    config = _read_config(sim_dir / COMMITTED_CONFIG, required=True)
    variant = config.get("variant") or DEFAULT_VARIANT
    pdk = _resolve(variant, _merge_local(config, sim_dir))
    if pdk.variant != variant:
        raise PdkNotFound(
            f"resolved PDK variant {pdk.variant!r}, not the pinned {variant!r}"
        )
    return pdk
