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
5. Built-in search roots -- volare store, open_pdks install prefixes.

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

import json
import os
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SIM_DIR = REPO_ROOT / "sim"

DEFAULT_VARIANT = "gf180mcuD"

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
#: ``options.ngspice_init``, and the local runner writes it into the grid's
#: work directory as ``.spiceinit``.
GF180_NGSPICE_INIT = ("set wnflag=1", "set num_threads=1")

# Search roots used when nothing else pins the PDK down. Each is a directory
# that is expected to *contain* variant directories (gf180mcuA..D).
BUILTIN_SEARCH_ROOTS = (
    "~/.volare",
    "~/.ciel",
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
automatically. If your PDK lives somewhere else, point the harness at it:

    export GF180_PDK_PATH=/path/to/gf180mcuD        # variant dir, contains libs.tech/
    # or the conventional pair:
    export PDK_ROOT=/path/to/pdk-root
    export PDK=gf180mcuD

...or commit-free machine-local config in sim/pdk.local.json:

    {"variant": "gf180mcuD", "search_roots": ["/my/pdks"]}
"""


class PdkNotFound(RuntimeError):
    """Raised when no usable gf180mcu install can be located."""


@dataclass(frozen=True)
class Pdk:
    """A located gf180mcu install."""

    path: Path          # .../gf180mcuD
    variant: str        # gf180mcuD
    source: str         # how we found it (for provenance in results)

    @property
    def ngspice_dir(self) -> Path:
        return self.path / "libs.tech" / "ngspice"

    @property
    def xschem_dir(self) -> Path:
        return self.path / "libs.tech" / "xschem"

    @property
    def design_include(self) -> Path:
        """Global switches / corner params. Must be included before models."""
        return self.ngspice_dir / "design.ngspice"

    @property
    def model_lib(self) -> Path:
        """Main device model library (``.lib <section>`` sections)."""
        return self.ngspice_dir / "sm141064.ngspice"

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


def _is_valid_variant_dir(path: Path) -> bool:
    return (path / "libs.tech" / "ngspice" / "sm141064.ngspice").is_file()


def _load_config() -> dict:
    """Merge sim/pdk.json with sim/pdk.local.json (local wins)."""
    config: dict = {}
    for name in ("pdk.json", "pdk.local.json"):
        candidate = SIM_DIR / name
        if candidate.is_file():
            try:
                config.update(json.loads(candidate.read_text()))
            except json.JSONDecodeError as exc:  # pragma: no cover - config typo
                raise RuntimeError(f"{candidate} is not valid JSON: {exc}") from exc
    return config


def _expand(path: str) -> Path:
    return Path(os.path.expandvars(os.path.expanduser(path)))


def find_pdk(variant: str | None = None) -> Pdk:
    """Locate a gf180mcu install, or raise :class:`PdkNotFound`."""
    config = _load_config()
    variant = variant or os.environ.get("PDK") or config.get("variant") or DEFAULT_VARIANT

    direct = os.environ.get("GF180_PDK_PATH")
    if direct:
        path = _expand(direct)
        if not _is_valid_variant_dir(path):
            raise PdkNotFound(
                f"GF180_PDK_PATH={direct} does not look like a gf180mcu variant "
                f"directory (expected {path}/libs.tech/ngspice/sm141064.ngspice).\n\n"
                + INSTALL_HINT
            )
        return Pdk(path=path, variant=path.name, source="GF180_PDK_PATH")

    tried: list[str] = []

    pdk_root = os.environ.get("PDK_ROOT")
    if pdk_root:
        path = _expand(pdk_root) / variant
        tried.append(str(path))
        if _is_valid_variant_dir(path):
            return Pdk(path=path, variant=variant, source="PDK_ROOT")

    roots = list(config.get("search_roots") or ()) + list(BUILTIN_SEARCH_ROOTS)
    for root in roots:
        path = _expand(root) / variant
        tried.append(str(path))
        if _is_valid_variant_dir(path):
            return Pdk(path=path, variant=variant, source=f"search_root:{root}")

    raise PdkNotFound(
        "Looked for gf180mcu variant %r in:\n  %s\n\n%s"
        % (variant, "\n  ".join(tried), INSTALL_HINT)
    )
