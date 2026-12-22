# clamp-diode-charge-step: why `cml-driver-eye` aborts on the clamped assembly DUT

Not an experiment of record. This directory holds the diagnostic behind
issue #900: it has no `tb.json`, so `sim/run_corners.py` does not load it,
and it writes nothing under `sim/*/records/`.

## The finding

`sim/cml-driver-eye` against the assembly DUT with its VDD-side clamps
(`layout/sim/gf180_tmds_pad_ring_assembly_dut.spice`, issue #210) reports
`timestep too small` at the first switching edge in the nominal 742.5 Mbps
run at the bench's specified tolerances. The cause is a defect in
ngspice-47's diode model.

- Above the sidewall junction's forward-bias boundary `fcs * php`, the model
  adds the **bottom** junction's constant `F1` to the **sidewall** depletion
  charge (`dioload.c` line 559 of the 47 release:
  `deplchargeSW = czeroSW*here->DIOtF1 + ...`). The clamp models' sidewall
  and bottom parameters differ, so the stored charge steps at that bias by
  about 1.5e-16 C per diode while the capacitance stays continuous.
- At the charge step, Newton iteration can alternate between the two sides
  of the boundary until the timestep reaches `delmin`. Raising `abstol`
  let the nominal run pass the first edge, but it aborted later.
- The eye bench reaches the boundary because it holds the DUT's VDD ring at
  the core rail (`vdd_val`) and its pads at the receiver's termination rail
  (3.3 V, and 3.63 V on the `avcc` +10 % copy). A pad above the ring
  forward-biases its `diode_pd2nw_06v0` clamps, and each bit swings the pad
  0.5 V back through the boundary.

Upstream ngspice has since given the sidewall its own constant
(`DIOtF1SW`). The fleet's engine is the 47 release at patch level `p1`,
which does not carry that fix; 2AMLogic/2am#10063 asks for it.

## What the diagnostic asks

`diagnose.py` reads the step directly, with no transient. For each clamp
model and temperature it sweeps the forced bias of one diode instance at DC
(the `area=2P pj=6U` geometry of all 80 clamp cards in the assembly DUT) and
compares, between neighbouring sweep points, the charge the model says it
moved with the charge its own capacitance accounts for over the junction
voltage:

    excess = (Q[i+1] - Q[i]) - (C[i] + C[i+1]) / 2 * (V[i+1] - V[i])

It reports the largest excess and calls it a step when it is more than half
of the capacitance-times-step amount.

## Running it

```bash
python3 sim/clamp-diode-charge-step/diagnose.py
python3 sim/clamp-diode-charge-step/diagnose.py --ngspice /path/to/ngspice
```

One short `ngspice -b` DC sweep per case, sequentially, under the
git-ignored `sim/.work/clamp-diode-charge-step/`. It needs the PDK
(`sim/harness/pdk.py`'s resolution) and ngspice. `--ngspice` reads another
binary, for example a build that carries the fix. It takes a path, which
may be relative to the directory the command is run from. Exit status is 0
when every case is continuous and 1 when any case steps. It is 3 when
nothing was measured: the PDK or ngspice is missing, ngspice cannot be
started, or a sweep fails, stops early or holds a value that is not finite.

## What it showed (2026-12-22, gf180mcuD)

On this worker's `ngspice`, called the stock engine below: the 47 release at
patch level `p1`, which the worker spec installs from the same artifact the
Spot `sim` image unpacks. The engine artifact is shared with the fleet. The
PDK install need not be, and the heading names no open_pdks revision for
the reason given under "Which PDK revision" below.

| Model | Temp (°C) | Step at junction (V) | Excess charge (C) | Capacitance × step (C) | Ratio | Charge |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| `diode_pd2nw_06v0` | −40 | 0.3095 | 1.529e-16 | 2.824e-18 | 54 | STEP |
| `diode_pd2nw_06v0` | 27 | 0.2505 | 1.505e-16 | 2.990e-18 | 50 | STEP |
| `diode_pd2nw_06v0` | 125 | 0.1635 | 1.452e-16 | 3.211e-18 | 45 | STEP |
| `diode_nd2ps_06v0` | −40 | 0.3445 | 2.815e-17 | 2.897e-18 | 9.7 | STEP |
| `diode_nd2ps_06v0` | 27 | 0.2405 | 7.313e-17 | 3.010e-18 | 24 | STEP |
| `diode_nd2ps_06v0` | 125 | 0.0865 | 1.568e-16 | 3.129e-18 | 50 | STEP |

On a throwaway build of the same release tarball (sha256 `894e6496...`, the
fleet recipe's pin) with `p1` and the three-edit sidewall fix
2AMLogic/2am#10063 lists, called the fixed build below, every case is
continuous: the largest ratio of the six is 4.3e-7. The two engines print
the same capacitance and junction voltage on all 701 rows of all six sweeps;
only the charge differs.

### Which PDK revision

`diagnose.py` reads the install `sim/harness/pdk.py` resolves and prints
that install's open_pdks revision in the banner above its table. The banner
names a run; no heading here can, because the revision depends on the host.
Two are in use, and a worker can hold both:

- `c6d73a35` under `~/.volare/gf180mcuD`. `sim/harness/pdk.py` searches
  `~/.volare` first, so where that install exists the diagnostic reads it.
- `f6eeac7d` under `~/.ciel/gf180mcuD`, which is what `klt pdk find`
  resolves, and under `/opt/pdk/gf180mcuD` in the Spot `sim` image
  (`sim/pad-clamp-sink-powered/records/20261222-134452-bd7da55.md`). The
  harness has resolved this one on a worker as well
  (`sim/esd-diode-clamp-cv/records/20261221-071332-d655221.md`).

Which of the two the run behind the table read was not kept. It does not
change the table. The revisions do not share `sm141064.ngspice` byte for
byte (`f6eeac7d` writes one parameter to a line), but for the two clamp
models they describe the same devices. Checked 2026-12-22 on a worker that
holds both installs, on the stock engine:

- Every parameter of the `diode_pd2nw_06v0` card (24) and of the
  `diode_nd2ps_06v0` card (25) has the same value in both revisions. So
  have the nine scale parameters of each of `diode_typical`, `diode_ss` and
  `diode_ff`. `php` and `tphp`, which place the boundary, are among the
  card parameters.
- The `diode_pd2nw_06v0` sweep at 27 °C was run once against each install:

  ```bash
  python3 sim/clamp-diode-charge-step/diagnose.py --models diode_pd2nw_06v0 --temps 27
  GF180_PDK_PATH=~/.ciel/gf180mcuD \
      python3 sim/clamp-diode-charge-step/diagnose.py --models diode_pd2nw_06v0 --temps 27
  ```

  The banners read `c6d73a35` and `f6eeac7d`. Both print the 27 °C row of
  the table, and the two 701-row sweep files are byte-identical.

The other five rows were not re-read on either revision. For them the
agreement between the revisions rests on the parameter comparison.

## From the step to the abort

All local runs below are single-point debug probes on the committed DUT
(sha256 `b3bc0ef3...`) and the committed bench (`cml_driver_eye.spice`,
sha256 `96bf3045...`), one `ngspice` at a time. None is a record.

1. **The stall sits on the boundary.** On the stock engine,
   `tt_27c_3.30v_742p5mbps` under the default trapezoidal rule accepts 3 to
   4 ps steps into the first edge and then collapses towards
   t = 12.17896 ns, the instant the fleet jobs abort at (12.179 ns). At
   that instant the falling pad of the `avcc` +10 % copy is 0.248 V above
   the VDD ring and falling at about 5 mV/ps. The 27 °C boundary is 0.25 V
   at the junction, which trails a falling pad through the model's series
   resistance. The cold fleet aborts come earlier in the edge (12.156 ns).
   That is consistent with a nominal-`avcc` pad, 0.33 V above a 2.97 V
   ring, needing to fall only 20 mV to the −40 °C boundary of 0.31 V; the
   cold point was not probed on the stock engine here.
2. **One diode is enough.** A single `diode_pd2nw_06v0`, its bias ramped
   from 0.35 V to 0.15 V over 2 ns by an ideal source (1 ps maximum step),
   reaches 0.24997 V and is still there when a 60 s limit ends the run.
3. **A looser `abstol` moves the abort past the first edge.** At
   `tt_27c_3.30v_742p5mbps`, the fleet run with `method=gear` aborted at
   12.179 ns (#900). Separate local probes with the KLU solver, `itl4=100`
   and `trtol=1` each stalled at 12.1790 ns. With `abstol=1e-7`, a run
   shortened to 13.5 ns passed the first edge. In one local run of the
   intact 61 ns deck on stock ngspice-47, the reviewer changed only
   `abstol` from `1e-9` to `1e-7`. The run passed the 12.179 ns edge and
   stopped at 20.3554 ns with `Timestep too small`.
   [Approval comment on PR #905](https://github.com/2AMLogic/gf180-tmds-tx/pull/905#issuecomment-7958014311)
4. **Where no clamp reaches the boundary, the stock engine completes.**
   `tt_27c_3.63v_742p5mbps` puts no pad above the ring. It completes on the
   stock engine under the default rule: 101 of 101 measurements, 44 s.
5. **With the fix, the four points of #900 complete.** On the fixed build,
   under the default trapezoidal rule and the bench's own tolerances, clamps
   and `.GLOBAL vsubs` present:

   | Point | Measurements | `swing_c0` (V) | `vcm_c0` (V) | `dj_ui_c0` (UI) | `trise_ui_c2` | `itail_dc` (mA) | Checks |
   | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
   | `tt_27c_3.30v_270mbps` | 101/101 | 0.5047 | 3.0475 | 2.4e-5 | 0.065 | 10.05 | pass |
   | `tt_27c_3.30v_742p5mbps` | 101/101 | 0.5057 | 3.0467 | 7.0e-5 | 0.178 | 10.05 | pass |
   | `ss_-40c_2.97v_270mbps` | 101/101 | 0.4939 | 3.0529 | 2.4e-5 | 0.065 | 9.83 | pass |
   | `ss_-40c_2.97v_742p5mbps` | 101/101 | 0.4951 | 3.0520 | 6.4e-5 | 0.179 | 9.83 | pass |

   About 40 s per point (`sim/run_corners.py ... --backend local --no-write
   -j 1`, one operating point per command).
6. **The fix changes nothing else.** At `tt_27c_3.63v_742p5mbps` the
   stock engine and the fixed build print byte-identical values for all 101
   measurements.

## Which grid points reach the boundary

A VDD-side clamp passes the boundary when its pad sits more than
`fcs * php` above the ring at the high level and less than that at the low
level, 0.5 V lower. The boundary is 0.31 V at −40 °C, 0.25 V at 27 °C and
0.16 V at 125 °C (the `diode_pd2nw_06v0` rows above). It is set by the
model card, which is the same in both PDK revisions ("Which PDK revision").

| Core rail (`vdd_val`) | Pad above ring, nominal-`avcc` copies | Pad above ring, `avcc` +10 % copy | Reaches the boundary |
| ---: | ---: | ---: | --- |
| 2.97 V | 0.33 V | 0.66 V | yes, at every temperature |
| 3.30 V | 0 V | 0.33 V | yes, at every temperature (the +10 % copy) |
| 3.63 V | −0.33 V | 0 V | no |

That is 60 of the 90 points of the `mos` grid by arithmetic. Measured: the
fleet aborts of #796 and #900 are all at 2.97 V or 3.30 V, and the one
3.63 V point probed completes. The other 29 points at 3.63 V are a
prediction.

The `diode_nd2ps_06v0` clamps run from VSS up to each pad and stay reverse
biased in every bench here, so their step is never reached.

## The remedy, and the command

The remedy is the engine fix. Until the fleet's ngspice carries it, no
`sim/run_corners.py` invocation completes a 2.97 V or 3.30 V point of this
bench on the clamped DUT, and `--solver-method` does not help.

Once it does, the run needs no solver flag. For the four points of #900:

```sh
python3 sim/run_corners.py cml-driver-eye --backend batch --stage-models --no-write \
    --dut layout/sim/gf180_tmds_pad_ring_assembly_dut.spice \
    --corners tt --temps 27 --supply 3.30 --supply-tol 0 --rates 270 742.5 --timeout 900
python3 sim/run_corners.py cml-driver-eye --backend batch --stage-models --no-write \
    --dut layout/sim/gf180_tmds_pad_ring_assembly_dut.spice \
    --corners ss --temps -40 --supply 2.97 --supply-tol 0 --rates 270 742.5 --timeout 900
```

Solver settings, all the bench's own (`testbench/tb.json`): the default
trapezoidal rule (no `method` option), `tran 10e-12 61e-9 0 20e-12`,
`reltol=1e-6`, `abstol=1e-9`, `vntol=1e-6`. The pre-clamp baseline of #222
takes the same command with its own `--dut`, so the pair is matched with no
flag to forget.

Before spending fleet jobs, check that 2AMLogic/2am#10063 has closed and
run this diagnostic on the worker. The worker spec and the Spot image pin
one ngspice artifact, so exit 0 here is the cheap sign that the fleet's
engine carries the fix. It speaks for the engine only. The worker's run may
read another open_pdks revision than the image's ("Which PDK revision"),
and nothing local shows which models a fleet job loaded. The four fleet
jobs are what prove it, engine and PDK both: each receipt reports the
worker's PDK stamp and whether it ran staged models or the image's
(`sim/README.md`, `--stage-models`).

## What is not affected

- **C-V and DC records.** `sim/esd-diode-clamp-cv` and `sim/esd-clamp-cv`
  run an `ac` analysis, which reads the capacitance, and the capacitance is
  the same on both engines. `sim/pad-clamp-sink-powered` runs an `op`
  analysis, which does not use the stored charge.
- **Transient records taken so far.** The pre-#210 DUT has no VDD-side
  clamp, and the schematic DUT has no clamp at all.
