"""``klt yield`` campaign driver tests -- no PDK, no ngspice, no fleet.

    python3 -m unittest sim.tests.test_run_yield -v

Pins ``sim/cml-driver-mismatch/run_yield.py`` (issue #229): the campaign's
seeds (the nominal draw numbered by the schedule ``run_mc.py`` submits
too, the control drawn from an independent offset), the probes (the
expressions ``run_mc.py`` measures, each with its row's limits), the
requests' shape -- written offline against ``harness.pdk``'s pinned
``Pdk``, whatever the host has installed (issue #804) -- and what
``report_problems`` accepts as a report that would grade ``met`` for T1
item 6 (synthetic reports shaped like ``klt yield``'s). The last class
turns the committed evidence into a contract: every ``klt yield`` report
``signoff/manifest.json`` cites for item 6
(analog) must still pass ``report_problems``, must pin the samples
document the manifest hashes, and that document's two source campaigns
must be the committed Monte Carlo reports.
"""

from __future__ import annotations

import contextlib
import datetime as _dt
import hashlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
SIM_DIR = REPO / "sim"
TESTS_DIR = Path(__file__).resolve().parent
MISMATCH_DIR = SIM_DIR / "cml-driver-mismatch"
for _dir in (SIM_DIR, TESTS_DIR, MISMATCH_DIR):
    if str(_dir) not in sys.path:
        sys.path.insert(0, str(_dir))

import campaign  # noqa: E402
from _harness_fixtures import FROZEN_UTC, fake_pdk, frozen_clock, init_git_repo  # noqa: E402
from harness import pdk as pdk_mod  # noqa: E402
from harness import report as report_mod  # noqa: E402
from harness.corners import CORNER_SETS, CORNERS  # noqa: E402

YIELD_DIR = SIM_DIR / "cml-driver-mismatch" / "yield"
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


