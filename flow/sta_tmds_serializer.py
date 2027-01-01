#!/usr/bin/env python3
"""Pre-layout STA of the synthesized ``tmds_serializer`` netlist (issue #997).

OpenSTA (inside ``openroad``) on
``flow/tmds_serializer/netlist/tmds_serializer.synth.v``, at the five 3.3 V
corners, for 480p (``clk_bit`` 270 MHz, ``clk_half`` 135 MHz, ``clk_pix``
27 MHz), plus a negative control at the 720p60 rates whose register-to-register
paths must violate at ``ss_125C_3v00``, the corner DR-0014 argues from.

Everything is **pre-layout**: ideal clocks (zero insertion delay, skew and
clock slew) and no wire-load model (nets carry pin capacitance only, zero
wire capacitance and resistance).

Two kinds of session, because one cannot do both jobs:

``half``
    ``clk_half`` is a clock generated from ``clk_bit`` on the divider flop's
    Q pin. At 45 % and 55 % duty its falling edge is shifted, standing for an
    external 135 MHz clock; the divider itself gives 50 %.
``div``
    only ``clk_bit`` is declared. In a ``half`` session the divider's Q is a
    clock source, so OpenSTA does not time Q -> D as data.

``klt sta`` is not used: its request has no clock duty cycle
(2AMLogic/klayout-tools#11013).

Writes ``flow/tmds_serializer/reports/<record-id>.sta_<corner>.{tcl,log}``
(all sessions of one corner, concatenated) and the append-only record
``flow/tmds_serializer/records/<record-id>.md``.

    python3 flow/sta_tmds_serializer.py [--no-record]

Exit status is non-zero if a tool run fails, an expected path is missing, or
the negative control does not report a violation. A 480p violation does not
change the exit status: it is a result, and the record states it.
"""

from __future__ import annotations

import argparse
import functools
import re
import sys
from collections.abc import Callable, Iterable
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if not __package__:  # launched by file path
    sys.path.insert(0, str(REPO_ROOT))

from flow import pnr_tmds_encoder as pnr  # noqa: E402
from flow import serializer_rate_feasibility as floor  # noqa: E402
from flow import sta_tmds_encoder as encsta  # noqa: E402
from flow import synth_tmds_encoder as enc  # noqa: E402
from flow import synth_tmds_serializer as synth  # noqa: E402
from sim.harness.pdk import PdkConfigError, PdkNotFound, find_pdk  # noqa: E402

CORNERS = encsta.CORNERS

#: clk_bit runs at twice clk_half and clk_pix at one fifth.
CLK_HALF_480P_MHZ = floor.CLK_HALF_MHZ["480p"]
CLK_HALF_720P60_MHZ = floor.CLK_HALF_MHZ["720p60"]
#: Session key of each 480p ``half`` run, in duty-band order.
DUTY_KEYS_480P = {d: f"480p_duty{round(d * 100)}" for d in floor.CLK_HALF_DUTY_BAND}

#: Latest arrival of `tmds` after the pixel edge: the encoder's launch flop
#: clock-to-Q as routed at ss_125C_3v00 (the sequential floor's own term).
#: Applied at every corner, so pessimistic at the faster ones. Earliest is 0.
TMDS_LAUNCH_MAX_NS = floor.SEQUENTIAL_CLK_TO_Q_NS

#: Instance roles, each found by the net on its Q pin.
ROLE_NETS = {"div": "clk_half", "sh0": "sh[0]", "ser_q0": "ser[0]", "ser_q1": "ser[1]", "pix_d": "pix_d"}

_INSTANCE_RE = re.compile(r"^  \S+ (\S+) \(\n(.*?)\n  \);", re.MULTILINE | re.DOTALL)
_PIN_RE = re.compile(r"\.(\w+)\((.*?)\)")


class StaError(RuntimeError):
    pass


