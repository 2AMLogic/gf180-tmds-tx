#!/usr/bin/env python3
"""Cold-start Yosys synthesis driver for ``rtl/tmds_encoder.v``.

Maps the TMDS encoder to the gf180mcu standard-cell library, within the 3.3 V
corner family ``spec/tmds-tx.md`` DR-0003 names (``gf180mcu_fd_sc_mcu9t5v0``),
and writes:

  - the gate-level netlist:  flow/tmds_encoder/netlist/tmds_encoder.synth.v
  - the exact Yosys script used, and its full log:
        flow/tmds_encoder/reports/<record-id>.synth.ys
        flow/tmds_encoder/reports/<record-id>.synth.log
  - an append-only evidence record: flow/tmds_encoder/records/<record-id>.md

## Timing-driven mapping (issue #100)

Issue #83's multi-corner STA (record `20260816-172539-930e864`) found that
the netlist this script previously produced -- mapped with **no** clock
constraint at all, area-only, every cell forced to drive strength 1 -- failed
setup at 74.25 MHz (`spec/tmds-tx.md` §2's 720p60 target) at 4 of 5 3.3 V
corners. This script now feeds ABC an explicit delay target instead:

  - **Target period**: `TARGET_PERIOD_NS` (13.4680 ns = 1/74.25 MHz, spec
    §2's 720p60 pixel clock -- not invented here; identical rounding to
    `flow/sta_tmds_encoder.py`'s own `period_ns(74.25)`), less the
    sequential overhead the "ABC's `-D` budgets combinational logic"
    section below describes -- i.e. `ABC_TARGET_NS`, not the raw period.
  - **Mapping corner**: `TIMING_CORNER` (`ss_125C_3v00`) rather than the
    `tt_025C_3v30` nominal corner DR-0003's synthesized-domain decision
    names. This is a **worst-case-corner synthesis** choice, not a DR-0003
    deviation -- `ss_125C_3v00` is itself one of DR-0003's own named "ff/ss
    counterparts" of the 3.3 V corner family, and #83's record confirms it is
    the worst of the five checked corners for every setup metric (worst
    slack, TNS, Fmax). Mapping ABC's `-D` delay target against the *slowest*
    corner's own cell-delay arcs means a netlist that meets the target there
    carries positive margin at every faster corner by construction -- the
    standard "synthesize at worst corner, verify all corners via STA"
    discipline, not a heuristic derating guess.
  - **I/O boundary assumptions** (`-constr`, ABC's own two-line format):
    `set_driving_cell`/`set_load` are kept numerically identical to
    this module's `DRIVING_CELL`/`OUTPUT_LOAD_PF`, which `flow/pnr_tmds_encoder.py` and
    `flow/sta_tmds_encoder.py` import (the smallest inverter driving inputs, 4x its own
    input capacitance loading outputs) so the synthesis-time boundary assumption cannot
    be tighter than what STA later checks against.

This does not by itself guarantee closure at every corner (that is what the
new STA evidence record this issue produces measures) -- it is the first,
least-invasive step of issue #100's scope, before clock-tree synthesis and,
if still insufficient, RTL pipelining.

## ABC's `-D` budgets combinational logic, not the clock period (issue #115)

ABC's `-D` target constrains the delay of the *combinational* logic it maps.
The clock period, by contrast, must also cover the launching flip-flop's
clock-to-Q delay, the capturing flip-flop's setup time, and the clock skew
between them -- none of which ABC models. Handing ABC the raw period
therefore over-states the logic budget by exactly that sequential overhead,
and on this design at the worst corner the overstatement is large: 3.12 ns
of a 13.468 ns period, nearly a quarter of it.

That is not a theoretical concern here. Issue #115's four-stage encoder
(`spec/tmds-tx.md` DR-0009), mapped with `-D` set to the raw period, came
out of place-and-route missing 720p60 setup at `ss_125C_3v00` by -0.3249 ns
on a *register-to-register* path -- ABC had mapped that path to just under
13.5 ns of logic, which is a correct answer to the question it was asked and
the wrong answer to the question that matters. `SEQUENTIAL_OVERHEAD_NS`
(below) subtracts the measured overhead, so the number ABC optimizes against
is the budget the logic actually has. Nothing about this relaxes the 74.25 MHz
target or the I/O boundary assumptions: it constrains synthesis *more*
tightly, not less.

Only the *measured* sequential overhead is subtracted, and deliberately so.
Subtracting a further interconnect allowance on top (ABC maps with no wire
model at all, so its own estimate is optimistic) was tried and recorded here
because it did **not** work: an extra 0.5 ns of target tightening made the
post-route worst-corner slack *worse*, from -0.0534 ns to -0.2642 ns, because
ABC's mapping is not monotonic in `-D` -- past a point it starts making
different structural choices that place-and-route then has to live with.
Squeezing the last fraction of a nanosecond is `repair_timing -setup`'s job
in `flow/pnr_tmds_encoder.py`, where real placement-derived parasitics are
available, not a matter of guessing a tighter number here.

See "no unmapped cells" below for what *is* checked mechanically.

PDK resolution reuses ``sim/harness/pdk.py`` (import, not a re-implementation
-- that module's own docstring says PDK discovery "has nothing to do with"
the domain adapting it, and this script's needs are a strict subset of what
it already resolves: a variant directory). The same env vars / sim/pdk.json
pin therefore apply here unchanged -- see sim/README.md's "PDK variant".

"No unmapped cells" is a *computed* claim, not an eyeballed one (same
discipline verification/README.md applies to "exhaustive"): after Yosys
writes the netlist, this script re-parses the written file itself and
asserts every cell instance is a `gf180mcu_fd_sc_mcu9t5v0__*` standard cell
-- independent of, and in addition to, the `select -assert-none t:$_*`
check the Yosys script itself runs before writing.

Cold-start invocation (from a clean checkout, PDK installed -- see
sim/README.md "PDK variant" / sim/harness/README.md "Prerequisites"):

    python3 flow/synth_tmds_encoder.py

Operational note for local/agent boxes running the ``yowasp-yosys`` pip
package (a WASM build of Yosys, not the apt/native binary CI installs):
its sandboxed filesystem access can silently fail to write output files
under ``/tmp`` even though reads from arbitrary absolute paths (e.g. the
PDK's liberty file) succeed -- confirmed by directly reproducing this with
plain writes under `/tmp` vs. under the repo tree while implementing this
script. This script therefore never writes anywhere but under the repo
tree (``flow/tmds_encoder/...``), which works with both the WASM build and
a native one.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as _dt
import fcntl
import hashlib
import os
import re
import stat
import subprocess
import sys
import tempfile
from collections import Counter
from collections.abc import Callable, Iterator
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if not __package__:  # launched by file path
    sys.path.insert(0, str(REPO_ROOT))

from sim.harness import report as _report  # noqa: E402
from sim.harness.pdk import Pdk, PdkConfigError, PdkNotFound, find_pdk  # noqa: E402

TOP = "tmds_encoder"
RTL_SOURCE = REPO_ROOT / "rtl" / "tmds_encoder.v"

OUT_DIR = REPO_ROOT / "flow" / "tmds_encoder"
NETLIST_PATH = OUT_DIR / "netlist" / "tmds_encoder.synth.v"
REPORTS_DIR = OUT_DIR / "reports"
RECORDS_DIR = OUT_DIR / "records"

# Standard-cell library, per spec/tmds-tx.md DR-0003 (the 3.3 V corner family).
STD_CELL_LIB = "gf180mcu_fd_sc_mcu9t5v0"
STD_CELL_CORNER = "tt_025C_3v30"  # 3.3 V nominal corner -- still the corner
# DR-0003 names for the synthesized domain generally; reported in the record
# for provenance, but no longer the corner ABC's delay-driven mapping itself
# runs against -- see TIMING_CORNER below.
CELL_PREFIX = f"{STD_CELL_LIB}__"

# Issue #100: timing-driven mapping. See this module's docstring
# "Timing-driven mapping" section for the full rationale.
# Its liberty is what ABC's `-D` delay target is mapped against.
TIMING_CORNER = "ss_125C_3v00"  # worst setup corner per issue #83's record
TARGET_FREQ_MHZ = 74.25  # 720p60 pixel clock, spec/tmds-tx.md §2
TARGET_PERIOD_NS = round(1000.0 / TARGET_FREQ_MHZ, 4)  # 13.4680 ns

# Sequential overhead subtracted from the clock period before handing ABC a
# delay target -- see this module's docstring, "ABC's `-D` budgets
# combinational logic, not the clock period" (issue #115). Measured, not
# guessed: at `TIMING_CORNER`, issue #115's own post-route STA
# (`flow/tmds_encoder/records/`) reports 2.3452 ns clk->Q on the
# `gf180mcu_fd_sc_mcu9t5v0__dffq_1` this design's registers map to, 0.7707 ns
# library setup time at the capture flop, and 0.004 ns launch-vs-capture
# clock skew -- 3.1199 ns in total, rounded up to a round 3.2 ns.
SEQUENTIAL_OVERHEAD_NS = 3.2
ABC_TARGET_NS = round(TARGET_PERIOD_NS - SEQUENTIAL_OVERHEAD_NS, 4)  # 10.2680 ns
ABC_TARGET_PS = round(ABC_TARGET_NS * 1000)

# The one definition of the I/O boundary assumption: the smallest inverter
# drives inputs, outputs are loaded with 4x its own input capacitance.
# flow/pnr_tmds_encoder.py (`repair_timing`) and flow/sta_tmds_encoder.py
# (sign-off STA) both import these, so all three stages share one boundary.
DRIVING_CELL = f"{STD_CELL_LIB}__inv_1"
DRIVING_CELL_PIN = "ZN"
DRIVING_CELL_INPUT_CAP_PF = 0.006813  # inv_1 pin(I) capacitance, tt_025C_3v30
OUTPUT_LOAD_PF = round(4 * DRIVING_CELL_INPUT_CAP_PF, 6)
CONSTR_LOAD_FF = round(OUTPUT_LOAD_PF * 1000, 3)  # femtofarads, ABC's -constr unit

_INSTANCE_RE = re.compile(r"^  (\S+) \S+ \($", re.MULTILINE)


class SynthError(RuntimeError):
    """A synthesis run failed, or its output failed a sanity check."""


def liberty_path(pdk: Pdk, corner: str = STD_CELL_CORNER) -> Path:
    """A corner's liberty, checked to exist; defaults to the nominal (tt_025C_3v30) corner."""
    path = pdk.path / "libs.ref" / STD_CELL_LIB / "lib" / f"{STD_CELL_LIB}__{corner}.lib"
    if not path.is_file():
        raise SynthError(
            f"standard-cell liberty file not found at {path}\n"
            f"(expected the gf180mcu {STD_CELL_LIB} library's {corner} corner -- "
            "check the PDK install / variant)"
        )
    return path


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _git(*args: str) -> str:
    return _report._run_git(*args, cwd=REPO_ROOT)


