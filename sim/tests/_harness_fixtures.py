"""Shared fixture scaffolding for the ``sim/tests`` harness suites.

The loader/builder primitives every suite was carrying as a private copy
live here so a fix lands once -- the same call ``_dut_netlist.py`` already
made for the extracted-DUT suites. ``unittest discover``'s ``test*.py``
pattern ignores this module, so it is never collected as a test of its own.

Per-caller state stays isolated by construction: the temporary-directory
helpers register cleanup on the calling case's own ``addCleanup``, and the
committed-record readers parse their records afresh on every call.
"""

from __future__ import annotations

import contextlib
import copy
import datetime as _dt
import hashlib
import importlib.util
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest
from collections.abc import Callable, Iterable
from pathlib import Path
from types import ModuleType
from unittest import mock

SIM_DIR = Path(__file__).resolve().parents[1]
if str(SIM_DIR) not in sys.path:
    sys.path.insert(0, str(SIM_DIR))

from compare_records import Results, is_error, load_record, parse_results  # noqa: E402
from harness import batch as batch_mod  # noqa: E402
from harness import corners as corners_mod  # noqa: E402
from harness import klt_envelope as klt_mod  # noqa: E402
from harness import report as report_mod  # noqa: E402
from harness import runner as runner_mod  # noqa: E402
from harness import testbench as tb_mod  # noqa: E402
from harness.pdk import Pdk  # noqa: E402

#: Raw members of a single report corner. A dict would lose the first status.
REPEATED_STATUSES = (
    '"status": "error", "status": "pass"',
    '"status": "pass", "status": "error"',
    '"status": "pass", "status": "pass"',
    r'"stat\u0075s": "error", "status": "pass"',
)


def repeat_corner_status(text: str, pair: str) -> str:
    """Replace the first passing corner's status, leaving the report summary alone."""
    status = '"status": "pass"'
    start = text.index(status, text.index('"corners": ['))
    return text[:start] + pair + text[start + len(status):]