def roles(netlist_text: str) -> dict[str, str]:
    """``{role: instance name}`` for the flip-flops the constraints name."""
    by_q: dict[str, str] = {}
    for instance in _INSTANCE_RE.finditer(netlist_text):
        name, body = instance.groups()
        q_net = None
        for pin in _PIN_RE.finditer(body):
            if pin[1] == "Q":
                q_net = pin[2]
        if q_net is not None:
            by_q[q_net.strip()] = name
    missing = sorted(net for net in ROLE_NETS.values() if net not in by_q)
    if missing:
        raise StaError(f"no flip-flop drives {missing} in the netlist")
    return {role: by_q[net] for role, net in ROLE_NETS.items()}


def build_sdc(kind: str, mhz: float, duty: float, inst: dict[str, str]) -> str:
    """Constraints for one session. `duty` is used by ``half`` sessions only."""
    period = encsta.period_ns(mhz)
    lines = [f"create_clock -name clk_bit -period {period / 2:.4f} [get_ports clk_bit]"]
    if kind == "half":
        # Source edges 1, 3, 5 of clk_bit make the divide-by-two; the shift
        # moves only the falling edge, which sets the duty cycle.
        shift = round((duty - 0.5) * period, 4)
        lines += [
            "create_generated_clock -name clk_half -source [get_ports clk_bit] "
            f"-edges {{1 3 5}} -edge_shift {{0 {shift:.4f} 0}} [get_pins {inst['div']}/Q]",
            # Virtual: no source object, so the clk_pix *port* has no arrival.
            f"create_clock -name clk_pix -period {period * 5:.4f}",
            "set data [get_ports {tmds[*]}]",
            f"set_input_delay -max {TMDS_LAUNCH_MAX_NS} -clock clk_pix $data",
            "set_input_delay -min 0 -clock clk_pix $data",
            # Each ser bit must settle before the clk_half edge that selects it.
            "set_output_delay 0 -clock clk_half [get_ports {ser[0]}]",
            "set_output_delay 0 -clock clk_half -clock_fall [get_ports {ser[1]}]",
        ]
    lines += [
        "set_input_delay 0 -clock clk_bit [get_ports rst]",
        f"set_driving_cell -lib_cell {enc.DRIVING_CELL} -pin {enc.DRIVING_CELL_PIN} "
        "[get_ports {tmds[*] rst}]",
        f"set_load {enc.OUTPUT_LOAD_PF} [all_outputs]",
    ]
    return "\n".join(lines) + "\n"


def _path(label: str, args: str) -> str:
    return (
        f'puts "=== {label} ==="\n'
        f"report_checks {args} -group_path_count 1 -format full_clock_expanded "
        "-fields {slew cap fanout} -digits 4\n"
    )


def build_queries(kind: str, inst: dict[str, str]) -> str:
    half = "[get_clocks clk_half]"
    if kind == "half":
        xfer = f"-from [get_pins {inst['sh0']}/CLK] -to [get_pins {inst['ser_q0']}/D]"
        paths = [
            ("R2R_SETUP", f"-path_delay max -from {half} -to {half}"),
            ("R2R_HOLD", f"-path_delay min -from {half} -to {half}"),
            ("FULL_SETUP", f"-path_delay max -rise_from {half} -rise_to {half}"),
            ("FULL_HOLD", f"-path_delay min -rise_from {half} -rise_to {half}"),
            ("XFER_SETUP", f"-path_delay max {xfer}"),
            ("XFER_HOLD", f"-path_delay min {xfer}"),
            ("TMDS_SETUP", f"-path_delay max -from [get_ports {{tmds[*]}}] -to {half}"),
            ("TMDS_HOLD", f"-path_delay min -from [get_ports {{tmds[*]}}] -to {half}"),
            ("SER0_SETUP", "-path_delay max -to [get_ports {ser[0]}]"),
            ("SER1_SETUP", "-path_delay max -to [get_ports {ser[1]}]"),
            ("RECOVERY", "-path_group asynchronous -path_delay max"),
            ("REMOVAL", "-path_group asynchronous -path_delay min"),
        ]
    else:
        loop = f"-from [get_pins {inst['div']}/CLK] -to [get_pins {inst['div']}/D]"
        rst = f"-from [get_ports rst] -to [get_pins {inst['div']}/D]"
        paths = [
            ("DIV_SETUP", f"-path_delay max {loop}"),
            ("DIV_HOLD", f"-path_delay min {loop}"),
            ("RST_DIV_SETUP", f"-path_delay max {rst}"),
            ("RST_DIV_HOLD", f"-path_delay min {rst}"),
        ]
    text = "".join(_path(label, args) for label, args in paths)
    text += 'puts "=== CHECK_SETUP ==="\ncheck_setup -verbose\n'
    text += (
        'puts "=== LIMITS ==="\n'
        "report_check_types -max_slew -max_capacitance -max_fanout -violators\n"
    )
    if kind == "half":
        text += (
            'puts "=== UNCONSTRAINED_PIX ==="\n'
            f"report_checks -unconstrained -path_delay max -to [get_pins {inst['pix_d']}/D]\n"
        )
    return text + 'puts "=== END ==="\n'