def record_id(when: _dt.datetime) -> str:
    """``<YYYYMMDD>-<HHMMSS>-<short-git-sha>``, matching sim/README.md's grammar."""
    return _report.format_record_id(_git("rev-parse", "--short", "HEAD") or "nogit", when)


def new_record_id(short_sha: str | None = None) -> tuple[_dt.datetime, str]:
    """Read the UTC clock once; return that timestamp and its record ID.

    A caller that has already read the commit passes its ``short_sha``, so the
    ID and the record body name the same one; otherwise ``HEAD`` is read here.
    """
    when = _dt.datetime.now(_dt.timezone.utc)
    return when, record_id(when) if short_sha is None else _report.format_record_id(short_sha, when)


# Output trees this shared helper's callers write to, none of which counts
# towards "dirty" -- each is exactly what that driver's own run leaves behind.
# `layout/gds/` is there because flow/pnr_tmds_encoder.py writes
# `layout/gds/tmds_encoder.gds` and its evidence text claims this exclusion
# (issue #100).
_OWN_OUTPUT_PREFIXES = ("flow/tmds_encoder/", "layout/gds/")
_OWN_OUTPUT_RE = re.compile("^(?:" + "|".join(map(re.escape, _OWN_OUTPUT_PREFIXES)) + ")")


