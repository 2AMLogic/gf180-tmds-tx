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

[Full-grid envelope](envelopes/20261221-161307-63b4402.json) · [Request](envelopes/20261221-161307-63b4402.request.json)

The request crosses four duties with TT/FF/SS/FS/SF, −40/27/125 °C and
2.97/3.30/3.63 V at 270 Mbps. The report was collected on 2026-12-21 as
four batch fleet jobs (ngspice-47, open_pdks `f6eeac7d`) and holds all
**180 points exactly once**, each with valid measurements for all four
loads. `klt sim` passed every corner, and
`python3 sim/run_envelope.py verify cml-driver-duty-eye 20261221-161307-63b4402`
passes. No corner exceeds 0.15 UI, so the sweep found no row 4 overrun.

**Controls.** At 50% duty the 45 PVT points match the archived realmux
envelope's 270 Mbps corners at every load. The largest difference is
**0.000007636 UI** on the 2 / 1 pF load at SS, 27 °C, 2.97 V; the 0, 1 and
2 pF loads differ by at most 0.000004532, 0.000005823 and 0.000007250 UI.
At 50% the ideal-grid and clock-referenced figures are equal.

**Duty response.** The table gives, for each duty, the corner with the
largest ideal-grid DJ. The clock-referenced column is the same corner and
load from the same transient. [Realmux control](../cml-driver-eye-realmux/envelopes/20261124-052136-d358846.json)

| CLKP-high duty | Binding PVT | OUTP / OUTN (pF) | Ideal-grid DJ (UI p-p) | Margin to 0.15 UI | Clock-referenced DJ (UI p-p) | Largest clock-referenced DJ in slice |
|---:|---|---:|---:|---:|---:|---:|
| 44.375% | FF / −40 °C / 3.63 V | 2 / 1 | 0.112601 | 0.037399 | 0.0000904783 | 0.000262887 |
| 45% | FF / −40 °C / 3.63 V | 2 / 1 | 0.100100 | 0.049900 | 0.0000908469 | 0.000277467 |
| 50% | SS / 125 °C / 2.97 V | 2 / 1 | 0.000372304 | 0.149628 | 0.000372304 | 0.000372304 |
| 55% | SS / 125 °C / 2.97 V | 2 / 1 | 0.100432 | 0.049568 | 0.000480249 | 0.000480249 |

The worst corner is **0.112601 UI p-p** at 44.375% duty, FF, −40 °C, 3.63 V
with 2 / 1 pF, leaving a margin of **0.037399 UI**. The three symmetric
loads bind at SS, 125 °C, 2.97 V with 0.112578, 0.112583 and 0.112576 UI
for 0, 1 and 2 pF.

At every corner outside 50% the ideal-grid DJ lies between 0.0002954 UI
below and 0.000432 UI above the duty term 2·|50 − d|/100, which is 0.1125 UI
at 44.375% and 0.10 UI at 45 and 55%. The pad carries the clock's duty
error nearly unchanged; PVT and pad load add less than 0.0005 UI. The
clock-referenced DJ from the same transients stays below 0.000481 UI, under
0.5% of the duty term, so the realmux definition alone would not show it.
At 50% both references read between 0.00000084 and 0.000372304 UI.

The duty term alone takes 75% of row 4's 0.15 UI allocation at the measured
44.375% minimum and 67% at the ratified band edges. This closes the
duty-cycle term DR-0017 left open, by measurement at the schematic stage:
the allocation holds with 0.037399 UI to spare. It picks no remedy and
leaves DR-0017's other open items unchanged, including the PLL-attributable
0.10 UI that the separate PLL row has not shown met. Results are
provisional while DR-0017 is Proposed.

From the repository root, collect a request once on a batch submitter that
has the `batch-runner-submit` profile, then verify coverage and compare
the controls. For a re-run, mint a fresh ID with
`python3 sim/run_envelope.py write cml-driver-duty-eye`, because the
committed report is append-only.

```sh
id=20261221-161307-63b4402
dir=sim/cml-driver-duty-eye/envelopes
test ! -e "$dir/$id.json" && klt sim "$dir/$id.request.json" --backend batch \
    --wait-for-capacity 600 --report-out "$dir/$id.json" -o "sim/.work/envelopes/$id"
python3 sim/run_envelope.py verify cml-driver-duty-eye "$id"
python3 sim/cml-driver-duty-eye/compare_realmux.py "$id"
```

`compare_realmux.py` first reads the saved request's process axis. A
report names each corner's process and none of the model sections that
ran, so every `corners.process` entry must name a harness corner and send
that corner's sections in order, and `_explicit_points` must be absent or
null. Otherwise the command names the corner with both section lists, or
the override, and exits 1 before printing either table: typical sections
sent as `ss` would be compared with the realmux slow corner (#2184). The
reader is `corners.saved_request_processes`, the one `verify` uses. A
custom duty request may select any subset of the harness corners, each
exactly once. The nominal runs select `tt` alone. Only `verify` requires
all five. Both commands require `corners.temperature_param` to be `temp_c`
and a nonempty list of distinct finite temperatures. The comparator
accepts a single nominal temperature such as 27 °C, while `verify`
requires every temperature in the bench grid.
Declare a subset directly in the process, temperature and parameter lists.
Both commands reject `exclude` rules and extra axes such as a
`corners.options` sweep.

`corners.params` must contain exactly the three columns `vdd_val`,
`rate_val` and `duty_pct`, all of the same length. Each combination of
supply, rate and duty must be unique, and every rate must be 270 Mbps.
If a combination repeats, the command names both rows, counting from one.
If a rate differs, it names both rates. Either error or an uneven column
makes the command exit 1 before printing either table.
It checks each reported point, including its rate, against the request
and exits 1 for missing, unexpected, duplicated or unmeasured points.
With complete coverage it reports each duty slice's binding corner and
margin.

Each 50% control needs exactly one 270 Mbps realmux corner at the same
process, temperature and supply. That corner must be measured and have a
finite `dj_ui_*` reading for each load. If either check fails, the command
names the affected point, excludes it from the pair count and both maxima
on every load, and exits 1.
`verify` also grades row 4. A valid result above 0.15 UI would leave it
failing and would be filed as a design finding, as #816 was.