def build_tcl(tech_lef: Path, sc_lef: Path, liberty: Path, netlist: Path, sdc: str, queries: str) -> str:
    return (
        f"read_lef {tech_lef}\nread_lef {sc_lef}\nread_liberty {liberty}\n"
        f"read_verilog {netlist}\nlink_design {synth.TOP}\n{sdc}{queries}exit\n"
    )


def slack(log: str, name: str) -> float:
    """Slack of the one path a section reports; a missing path is an error."""
    found = encsta.first_slack(encsta.section(log, name))
    if found is None:
        raise StaError(f"section {name} reports no constrained path")
    return found


#: Slack of ``(corner, session key, section)``, as one invocation reads it.
SlackLookup = Callable[[str, str, str], float]


def slack_lookup(results: dict) -> SlackLookup:
    """Parse each section of `results` once, when first asked for."""
    return functools.cache(lambda corner, key, name: slack(results[corner, key], name))


def sessions() -> list[tuple[str, str, float, float]]:
    """``(key, kind, clk_half MHz, duty)`` run at every corner."""
    out = [(key, "half", CLK_HALF_480P_MHZ, d) for d, key in DUTY_KEYS_480P.items()]
    out.append(("480p_div", "div", CLK_HALF_480P_MHZ, 0.5))
    out.append(("720p60_duty50", "half", CLK_HALF_720P60_MHZ, 0.5))
    out.append(("720p60_div", "div", CLK_HALF_720P60_MHZ, 0.5))
    return out


def negative_control_holds(read: SlackLookup) -> bool:
    """DR-0014's prediction: at its own corner, the 720p60 run violates on both
    the full-period and the half-period register paths."""
    return all(read(enc.TIMING_CORNER, "720p60_duty50", s) < 0 for s in ("FULL_SETUP", "XFER_SETUP"))


def _table(read: SlackLookup, key: str, columns: list[tuple[str, str]]) -> str:
    rows = [
        "| Corner | " + " | ".join(title for title, _ in columns) + " |",
        "|---" * (len(columns) + 1) + "|",
    ]
    for c in CORNERS:
        cells = []
        for _title, name in columns:
            value = read(c, key, name)
            cells.append(f"{value:+.4f}" + (" **VIOLATED**" if value < 0 else ""))
        rows.append(f"| `{c}` | " + " | ".join(cells) + " |")
    return "\n".join(rows)


def floor_comparison(read: SlackLookup, mux_ns: float) -> str:
    """Netlist requirement (span less slack) against the library floor."""
    corner = enc.TIMING_CORNER
    period = encsta.period_ns(CLK_HALF_480P_MHZ)
    rows = [
        "| Path | Span ns | Floor requires | Floor margin | Netlist requires | Netlist margin | Netlist vs floor |",
        "|---|---|---|---|---|---|---|",
    ]
    items = [("full period (rise to rise)", DUTY_KEYS_480P[0.5], "FULL_SETUP", period,
              floor.SEQUENTIAL_OVERHEAD_NS_EXACT + mux_ns)]
    items += [
        (f"half period, {round(d * 100)} % duty", key, "XFER_SETUP", round(d * period, 4),
         floor.SEQUENTIAL_OVERHEAD_NS_EXACT)
        for d, key in DUTY_KEYS_480P.items()
    ]
    items.append(("divider Q->D (`clk_bit` period)", "480p_div", "DIV_SETUP", round(period / 2, 4),
                  floor.SEQUENTIAL_OVERHEAD_NS_EXACT))
    for label, key, name, span, needed in items:
        margin = read(corner, key, name)
        floor_margin = span - needed
        verdict = "**WORSE**" if margin < floor_margin else "better"
        rows.append(
            f"| {label} | {span:.4f} | {needed:.4f} | {floor_margin:+.4f} | {span - margin:.4f} | "
            f"{margin:+.4f} | {verdict} by {abs(margin - floor_margin):.4f} ns |"
        )
    return "\n".join(rows)