def working_tree_dirty() -> bool:
    return _report.working_tree_dirty(REPO_ROOT, ignore=_OWN_OUTPUT_RE)


def working_tree_status(dirty: bool) -> str:
    """A record's Reproducibility wording for ``working_tree_dirty()``'s result."""
    if not dirty:
        return "clean"
    ignored = " and ".join(_OWN_OUTPUT_PREFIXES)
    return (
        f"DIRTY (uncommitted changes outside {ignored} at run time "
        "-- re-run against a clean checkout before trusting this record)"
    )


def output_problem(staged: Path) -> str | None:
    """Why ``staged`` is not a file the tool just wrote, or ``None`` if it may be.

    A link of either kind can name an earlier run's output. Moving a symlink
    would publish only the link, and a hard link shares its mode with the other
    name, so ``restrict_output`` would change that file too.
    """
    try:
        info = staged.lstat()
    except FileNotFoundError:
        return "was not written"
    if stat.S_ISLNK(info.st_mode):
        return "was staged as a symlink"
    if not stat.S_ISREG(info.st_mode):
        return "was not written as a regular file"
    if info.st_nlink > 1:
        return "was staged as a hard link to another file"
    if info.st_size == 0:
        return "is empty"
    return None


def output_permissions(path: Path) -> int:
    """The permission bits a replacement for ``path`` may have.

    Renaming a staged file over ``path`` needs only a writable directory, so
    this refuses what opening ``path`` for writing would: a file the caller
    cannot write, or a special file. A symlink is replaced, not followed.
    """
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return 0o777
    if stat.S_ISLNK(mode):
        return 0o777
    if not stat.S_ISREG(mode):
        raise OSError(f"{path} exists and is not a regular file")
    if not os.access(path, os.W_OK):
        raise PermissionError(f"{path} is not writable -- refusing to replace it")
    return stat.S_IMODE(mode) & 0o777