def _load_run_yield():
    path = SIM_DIR / "cml-driver-mismatch" / "run_yield.py"
    spec = importlib.util.spec_from_file_location("run_yield_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


run_yield = _load_run_yield()


class _Pdk:
    variant = "gf180mcuD"
    path = Path("/pdk/gf180mcuD")
    model_lib = "/pdk/gf180mcuD/libs.tech/ngspice/sm141064.ngspice"


def _yield_report(**overrides) -> dict:
    """A ``klt yield`` report for three measurements that would grade met."""
    measurements = []
    for spec in run_yield.MEASUREMENTS:
        name, limits = spec["name"], spec["limits"]
        mid = (limits["min"] + limits["max"]) / 2
        measurement = {
            "name": name,
            "n": 200,
            "errored": 0,
            "inconclusive": 0,
            "limits": limits.copy(),
            "distribution": {"mean": mid, "stddev": 0.0, "min": mid, "max": mid},
            "sample_size": {"verdict": "sufficient", "required_n": 183},
            "negative_control": {"verdict": "detected"},
        }
        measurement.update(overrides.get(name, {}))
        measurements.append(measurement)
    return {"status": "reported", "measurements": measurements}


class RunMcParityTests(unittest.TestCase):
    """The campaign re-expresses ``run_mc.py``'s deck. Both drivers build
    from the one ``campaign.py`` definition (issue #789); these checks
    catch a driver that shadows a shared constant with a local copy."""

    def _run_mc(self):
        path = SIM_DIR / "cml-driver-mismatch" / "run_mc.py"
        spec = importlib.util.spec_from_file_location("run_mc_for_run_yield", path)
        run_mc = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = run_mc
        spec.loader.exec_module(run_mc)
        return run_mc

    def test_deck_constants_match_run_mc(self):
        run_mc = self._run_mc()
        self.assertEqual(run_yield.TEMP_C, run_mc.TEMP_C)
        self.assertEqual(
            (run_yield.PAR_PAIR_NOMINAL, run_yield.PAR_TAIL_NOMINAL, run_yield.PAR_MIRROR_NOMINAL),
            (run_mc.PAR_PAIR_NOMINAL, run_mc.PAR_TAIL_NOMINAL, run_mc.PAR_MIRROR_NOMINAL),
        )
        self.assertEqual(run_yield.NEG_CTRL_PAR_TAIL, run_mc.NEG_CTRL_PAR_TAIL)
        self.assertEqual(run_yield.NGSPICE_INIT, run_mc.NGSPICE_INIT)
        self.assertEqual(run_yield.BASE_SEED, run_mc.BASE_SEED)
        self.assertEqual(run_yield.PROCESS_CORNERS, [CORNERS[name] for name in CORNER_SETS["mos"]])
        probes = [(m["name"], m["expr"]) for m in run_mc.MEASUREMENTS]
        self.assertEqual(probes, list(campaign.DC_PROBES))
        self.assertEqual([(m["name"], m["expr"]) for m in run_yield.MEASUREMENTS[:2]], probes)
        # run_mc.py numbers corner k's first sample base_seed + k*1000 + 1
        # (its default base seed is 20260814, the seed its records cite)
        self.assertEqual(run_yield._seed(2, False), 20260814 + 2 * 1000 + 1)
        self.assertEqual(run_yield._seed(2, False), campaign.first_sample_seed(20260814, 2))

    def test_a_probe_correction_in_the_campaign_reaches_both_drivers(self):
        """A corrected expression in ``campaign.py`` lands in both drivers'
        requests: a driver that spelled its probe out itself would keep
        submitting the old formula under the same measurement name."""
        corrected = (("swing_dc", "v(outp)-v(outn)"), ("vcm_dc", "(v(outp)+v(outn))/2"))
        with mock.patch.object(campaign, "DC_PROBES", corrected):
            run_mc = self._run_mc()
            corrected_yield = _load_run_yield()
        self.assertEqual(run_mc.MEASUREMENTS, [{"name": name, "expr": expr} for name, expr in corrected])
        self.assertEqual([(m["name"], m["expr"]) for m in corrected_yield.MEASUREMENTS[:2]], list(corrected))
        self.assertEqual(
            [(m["name"], m["spec_row"], m["limits"]) for m in corrected_yield.MEASUREMENTS],
            [
                ("swing_dc", "1", {"min": 0.4, "max": 0.6}),
                ("vcm_dc", "2", {"min": 2.8, "max": 3.3}),
                ("itail_dc", "9", {"min": 8e-3, "max": 12e-3}),
            ],
        )

    def test_both_decks_carry_the_same_param_block(self):
        """``write_body`` and ``compose_body`` render the same ``.param``
        lines, and ``run_mc.py`` keeps the switch after the PDK design
        include it overrides (``design.ngspice`` defaults
        ``sw_stat_mismatch`` to 0)."""
        run_mc = self._run_mc()
        pdk = fake_pdk()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "mc.body.spice"
            run_mc.write_body(
                pdk, path, sw_stat_mismatch=1, par_pair=run_mc.PAR_PAIR_NOMINAL,
                par_tail=run_mc.PAR_TAIL_NOMINAL, par_mirror=run_mc.PAR_MIRROR_NOMINAL,
            )
            written = path.read_text()
        composed = run_yield.compose_body(
            sw_stat_mismatch=1, par_tail=run_yield.PAR_TAIL_NOMINAL,
            dut_rel="dut.spice", fragment_rel="fragment.spice",
        )
        params = [
            ".param vdd_val=3.3", ".param par_pair_val=64", ".param par_tail_val=200",
            ".param par_mirror_val=10", ".param sw_stat_mismatch=1",
        ]
        self.assertEqual([line for line in written.splitlines() if line.startswith(".param")], params)
        self.assertEqual([line for line in composed.splitlines() if line.startswith(".param")], params)
        lines = written.splitlines()
        self.assertLess(
            lines.index(f'.include "{pdk.design_include}"'), lines.index(".param sw_stat_mismatch=1")
        )


class SeedTests(unittest.TestCase):
    def test_nominal_seeds_are_run_mc_sample_numbers(self):
        # run_mc.py: sample i (1..N) of corner k runs base + k*1000 + i
        self.assertEqual(run_yield.BASE_SEED, 20260814)
        self.assertEqual([run_yield._seed(k, control=False) for k in range(5)], [20260815, 20261815, 20262815, 20263815, 20264815])

    def test_control_seeds_are_independent_of_the_nominal_draw(self):
        for k in range(5):
            nominal = range(run_yield._seed(k, False), run_yield._seed(k, False) + 10_000)
            control = range(run_yield._seed(k, True), run_yield._seed(k, True) + 10_000)
            self.assertFalse(set(nominal) & set(control))
        self.assertEqual(run_yield._seed(0, True), 20260814 + run_yield.CONTROL_SEED_OFFSET + 1)

    def test_seeds_come_from_the_campaign_schedule(self):
        """``_seed`` is the schedule ``run_mc.py`` submits from too
        (``campaign.first_sample_seed``), taken at the base seed or at the
        control's offset from it -- never a private formula."""
        self.assertIs(run_yield.first_sample_seed, campaign.first_sample_seed)
        asked = []

        def schedule(base_seed, corner_index):
            asked.append((base_seed, corner_index))
            return base_seed + 7 * corner_index + 1

        with mock.patch.object(run_yield, "first_sample_seed", schedule):
            self.assertEqual(
                [run_yield._seed(k, control=False) for k in (0, 2)], [20260815, 20260814 + 7 * 2 + 1]
            )
            self.assertEqual(
                run_yield._seed(2, control=True), 20260814 + run_yield.CONTROL_SEED_OFFSET + 7 * 2 + 1
            )
        self.assertEqual(
            asked, [(20260814, 0), (20260814, 2), (20260814 + run_yield.CONTROL_SEED_OFFSET, 2)]
        )


class CampaignFileTests(unittest.TestCase):
    def setUp(self):
        self.directory = (YIELD_DIR / "20990101-000000-abcdef0").resolve()
        self.files = run_yield.campaign_files(self.directory, 200, _Pdk())

    def test_file_set(self):
        self.assertEqual(
            sorted(self.files),
            sorted(
                ["mc.body.spice", "negctl.body.spice", "nominal.body.spice", "nominal.request.json"]
                + [f"{kind}_{c}.request.json" for kind in ("mc", "negctl") for c in ("tt", "ff", "ss", "fs", "sf")]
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
        self.assertEqual(len(nominal["corners"]["process"]), 5)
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


class RecordIdAllocationTests(unittest.TestCase):
    """``run_yield.py`` mints ids through ``report.allocate_record_id``
    (issue #779) under its own occupancy rule -- the exact ``<id>/``
    campaign directory -- and never the working-tree scan: the campaign
    writer records no dirty flag, so ``git status`` had nothing to feed.
    """

    def setUp(self):
        self.root, self.git = init_git_repo(self)
        (self.root / "README.md").write_text("seed\n")
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", "seed")
        # Dirty on purpose: a scan would have an answer, and must not run.
        (self.root / "README.md").write_text("changed\n")
        self.short = self.git("rev-parse", "HEAD").stdout.strip()[:7]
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

    def id_at(self, seconds: int = 0) -> str:
        """The id an allocation mints ``seconds`` after the frozen clock."""
        return report_mod.format_record_id(self.short, FROZEN_UTC + _dt.timedelta(seconds=seconds))

    @contextlib.contextmanager
    def allocating(self):
        """The frozen clock, yielding a trace of every ``git`` subcommand
        run inside -- the record of whether an allocation scanned the tree."""
        with (
            frozen_clock(),
            mock.patch.object(report_mod, "_git", wraps=report_mod._git) as git,
        ):
            yield git

    def test_an_empty_directory_takes_the_clock_second_without_a_scan(self):
        with self.allocating() as git:
            record_id = run_yield._mint_record_id(self.yield_root)
        self.assertEqual(record_id, self.id_at(0))
        # git_identity's two lookups, and nothing else: no ``status``.
        self.assertEqual([call.args[1] for call in git.call_args_list], ["rev-parse", "rev-parse"])

    def test_an_envelope_file_is_not_a_campaign(self):
        # The other klt writer names its envelopes ``<id>.*``; the yield
        # rule looks for the ``<id>/`` directory only, so the id stays free.
        (self.yield_root / f"{self.id_at(0)}.request.json").write_text("{}\n")
        with self.allocating():
            record_id = run_yield._mint_record_id(self.yield_root)
        self.assertEqual(record_id, self.id_at(0))

    def test_an_existing_campaign_directory_occupies_its_id(self):
        (self.yield_root / self.id_at(0)).mkdir()
        with self.allocating():
            record_id = run_yield._mint_record_id(self.yield_root)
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
        self.assertEqual([call.args[1] for call in git.call_args_list], ["rev-parse", "rev-parse"])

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
        report = _yield_report(itail_dc={"negative_control": {"verdict": "not_detected"}})
        self.assertEqual(run_yield.report_problems(report, 200), ["itail_dc: negative_control.verdict 'not_detected'"])

    def test_missing_control_is_a_problem(self):
        report = _yield_report(swing_dc={"negative_control": None})
        self.assertEqual(run_yield.report_problems(report, 200), ["swing_dc: negative_control.verdict None"])

    def test_errored_or_short_draw_is_a_problem(self):
        report = _yield_report(vcm_dc={"errored": 3, "inconclusive": 1, "n": 196})
        self.assertEqual(
            run_yield.report_problems(report, 200),
            ["vcm_dc: 196 usable samples, expected 200", "vcm_dc: 3 errored, 1 inconclusive draws"],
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
    """The committed contract for every item-6 (analog) citation."""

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

    def test_one_report_per_process_corner(self):
        self.assertEqual(
            sorted(Path(c["file"]).name for c, _ in self._cited()),
            sorted(f"yield_{c}.json" for c in ("tt", "ff", "ss", "fs", "sf")),
        )
        self.assertEqual([r["id"] for r in self.rows], ["1", "2", "9"])
        for citation, path in self._cited():
            expected = ["1", "2"] if path.parent.name == GROUND_SENSOR_CAMPAIGN else ["1", "2", "9"]
            self.assertEqual(citation["rows"], expected)

    def test_cited_reports_would_grade_and_pin_their_samples(self):
        for citation, path in self._cited():
            report = json.loads(path.read_text())
            request = path.parent / path.name.replace("yield_", "mc_").replace(".json", ".request.json")
            n = json.loads(request.read_text())["monte_carlo"]["n"]
            self.assertEqual(run_yield.report_problems(report, n), [], citation["file"])
            self.assertEqual(report["status"], "reported", citation["file"])
            samples = REPO / report["samples"]
            self.assertTrue(samples.is_file(), report["samples"])
            self.assertEqual(
                citation["content_hash"], "sha256:" + hashlib.sha256(samples.read_bytes()).hexdigest(), citation["file"]
            )

    def test_samples_come_from_the_committed_campaigns(self):
        for citation, path in self._cited():
            report = json.loads(path.read_text())
            derived = json.loads((REPO / report["samples"]).read_text())
            for role in ("nominal", "negative_control"):
                source = REPO / derived["derivation"][role]["path"]
                self.assertTrue(source.is_file(), derived["derivation"][role]["path"])
                self.assertEqual(
                    derived["derivation"][role]["content_hash"],
                    "sha256:" + hashlib.sha256(source.read_bytes()).hexdigest(),
                )
            for measurement in derived["measurements"]:
                self.assertEqual(measurement["negative_control"]["description"], run_yield.CONTROL_DESCRIPTION)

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

    def test_monte_carlo_reports_ran_the_committed_bodies(self):
        for citation, path in self._cited():
            directory = path.parent
            for stem, body in (("mc", "mc"), ("negctl", "negctl"), ("nominal", "nominal")):
                report_path = directory / (f"{stem}.json" if stem == "nominal" else f"{stem}_{path.name.split('_', 1)[1]}")
                report = json.loads(report_path.read_text())
                self.assertEqual(report["netlist"], {"path": str((directory / f"{body}.body.spice").relative_to(REPO)), "scope": "repo"}, str(report_path))
                self.assertEqual(
                    report["provenance"]["input"]["content_hash"],
                    "sha256:" + hashlib.sha256((directory / f"{body}.body.spice").read_bytes()).hexdigest(),
                    str(report_path),
                )
                self.assertEqual(report["environment"]["engine_host"], "worker", str(report_path))
                for point in report["corners"]:
                    measured = {m["name"]: m["value"] for m in point["measurements"]}
                    # Sum of the two 50-ohm termination currents at AVCC=3.3 V.
                    load_current = 2 * (3.3 - measured["vcm_dc"]) / 50
                    # The archived campaign also sensed the 500 uA bias branch.
                    bias = 500e-6 if directory.name == GROUND_SENSOR_CAMPAIGN else 0.0
                    # ngspice prints common-mode voltage to the nearest microvolt.
                    self.assertAlmostEqual(measured["itail_dc"], load_current + bias, delta=3e-8,
                                           msg=f"{report_path.name} {point['corner_id']}")
                for measurement in report["measurements"]:
                    self.assertIn(measurement["name"], [m["name"] for m in run_yield.MEASUREMENTS])


if __name__ == "__main__":
    unittest.main()