def render_record(*, rid, when, pdk, results, read, mux_ns, inst, hashes, versions, sha, dirty) -> str:
    corner = enc.TIMING_CORNER
    nominal = DUTY_KEYS_480P[0.5]
    main_log = results[corner, nominal]
    check = encsta.section(main_log, "CHECK_SETUP").strip()
    div_check = encsta.section(results[corner, "480p_div"], "CHECK_SETUP").strip()

    def limits(key: str) -> str:
        bad = [c for c in CORNERS if encsta.section(results[c, key], "LIMITS").strip()]
        return f"violations reported at {bad} (see the logs)" if bad else "none reported at any corner"

    # Each list titles a table's columns and selects its sections for a headline minimum.
    register_columns = [("R2R setup (all)", "R2R_SETUP"), ("R2R hold (all)", "R2R_HOLD")]
    transfer_columns = [
        ("`tmds`->`sh` setup", "TMDS_SETUP"), ("`tmds`->`sh` hold", "TMDS_HOLD"),
        ("`ser[0]` setup", "SER0_SETUP"), ("`ser[1]` setup", "SER1_SETUP"),
    ]
    divider_columns = [
        ("Q->D setup", "DIV_SETUP"), ("Q->D hold", "DIV_HOLD"),
        ("`rst`->D setup", "RST_DIV_SETUP"), ("`rst`->D hold", "RST_DIV_HOLD"),
    ]

    half_tables = "\n\n".join(
        f"### {round(d * 100)} % duty"
        + (" (the divider, the RTL as it is)" if d == 0.5 else " (only if an external 135 MHz clock replaces the divider)")
        + "\n\n"
        + _table(read, key, [
            *register_columns,
            # Breakdowns of R2R, shown here but not selected for the headline.
            ("Full-period setup", "FULL_SETUP"), ("Full-period hold", "FULL_HOLD"),
            ("Half-period setup", "XFER_SETUP"), ("Half-period hold", "XFER_HOLD"),
        ])
        + "\n\nPixel-domain transfer and `ser` settling:\n\n"
        + _table(read, key, transfer_columns)
        for d, key in DUTY_KEYS_480P.items()
    )

    def worst_of(keys: Iterable[str], columns: list[tuple[str, str]]) -> tuple[float, str]:
        return min((read(c, k, n), c) for c in CORNERS for k in keys for _title, n in columns)

    half_worst, half_corner = worst_of(DUTY_KEYS_480P.values(), register_columns + transfer_columns)
    div_worst, div_corner = worst_of(("480p_div",), divider_columns)

    def verdict(value: float, where: str) -> str:
        state = "met" if value >= 0 else "**VIOLATED**"
        return f"{state}, worst slack {value:+.4f} ns (`{where}`)"

    control_met = [
        c for c in CORNERS
        if read(c, "720p60_duty50", "R2R_SETUP") >= 0
    ]
    half_t = encsta.period_ns(CLK_HALF_480P_MHZ)
    hashes_md = "\n".join(f"  - `{k}`: `{v}`" for k, v in hashes.items())

    return f"""\
# Record {rid}

- **Record ID**: {rid}
- **Claim**: pre-layout static timing of the synthesized `tmds_serializer` netlist at
  480p (`clk_bit` 270 MHz, `clk_half` 135 MHz, `clk_pix` 27 MHz), five 3.3 V corners
  (issue #997).
- **Every figure below is PRE-LAYOUT**: ideal clocks (zero insertion delay, skew,
  uncertainty and clock slew) and **no wire-load model** (pin capacitance only; zero wire
  capacitance and resistance). No placement, routing or clock tree exists. All slacks in ns.
- **480p, `clk_half` domain** (every data path, setup or hold, three duties): {verdict(half_worst, half_corner)}.
- **480p, divider in the `clk_bit` domain** (setup or hold): {verdict(div_worst, div_corner)}.
- `rst` recovery/removal is reported separately; **removal reports violations**,
  explained under "Reset".
- **This is not timing closure.** Layout adds wire load and clock skew, both of which
  consume margin.

## `clk_half` domain, 480p

"R2R" is the worst of all `clk_half` register-to-register paths; "full-period" is rising
to rising edge; "half-period" is DR-0022's `sh[0]` (`{inst['sh0']}`, rising) to `ser_q0`
(`{inst['ser_q0']}`, falling). The 45 % and 55 % rows shift the falling edge only, and
describe an external clock: the present divider cannot produce them.

{half_tables}

## Divider, `clk_bit` domain (270 MHz)

`{inst['div']}` Q -> D, and `rst` (synchronous here) -> D. Q also drives every `clk_half`
clock pin with no clock tree, so this path carries that whole load. Timed in a session with
only `clk_bit` declared: with `clk_half` generated on Q, OpenSTA does not time Q -> D.

{_table(read, "480p_div", divider_columns)}

The `ss_125C_3v00` result comes from the load: `{inst['div']}` is a drive-1 flop whose Q
feeds every `clk_half` clock pin directly (the log's fanout and slew columns show it), so its
clock-to-Q is far above the floor's. A clock tree would buffer this net; **no run here shows
that doing so closes the path**, and this record does not claim it.

Electrical limits (max slew / capacitance / fanout): divider sessions, {limits("480p_div")};
`clk_half` sessions, {limits(nominal)}.

## Comparison with the floor (`flow/serializer_rate_feasibility.py`, `{corner}`)

{floor_comparison(read, mux_ns)}

**The floor is not like-for-like and is not retired by this.** Its
{floor.SEQUENTIAL_OVERHEAD_NS_EXACT:.4f} ns sequential term is **post-route** (a routed
encoder path, with a real clock tree and `dffq_1` flops), and its full-period row adds one
`mux2_2` arc ({mux_ns:.4f} ns). The netlist figures are pre-layout, with no wire and zero
clock slew. A netlist row that is "better" can become worse after layout; a row that is
"**WORSE**" is already worse before layout.

## The two transfers from the pixel domain

1. **`tmds[9:0]` -> `sh`: timed** (tables above). The RTL header gives launch to load as one
   `clk_half` period when the pixel edge coincides with a rising edge, 1.5 when it coincides
   with a falling edge. The **one-period** relation is constrained (virtual `clk_pix`, rising
   edge at 0, captured at the next rising edge), being the tighter. The 1.5 case is not run:
   by that relation it has {half_t / 2:.4f} ns more setup slack at 50 % duty. Latest arrival
   {TMDS_LAUNCH_MAX_NS} ns after the pixel edge (the encoder's routed clock-to-Q at
   `ss_125C_3v00`, used at all corners), earliest 0.
2. **`clk_pix` -> `pix_d` (`{inst['pix_d']}`/D): NOT TIMEABLE, left unconstrained on purpose.**
   `clk_pix` is a clock sampled as data, and in the RTL its edge coincides with a `clk_half`
   edge, on either polarity depending on the divider's phase out of reset. No input delay
   describes it: a coincident transition is at the sampling instant by construction.
   **Hazard**: if the pixel *rising* edge coincides with a `clk_half` *rising* edge, that
   edge may sample 0 or 1 (or go metastable) as routed delays, skew and jitter fall; if the
   choice varies from character to character, the load moves by a cycle and a character
   boundary is 4 or 6 `clk_half` cycles instead of 5, corrupting output. If it coincides
   with a falling edge, the rising pixel edge is sampled half a period later; the
   coincident `clk_half` rising edge is then, for a 50 % `clk_pix`, the falling pixel edge, which the rising-edge detector does not
   load on (an argument from the RTL, not a timing result). Zero-delay RTL simulation cannot
   show this. The phase relation between `clk_pix` and `clk_half` has to be fixed by
   design before this path can be closed.

## Reset (`rst`)

- **Assertion is asynchronous** (`rst` -> `RN`) and is not timed.
- **Divider**: synchronous; timed above with `rst` assumed launched on a `clk_bit` rising
  edge with zero external delay. Nothing in the RTL synchronizes `rst`, so that is an
  integration requirement, not something this block guarantees.
- **Recovery / removal** at the `clk_half` flops, 50 % duty (the divider):

{_table(read, nominal, [("Worst recovery", "RECOVERY"), ("Worst removal", "REMOVAL")])}

  OpenSTA does not know that `rst` holds `clk_half` stopped. It checks removal against a
  `clk_half` edge at the very `clk_bit` edge that launches the release, and reports what is
  above. In the circuit, under the assumption just stated, the first `clk_half` edge after
  release comes from a later `clk_bit` edge (plus divider clock-to-Q), so no edge exists for
  that removal check to protect. This is an argument from the RTL; the numbers are not
  waived with a false-path constraint. Recovery is checked over one `clk_bit` period.
  With an external `clk_half` this argument does not hold and `rst` would need a
  synchronizer; the 45 % / 55 % sessions' recovery/removal figures are not reported.

## Unconstrained endpoints (tool report)

`check_setup -verbose`, `clk_half` sessions (`{corner}`, 50 %):

```
{check}
```

- `{inst['pix_d']}/D` and the `clk_pix` port: transfer 2 above.
- `clk_half` output port: the clock itself, forwarded to the custom multiplexer; no data
  relationship to constrain.

Divider session (`clk_half` not declared, so its registers are unclocked there by design;
they are covered by the sessions above):

```
{div_check}
```

## Negative control: 720p60 (`clk_half` {CLK_HALF_720P60_MHZ} MHz)

Same netlist and script. DR-0014 predicts a violation from its `{corner}` floor, and the
run violates there on the full-period and half-period paths.
{f"**At {', '.join(f'`{c}`' for c in control_met)} the register-to-register paths MEET timing pre-layout**; those corners still violate on other paths below. This is no evidence that 720p60 closes: there is no wire or clock tree, and DR-0014 is a slow-corner argument." if control_met else "Register-to-register paths violate at every corner."}

{_table(read, "720p60_duty50", [("R2R setup", "R2R_SETUP"), ("Full-period setup", "FULL_SETUP"),
                                   ("Half-period setup", "XFER_SETUP"), ("`tmds`->`sh` setup", "TMDS_SETUP")])}

{_table(read, "720p60_div", [("Divider Q->D setup (742.5 MHz)", "DIV_SETUP")])}

## What would not carry over to DR-0017 (`Proposed`, not ratified)

The RTL timed here has the divider and takes `clk_pix` as an input. Under DR-0017's scheme
a 135 MHz PLL clock becomes `clk_half` and the pixel clock is derived from it. Then: the
divider results and the `rst` divider paths disappear; the recovery/removal argument no
longer holds; the `clk_pix` sampling hazard and the `tmds`->`sh` relation are replaced by
whatever the derived pixel clock defines; the netlist changes, so every figure here needs a
new run (the 45 / 55 % rows are only indicative of an external clock).

## Provenance

- **Hashes (SHA-256)**:
{hashes_md}
- **Tools**: OpenSTA in OpenROAD `{versions}`; PDK `{pdk.variant}`, open_pdks `{pdk.version}`.
- **Boundary**: `set_driving_cell {enc.DRIVING_CELL}` on `tmds` and `rst`;
  `set_load {enc.OUTPUT_LOAD_PF}` pF on outputs; `ser` output delay 0 against the edge that
  selects each bit.
- **Scripts and logs**: `flow/tmds_serializer/reports/{rid}.sta_<corner>.{{tcl,log}}`
  (each holds that corner's SDC and every session).
- **Reproducibility**: working tree {"DIRTY (the hashes above identify what ran)" if dirty else "clean"} at commit `{sha}`.
- **Timestamp / author**: {when:%Y-%m-%d %H:%M:%S UTC}, `flow/sta_tmds_serializer.py` (agent-run)
"""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--no-record", action="store_true", help="write scripts and logs, no record")
    args = parser.parse_args()

    try:
        pdk = find_pdk()
    except (PdkConfigError, PdkNotFound) as exc:
        print(str(exc), file=sys.stderr)
        return 3

    netlist = synth.NETLIST_PATH
    try:
        tech_lef, sc_lef = pnr.lef_paths(pdk)
        if not netlist.is_file():
            raise StaError(f"required input not found: {netlist}")
        liberties = {c: enc.liberty_path(pdk, c) for c in CORNERS}
        inst = roles(netlist.read_text())
        mux_ns = floor.mux2_i0_to_z_fall_ns(liberties[enc.TIMING_CORNER].read_text())

        git = synth.record_provenance()  # before this run writes anything
        when, rid = enc.new_record_id(git["short"])
        synth.REPORTS_DIR.mkdir(parents=True, exist_ok=True)
        synth.RECORDS_DIR.mkdir(parents=True, exist_ok=True)
        work = REPO_ROOT / "flow" / "build" / "sta_serializer"
        work.mkdir(parents=True, exist_ok=True)

        # The constraints and queries do not depend on the corner; only the Liberty does.
        prepared = [
            (key, build_sdc(kind, mhz, duty, inst), build_queries(kind, inst))
            for key, kind, mhz, duty in sessions()
        ]
        results: dict[tuple[str, str], str] = {}
        for corner in CORNERS:
            scripts, logs = [], []
            for key, sdc, queries in prepared:
                tcl = build_tcl(tech_lef, sc_lef, liberties[corner], netlist, sdc, queries)
                returncode, log = pnr.run_openroad(tcl, work / f"{corner}_{key}.log")
                scripts.append(f"# ##### session {key} #####\n{tcl}")
                logs.append(f"##### session {key} #####\n{log}")
                if returncode != 0 or "=== END ===" not in log or re.search(r"^(Error|\[ERROR)", log, re.M):
                    raise StaError(f"openroad failed for {corner} {key} -- see {work}")
                results[corner, key] = log
            (synth.REPORTS_DIR / f"{rid}.sta_{corner}.tcl").write_text("".join(scripts))
            (synth.REPORTS_DIR / f"{rid}.sta_{corner}.log").write_text("".join(logs))
            print(f"STA: {corner} done")

        read = slack_lookup(results)
        if not negative_control_holds(read):
            raise StaError(f"negative control: 720p60 meets register timing at {enc.TIMING_CORNER}")

        hashes = {
            "flow/tmds_serializer/netlist/tmds_serializer.synth.v": enc.sha256(netlist),
            "rtl/tmds_serializer.v": enc.sha256(synth.RTL_SOURCE),
            "flow/sta_tmds_serializer.py": enc.sha256(Path(__file__)),
            **{lib.name: enc.sha256(lib) for lib in liberties.values()},
        }
        version = pnr.openroad_version(log)
        if version == "unknown":
            version = pnr.subprocess.run(
                ["openroad", "-version"], capture_output=True, text=True, check=True
            ).stdout.strip()
        record = render_record(
            rid=rid, when=when, pdk=pdk, results=results, read=read, mux_ns=mux_ns, inst=inst,
            hashes=hashes, versions=version,
            sha=git["commit"], dirty=git["dirty"],
        )
    except (StaError, encsta.StaError, enc.SynthError, pnr.PnrError, floor.FeasibilityError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if args.no_record:
        print(record)
        return 0
    path = synth.RECORDS_DIR / f"{rid}.md"
    return enc.publish_record(path, record)


if __name__ == "__main__":
    raise SystemExit(main())