def restrict_output(staged: Path, destination: Path, allowed: int) -> None:
    """Prepare ``staged`` to replace ``destination`` without widening its access.

    ``allowed`` is ``output_permissions(destination)`` from before the tool
    ran. The destination may have changed since, so it is checked again here.
    """
    allowed &= output_permissions(destination)
    staged.chmod(stat.S_IMODE(staged.stat().st_mode) & allowed)


@contextlib.contextmanager
def output_lock(directory: Path) -> Iterator[None]:
    """Keep other drivers from replacing outputs in ``directory``.

    Locking the directory itself leaves no lock file beside the outputs.
    """
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def publish_output(staged: Path, destination: Path, allowed: int) -> None:
    """Replace ``destination`` with ``staged``, as ``restrict_output`` allows.

    The lock spans the check and the rename. Otherwise another run could
    publish a private file between them and have its access widened.
    """
    with output_lock(destination.parent):
        restrict_output(staged, destination, allowed)
        staged.replace(destination)


def publish_record(path: Path, payload: str, refusal: str | None = None) -> int:
    """Publish a prepared record at ``path``, append-only.

    Shared last step of every flow driver that writes a Markdown record: claims
    ``path`` through the simulation harness's exclusive-create writer and prints
    where the record went (returns 0), or, if the file is already there, prints
    ``refusal`` on stderr and leaves it untouched (returns 1). An omitted
    ``refusal`` defaults to a short "already exists" message naming ``path``.
    """
    if refusal is None:
        refusal = f"ERROR: record {path} already exists"
    try:
        _report._create_exclusive(path, payload, refusal)
    except _report.RecordExists:
        print(refusal, file=sys.stderr)
        return 1
    print(f"Evidence record written to {path}")
    return 0


def write_flow_record(rid: str, render: Callable[[str, bool], str]) -> int:
    """Write ``RECORDS_DIR/<rid>.md`` from ``render(sha, dirty)``, append-only.

    Shared tail of every flow driver's ``main()``: refuses (returns 1, message
    on stderr) if the record already exists, otherwise writes it and prints
    where. Returns 0 on success.

    The existence check comes first, so a record already on disk is refused
    before ``render`` runs (STA's renderer reads provenance files). The
    payload is then rendered before the destination is claimed, and claimed
    through the simulation harness's exclusive-create writer (issue #575), so
    of two same-ID writers that both pass the check exactly one gets the file
    and the other is refused with the same diagnostic -- where the former
    ``Path.write_text`` let both through and kept whichever payload landed
    last (issue #724).
    """
    RECORDS_DIR.mkdir(parents=True, exist_ok=True)
    record_path = RECORDS_DIR / f"{rid}.md"
    refusal = f"ERROR: record {record_path} already exists -- refusing to overwrite"
    if record_path.exists():
        print(refusal, file=sys.stderr)
        return 1
    sha = _git("rev-parse", "HEAD") or "unknown"
    payload = render(sha, working_tree_dirty())
    return publish_record(record_path, payload, refusal)


