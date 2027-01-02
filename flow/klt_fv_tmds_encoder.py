#!/usr/bin/env python3
"""`klt functional-verification` envelopes for `tmds_encoder` (T1 items 5 and 7, digital).

Runs the existing cocotb bench (`verification/tmds_encoder/`) through the
`klt` verb twice and writes each response unmodified:

  - `flow/tmds_encoder/klt_fv_zero_delay.json` -- `rtl/tmds_encoder.v`,
    zero delay (item 5's functional leg).
  - `flow/tmds_encoder/klt_fv_sdf.json` -- the routed gate-level netlist
    (`flow/tmds_encoder/netlist/tmds_encoder.pnr.v`) with the post-route SDF
    back-annotated through `options.sdf` (item 7). The SDF's INTERCONNECT
    entries name the instances place-and-route inserted (CTS and hold
    buffers, fillers, taps), which the synthesized netlist lacks, so the
    routed netlist is the one read and the vendor cell models are filtered
    from it. Those models still need `flow/gate_level_sim_tmds_encoder.py`'s
    `ifnone` rewrite for Icarus, so its `build_filtered_library` is reused.
    The SDF is passed as committed: `klt` drops every entry Icarus cannot
    annotate and counts them under `environment.sdf.dropped`.

The simulator clock period is `gate_level_sim_tmds_encoder.CLOCK_PERIOD_NS`
for the SDF run, exported to the bench as TMDS_SIM_CLOCK_PERIOD_NS.

    python3 flow/klt_fv_tmds_encoder.py [--klt PATH] [--only zero-delay|sdf]

The SDF leg needs `klt` >= 0.10.0, the first release to run this SDF rather
than abort `vvp` (klayout-tools#3740, #5002). Its result is a partial
annotation (`environment.sdf.partial: true`), qualified in
`signoff/README.md`; the envelope records the filtered library under
`flow/build/` (not committed), so its inputs are not re-verified at grade time.

Needs cocotb, Icarus Verilog >= 13 and the gf180mcuD PDK (find_pdk()).
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if not __package__:  # launched by file path
    sys.path.insert(0, str(REPO_ROOT))

from flow import gate_level_sim_tmds_encoder as gl  # noqa: E402
from flow import gen_pnr_netlist  # noqa: E402
from flow import sdf_tmds_encoder as sdf  # noqa: E402
from sim.harness.pdk import PdkConfigError, PdkNotFound, find_pdk  # noqa: E402

FLOW_DIR = REPO_ROOT / "flow" / "tmds_encoder"
BUILD_DIR = REPO_ROOT / "flow" / "build" / "klt"
TESTBENCH = {"module": "test_tmds_encoder", "search_path": str(REPO_ROOT / "verification" / "tmds_encoder")}


def _request(sources: list[Path], sdf_path: Path | None = None) -> dict:
    """The request both legs share; `sdf_path` adds typ-corner back-annotation."""
    request = {
        "schema": "klt.functional_verification.request/1",
        "sources": [str(source) for source in sources],
        "hdl_toplevel": "tmds_encoder",
        "testbench": TESTBENCH,
        "engine": "icarus",
    }
    if sdf_path is not None:
        request["options"] = {"sdf": {"file": str(sdf_path), "corner": "typ"}}
    return request


def sdf_request() -> dict:
    pdk = find_pdk()
    netlist = gen_pnr_netlist.DEFAULT_OUT
    filtered_lib = gl.build_filtered_library(pdk, netlist.read_text())
    return _request([netlist, gl.primitives_path(pdk), filtered_lib], sdf.SDF_PATH)


def run(klt: str, name: str, request: dict, env: dict) -> int:
    # Keep the XML and logs each envelope cites by hash in separate directories.
    outdir = BUILD_DIR / f"fv_{name}"
    # With stdin, klt otherwise derives the report paths from the caller's cwd.
    proc = subprocess.run(
        [
            klt, "functional-verification", "-",
            "--base-dir", str(REPO_ROOT),
            "--outdir", str(outdir),
            "--format", "json",
        ],
        input=json.dumps(request),
        capture_output=True,
        text=True,
        env=env,
    )
    if not proc.stdout.strip():
        print(proc.stderr, file=sys.stderr)
        print(f"ERROR: klt functional-verification ({name}) exited {proc.returncode} with no envelope", file=sys.stderr)
        return 1
    out_path = FLOW_DIR / f"klt_fv_{name}.json"
    out_path.write_text(proc.stdout)
    r = json.loads(proc.stdout)
    print(f"{name}: {r['status']} ({r['passed_count']}/{r['test_count']} passed) -> {out_path}")
    return 0 if r["status"] == "pass" else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--klt", default="klt")
    parser.add_argument("--only", choices=["zero-delay", "sdf"])
    args = parser.parse_args()

    rc = 0
    if args.only in (None, "zero-delay"):
        request = _request([REPO_ROOT / "rtl" / "tmds_encoder.v"])
        rc |= run(args.klt, "zero_delay", request, dict(os.environ))
    if args.only in (None, "sdf"):
        try:
            request = sdf_request()
        except (PdkConfigError, PdkNotFound) as exc:
            print(str(exc), file=sys.stderr)
            return 3
        env = dict(os.environ, TMDS_SIM_CLOCK_PERIOD_NS=str(gl.CLOCK_PERIOD_NS))
        rc |= run(args.klt, "sdf", request, env)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
