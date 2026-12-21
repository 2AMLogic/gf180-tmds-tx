# Clock duty and deterministic pad jitter at 270 Mbps

This bench drives the schematic final mux and CML driver with the realmux
16-bit pattern at the proposed DR-0017 half-rate clock of 135 MHz. Each
transient measures differential pad crossings on 0, 1 and 2 pF symmetric
loads and the 2 pF OUTP / 1 pF OUTN mismatch. The receiver terminations are
50 Ω per leg to 3.3 V. The transmitter supply varies with PVT.

The first falling pad crossing is the time origin. The third fall should
follow four ideal bit intervals later and the second rise three intervals
later. Each `grid_dj_ui_*` takes the peak-to-peak range of the three edge
errors (zero and the two spacing errors) in ideal UI. The reference is a
separate unloaded 50% source timed solely by `tbit_s = 1e-6/rate_val`.
The `dj_ui_*` controls use the same pad crossings and the actual driven
clock spacings, following the realmux definition. Only the four ideal-grid
measurements grade the existing row 4 limit of 0.15 UI p-p.

## Nominal-corner measurements

At TT, 27 °C and 3.30 V, the largest measured DJ was **0.112545 UI p-p**
at 44.375% CLKP-high duty with 2 pF on each pad. Its margin was
**0.037455 UI**. At 50% the two references agreed on all four loads, and
the largest difference from the matched realmux control was 0.000002525 UI.
The table pairs the two measurements for the load with the highest
ideal-grid DJ at each duty. [Nominal envelope](envelopes/20261221-161308-63b4402.json) · [Realmux control](../cml-driver-eye-realmux/envelopes/20261124-052136-d358846.json)

| CLKP-high duty | OUTP / OUTN (pF) | Ideal-grid DJ (UI p-p) | Clock-referenced DJ (UI p-p) | Margin to 0.15 UI |
|---:|---:|---:|---:|---:|
| 44.375% | 2 / 2 | 0.112545 | 0.0000404982 | 0.037455 |
| 45% | 2 / 2 | 0.100040 | 0.0000363018 | 0.049960 |
| 50% | 2 / 1 | 0.000139698 | 0.000139698 | 0.149860302 |
| 55% | 2 / 1 | 0.100179 | 0.000198530 | 0.049821 |

The nominal envelope supersedes the first control run. In that run the
bench fixed the falling clock edge. Below 50% duty, D1 changed while still
selected, introducing an extra crossing. At 45%, the 0 pF first falling
crossing occurred at 29.7704 ns, one bit early. The corrected bench holds
the rising edge fixed relative to the original D1 update at 8 UI and sweeps
the falling edge. The corresponding pad crossing occurs at 33.1011 ns.
The first run and its stimulus at commit `63c68244` are retained for
reproduction. [Superseded envelope](envelopes/20261221-161045-9c4f639.json)

## Full batch sweep

The full request crosses four duties with TT/FF/SS/FS/SF, −40/27/125 °C and
2.97/3.30/3.63 V at 270 Mbps. Each of the 180 points contains all four loads.
The measured envelope above covers one PVT corner. The worst PVT corner and
its margin remain open pending collection of the batch report. [Full request](envelopes/20261221-161307-63b4402.request.json)

From the repository root, collect the prepared request once on a batch
submitter and verify coverage. For a re-run, mint a fresh ID with
`python3 sim/run_envelope.py write cml-driver-duty-eye`.

```sh
id=20261221-161307-63b4402
dir=sim/cml-driver-duty-eye/envelopes
test ! -e "$dir/$id.json" && klt sim "$dir/$id.request.json" --backend batch \
    --wait-for-capacity 600 --report-out "$dir/$id.json" -o "sim/.work/envelopes/$id"
python3 sim/run_envelope.py verify cml-driver-duty-eye "$id"
```

Compare each 50% row with its matching realmux PVT and load. At the band
edges the ideal-grid DJ should show the approximately 0.10 UI duty term
seen in the nominal control. Record the binding PVT, load, duty and margin
from the collected report. A row 4 overrun is a design finding under #825.