def yosys_version() -> str:
    result = subprocess.run(["yosys", "-V"], capture_output=True, text=True, check=True)
    return (result.stdout or result.stderr).strip()


def build_constr_file() -> str:
    """ABC's own two-line `-constr` format (`help abc`): driving cell for
    primary inputs, load (femtofarads) for primary outputs. See this
    module's docstring "Timing-driven mapping" section.
    """
    return f"set_driving_cell {DRIVING_CELL}\nset_load {CONSTR_LOAD_FF}\n"


def build_yosys_script(
    *,
    rtl_source: Path,
    top: str,
    abc_target_ps: int,
    netlist_path: Path,
    timing_liberty: Path,
    nominal_liberty: Path,
    constr_path: Path,
) -> str:
    """The one Yosys mapping recipe both synthesis drivers render (issue #1028).

    Generic ASIC mapping recipe: proc/opt/fsm/memory/techmap, then
    dfflibmap+abc against the *worst-setup-corner* liberty file
    (`timing_liberty`), with an explicit ABC delay target (`abc_target_ps`) and I/O boundary
    constraint (`-constr`), using Yosys's default ABC recipe for that case
    -- see this module's docstring "Timing-driven mapping" section for why the
    worst corner, not the nominal one DR-0003 names, drives the mapping itself. `nominal_liberty` (tt_025C_3v30) is used only
    for the post-mapping `stat` area/cell report, for provenance continuity
    with prior records.

    `check` runs twice, each time with `-assert`, so that a net with no driver
    makes Yosys itself exit non-zero (issue #2047). The drivers also read the
    log, but a `yowasp-yosys` log can end inside `abc`, before the lines that
    would report the net:

    - Before `dfflibmap`, for a driver missing from the RTL or lost ahead of
      mapping. `abc` ties such a net to 0 if logic reads it, after which no
      check can find it.
    - On the mapped netlist, for a driver lost during mapping.

    `read_liberty -lib` loads the library's cells as blackboxes just before
    the second `check`, which is what tells it the pin directions of the mapped
    cells. Without them it reports every net whose only driver is a flip-flop's
    `Q` as undriven, and cannot report a net that nothing drives and only a
    cell input reads. `write_verilog` skips blackbox modules, so the netlist
    written is the same with or without this line.

    Everything design-specific -- the RTL read (`rtl_source`), the top
    module, the ABC delay target and the netlist written -- is a parameter,
    so ``flow/synth_tmds_serializer.py`` renders this same command sequence
    instead of keeping a copy of it.
    """
    return f"""\
read_verilog {rtl_source}
hierarchy -check -top {top}
proc
opt
fsm
opt
memory
opt
techmap
opt
check -assert
dfflibmap -liberty {timing_liberty}
abc -liberty {timing_liberty} -constr {constr_path} -D {abc_target_ps}
opt_clean -purge
clean
setundef -zero
stat -liberty {nominal_liberty}
select -assert-none t:$_*
read_liberty -lib {timing_liberty}
check -noinit -assert
write_verilog -noattr {netlist_path}
"""