def load_script(path: Path, alias: str) -> ModuleType:
    """Load a fresh script module, registering its alias before dataclasses resolve it."""
    spec = importlib.util.spec_from_file_location(alias, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load {alias} from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[alias] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        del sys.modules[alias]
        raise
    return module


def make_temp_dir(case: unittest.TestCase) -> Path:
    """A fresh temporary directory, removed on the calling case's cleanup.

    Registered on ``case``'s own ``addCleanup``, so the directory outlives
    the call and is gone before the next case starts. Tests needing two
    fixtures in one method simply call this twice.

    The path is resolved: the harness resolves the paths it loads, so a
    symlinked ``TMPDIR`` would otherwise give a test and the code under it
    two names for one directory (issue #1838).
    """
    tmp = tempfile.TemporaryDirectory()
    case.addCleanup(tmp.cleanup)
    return Path(tmp.name).resolve()


def _write_manifest(
    bench: Path, manifest: dict | str, netlist_body: str = "* fragment\n"
) -> Path:
    """Write ``manifest`` and its netlist fragment into ``bench``; return the
    manifest path. The caller creates the directory.

    Every fixture's ``frag.spice`` and ``tb.json`` are written here, so the
    file layout and the manifest's serialization change in one place. A
    ``str`` is the manifest's JSON text itself, for a file ``json.dumps``
    cannot write -- one repeating a key within an object (issue #2031). The
    fragment is always ``frag.spice``, whatever ``netlist`` the manifest
    names: a manifest naming a file that is not there is how the
    missing-netlist cases are built.
    """
    (bench / "frag.spice").write_text(netlist_body)
    manifest_path = bench / tb_mod.MANIFEST_NAME
    manifest_path.write_text(manifest if isinstance(manifest, str) else json.dumps(manifest))
    return manifest_path


def load_testbench(
    case: unittest.TestCase, manifest: dict | str, netlist_body: str = "* fragment\n"
) -> tb_mod.Testbench:
    """Write ``manifest`` and its netlist fragment into a fresh temporary
    directory, register that directory's removal with the calling test's
    ``addCleanup``, and load a Testbench with the real loader (issue #394).

    A ``str`` is the manifest's JSON text as written, for a file
    ``json.dumps`` cannot produce -- one repeating a key within an object
    (issue #2031).

    The directory outlives the call: unlike a Testbench returned from inside
    a ``TemporaryDirectory`` context manager -- whose files are deleted
    before any assertion runs -- the loaded Testbench's netlist file and its
    ``netlist_sha256``/``manifest_sha256`` stay readable until the calling
    test's own cleanup. Tests needing two fixtures in one method simply call
    this twice; each call gets its own directory.
    """
    directory = make_temp_dir(case) / "exp" / "testbench"
    directory.mkdir(parents=True)
    _write_manifest(directory, manifest, netlist_body)
    return tb_mod.load(directory)


def _experiment(case: unittest.TestCase, name: str = "exp") -> tuple[Path, Path, Path]:
    """A standard-layout fixture in a fresh temporary directory.

    Returns ``(<tmp>/<name>, <tmp>/<name>/testbench, <...>/testbench/tb.json)``.
    """
    exp = make_temp_dir(case) / name
    bench = exp / tb_mod.TESTBENCH_DIRNAME
    bench.mkdir(parents=True)
    manifest = _write_manifest(bench, {"netlist": "frag.spice", "measure": {"vout": "v(out)"}})
    return exp, bench, manifest


def fake_pdk() -> Pdk:
    """The text-only-composition PDK stand-in.

    A nonexistent path is fine: ``compose_deck``/``compose_swept_body`` only ever
    render ``pdk.variant``/``pdk.version``/``pdk.design_include``/
    ``pdk.model_lib`` into deck text, and the batch request builders only
    relativize ``model_lib`` against ``path`` -- none of them reads these
    files, and ``version`` falls back to ``"unknown"`` with no ``SOURCES``
    file present.
    """
    return Pdk(path=Path("/nonexistent/gf180mcuD"), variant="gf180mcuD", source="test")


def fake_ngspice(version: str = "ngspice-47") -> runner_mod.Ngspice:
    """The ``runner.find_ngspice`` double of a suite that launches nothing:
    ``version`` as the banner of an executable that does not exist."""
    return runner_mod.Ngspice("/nonexistent/bin/ngspice", version)


NAMED_SOURCES = "gf180mcu 0f1e2d3c\nopen_pdks 9a8b7c6d\n"
LEGACY_SOURCES = "legacy-install-2024-08-11\n"


def metadata_pdk(case: unittest.TestCase, sources: str | None = None) -> Pdk:
    """``fake_pdk`` with a real variant directory that ``SOURCES`` may sit in.

    ``sources`` is that file's text -- ``NAMED_SOURCES`` carries an
    ``open_pdks <commit>`` entry, ``LEGACY_SOURCES`` only a first line --
    or ``None`` to leave the file out, the ``unknown`` fallback. The
    directory outlives the call and is removed on the case's cleanup, so a
    test can rewrite ``<pdk.path>/SOURCES`` between two grids over the same
    ``Pdk``.
    """
    path = make_temp_dir(case) / "gf180mcuD"
    path.mkdir()
    if sources is not None:
        (path / "SOURCES").write_text(sources)
    return Pdk(path=path, variant="gf180mcuD", source="test")


@contextlib.contextmanager
def counted_sources_reads():
    """Count the reads of a PDK's ``SOURCES`` file made inside the block."""
    seen = []
    read_text = Path.read_text

    def spy(self, *args, **kwargs):
        if self.name == "SOURCES":
            seen.append(self)
        return read_text(self, *args, **kwargs)

    with mock.patch.object(Path, "read_text", spy):
        yield seen


@contextlib.contextmanager
def counted_byte_reads(path: Path):
    """Count binary opens of ``path``, once per read even when streamed in chunks."""
    seen = []
    path_open = Path.open

    def spy(self, mode="r", *args, **kwargs):
        if self == path and mode == "rb":
            seen.append(self)
        return path_open(self, mode, *args, **kwargs)

    with mock.patch.object(Path, "open", spy):
        yield seen


@contextlib.contextmanager
def replaced_after_first_read(replacements: dict[Path, bytes]):
    """Overwrite each path in ``replacements`` on disk the moment it is first
    read through ``Path`` inside the block, so every later read of that path
    sees the replacement, as it would after an edit landing mid-run.

    Yields the list of paths replaced so far: a path missing from it was never
    read through ``Path``, and whatever the caller observed proves nothing.
    """
    replaced: list[Path] = []
    real_read_text, real_read_bytes = Path.read_text, Path.read_bytes

    def replace_after_first_read(path: Path, data: str | bytes) -> str | bytes:
        if path in replacements and path not in replaced:
            path.write_bytes(replacements[path])
            replaced.append(path)
        return data

    def read_text(path: Path, *args, **kwargs):
        return replace_after_first_read(path, real_read_text(path, *args, **kwargs))

    def read_bytes(path: Path):
        return replace_after_first_read(path, real_read_bytes(path))

    with (
        mock.patch.object(Path, "read_text", autospec=True, side_effect=read_text),
        mock.patch.object(Path, "read_bytes", autospec=True, side_effect=read_bytes),
    ):
        yield replaced


DUT_NAME = "dut_under_test.spice"


def dut_testbench(
    case: unittest.TestCase,
    *,
    dut_body: str = ".subckt dut_under_test\n* as prepared\n.ends\n",
    **extra,
) -> tuple[tb_mod.Testbench, Path]:
    """``options_testbench``'s manifest naming a DUT, plus the DUT's path.

    The DUT is a third file in the same temporary directory as the fragment,
    so a test can rewrite it between two grids over the same ``Testbench``
    and the loader's cleanup still removes it (issue #710). ``dut_body``
    must hold subcircuit definitions only, like any DUT (``validate_dut``).
    """
    manifest = {
        "netlist": "frag.spice",
        "measure": {"vout": "v(out)"},
        "analyses": ["op"],
        "dut": DUT_NAME,
    }
    manifest.update(extra)
    directory = make_temp_dir(case) / "exp" / "testbench"
    directory.mkdir(parents=True)
    _write_manifest(directory, manifest)
    (directory / DUT_NAME).write_text(dut_body)
    return tb_mod.load(directory), directory / DUT_NAME


def grid_of(tb: tb_mod.Testbench, **overrides) -> list[corners_mod.PvtPoint]:
    """The resolver's grid for ``tb`` under the CLI's subset overrides -- a
    full process x temperature x (supply, rate) product, as a swept leg
    needs."""
    return list(corners_mod.resolve_grid(tb, **overrides).points)


def request_units(request: dict, *, rated: bool = True) -> list[corners_mod.PvtPoint]:
    """Expand a request in ``klt sim`` order for comparison with ``grid_of``.

    Check the ordered model sections before trusting a process name. A
    report echoes ``ss`` even if the request sent ``diode_typical`` (#1938,
    #2241). The bench determines whether the aligned rows must include
    a rate, so a missing or unexpected rate cannot change the grid silently.
    """
    corners = request["corners"]
    params = corners.get("params")
    names = ("vdd_val", "rate_val") if rated else ("vdd_val",)
    try:
        processes = corners_mod.request_corners(corners.get("process"))
        rows = corners_mod.request_param_rows(params, *names)
        if not rated and "rate_val" in params:
            raise corners_mod.RequestCornerError("corners.params has an unexpected 'rate_val'")
    except corners_mod.RequestCornerError as exc:
        raise AssertionError(f"request over {request['netlist']}: {exc}") from exc
    return [
        corners_mod.PvtPoint(corner, temp, *row)
        for corner in processes
        for temp in corners["temperature_c"]
        for row in rows
    ]


def section_edits(name: str) -> dict[str, dict]:
    """What a process entry named ``name`` can carry beside its name in
    place of that corner's sections, by case label: another corner's whole
    bundle, one diode section, the list reversed, no list (issue #2107's four
    edits). Built afresh on every call. A suite spells out the diagnostic it
    expects itself."""
    own = list(corners_mod.CORNERS[name].sections)
    other = corners_mod.CORNERS["tt" if name != "tt" else "ss"]
    diode = next(i for i, section in enumerate(own) if section.startswith("diode_"))
    swapped = list(own)
    swapped[diode] = "diode_ss" if own[diode] == "diode_typical" else "diode_typical"
    return {
        "another corner's bundle": {"sections": list(other.sections)},
        "one diode section": {"sections": swapped},
        "reversed": {"sections": own[::-1]},
        "omitted": {},
    }


def with_process_entry(request: dict, name: str, entry: dict) -> dict:
    """A deep copy of ``request`` whose process entry ``name`` keeps its name
    and its place and carries ``entry``'s keys instead of its own."""
    doctored = copy.deepcopy(request)
    processes = doctored["corners"]["process"]
    index = [process["name"] for process in processes].index(name)
    processes[index] = {"name": name, **entry}
    return doctored


def make_point(
    corner: str = "tt",
    temp_c: float = 27.0,
    vdd: float = 3.3,
    rate_mbps: float | None = None,
) -> corners_mod.PvtPoint:
    return corners_mod.PvtPoint(
        corner=corners_mod.CORNERS[corner], temp_c=temp_c, vdd=vdd, rate_mbps=rate_mbps
    )


#: Records of the extended clamp C-V bench (issue #850), oldest first: the
#: 45-point grid run, then the subset re-runs of the points the batch fleet
#: refused for capacity during it. Together they measure every point of the
#: grid, and three of its points twice.
CLAMP_CV_RECORDS = (
    "20261221-183056-1363542",
    "20261221-194457-1363542",
    "20261221-195609-d1d3a61",
)


def clamp_cv_readings() -> tuple[dict[str, dict[str, float]], dict[str, Results]]:
    """The clamp C-V readings, and the record tables they were selected from.

    Returns ``({corner-id: {probe: value}}, {record-id: parse_results(...)})``.
    A corner's reading is its row in the oldest of :data:`CLAMP_CV_RECORDS`
    that completed it -- an ``ERROR`` row never supplies one -- so a later
    record's row at the same corner is left for the caller to compare. The
    records are parsed on every call: what one suite does to its readings
    never reaches another's.
    """
    readings: dict[str, dict[str, float]] = {}
    tables: dict[str, Results] = {}
    for record_id in CLAMP_CV_RECORDS:
        path = SIM_DIR / "esd-diode-clamp-cv" / "records" / f"{record_id}.md"
        tables[record_id] = _, rows, statuses = parse_results(load_record(path))
        for corner, row in rows.items():
            if not is_error(statuses[corner]):
                readings.setdefault(corner, row)
    return readings, tables


def assert_envelope_regenerates(
    case: unittest.TestCase,
    tb: tb_mod.Testbench,
    report_path: Path,
    *,
    spec_rows: dict[str, str] | None = None,
    slice_of: Callable[[dict], float | None] | None = None,
) -> bytes:
    """Fail ``case`` unless the envelope filed beside ``report_path`` is the
    one ``tb`` writes now, byte for byte: its ``.body.spice`` and its
    ``.request.json``, the siblings ``Path.with_suffix`` names. Returns the
    body bytes that were compared.

    The one assertion behind every "this committed envelope is of this
    bench" test (issue #2100): the body cites the digests of the bench's DUT
    and fragment, so either file changing fails it until the grid is re-run.
    Each saved file is read once. ``slice_of`` selects a sliced bench's rate
    from the decoded request, so the bytes compared are also the bytes that
    chose the slice, and a caller pinning the body's digest hashes the bytes
    returned instead of reading the file again.
    """
    body_path = report_path.with_suffix(".body.spice")
    request_path = report_path.with_suffix(".request.json")
    saved_body, saved_request = body_path.read_bytes(), request_path.read_bytes()
    rate = None if slice_of is None else slice_of(json.loads(saved_request))
    body, request = klt_mod.render_envelope(tb, body_path, rate=rate, spec_rows=spec_rows)
    bench = tb.experiment
    case.assertEqual(
        body.encode(), saved_body, f"{bench}/{body_path.name} is stale against its bench"
    )
    case.assertEqual(
        (json.dumps(request, indent=2) + "\n").encode(),
        saved_request,
        f"{bench}/{request_path.name} is stale against its bench",
    )
    return saved_body


def recorded_closure(*files: Path) -> list[dict]:
    """The ``environment.netlist_closure`` entries ``klt sim`` records for
    ``files``, in the order given, each digest being of the file's bytes
    now: a file of this checkout is ``{"path": <from the root>, "scope":
    "repo", "sha256"}`` and any other file ``{"path": None, "scope":
    "external", "sha256"}``.

    For a synthetic report that ``sim/run_envelope.py verify`` must take as
    a run of its bench's own DUT and fragment (issue #2100). It is written
    from the report format and shares nothing with the harness's reader of
    it: ``test_klt_envelope`` holds it to the closure of every archived
    report whose inputs are unchanged.
    """
    root = SIM_DIR.parent
    entries = []
    for file in files:
        resolved = Path(file).resolve()
        if resolved.is_relative_to(root):
            placed = {"path": resolved.relative_to(root).as_posix(), "scope": "repo"}
        else:
            placed = {"path": None, "scope": "external"}
        entries.append({**placed, "sha256": hashlib.sha256(resolved.read_bytes()).hexdigest()})
    return entries


def init_git_repo(
    case: unittest.TestCase,
) -> tuple[Path, Callable[..., subprocess.CompletedProcess]]:
    """A throwaway git repo: temp directory with cleanup on ``case``, ``git
    init`` and committer identity configured.

    Returns ``(root, git_fn)`` where ``git_fn`` runs ``git`` inside ``root``
    (checked, text mode). Seeding the tree and committing is the caller's
    job -- each suite commits a different shape of fixture.
    """
    root = make_temp_dir(case)

    def git(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ("git", *args),
            cwd=str(root),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=True,
        )

    git("init", "--quiet")
    git("config", "user.email", "test@example.invalid")
    git("config", "user.name", "test")
    return root, git


#: The instant ``frozen_clock`` holds ``datetime.now()`` at: 2026-12-21
#: 06:00:00 UTC, so an id minted under it reads ``20261221-060000-<sha>``.
FROZEN_UTC = _dt.datetime(2026, 12, 21, 6, 0, 0, tzinfo=_dt.timezone.utc)


@contextlib.contextmanager
def frozen_clock(when: _dt.datetime = FROZEN_UTC):
    """Hold ``datetime.now()`` at ``when`` for the duration.

    Every ``import datetime`` binds the one shared module, so replacing
    ``datetime.datetime`` with a subclass reaches each writer's own
    ``_dt.datetime.now`` at once, and ``isinstance`` checks against the
    real class keep holding. ``now(tz)`` answers in ``tz`` and ``now()``
    naive, like the real clock; the clock never advances by itself, so a
    record-id loop that advances one second per collision is the only
    thing moving the timestamp.
    """
    class _Frozen(_dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return when.astimezone(tz) if tz is not None else when.astimezone().replace(tzinfo=None)

    with mock.patch.object(_dt, "datetime", _Frozen):
        yield when


class RecordIdAllocationMixin:
    """Setup and helpers for allocation tests: a one-commit temporary repo
    whose short commit SHA the expected record IDs carry."""

    def setUp(self):
        self.root, self.git = init_git_repo(self)
        (self.root / "README.md").write_text("seed\n")
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", "seed")
        self.short = self.git("rev-parse", "HEAD").stdout.strip()[:7]

    def id_at(self, seconds: int = 0) -> str:
        """The expected record ID at an offset from the frozen clock."""
        when = FROZEN_UTC + _dt.timedelta(seconds=seconds)
        return report_mod.format_record_id(self.short, when)

    @contextlib.contextmanager
    def allocating(self):
        """Freeze the clock and trace the Git calls made during allocation."""
        with (
            frozen_clock(),
            mock.patch.object(report_mod, "_git", wraps=report_mod._git) as git,
        ):
            yield git


def run_cli(
    main_fn: Callable[[list[str]], int],
    argv: Iterable[str] = (),
    env: dict[str, str] | None = None,
) -> tuple[int, str]:
    """Run a harness ``main(argv)`` with stdout captured.

    Returns ``(exit_code, captured_stdout)``. ``env``, when given, is
    layered over ``os.environ`` for the duration of the call only -- a key
    mapped to ``""`` masks the ambient value without removing it.
    """
    buffer = io.StringIO()
    patched = (
        mock.patch.dict(os.environ, env) if env is not None else contextlib.nullcontext()
    )
    with patched, contextlib.redirect_stdout(buffer):
        code = main_fn(list(argv))
    return code, buffer.getvalue()


#: The shells a printed command is pasted into. Bash is the one the manual
#: commands are documented for (``signoff/README.md``); ``sh`` is Dash on the
#: CI image and the fleet hosts.
PASTE_SHELLS = ("bash", "sh")


def pasted_argv(shell: str, command: str, cwd: Path) -> list[str]:
    """The arguments ``shell`` hands the program ``command`` names when the
    text is pasted in ``cwd`` with no variable set but ``PATH``.

    The text runs as ``set -- <command>``: the shell splits, expands and
    globs it as it would before an exec, and nothing is launched. The
    arguments come back NUL-separated, so one holding a space or a newline
    stays one. Text the shell cannot parse fails the calling test.
    """
    proc = subprocess.run(
        [shell, "-c", f"set -- {command}\nprintf '%s\\0' \"$@\"\n"],
        cwd=cwd, capture_output=True, text=True, check=False,
        env={"PATH": os.environ.get("PATH", os.defpath)},
    )
    if proc.returncode != 0:
        raise AssertionError(f"{shell} cannot parse {command!r}: {proc.stderr.strip()}")
    return proc.stdout.split("\0")[:-1]


#: Directory names a shell reads as more than a name, each with the sibling
#: an unquoted spelling of it names instead where one has to exist for that.
#: A run of spaces splits the path and collapses, ``[1]`` is a pattern for
#: ``1``, a lone quote never closes, ``$HOME`` expands and a backslash is
#: dropped. ``plain`` is the control: nothing in it is quoted.
PASTE_DIRECTORIES = (
    ("plain", None),
    ("two  words", None),
    ("eye[1]", "eye1"),
    ("it's", None),
    ("$HOME", None),
    ("back\\slash", None),
)


def logged_commands(transcript: str) -> list[str]:
    """The command of every ``$ `` line of a ``klt sim`` transcript, in the
    order the submits were made."""
    return [line[2:] for line in transcript.split("\n") if line.startswith("$ ")]


def options_testbench(case: unittest.TestCase, **extra) -> tb_mod.Testbench:
    """The minimal op-point manifest the ``.options`` suites feed both
    composers, plus whatever ``options``/``transient`` the test adds."""
    manifest = {
        "netlist": "frag.spice",
        "measure": {"vout": "v(out)"},
        "analyses": ["op"],
    }
    manifest.update(extra)
    return load_testbench(case, manifest)


DEFAULT_TRAN_LINE = "tran 2e-12 20e-9"
SHORT_TRAN_LINE = "tran 2e-12 5e-9"


#: A one-rate transient manifest whose options name no integration method:
#: the shape ``--solver-method`` is for.
SOLVER_METHOD_TRANSIENT = {
    "rates_mbps": [742.5],
    "transient": {"tstep_s": 2e-12, "tstop_s": 5e-9, "reltol": 1e-6},
    "analyses": [SHORT_TRAN_LINE],
}


def per_rate_testbench(case: unittest.TestCase, **extra) -> tb_mod.Testbench:
    """Two-rate transient manifest with a shorter per-rate ``.tran`` window
    for 742.5 Mbps and the default window for 270.0 Mbps / rateless points."""
    manifest = {
        "netlist": "frag.spice",
        "measure": {"x": "v(x)"},
        "rates_mbps": [742.5, 270.0],
        "transient": {
            "tstep_s": 2e-12,
            "tstop_s": 20e-9,
            "tstop_s_by_rate": {"742.5": 5e-9},
        },
        "analyses": [DEFAULT_TRAN_LINE],
        "analyses_by_rate": {"742.5": SHORT_TRAN_LINE},
    }
    manifest.update(extra)
    return load_testbench(case, manifest)


def transient_testbench(case: unittest.TestCase) -> tb_mod.Testbench:
    """Two-rate transient manifest on the default ``.tran`` window at both
    rates: ``per_rate_testbench`` without the per-rate overrides."""
    return load_testbench(
        case,
        {
            "netlist": "frag.spice",
            "analyses": [DEFAULT_TRAN_LINE],
            "measure": {"vout": "v(out)"},
            "rates_mbps": [742.5, 270.0],
            "transient": {"tstep_s": 2e-12, "tstop_s": 20e-9},
        },
    )


def dc_testbench(case: unittest.TestCase) -> tb_mod.Testbench:
    """``op``-only manifest: the DC bench, whose grid has no rate axis."""
    return load_testbench(
        case,
        {
            "netlist": "frag.spice",
            "analyses": ["op"],
            "measure": {"vout": "v(out)"},
        },
    )


def both_options_lines(
    case: unittest.TestCase, **extra
) -> tuple[list[str], list[str]]:
    """The ``.options`` lines each backend renders for the same testbench."""
    tb = options_testbench(case, **extra)
    pdk, point = fake_pdk(), make_point()
    deck = runner_mod.compose_deck(tb, pdk, point)
    body = batch_mod.compose_swept_body(tb, pdk, [point])
    return (
        [ln.strip() for ln in deck.splitlines() if ln.strip().startswith(".options")],
        [ln.strip() for ln in body.splitlines() if ln.strip().startswith(".options")],
    )


FAKE_KLT = textwrap.dedent(
    '''\
    #!/usr/bin/env python3
    import hashlib, json, os, sys
    def fault(name):
        # A failure is on while its file exists beside this stub; nothing
        # is read from the environment.
        try:
            return open(__file__ + "." + name).read()
        except FileNotFoundError:
            return None
    args = sys.argv[1:]
    assert args[:2] == ["artifact", "put"], args
    if "--help" in args:
        many = "[--name-prefix PREFIX] [--name-root DIR] "
        if fault("no-prefix") is not None:
            many = ""
        print("usage: klt artifact put [-h] [--manifest PATH] [--name NAME] "
              + many + "[--media-type MEDIA_TYPE] FILE [FILE ...]")
        sys.exit(0 if fault("no-put") is None else 2)
    opts, files = {}, []
    rest = iter(args[2:])
    for arg in rest:
        if arg.startswith("--"):
            opts[arg] = next(rest)
        else:
            files.append(arg)
    assert "--name-prefix" in opts and "--name" not in opts, args
    head = opts["--name-prefix"].rstrip("/")
    root = os.path.realpath(opts["--name-root"])
    fail_on = fault("fail-on")
    uri_prefix = fault("uri-prefix")
    if uri_prefix is None:
        uri_prefix = "artifact:evidence/o__r/"
    entries = []
    for path in files:
        if fail_on is not None and fail_on in os.path.basename(path):
            print("broker unreachable", file=sys.stderr)
            sys.exit(1)
        data = open(path, "rb").read()
        sha = hashlib.sha256(data).hexdigest()
        relative = os.path.relpath(os.path.realpath(path), root)
        entries.append({
            "sha256": sha, "size": len(data), "kind": "evidence",
            "producer": {"tool": "klt", "version": "0", "loom.repo": "o/r", "commit": None},
            "uri": uri_prefix + sha,
            "name": head + "/" + relative.replace(os.sep, "/"),
            "media_type": opts["--media-type"],
        })
    edit = fault("bad-entry")
    if edit is not None:
        for field, value in json.loads(edit).items():
            if value is None:
                del entries[0][field]
            else:
                entries[0][field] = value
    manifest = opts["--manifest"]
    doc = {"schema_version": 1, "entries": []}
    if os.path.exists(manifest):
        doc = json.load(open(manifest))
    doc["entries"] += entries
    text = json.dumps(doc)
    member = fault("repeat-key")
    if member is not None:
        # One JSON member, written ahead of the first member with its key,
        # so a reader that keeps the last still reads this stub's own value.
        key = member.split(":", 1)[0] + ":"
        assert key in text, (key, text)
        text = text.replace(key, member + ", " + key, 1)
    open(manifest, "w").write(text)
    '''
)


class FixtureError(RuntimeError):
    """A shared fixture cannot be set up on this host.

    An environment problem, never a product failure: the message names the
    cause and the way around it.
    """


def _noexec_message(stub: Path, resolved: str | None) -> str:
    fell_through = (
        ""
        if resolved is None
        else f" shutil.which('klt') resolved to {resolved!r} instead, so the tests "
        "would run that klt."
    )
    return (
        f"the fake klt at {stub} cannot be executed from its temp directory: a "
        f"noexec mount keeps the execute bit but cannot run the file.{fell_through} "
        "Set TMPDIR to a directory on an executable filesystem, outside any git "
        "checkout, and rerun: TMPDIR=<that directory> "
        "python3 -m unittest discover -s sim/tests -q"
    )


def _write_fake_klt(path: Path) -> Path:
    path.write_text(FAKE_KLT)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


def fake_klt(path: Path) -> Path:
    """Write the ``klt`` artifact-command stub (:data:`FAKE_KLT`) to ``path``.

    The stub stands in for ``klt artifact put`` storing a run in one call:
    it checks the subcommand, names each file ``--name-prefix`` plus its real
    path under ``--name-root`` and, like the real one, writes the manifest
    only once every file is stored. It simulates a failure only when
    :func:`fake_klt_fault` switches one on for this stub. Returns
    ``path`` for a caller that hands the stub to ``evidence_store``
    explicitly (``klt=str(path)``); the file lives in the caller's own
    fixture directory, so it registers no cleanup. Raises
    :class:`FixtureError` when the directory cannot execute it.
    """
    _write_fake_klt(path)
    if not os.access(path, os.X_OK):
        raise FixtureError(_noexec_message(path, None))
    return path


#: The failures :data:`FAKE_KLT` simulates: ``no-put`` (no ``artifact put``),
#: ``no-prefix`` (the help of a ``klt`` before 0.10.1, without the two naming
#: options), ``fail-on`` (the broker fails on the first file whose name
#: contains the value), ``bad-entry`` (the put exits 0, but the first entry
#: it writes takes the fields of the JSON object in the value; a ``null``
#: removes the field), ``uri-prefix`` (the put exits 0, but every ``uri``
#: is the value followed by the entry's own sha256, in place of the logical
#: ``artifact:evidence/o__r/``) and ``repeat-key`` (the put exits 0, but the
#: value -- one JSON member, such as ``"name": "x.log"`` -- is also written
#: ahead of the manifest's first member with that key, which repeats the key
#: in one object and leaves the member ``json`` keeps, the last, as it was).
FAKE_KLT_FAULTS = ("no-put", "no-prefix", "fail-on", "bad-entry", "uri-prefix", "repeat-key")


def fake_klt_fault(stub: Path, fault: str, value: str | None = "") -> None:
    """Switch one of :data:`FAKE_KLT_FAULTS` on for the stub at ``stub``, or off
    with ``value=None``.

    The switch is a file beside the stub, named after it, in the fixture
    directory its case already owns and removes. The stub reads nothing else:
    a setting inherited from the parent process, or left by another case's
    stub, cannot change what this one does (issue #1876).
    """
    if fault not in FAKE_KLT_FAULTS:
        raise ValueError(f"unknown fake klt fault {fault!r}; one of {FAKE_KLT_FAULTS}")
    switch = stub.with_name(f"{stub.name}.{fault}")
    if value is None:
        switch.unlink(missing_ok=True)
    else:
        switch.write_text(value)


def install_fake_klt(case: unittest.TestCase, directory: Path) -> Path:
    """The ``klt`` stub (:data:`FAKE_KLT`) as ``directory/klt``, ``directory`` first on ``PATH``.

    For the suites whose code resolves a plain ``klt`` (the Spot
    campaign); the previous ``PATH`` is put back on ``case``'s cleanup.
    Fails with :class:`FixtureError` unless ``shutil.which("klt")`` resolves
    to the stub, before the case can run an artifact command: a temp
    directory that cannot execute it makes the lookup skip the stub and
    offer the next ``klt`` on ``PATH`` -- an installed one (issue #750).
    """
    directory.mkdir(parents=True, exist_ok=True)
    stub = _write_fake_klt(directory / "klt")
    patcher = mock.patch.dict(
        os.environ, {"PATH": f"{directory}{os.pathsep}{os.environ['PATH']}"}
    )
    patcher.start()
    case.addCleanup(patcher.stop)
    resolved = shutil.which("klt")
    if resolved is None or Path(resolved) != stub:
        raise FixtureError(_noexec_message(stub, resolved))
    return stub


#: A stand-in ``ngspice``: its banner for ``--version``, and for a deck a
#: transcript that names the banner and holds one ``vout`` reading.
STUB_NGSPICE = """\
#!/bin/sh
if [ "$1" = "--version" ]; then
    echo "******"
    echo "** {version} : Circuit level simulation program"
    exit 0
fi
echo "* simulated by {version}"
echo "m_vout = {vout}"
"""

#: What each of :func:`shadowed_ngspice_engines`' stubs reads for ``vout``.
SELECTED_VOUT = 1.47
FALLBACK_VOUT = 1.42


def _write_stub_ngspice(path: Path, version: str, vout: float) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(STUB_NGSPICE.format(version=version, vout=vout))
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


def shadowed_ngspice_engines(case: unittest.TestCase) -> runner_mod.Ngspice:
    """Two stub engines on ``PATH`` until ``case`` ends (issue #2064).

    The process moves to a fresh directory. ``PATH`` then starts with a
    directory named relative to it, holding an ngspice-47 that reads
    :data:`SELECTED_VOUT`, followed by an absolute directory holding an
    ngspice-42 that reads :data:`FALLBACK_VOUT`. A lookup from here selects
    the first. One from any other directory -- a grid's scratch directory --
    cannot see it and finds the second.

    Returns what ``runner.find_ngspice`` must answer: the first stub's
    absolute path and banner. Raises :class:`FixtureError` when the lookup
    does not reach that stub, as under a temp directory mounted noexec.
    """
    start = make_temp_dir(case)
    selected = _write_stub_ngspice(start / "first" / "ngspice", "ngspice-47", SELECTED_VOUT)
    fallback = _write_stub_ngspice(
        make_temp_dir(case) / "ngspice", "ngspice-42", FALLBACK_VOUT
    )
    cwd = os.getcwd()
    os.chdir(start)
    case.addCleanup(os.chdir, cwd)
    path = mock.patch.dict(
        os.environ,
        {"PATH": os.pathsep.join(["first", str(fallback.parent), os.environ["PATH"]])},
    )
    path.start()
    case.addCleanup(path.stop)
    resolved = shutil.which(runner_mod.NGSPICE)
    if resolved is None or Path(resolved).absolute() != selected:
        raise FixtureError(
            f"the stub ngspice at {selected} is not the one PATH resolves "
            f"({resolved!r}): a noexec mount keeps the execute bit but cannot run "
            "the file. Set TMPDIR to a directory on an executable filesystem and rerun"
        )
    return runner_mod.Ngspice(str(selected), "ngspice-47 : Circuit level simulation program")


@contextlib.contextmanager
def recorded_ngspice_launches():
    """Spy on ``runner``'s ngspice lookups and launches inside the block.

    Yields ``(lookups, launches)``: the ``shutil.which`` calls that asked for
    ngspice, and the executable of every ``subprocess.run`` whose program is
    named ngspice -- the version probe first, then one per deck. Both calls
    still run for real.
    """
    lookups: list[str] = []
    launches: list[str] = []
    real_which, real_run = shutil.which, subprocess.run

    def which(cmd, *args, **kwargs):
        if cmd == runner_mod.NGSPICE:
            lookups.append(cmd)
        return real_which(cmd, *args, **kwargs)

    def run(*args, **kwargs):
        argv = args[0] if args else kwargs["args"]
        program = argv if isinstance(argv, (str, os.PathLike)) else argv[0]
        if Path(program).name == runner_mod.NGSPICE:
            launches.append(program)
        return real_run(*args, **kwargs)

    with (
        mock.patch.object(runner_mod.shutil, "which", which),
        mock.patch.object(runner_mod.subprocess, "run", run),
    ):
        yield lookups, launches
