"""``klt yield`` campaign driver tests -- no PDK, no ngspice, no fleet.

    python3 -m unittest sim.tests.test_run_yield -v

Pins ``sim/cml-driver-mismatch/run_yield.py`` (issue #229): the campaign's
seeds (the nominal draw numbered as the Markdown mismatch records number it,
the control drawn from an independent offset), the deck's ``.param`` block,
the probes (each with its row's limits), the requests' shape -- written
offline against ``harness.pdk``'s pinned
``Pdk``, whatever the host has installed (issue #804) -- the ``derive``
command ``write`` prints, which carries the writer's sample count (issue
#1931), every printed command as a real shell delivers it (issue #2063),
and what
``report_problems`` accepts as a report that would grade ``met`` for T1
item 6 (synthetic reports shaped like ``klt yield``'s, decoded as
``derive`` does: a report repeating a JSON key is refused before it is
saved, issue #2271). The last class
turns the committed evidence into a contract: every ``klt yield`` report
``signoff/manifest.json`` cites for item 6
(analog) must still pass ``report_problems``, must pin the samples
document the manifest hashes, and that document's two source campaigns
must be the committed Monte Carlo reports, every draw of them simulated at
the process corner the citation names (issue #1955).
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import shlex
import sys
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
SIM_DIR = REPO / "sim"
TESTS_DIR = Path(__file__).resolve().parent
for _dir in (SIM_DIR, TESTS_DIR):
    if str(_dir) not in sys.path:
        sys.path.insert(0, str(_dir))

from _harness_fixtures import (  # noqa: E402
    PASTE_SHELLS,
    RecordIdAllocationMixin,
    load_script,
    pasted_argv,
    run_cli,
)
from harness import pdk as pdk_mod  # noqa: E402
from harness.provenance import decode_json, digest_and_text  # noqa: E402

YIELD_DIR = SIM_DIR / "cml-driver-mismatch" / "yield"
#: The five process corners item 6 is claimed at, one ``klt yield`` report
#: each. Written out here, never read from ``run_yield.PROCESS_CORNERS``: it
#: is what the request inventory, the mismatch-off request, the citations and
#: the worker reports behind them are each held to.
PROCESS_CORNERS = ("tt", "ff", "ss", "fs", "sf")
# Immutable fleet record in which the ground sensor includes the bias reference.
GROUND_SENSOR_CAMPAIGN = "20261124-052148-d358846"
# A host with no usable gf180mcu install that exports another variant: the
# environment the signoff ``write`` must still generate the ratified campaign
# in (issue #804).
HOSTILE_PDK_ENV = {
    "GF180_PDK_PATH": "/tmp/missing-pdk/gf180mcuD",
    "PDK_ROOT": "/tmp/missing-pdk",
    "PDK": "gf180mcuC",
}

run_yield = load_script(SIM_DIR / "cml-driver-mismatch" / "run_yield.py", "run_yield_under_test")


class _Pdk:
    variant = "gf180mcuD"
    path = Path("/pdk/gf180mcuD")
    model_lib = "/pdk/gf180mcuD/libs.tech/ngspice/sm141064.ngspice"


def _yield_report(*, n: int = 200, **overrides) -> dict:
    """A ``klt yield`` report for three measurements that would grade met."""
    measurements = []
    for spec in run_yield.MEASUREMENTS:
        name, limits = spec["name"], spec["limits"]
        mid = (limits["min"] + limits["max"]) / 2
        measurement = {
            "name": name,
            "n": n,
            "errored": 0,
            "inconclusive": 0,
            "limits": limits.copy(),
            "distribution": {"mean": mid, "stddev": 0.0, "min": mid, "max": mid},
            "sample_size": {"verdict": "sufficient", "required_n": 183},
            "negative_control": {"verdict": "detected", "n": n, "errored": 0},
        }
        measurement.update(overrides.get(name, {}))
        measurements.append(measurement)
    return {"status": "reported", "measurements": measurements}


class DeckTests(unittest.TestCase):
    def test_the_body_carries_the_param_block(self):
        """``compose_body`` renders the ``.param`` lines, then the mismatch
        switch."""
        composed = run_yield.compose_body(
            sw_stat_mismatch=1, par_tail=run_yield.PAR_TAIL_NOMINAL,
            dut_rel="dut.spice", fragment_rel="fragment.spice",
        )
        params = [
            ".param vdd_val=3.3", ".param par_pair_val=64", ".param par_tail_val=200",
            ".param par_mirror_val=10", ".param sw_stat_mismatch=1",
        ]
        self.assertEqual([line for line in composed.splitlines() if line.startswith(".param")], params)


class SeedTests(unittest.TestCase):
    def test_nominal_seeds_are_the_recorded_sample_numbers(self):
        # the Markdown mismatch records: sample i (1..N) of corner k runs base + k*1000 + i
        self.assertEqual(run_yield.BASE_SEED, 20260814)
        self.assertEqual([run_yield._seed(k, control=False) for k in range(5)], [20260815, 20261815, 20262815, 20263815, 20264815])

    def test_control_seeds_are_independent_of_the_nominal_draw(self):
        for k in range(5):
            nominal = range(run_yield._seed(k, False), run_yield._seed(k, False) + 10_000)
            control = range(run_yield._seed(k, True), run_yield._seed(k, True) + 10_000)
            self.assertFalse(set(nominal) & set(control))
        self.assertEqual(run_yield._seed(0, True), 20260814 + run_yield.CONTROL_SEED_OFFSET + 1)


class CampaignFileTests(unittest.TestCase):
    def setUp(self):
        self.directory = (YIELD_DIR / "20990101-000000-abcdef0").resolve()
        self.files = run_yield.campaign_files(self.directory, 200, _Pdk())

    def test_file_set(self):
        self.assertEqual(
            sorted(self.files),
            sorted(
                ["mc.body.spice", "negctl.body.spice", "nominal.body.spice", "nominal.request.json"]
                + [f"{kind}_{c}.request.json" for kind in ("mc", "negctl") for c in PROCESS_CORNERS]
            ),
        )

    def test_requests(self):
        mc = json.loads(self.files["mc_ss.request.json"])
        self.assertEqual(mc["netlist"], "mc.body.spice")
        self.assertEqual(mc["analysis"], {"kind": "op", "args": ""})
        self.assertEqual([p["name"] for p in mc["corners"]["process"]], ["ss"])
        self.assertEqual(mc["corners"]["temperature_c"], [27.0])
        self.assertEqual(
            mc["monte_carlo"],
            {"n": 200, "seed": 20262815, "vary": "mismatch", "seed_mode": "sequential", "seed_scope": "point"},
        )
        self.assertEqual(
            mc["measurements"],
            [
                {"name": "swing_dc", "expr": "v(outn)-v(outp)", "spec_row": "1", "limits": {"min": 0.4, "max": 0.6}},
                {"name": "vcm_dc", "expr": "(v(outn)+v(outp))/2", "spec_row": "2", "limits": {"min": 2.8, "max": 3.3}},
                {"name": "itail_dc", "expr": "((v(avcc)-v(outp))+(v(avcc)-v(outn)))/50", "spec_row": "9", "limits": {"min": 8e-3, "max": 12e-3}},
            ],
        )
        self.assertEqual(mc["models"], {"pdk": "gf180mcuD", "lib": "libs.tech/ngspice/sm141064.ngspice", "param_file": "libs.tech/ngspice/design.ngspice"})
        self.assertEqual(mc["options"], {"timeout_s": run_yield.TIMEOUT_S, "keep_artifacts": False, "ngspice_init": list(run_yield.NGSPICE_INIT)})
        self.assertEqual(mc["batch"], {"capacity_wait_s": 600, "job_ceiling_check": "split"})
        self.assertEqual(mc["netlist_source"], "schematic")
        # one job: n samples at the per-unit timeout stay inside the 3600 s ceiling
        self.assertLess(run_yield.TIMEOUT_S * 200 + 120, 3600)

        control = json.loads(self.files["negctl_ss.request.json"])
        self.assertEqual(control["monte_carlo"]["seed"], 20262815 + run_yield.CONTROL_SEED_OFFSET)
        self.assertEqual(control["netlist"], "negctl.body.spice")

        nominal = json.loads(self.files["nominal.request.json"])
        self.assertNotIn("monte_carlo", nominal)
        self.assertCountEqual([p["name"] for p in nominal["corners"]["process"]], PROCESS_CORNERS)
        self.assertEqual(nominal["netlist"], "nominal.body.spice")

    def test_bodies_differ_only_where_the_campaign_says_so(self):
        mc, control, nominal = (self.files[f"{n}.body.spice"] for n in ("mc", "negctl", "nominal"))

        def sans(body, *prefixes):
            return [line for line in body.splitlines() if not line.startswith(prefixes)]

        self.assertIn(f".param par_tail_val={run_yield.PAR_TAIL_NOMINAL}\n", mc)
        self.assertIn(f".param par_tail_val={run_yield.NEG_CTRL_PAR_TAIL}\n", control)
        self.assertIn(".param sw_stat_mismatch=1\n", mc)
        self.assertIn(".param sw_stat_mismatch=0\n", nominal)
        self.assertEqual(
            sans(mc, ".param par_tail_val", "* sw_stat_mismatch"),
            sans(control, ".param par_tail_val", "* sw_stat_mismatch"),
        )
        self.assertEqual(
            sans(mc, ".param sw_stat_mismatch", "* sw_stat_mismatch"),
            sans(nominal, ".param sw_stat_mismatch", "* sw_stat_mismatch"),
        )
        for body in (mc, control, nominal):
            self.assertNotIn("/home/", body)
            self.assertNotIn(str(REPO), body)
            includes = [line.split('"')[1] for line in body.splitlines() if line.startswith(".include")]
            self.assertEqual(len(includes), 2)
            for include in includes:
                self.assertTrue(Path(os.path.normpath(self.directory / include)).is_file(), include)
                self.assertFalse(include.startswith("/"), include)


class RecordIdAllocationTests(RecordIdAllocationMixin, unittest.TestCase):
    """``run_yield.py`` mints ids through ``report.allocate_record_id``
    (issue #779) under its own occupancy rule -- the exact ``<id>/``
    campaign directory -- and never the working-tree scan: the campaign
    writer records no dirty flag, so ``git status`` had nothing to feed.
    """

    def setUp(self):
        super().setUp()
        # Dirty on purpose: a scan would have an answer, and must not run.
        (self.root / "README.md").write_text("changed\n")
        self.yield_root = self.root / "sim" / "cml-driver-mismatch" / run_yield.YIELD_DIRNAME
        self.yield_root.mkdir(parents=True)
        # The host this class writes under has no usable gf180mcu install and
        # exports another variant (issue #804): ``write`` generates the
        # ratified campaign regardless, and looks no install up.
        for patched in (
            mock.patch.object(run_yield, "REPO_ROOT", self.root),
            mock.patch.object(run_yield, "SIM_DIR", self.root / "sim"),
            mock.patch.object(run_yield, "WORK_DIR", self.root / "sim" / ".work" / run_yield.YIELD_DIRNAME),
            mock.patch.dict(os.environ, HOSTILE_PDK_ENV),
            mock.patch.object(pdk_mod, "find_pdk", side_effect=AssertionError("must stay offline")),
            mock.patch.object(pdk_mod, "find_pinned_pdk", side_effect=AssertionError("must stay offline")),
        ):
            patched.start()
            self.addCleanup(patched.stop)

    def test_an_empty_directory_takes_the_clock_second_without_a_scan(self):
        with self.allocating() as git:
            record_id = run_yield.allocate_record_id(
                run_yield.REPO_ROOT, self.yield_root, occupied=run_yield._campaign_occupied
            )
        self.assertEqual(record_id, self.id_at(0))
        # The commit lookup alone: no branch lookup, no ``status``.
        self.assertEqual([call.args[1:] for call in git.call_args_list], [("rev-parse", "HEAD")])

    def test_an_envelope_file_is_not_a_campaign(self):
        # The other klt writer names its envelopes ``<id>.*``; the yield
        # rule looks for the ``<id>/`` directory only, so the id stays free.
        (self.yield_root / f"{self.id_at(0)}.request.json").write_text("{}\n")
        with self.allocating():
            record_id = run_yield.allocate_record_id(
                run_yield.REPO_ROOT, self.yield_root, occupied=run_yield._campaign_occupied
            )
        self.assertEqual(record_id, self.id_at(0))

    def test_an_existing_campaign_directory_occupies_its_id(self):
        (self.yield_root / self.id_at(0)).mkdir()
        with self.allocating():
            record_id = run_yield.allocate_record_id(
                run_yield.REPO_ROOT, self.yield_root, occupied=run_yield._campaign_occupied
            )
        self.assertEqual(record_id, self.id_at(1))

    def test_write_puts_the_minted_campaign_under_its_own_id(self):
        with self.allocating() as git, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(run_yield.cmd_write(None, 200), 0)
        campaign = self.yield_root / self.id_at(0)
        self.assertEqual([path.name for path in self.yield_root.iterdir()], [self.id_at(0)])
        self.assertEqual(
            sorted(path.name for path in campaign.iterdir()),
            sorted(run_yield.campaign_files(campaign, 200, _Pdk())),
        )
        self.assertEqual([call.args[1:] for call in git.call_args_list], [("rev-parse", "HEAD")])

    def test_write_looks_up_no_install_and_pins_the_ratified_variant(self):
        """Issue #804: ``write`` builds every request against ``harness.pdk``'s
        offline ``PINNED_PDK``, the design include through the builder's own
        ``param_file`` -- so on this class's host, whose ``GF180_PDK_PATH``
        names no variant, it still writes the eleven requests, each naming
        DR-0010's variant and both PDK-relative model paths."""
        record_id = "20990101-000000-abcdef0"
        with (
            mock.patch.object(run_yield.batch, "build_mc_request", wraps=run_yield.batch.build_mc_request) as spy,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(run_yield.cmd_write(record_id, 200), 0)
        self.assertEqual(spy.call_count, 11)
        for call in spy.call_args_list:
            self.assertIs(call.args[0], pdk_mod.PINNED_PDK)
            self.assertEqual(call.kwargs["param_file"], pdk_mod.GF180_NGSPICE_DESIGN_INCLUDE)
        requests = sorted((self.yield_root / record_id).glob("*.request.json"))
        self.assertEqual(len(requests), 11)
        for path in requests:
            self.assertEqual(
                json.loads(path.read_text())["models"],
                {
                    "pdk": "gf180mcuD",
                    "lib": "libs.tech/ngspice/sm141064.ngspice",
                    "param_file": "libs.tech/ngspice/design.ngspice",
                },
                path.name,
            )

    def test_an_explicit_record_id_is_used_verbatim_and_never_reused(self):
        record_id = "20990101-000000-abcdef0"
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(run_yield.cmd_write(record_id, 200), 0)
            with self.assertRaisesRegex(SystemExit, "already exists; yield campaigns are append-only"):
                run_yield.cmd_write(record_id, 200)
        self.assertEqual([path.name for path in self.yield_root.iterdir()], [record_id])
        self.assertIn(f"run_yield.py derive {record_id}", out.getvalue())
        campaign = f"sim/cml-driver-mismatch/yield/{record_id}"
        self.assertIn(
            f"\n  klt sim {campaign}/nominal.request.json --backend batch"
            f" --wait-for-capacity 600 --format json --report-out {campaign}/nominal.json"
            f" -o sim/.work/yield/{record_id}/nominal\n",
            out.getvalue(),
        )

    def test_every_printed_command_reaches_the_shell_as_the_id_written(self):
        """Issue #2063: the eleven printed ``klt sim`` commands and the
        ``derive`` after them are pasted into a shell. Unquoted, a space in
        the id split every path in two, and ``[x]`` beside the campaign ``x``
        selected that campaign's requests -- its sample count with them --
        and aimed ``--report-out`` at its collected reports."""
        stems = [f"{kind}_{corner}" for kind in ("mc", "negctl") for corner in PROCESS_CORNERS] + ["nominal"]
        # The neighbour ``[x]`` matches as a pattern, at the other count.
        code, _ = run_cli(run_yield.main, ["write", "--record-id", "x"])
        self.assertEqual(code, 0)
        for stem in stems:
            (self.yield_root / "x" / f"{stem}.json").write_text("the 200-draw report\n")
            (run_yield.WORK_DIR / "x" / stem).mkdir(parents=True)
        for record_id in ("20990101 000000-abcdef0", "[x]"):
            with self.subTest(record_id=record_id):
                code, out = run_cli(run_yield.main, ["write", "--record-id", record_id, "--n", "400"])
                self.assertEqual(code, 0)
                campaign = f"sim/cml-driver-mismatch/yield/{record_id}"
                printed = out.split("run each from the repo root, then `derive`:\n")[1].splitlines()
                self.assertEqual(len(printed), len(stems) + 1)
                for shell in PASTE_SHELLS:
                    self.assertEqual(
                        [pasted_argv(shell, line, self.root) for line in printed[:-1]],
                        [
                            [
                                "klt", "sim", f"{campaign}/{stem}.request.json", "--backend", "batch",
                                "--wait-for-capacity", "600", "--format", "json",
                                "--report-out", f"{campaign}/{stem}.json",
                                "-o", f"sim/.work/yield/{record_id}/{stem}",
                            ]
                            for stem in stems
                        ],
                        shell,
                    )
                    derive = pasted_argv(shell, printed[-1], self.root)
                    self.assertEqual(
                        derive,
                        ["python3", "sim/cml-driver-mismatch/run_yield.py", "derive", record_id, "--n", "400"],
                        shell,
                    )
                    code, out, klt_run = self._derive(derive[2:], 400)
                    self.assertEqual(code, 0, out)
                    self.assertEqual(
                        [call.args[1][1] for call in klt_run.call_args_list if call.args[1][0] == "yield-samples"],
                        [f"{campaign}/mc_{corner}.json" for corner in PROCESS_CORNERS],
                        shell,
                    )
                sampled = [self.root / campaign / f"{stem}.request.json" for stem in stems[:-1]]
                self.assertEqual({json.loads(p.read_text())["monte_carlo"]["n"] for p in sampled}, {400})

    def _derive(self, argv: list[str], usable: int) -> tuple[int, str, mock.Mock]:
        """``main(argv)`` over synthetic ``klt`` output: every corner's
        ``klt yield`` report carries ``usable`` draws of each measurement and
        would otherwise grade."""
        report = json.dumps(_yield_report(n=usable))
        with mock.patch.object(
            run_yield, "_run", side_effect=lambda klt, args: report if args[0] == "yield" else "{}\n"
        ) as klt_run:
            code, out = run_cli(run_yield.main, argv)
        return code, out, klt_run

    def test_printed_derive_reads_campaigns_named_like_options(self):
        """Issue #2214: ``derive --help`` exited successfully without checking any samples."""
        for record_id in ("--", "--help", "--n=1", "-$TRIAL"):
            code, out = run_cli(run_yield.main, ["write", f"--record-id={record_id}", "--n", "400"])
            self.assertEqual(code, 0, out)
            command = out.splitlines()[-1]
            campaign = f"sim/cml-driver-mismatch/yield/{record_id}"
            for shell in PASTE_SHELLS:
                with self.subTest(record_id=record_id, shell=shell):
                    argv = pasted_argv(shell, command, self.root)
                    code, out, klt_run = self._derive(argv[2:], 400)
                    self.assertEqual(code, 0, out)
                    calls = [call.args[1] for call in klt_run.call_args_list]
                    self.assertEqual(
                        [args[1:4] for args in calls if args[0] == "yield-samples"],
                        [
                            [f"{campaign}/mc_{corner}.json", "--negative-control", f"{campaign}/negctl_{corner}.json"]
                            for corner in PROCESS_CORNERS
                        ],
                    )

    def test_the_printed_derive_command_checks_the_count_write_requested(self):
        """Issue #1931: ``write`` prints ``derive`` with its own ``--n``, so
        following the printed command holds every corner to the count the
        requests ask for, never to ``derive``'s default."""
        corners = len(run_yield.PROCESS_CORNERS)
        for flags, written in (([], run_yield.DEFAULT_N), (["--n", "400"], 400)):
            with self.subTest(written=written):
                record_id = f"20990101-000000-{written:07d}"
                code, out = run_cli(run_yield.main, ["write", "--record-id", record_id, *flags])
                self.assertEqual(code, 0)
                sampled = sorted((self.yield_root / record_id).glob("*_*.request.json"))
                self.assertEqual(len(sampled), 2 * corners)
                self.assertEqual({json.loads(p.read_text())["monte_carlo"]["n"] for p in sampled}, {written})
                printed = out.splitlines()[-1]
                self.assertEqual(
                    printed, f"  python3 sim/cml-driver-mismatch/run_yield.py derive {record_id} --n {written}"
                )
                derive = shlex.split(printed)[2:]
                code, out, _ = self._derive(derive, written)
                self.assertEqual(code, 0, out)
                # One draw short, and the other campaign size's full count.
                for usable in (written - 1, 600 - written):
                    code, out, _ = self._derive(derive, usable)
                    self.assertEqual(code, 1, out)
                    self.assertEqual(
                        out.count(f"{usable} usable samples, expected {written}"),
                        2 * len(run_yield.MEASUREMENTS) * corners,
                        out,
                    )
                    self.assertIn(f"FAIL: {corners} report(s) would not grade", out)
                # The printed command takes the recipe's ``--klt`` unchanged.
                code, out, klt_run = self._derive([*derive, "--klt", "pinned-klt"], written)
                self.assertEqual(code, 0, out)
                self.assertEqual({call.args[0] for call in klt_run.call_args_list}, {"pinned-klt"})

    def test_a_hand_typed_derive_still_defaults_to_200_draws(self):
        record_id = "20990101-000000-abcdef0"
        self.assertEqual(run_cli(run_yield.main, ["write", "--record-id", record_id])[0], 0)
        code, out, klt_run = self._derive(["derive", record_id], 200)
        self.assertEqual(code, 0, out)
        self.assertEqual({call.args[0] for call in klt_run.call_args_list}, {"klt"})
        code, out, _ = self._derive(["derive", record_id], 400)
        self.assertEqual(code, 1, out)
        self.assertIn("400 usable samples, expected 200", out)

    def test_a_yield_report_repeating_a_key_fails_its_corner_and_is_not_saved(self):
        """Issue #2271: ``json.loads`` keeps the last of two members, so a tt
        report writing ``n`` 100 then 200 graded as 200 draws. Either order
        fails that corner naming the report and the key, leaves no yield
        report behind in the fresh campaign, and still derives the rest."""
        clean = json.dumps(_yield_report())
        head, member, tail = clean.partition('"n": 200')
        self.assertEqual(member, '"n": 200')
        for first, second in ((100, 200), (200, 100)):
            record_id = f"20990101-000000-{first:07d}"
            with self.subTest(order=(first, second)):
                code, out = run_cli(run_yield.main, ["write", "--record-id", record_id])
                self.assertEqual(code, 0, out)
                campaign = self.yield_root / record_id
                reports = {
                    corner: f'{head}"n": {first}, "n": {second}{tail}' if corner == "tt" else clean
                    for corner in PROCESS_CORNERS
                }
                with mock.patch.object(
                    run_yield, "_run",
                    side_effect=lambda klt, args: (
                        reports[Path(args[1]).name.removeprefix("samples_").removesuffix(".json")]
                        if args[0] == "yield" else "{}\n"
                    ),
                ):
                    code, out = run_cli(run_yield.main, ["derive", record_id])
                self.assertEqual(code, 1, out)
                self.assertIn(
                    f"sim/cml-driver-mismatch/yield/{record_id}/yield_tt.json:"
                    " ambiguous klt yield report, not saved: object repeats key 'n'",
                    out,
                )
                self.assertIn("FAIL: 1 report(s) would not grade", out)
                self.assertEqual(
                    sorted(p.name for p in campaign.glob("yield_*.json")),
                    sorted(f"yield_{corner}.json" for corner in PROCESS_CORNERS[1:]),
                )
                for corner in PROCESS_CORNERS[1:]:
                    self.assertEqual((campaign / f"yield_{corner}.json").read_text(), clean)
                self.assertEqual(len(list(campaign.glob("samples_*.json"))), len(PROCESS_CORNERS))

    def test_a_report_that_only_fails_grading_is_still_saved_as_klt_wrote_it(self):
        """Issue #2271: an unambiguous report is committed before grading,
        so one that is short stays on disk as the record of what failed."""
        record_id = "20990101-000000-abcdef0"
        self.assertEqual(run_cli(run_yield.main, ["write", "--record-id", record_id])[0], 0)
        campaign = self.yield_root / record_id
        code, out, _ = self._derive(["derive", record_id], 100)
        self.assertEqual(code, 1, out)
        self.assertIn("100 usable samples, expected 200", out)
        self.assertEqual(
            sorted(p.name for p in campaign.glob("yield_*.json")),
            sorted(f"yield_{corner}.json" for corner in PROCESS_CORNERS),
        )
        for corner in PROCESS_CORNERS:
            self.assertEqual((campaign / f"yield_{corner}.json").read_text(), json.dumps(_yield_report(n=100)))

    def test_a_record_id_claimed_during_write_is_refused_and_left_alone(self):
        record_id = "20990101-000000-abcdef0"
        campaign = self.yield_root / record_id
        real_mkdir = Path.mkdir

        def claim_first(path, *args, **kwargs):
            if path == campaign:
                real_mkdir(path, parents=True)
                (path / "winner").write_text("theirs\n")
            return real_mkdir(path, *args, **kwargs)

        with (
            mock.patch.object(Path, "mkdir", autospec=True, side_effect=claim_first),
            contextlib.redirect_stdout(io.StringIO()) as out,
            self.assertRaisesRegex(SystemExit, "already exists; yield campaigns are append-only"),
        ):
            run_yield.cmd_write(record_id, 200)
        self.assertEqual([path.name for path in campaign.iterdir()], ["winner"])
        self.assertEqual((campaign / "winner").read_text(), "theirs\n")
        self.assertEqual(out.getvalue(), "")


class ReportProblemTests(unittest.TestCase):
    def test_a_sized_detected_in_limit_report_has_no_problems(self):
        self.assertEqual(run_yield.report_problems(_yield_report(), 200), [])

    def test_each_expected_measurement_is_required_exactly_once(self):
        report = _yield_report()
        report["measurements"][2] = report["measurements"][0]
        self.assertEqual(run_yield.report_problems(report, 200), [
            "swing_dc: 2 results, expected exactly 1", "itail_dc: 0 results, expected exactly 1",
        ])
        self.assertEqual(len(run_yield.report_problems(_yield_report() | {"measurements": []}, 200)), 3)

    def test_missing_or_changed_limits_are_a_problem(self):
        for limits in (None, {"min": 0.008}, {"min": 0.007, "max": 0.012}):
            report = _yield_report(itail_dc={"limits": limits})
            if limits is None:
                del report["measurements"][2]["limits"]
            with self.subTest(limits=limits):
                problems = run_yield.report_problems(report, 200)
                self.assertEqual(len(problems), 1)
                self.assertIn("itail_dc: reported limits", problems[0])

    def test_undersized_sample_is_a_problem(self):
        report = _yield_report(vcm_dc={"sample_size": {"verdict": "insufficient", "required_n": 400}})
        self.assertEqual(run_yield.report_problems(report, 200), ["vcm_dc: sample_size.verdict 'insufficient'"])

    def test_undetected_control_is_a_problem(self):
        report = _yield_report(itail_dc={"negative_control": {"verdict": "not_detected", "n": 200}})
        self.assertEqual(run_yield.report_problems(report, 200), ["itail_dc: negative_control.verdict 'not_detected'"])

    def test_missing_control_is_a_problem(self):
        report = _yield_report(swing_dc={"negative_control": None})
        self.assertEqual(run_yield.report_problems(report, 200), ["swing_dc: negative_control.verdict None"])

    def test_detected_control_still_requires_a_complete_campaign(self):
        for draws, problem in (
            ({"n": 100}, "100 usable samples, expected 200"),
            ({"n": 201}, "201 usable samples, expected 200"),
            ({}, "None usable samples, expected 200"),
            ({"n": 200, "errored": 1}, "1 errored, 0 inconclusive draws"),
            ({"n": 200, "inconclusive": 2}, "0 errored, 2 inconclusive draws"),
        ):
            with self.subTest(draws=draws):
                report = _yield_report(swing_dc={"negative_control": {"verdict": "detected", **draws}})
                self.assertEqual(
                    run_yield.report_problems(report, 200),
                    [f"swing_dc.negative_control: {problem}"],
                )

    def test_errored_or_short_draw_is_a_problem(self):
        report = _yield_report(vcm_dc={"errored": 3, "inconclusive": 1, "n": 196})
        self.assertEqual(
            run_yield.report_problems(report, 200),
            ["vcm_dc: 196 usable samples, expected 200", "vcm_dc: 3 errored, 1 inconclusive draws"],
        )

    def test_equal_extremes_and_exact_limits_are_valid(self):
        report = _yield_report(
            swing_dc={"distribution": {"min": 0.4, "max": 0.6}},
            vcm_dc={"distribution": {"min": 3, "max": 3}},
        )
        self.assertEqual(run_yield.report_problems(report, 200), [])

    def test_each_reversed_span_is_one_problem(self):
        report = _yield_report(
            swing_dc={"distribution": {"min": 0.67, "max": 0.474224}},
            vcm_dc={"distribution": {"min": 3.1, "max": 3.0}},
        )
        self.assertEqual(
            run_yield.report_problems(report, 200),
            ["swing_dc: invalid range min 0.67, max 0.474224", "vcm_dc: invalid range min 3.1, max 3.0"],
        )

    def test_missing_or_malformed_extremes_are_reported_as_a_pair(self):
        for dist in (
            {"max": 0.5}, {"min": 0.5}, {"min": None, "max": None},
            {"min": False, "max": 0.5}, {"min": 0.5, "max": True},
            {"min": "0.4", "max": 0.5}, {"min": 0.5, "max": []},
            {"min": float("nan"), "max": 0.5}, {"min": 0.5, "max": float("inf")},
        ):
            with self.subTest(distribution=dist):
                report = _yield_report(swing_dc={"distribution": dist})
                self.assertEqual(
                    run_yield.report_problems(report, 200),
                    [f"swing_dc: invalid range min {dist.get('min')!r}, max {dist.get('max')!r}"],
                )

    def test_observed_span_outside_the_row_limits_is_a_problem(self):
        report = _yield_report(
            swing_dc={"distribution": {"min": -0.39, "max": 1.61, "mean": 0.5, "stddev": 0.01}}
        )
        self.assertEqual(
            run_yield.report_problems(report, 200),
            ["swing_dc: min -0.39 below limit 0.4", "swing_dc: max 1.61 above limit 0.6"],
        )

    def test_failing_status_is_a_problem(self):
        report = _yield_report()
        report["status"] = "fail"
        self.assertEqual(run_yield.report_problems(report, 200), ["klt yield status 'fail'"])


class CitedYieldReportTests(unittest.TestCase):
    """The committed contract for every item-6 (analog) citation.

    A citation names one process corner's ``klt yield`` report. The samples
    document it pins and that document's two source reports must be that
    corner's files in the citation's own campaign directory, and each is
    hashed and parsed from one read (issue #1888): the bytes a recorded hash
    pins are the bytes the simulation assertions run on. A filename is only
    a claim about the corner, so every point of a source report must also
    say the worker simulated it (issue #1955).
    """

    #: ``run_yield.cmd_derive``: derivation role -> source report prefix.
    SOURCE_PREFIXES = {"nominal": "mc", "negative_control": "negctl"}

    def setUp(self):
        manifest = json.loads((REPO / "signoff" / "manifest.json").read_text())
        self.citations = (manifest.get("evidence") or {}).get("6.analog")
        self.rows = (manifest.get("spec_rows") or {}).get("6.analog")
        if not isinstance(self.citations, list):
            self.fail("manifest cites no item-6 (analog) klt yield reports")
        if not isinstance(self.rows, list):
            self.fail('manifest declares no spec_rows."6.analog" row set')

    def _cited(self):
        for citation in self.citations:
            path = Path(citation["file"])
            self.assertEqual(path.parts[0], "sim", citation["file"])
            yield citation, REPO / path

    def _assert_ran_the_committed_body(
        self, report: dict, directory: Path, body: str, processes: tuple[str, ...]
    ) -> None:
        """``report`` is a fleet worker's ``klt sim`` run of ``directory``'s
        committed ``<body>.body.spice`` at ``processes`` -- one entry per
        simulated point, in any order -- with a tail current that is the
        load current its own common mode implies."""
        body_path = directory / f"{body}.body.spice"
        self.assertEqual(report["netlist"], {"path": str(body_path.relative_to(REPO)), "scope": "repo"})
        self.assertEqual(
            report["provenance"]["input"]["content_hash"],
            "sha256:" + hashlib.sha256(body_path.read_bytes()).hexdigest(),
        )
        self.assertEqual(report["environment"]["engine_host"], "worker")
        self.assertCountEqual([point["process"] for point in report["corners"]], processes)
        for point in report["corners"]:
            measured = {m["name"]: m["value"] for m in point["measurements"]}
            # Sum of the two 50-ohm termination currents at AVCC=3.3 V.
            load_current = 2 * (3.3 - measured["vcm_dc"]) / 50
            # The archived campaign also sensed the 500 uA bias branch.
            bias = 500e-6 if directory.name == GROUND_SENSOR_CAMPAIGN else 0.0
            # ngspice prints common-mode voltage to the nearest microvolt.
            self.assertAlmostEqual(measured["itail_dc"], load_current + bias, delta=3e-8, msg=point["corner_id"])
        for measurement in report["measurements"]:
            self.assertIn(measurement["name"], [m["name"] for m in run_yield.MEASUREMENTS])

    def test_each_citation_grades_and_traces_to_its_own_corner_runs(self):
        self.assertEqual([r["id"] for r in self.rows], ["1", "2", "9"])
        corners = []
        for citation, path in self._cited():
            directory, corner = path.parent, path.stem.removeprefix("yield_")
            corners.append(corner)
            with self.subTest(report=citation["file"]):
                self.assertEqual(path.name, f"yield_{corner}.json")
                report = decode_json(path.read_text())
                samples = directory / f"samples_{corner}.json"
                samples_digest, samples_text = digest_and_text(samples)
                derived = json.loads(samples_text)
                # Both sampled legs draw the count the nominal request asks for.
                n = json.loads((directory / f"mc_{corner}.request.json").read_text())["monte_carlo"]["n"]
                with self.subTest(check="rows"):
                    expected = ["1", "2"] if directory.name == GROUND_SENSOR_CAMPAIGN else ["1", "2", "9"]
                    self.assertEqual(citation["rows"], expected)
                with self.subTest(check="grading"):
                    self.assertEqual(run_yield.report_problems(report, n), [])
                    self.assertEqual(report["status"], "reported")
                with self.subTest(check="samples pin"):
                    self.assertEqual(report["samples"], str(samples.relative_to(REPO)))
                    self.assertEqual(citation["content_hash"], "sha256:" + samples_digest)
                    for measurement in derived["measurements"]:
                        self.assertEqual(measurement["negative_control"]["description"], run_yield.CONTROL_DESCRIPTION)
                for role, prefix in self.SOURCE_PREFIXES.items():
                    with self.subTest(source=role):
                        source = directory / f"{prefix}_{corner}.json"
                        source_digest, source_text = digest_and_text(source)
                        recorded = derived["derivation"][role]
                        self.assertEqual(recorded["path"], str(source.relative_to(REPO)))
                        self.assertEqual(recorded["content_hash"], "sha256:" + source_digest)
                        self._assert_ran_the_committed_body(
                            json.loads(source_text), directory, prefix, (corner,) * n
                        )
        self.assertCountEqual(corners, PROCESS_CORNERS)

    def test_mismatch_off_references_ran_the_committed_body(self):
        """Each cited campaign shares one five-corner mismatch-off reference."""
        for directory in sorted({path.parent for _, path in self._cited()}):
            with self.subTest(campaign=directory.name):
                report = json.loads((directory / "nominal.json").read_text())
                self._assert_ran_the_committed_body(report, directory, "nominal", PROCESS_CORNERS)

    def test_campaign_inputs_regenerate_byte_for_byte(self):
        """Regenerated with the ``Pdk`` ``write`` itself builds against
        (issue #804): the committed campaigns are what the offline pinned
        configuration produces, not what some host's install once did."""
        for request_path in sorted(YIELD_DIR.glob("*/mc_tt.request.json")):
            directory = request_path.parent
            n = json.loads(request_path.read_text())["monte_carlo"]["n"]
            files = run_yield.campaign_files(directory, n, pdk_mod.PINNED_PDK)
            committed = sorted(p.name for p in directory.iterdir() if p.name.endswith((".request.json", ".body.spice")))
            self.assertEqual(sorted(files), committed, str(directory))
            for name, text in files.items():
                if directory.name == GROUND_SENSOR_CAMPAIGN:
                    # Reproduce this archived input, including its known wiring error.
                    text = text.replace("((v(avcc)-v(outp))+(v(avcc)-v(outn)))/50", "i(vsens)")
                self.assertEqual((directory / name).read_text(), text, f"{directory.name}/{name} is stale")


if __name__ == "__main__":
    unittest.main()