def run_yosys(args: list[str], log_path: Path) -> tuple[int, str]:
    """Run Yosys and return its exit code and the transcript written to log_path."""
    result = subprocess.run(
        ["yosys", *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    log_text = (result.stdout or "") + (result.stderr or "")
    log_path.write_text(log_text)
    return result.returncode, log_text


def cell_counts(netlist_path: Path) -> dict[str, int]:
    """Parse the written netlist and count instances by cell type.

    Independent of, and a cross-check on, the Yosys-side
    `select -assert-none t:$_*` -- see this module's docstring.
    """
    text = netlist_path.read_text()
    return Counter(_INSTANCE_RE.findall(text))


def assert_fully_mapped(counts: dict[str, int]) -> None:
    unmapped = sorted(t for t in counts if not t.startswith(CELL_PREFIX))
    if unmapped:
        raise SynthError(
            "netlist contains non-standard-cell instances (unmapped): "
            + ", ".join(f"{t} x{counts[t]}" for t in unmapped)
        )
    if not counts:
        raise SynthError("netlist contains no cell instances at all -- synthesis produced nothing")


def synthesize(
    script_path: Path,
    *,
    inline: bool,
    rtl_source: Path,
    top: str,
    abc_target_ps: int,
    netlist_path: Path,
    timing_liberty: Path,
    nominal_liberty: Path,
) -> tuple[dict[str, int], str]:
    """Run the mapping recipe and check the netlist in the caller's private directory."""
    constr_path = script_path.with_suffix(".constr")
    log_path = script_path.with_suffix(".log")
    script = build_yosys_script(
        rtl_source=rtl_source,
        top=top,
        abc_target_ps=abc_target_ps,
        netlist_path=netlist_path,
        timing_liberty=timing_liberty,
        nominal_liberty=nominal_liberty,
        constr_path=constr_path,
    )
    # Creating the script claims all three report names. Otherwise a second
    # writer could redirect a pending yosys -s to its own private netlist.
    try:
        with script_path.open("x") as handle:
            handle.write(script)
    except FileExistsError:
        raise SynthError(
            f"Yosys script {script_path} already exists -- refusing to overwrite"
        ) from None
    constr_path.write_text(build_constr_file())
    args = ["-p", script] if inline else ["-s", str(script_path)]
    returncode, log = run_yosys(args, log_path)
    if returncode != 0:
        raise SynthError(f"yosys exited {returncode} -- see {log_path}")
    problem = output_problem(netlist_path)
    if problem:
        raise SynthError(f"yosys reported success but {netlist_path} {problem}")
    counts = cell_counts(netlist_path)
    assert_fully_mapped(counts)
    return counts, log


#: Known-benign Yosys/ABC warnings, matched by regex, with the explanation
#: both synthesis drivers record rather than leaving unexplained (per issue
#: #82's acceptance criteria). An unrecognized warning is printed verbatim and
#: fails the run before an evidence record is written.
#:
#: Neither way an undriven net is reported has an entry, deliberately (issue
#: #2047): `check`'s "used but has no driver", and ABC's "Constant-0 drivers
#: added to N non-driven nets" for a net that logic reads. With the library
#: read before `check` (see ``build_yosys_script``) each is a real missing
#: driver.
_KNOWN_WARNINGS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(r"^Warning: Detected \d+ multi-output cells"),
        "ABC's liberty reader reporting that the library contains multi-output "
        "cells (for example the full adder `gf180mcu_fd_sc_mcu9t5v0__addf_1`, "
        "S and CO on one instance). It describes the *library*, not this "
        "design: this record's cell breakdown lists every cell type the "
        "netlist instantiates.",
    ),
    (
        re.compile(r'^Warning: The network is combinational \(run "fraig" or "fraig_sweep"\)\.$'),
        "ABC's `scorr` step (sequential sweeping, part of Yosys's default ABC "
        "script) reporting that it has nothing to do. Yosys hands ABC only the "
        "logic between the flip-flops, so on every run the network ABC sees "
        "contains no register.",
    ),
]

#: Native Yosys relays ABC's output behind this prefix. `yowasp-yosys` prints
#: the same lines bare, so the patterns above are written without it.
_ABC_PREFIX = "ABC: "


def extract_warnings(log_text: str) -> list[str]:
    """Every distinct ``Warning: ...`` line in the captured log, in order.

    Yosys's own and the ones ABC prints, each verbatim.
    """
    lines = map(str.strip, log_text.splitlines())
    return list(
        dict.fromkeys(
            line for line in lines if line.removeprefix(_ABC_PREFIX).startswith("Warning:")
        )
    )


def explain_warning(warning: str) -> str | None:
    """The recorded explanation for ``warning``, or ``None`` if it is unknown."""
    for pattern, explanation in _KNOWN_WARNINGS:
        if pattern.match(warning.removeprefix(_ABC_PREFIX)):
            return explanation
    return None


def explained_warnings(log_text: str) -> dict[str, str]:
    """Each distinct warning in ``log_text`` with its recorded explanation.

    Raises ``SynthError`` naming every warning that has none, so that neither
    synthesis driver records such a run.
    """
    warnings = {w: explain_warning(w) for w in extract_warnings(log_text)}
    unexplained = [w for w, explanation in warnings.items() if explanation is None]
    if unexplained:
        raise SynthError(
            "unexplained synthesis warning(s) -- fix the cause, or explain a benign "
            "one in _KNOWN_WARNINGS\n"
            + "\n".join(f"  {w}" for w in unexplained)
        )
    return warnings


def render_record(
    *,
    rid: str,
    when: _dt.datetime,
    pdk: Pdk,
    liberty: Path,
    timing_liberty: Path,
    yosys_v: str,
    counts: dict[str, int],
    sha: str,
    dirty: bool,
    warnings: dict[str, str],
    netlist_sha256: str,
) -> str:
    total_cells = sum(counts.values())
    seq_cells = sum(n for t, n in counts.items() if "dff" in t or "lat" in t)
    comb_cells = total_cells - seq_cells
    breakdown = "\n".join(f"  - `{t}`: {n}" for t, n in sorted(counts.items()))
    if warnings:
        warnings_block = "\n".join(
            f"  - `{w}` -- {explanation}" for w, explanation in warnings.items()
        )
    else:
        warnings_block = "  - none observed"
    return f"""\
# Record {rid}

- **Record ID**: {rid}
- **Claim**: A gate-level netlist for `tmds_encoder` exists, timing-driven-synthesized
  (issue #100, follow-up to #83's STA finding that the prior area-only netlist failed
  setup at 4/5 corners) against the gf180mcu standard-cell library
  (`{STD_CELL_LIB}`), within the 3.3 V corner family spec/tmds-tx.md DR-0003 names for
  the synthesized domain. Closes #65 item 1 (design sources) on the digital partition.
- **Scope**: Synthesis only, now timing-driven (issue #100 step 1 of 3 -- see
  `flow/synth_tmds_encoder.py`'s "Timing-driven mapping" docstring section). No
  standalone STA/timing-closure claim is made by *this* record -- that is
  `flow/sta_tmds_encoder.py`'s job, re-run separately after this netlist and its
  place-and-route.
- **Tool versions**:
  - Yosys: `{yosys_v}`
  - gf180mcu PDK: variant `{pdk.variant}`, open_pdks `{pdk.version}` (via {pdk.source})
- **Standard-cell library**: `{liberty.relative_to(pdk.path)}` (`{STD_CELL_LIB}`,
  `{STD_CELL_CORNER}` nominal corner -- reporting/provenance only, see below)
- **Timing-driven mapping** (issue #100):
  - ABC delay target: `-D {ABC_TARGET_PS}` ({ABC_TARGET_NS:.4f} ns) -- the
    {TARGET_PERIOD_NS:.4f} ns = 1/{TARGET_FREQ_MHZ:g} MHz 720p60 pixel clock
    `spec/tmds-tx.md` §2 states (not invented here), less {SEQUENTIAL_OVERHEAD_NS:.1f} ns of
    measured sequential overhead (flop clock-to-Q + capture setup time + clock skew at
    `{TIMING_CORNER}`), because `-D` budgets the *combinational* logic ABC maps and not
    the whole period -- see this module's docstring, "ABC's `-D` budgets combinational
    logic, not the clock period" (issue #115).
  - Mapping corner: `{timing_liberty.relative_to(pdk.path)}` (`{TIMING_CORNER}`) --
    the **worst setup corner** per issue #83's STA record `20260816-172539-930e864`,
    not the `{STD_CELL_CORNER}` nominal corner DR-0003 names for the synthesized
    domain generally. Synthesizing against the slowest corner's own cell-delay arcs
    means a netlist meeting the `-D` target there carries positive margin at every
    faster corner by construction -- see this module's docstring for the full
    rationale for why this is not a DR-0003 deviation.
  - I/O boundary (`-constr`, exact file: `flow/tmds_encoder/reports/{rid}.synth.constr`):
    `set_driving_cell {DRIVING_CELL}` / `set_load {CONSTR_LOAD_FF}` (femtofarads)
    -- derived from the same `DRIVING_CELL`/`OUTPUT_LOAD_PF` assumption
    `flow/sta_tmds_encoder.py` checks against, so synthesis cannot assume a tighter
    boundary than STA later checks against.
- **Synthesis constraints**: technology mapping plus the timing-driven target above.
  Recipe: `proc; opt; fsm; opt; memory; opt; techmap; opt; dfflibmap -liberty <timing
  lib>; abc -liberty <timing lib> -constr <constr file> -D {ABC_TARGET_PS};
  opt_clean -purge; clean`. ABC runs Yosys's default recipe for that command line.
  `check -assert` before `dfflibmap`, and `check -noinit -assert` on the mapped
  netlist, make Yosys fail on any undriven net.
  Exact scripts: `flow/tmds_encoder/reports/{rid}.synth.ys` (Yosys) and the `-constr`
  file above; the full log below echoes the ABC commands that ran.
- **Result**: PASS -- {total_cells} cell instances ({seq_cells} sequential, {comb_cells}
  combinational), 0 unmapped cells (every instance is a `{CELL_PREFIX}*` standard
  cell; checked both by the synthesis script's own
  `select -assert-none t:$_*` and by re-parsing the written netlist -- see
  `cell_counts`/`assert_fully_mapped` in `flow/synth_tmds_encoder.py`). Cell
  breakdown:
{breakdown}
- **Warnings**: every distinct `Warning:` line the run's log contains, explained rather
  than left as noise (per issue #82's "no synthesis warnings left unexplained"
  acceptance criterion; note the captured log can end early on this repo's
  `yowasp-yosys` install after ABC's liberty-load stage even though the run itself
  completes successfully -- see `flow/README.md`'s "yowasp-yosys" gotcha -- so this
  list is a lower bound, not a guarantee no further warning was printed):
{warnings_block}
- **Reproducibility**: working tree {working_tree_status(dirty)} at commit `{sha}`.
- **Links**:
  - RTL source: `rtl/tmds_encoder.v`
  - Netlist: `flow/tmds_encoder/netlist/tmds_encoder.synth.v` -- SHA-256 `{netlist_sha256}`
  - Yosys script: `flow/tmds_encoder/reports/{rid}.synth.ys`
  - ABC `-constr` file: `flow/tmds_encoder/reports/{rid}.synth.constr`
  - Full log: `flow/tmds_encoder/reports/{rid}.synth.log`
- **Timestamp / author**: {when.strftime("%Y-%m-%d %H:%M:%S UTC")}, `flow/synth_tmds_encoder.py` (agent-run)
"""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--no-record",
        action="store_true",
        help="run synthesis and write the netlist, but skip minting an evidence record",
    )
    args = parser.parse_args()

    try:
        pdk = find_pdk()
    except (PdkConfigError, PdkNotFound) as exc:
        print(str(exc), file=sys.stderr)
        return 3

    try:
        liberty = liberty_path(pdk)
        timing_liberty = liberty_path(pdk, TIMING_CORNER)
    except SynthError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    when, rid = new_record_id()
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    NETLIST_PATH.parent.mkdir(parents=True, exist_ok=True)
    print(
        f"Synthesizing {TOP} against {timing_liberty} "
        f"(timing-driven, -D {ABC_TARGET_PS}ps target) ..."
    )
    try:
        allowed = output_permissions(NETLIST_PATH)
        with tempfile.TemporaryDirectory(dir=NETLIST_PATH.parent) as tmp:
            netlist = Path(tmp) / NETLIST_PATH.name
            counts, log_text = synthesize(
                REPORTS_DIR / f"{rid}.synth.ys",
                inline=True,
                rtl_source=RTL_SOURCE,
                top=TOP,
                abc_target_ps=ABC_TARGET_PS,
                netlist_path=netlist,
                timing_liberty=timing_liberty,
                nominal_liberty=liberty,
            )
            warnings = explained_warnings(log_text)
            # Another run can replace NETLIST_PATH once this one is published.
            netlist_sha256 = sha256(netlist)
            publish_output(netlist, NETLIST_PATH, allowed)
    except (SynthError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    total = sum(counts.values())
    print(f"OK: {total} cell instances, 0 unmapped -- netlist written to {NETLIST_PATH}")
    for w in warnings:
        print(f"WARNING: {w}")

    if not args.no_record:
        status = write_flow_record(
            rid,
            lambda sha, dirty: render_record(
                rid=rid,
                when=when,
                pdk=pdk,
                liberty=liberty,
                timing_liberty=timing_liberty,
                yosys_v=yosys_version(),
                counts=counts,
                sha=sha,
                dirty=dirty,
                warnings=warnings,
                netlist_sha256=netlist_sha256,
            ),
        )
        if status:
            return status

    return 0


if __name__ == "__main__":
    sys.exit(main())
