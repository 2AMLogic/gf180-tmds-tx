#!/usr/bin/env python3
"""Unit tests for the Spot campaign (``sim/harness/spot_campaign.py``).

No PDK, ngspice, klt or broker required: the grid is a stub that writes the
logs ``runner.run_grid`` would, a fake ``klt`` stands in for
``klt artifact put``, and the collected shard, the staged job folder and the
completion record are fixtures shaped like what ``repo-script-submit.py``
hands back.

    python3 -m unittest discover -s sim/tests -v
"""

from __future__ import annotations

import contextlib
import datetime as _dt
import hashlib
import inspect
import io
import json
import os
import re
import shutil
import sys
import unittest
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch

SIM_DIR = Path(__file__).resolve().parents[1]
REPO_SIM_DIR = SIM_DIR
sys.path.insert(0, str(SIM_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from _harness_fixtures import (  # noqa: E402
    LEGACY_SOURCES,
    NAMED_SOURCES,
    SELECTED_VOUT,
    _write_manifest,
    counted_sources_reads,
    metadata_pdk,
    fake_klt_fault,
    fake_ngspice,
    fake_pdk,
    frozen_clock,
    init_git_repo,
    install_fake_klt,
    load_testbench,
    make_point,
    make_temp_dir,
    recorded_ngspice_launches,
    run_cli,
    shadowed_ngspice_engines,
)
from harness import (  # noqa: E402
    HARNESS_VERSION,
    artifact_manifest,
    batch as batch_mod,
    cli as cli_mod,
    corners as corners_mod,
    evidence_lint,
    evidence_store,
    pdk as pdk_mod,
    report,
    runner,
    spot_campaign,
    testbench as tb_mod,
)
from harness.pdk import Pdk  # noqa: E402
from harness.runner import PointResult  # noqa: E402
from harness.runner import find_ngspice as real_find_ngspice  # noqa: E402
from harness.runner import run_grid as real_run_grid  # noqa: E402

EXPERIMENT = "bench"
GROUP = "rs-20261207T000000Z-abc12345"
JOB = f"{GROUP}-s00"
TARBALL_SHA = "ab12" * 16
RUNNER_SHA = "cd34" * 16
IMAGE_ID = "ami-0123456789abcdef0"
PIN_DIGEST = "sha256:" + "5678" * 16
OUT_REL = spot_campaign.default_out(EXPERIMENT)
#: What the stubbed lookup answers on the runner: an executable and its banner.
ENGINE = fake_ngspice("ngspice-47-test")

MANIFEST = {
    "name": "bench",
    "netlist": "frag.spice",
    "corners": ["tt", "ff", "ss", "fs", "sf"],
    "analyses": ["op"],
    "measure": {"vout": "v(out)"},
    "checks": {"vout": {"min": 0, "max": 2}},
}
TRANSIENT_MANIFEST = {
    **MANIFEST,
    "rates_mbps": [742.5, 270.0],
    "transient": {"tstep_s": 2e-12, "tstop_s": 20e-9},
    "analyses": ["tran 2e-12 20e-9"],
}
GRID = [
    f"{corner}_{temp:g}c_{vdd:.2f}v"
    for corner in MANIFEST["corners"]
    for temp in (-40.0, 27.0, 125.0)
    for vdd in (2.97, 3.3, 3.63)
]


def run_quietly(main_fn, argv, env=None) -> tuple[int, str]:
    """``run_cli`` with stderr captured too: a refusal under test prints to it."""
    out = io.StringIO()
    with contextlib.redirect_stderr(out):
        code, stdout = run_cli(main_fn, argv, env)
    return code, stdout + out.getvalue()


def write_testbench(root: Path, slug: str, manifest: dict) -> None:
    directory = root / "sim" / slug / "testbench"
    directory.mkdir(parents=True)
    _write_manifest(directory, manifest, "* fragment\nV1 in 0 DC 1\n")


def write_pdk_tree(root: Path, *variants: str) -> Path:
    """A fake PDK install: one variant directory per name under ``root``,
    each holding the model file the resolver probes for."""
    for variant in variants:
        models = root / variant / "libs.tech" / "ngspice"
        models.mkdir(parents=True)
        (models / "sm141064.ngspice").write_text(f"* {variant} models\n")
    return root


def write_config(path: Path, body) -> Path:
    """Write one PDK config file: a mapping as JSON, or raw text as is."""
    path.write_text(body if isinstance(body, str) else json.dumps(body))
    return path


@contextlib.contextmanager
def counted_reads(path: Path):
    """Count the ``read_text`` calls made on ``path`` inside the block."""
    seen = []
    read_text = Path.read_text

    def spy(self, *args, **kwargs):
        if self == path:
            seen.append(self)
        return read_text(self, *args, **kwargs)

    with patch.object(Path, "read_text", spy):
        yield seen


class LogInventoryTests(unittest.TestCase):
    def test_one_log_cannot_satisfy_two_points_with_the_same_id(self):
        log_dir = make_temp_dir(self)
        point = make_point()
        log = log_dir / f"{point.corner_id}.log"
        log.touch()

        self.assertEqual(evidence_store._log_inventory(log_dir, [point, point]), ([log], []))


class PublicSafeRuleTests(unittest.TestCase):
    """Issue #2138: the envelope and the stored-evidence manifests each kept
    a storage-location pattern, and the manifests' had fallen behind."""

    def test_the_envelope_rule_is_the_manifest_rule_plus_the_account_id(self):
        envelope, manifest = spot_campaign.PUBLIC_SAFE_RE, artifact_manifest.STORAGE_LOCATION_RE
        # Built from the one spelling, so a change to it reaches both.
        self.assertIn(artifact_manifest.STORAGE_LOCATION, envelope.pattern)
        for location in (
            "s3://bucket/key",
            "S3://bucket/key",
            "http://broker.example.invalid:14351/objects",
            "HTTPS://broker.example.invalid/objects",
            "arn:aws:s3:::bucket",
        ):
            with self.subTest(location=location):
                self.assertIsNotNone(manifest.search(location))
                self.assertIsNotNone(envelope.search(location))
        # A manifest lists sizes and digests; only an envelope could name
        # who pays.
        account = "x/221082181346/y"
        self.assertIsNotNone(envelope.search(account))
        self.assertIsNone(manifest.search(account))


class CampaignCase(unittest.TestCase):
    """A stubbed Spot run with a recording checkout and fake klt by default."""

    def setUp(self):
        root, self.git = init_git_repo(self)
        self._set_up_runner(root)
        (self.root / ".gitignore").write_text("*.log\nsim/.work/\n")
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", "seed")
        self.head = self.git("rev-parse", "HEAD").stdout.strip()
        self.branch = self.git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
        self.stage = self.write_stage()

        self._swap(evidence_store, STAGE_ROOT=self.root / "sim" / ".work" / ".stage")
        self.klt = install_fake_klt(self, self.root / "bin")
        os.environ[evidence_store.ENV_BROKER] = "http://broker.invalid"

    def _set_up_runner(self, root: Path) -> None:
        environ = patch.dict(os.environ)
        environ.start()
        self.addCleanup(environ.stop)
        self.root = root
        (self.root / "sim").mkdir()
        (self.root / "sim" / "pdk.json").write_text(
            json.dumps({"variant": "gf180mcuD", "search_roots": []})
        )
        write_testbench(self.root, EXPERIMENT, MANIFEST)
        self.image_manifest = self.root / "eda-batch-image.json"
        self.image_manifest.write_text(
            json.dumps(
                {
                    "pin_digest": PIN_DIGEST,
                    "built_at": "2026-12-01T00:00:00Z",
                    "tools": {"ngspice": "47", "klt": "0.10.0", "xschem": "3.4.7"},
                    "pdk": {"root_default": "/opt/pdk", "gf180mcu_open_pdks": "f6eeac7d"},
                }
            )
        )

        self.grid_calls = 0
        self.grid_engines: list[str] = []
        self.fail_points: set[str] = set()
        self.out_of_spec: set[str] = set()
        self.measurements_for = None
        self.skip_logs: set[str] = set()
        self.empty_logs: set[str] = set()
        self.pinned_calls: list = []
        self._swap(
            spot_campaign,
            REPO_ROOT=self.root,
            SIM_DIR=self.root / "sim",
            IMAGE_MANIFEST=self.image_manifest,
            find_pinned_pdk=self._fake_pinned_pdk,
        )
        self._swap(
            runner,
            find_ngspice=lambda: ENGINE,
            run_grid=self._fake_run_grid,
        )

    def _swap(self, obj, **attrs):
        saved = {name: getattr(obj, name) for name in attrs}
        self.addCleanup(lambda: [setattr(obj, k, v) for k, v in saved.items()])
        for name, value in attrs.items():
            setattr(obj, name, value)

    def _set_manifest(self, manifest: dict) -> None:
        (self.root / "sim" / EXPERIMENT / "testbench" / "tb.json").write_text(
            json.dumps(manifest)
        )
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", "update bench manifest")
        self.head = self.git("rev-parse", "HEAD").stdout.strip()
        self.stage = self.write_stage()

    def _fake_pinned_pdk(self, sim_dir=None):
        """The Spot pin, as the fixture repo's ``pdk.json`` states it."""
        self.pinned_calls.append(sim_dir)
        return Pdk(
            path=self.root / "fake-pdk",
            variant=json.loads((self.root / "sim" / "pdk.json").read_text())["variant"],
            source="test fixture",
        )

    def _fake_find_pdk(self):
        return Pdk(
            path=self.root / "fake-pdk",
            variant="gf180mcuD",
            source="test fixture",
        )

    def _fake_run_grid(
        self, tb, pdk, points, workdir, jobs=1, timeout_s=0, on_result=None, log_dir=None,
        pdk_version=None, ngspice=runner.NGSPICE,
    ):
        self.grid_calls += 1
        self.grid_engines.append(ngspice)
        dut_sha256 = tb.dut_sha256
        results = []
        for point in points:
            log = (log_dir or workdir) / f"{point.corner_id}.log"
            deck = f"{point.corner_id}.spice"
            if point.corner_id in self.fail_points:
                if point.corner_id not in self.skip_logs:
                    log.parent.mkdir(parents=True, exist_ok=True)
                    log.write_text(
                        ""
                        if point.corner_id in self.empty_logs
                        else f"* {tb.name} @ {point.corner_id}\nError: fixture failure\n"
                    )
                result = PointResult(
                    point=point,
                    status="failed",
                    missing=list(tb.measure),
                    deck=deck,
                    log=log.name,
                    message="Error: fixture failure",
                    dut_sha256=dut_sha256,
                )
            else:
                if self.measurements_for is not None:
                    measurements = dict(self.measurements_for(point.corner_id, tb))
                else:
                    value = 3.0 if point.corner_id in self.out_of_spec else 1.0
                    measurements = {name: value for name in tb.measure}
                if point.corner_id not in self.skip_logs:
                    log.parent.mkdir(parents=True, exist_ok=True)
                    if point.corner_id in self.empty_logs:
                        log.write_text("")
                    else:
                        lines = [f"* {tb.name} @ {point.corner_id}"] + [
                            f"m_{name} = {val:e}" for name, val in measurements.items()
                        ]
                        log.write_text("\n".join(lines) + "\n")
                result = PointResult(
                    point=point,
                    status="ok",
                    measurements=measurements,
                    seconds=0.01,
                    deck=deck,
                    log=log.name,
                    dut_sha256=dut_sha256,
                )
            results.append(result)
            if on_result is not None:
                on_result(result)
        return results

    def runner_env(self) -> dict:
        return {
            spot_campaign.ENV_RUNNER_MARKER: "1",
            spot_campaign.ENV_COMMIT: self.head,
            spot_campaign.ENV_SRC_SHA256: TARBALL_SHA,
            spot_campaign.ENV_SOURCE_COMMIT: self.head,
        }

    def run_campaign(self, env: dict | None = None, *extra: str) -> tuple[int, str]:
        """``run`` with both streams captured; returns ``(exit code, output)``."""
        return run_quietly(
            spot_campaign.main,
            ["run", EXPERIMENT, *extra],
            self.runner_env() if env is None else env,
        )

    def results(self, out_rel: str = OUT_REL) -> dict:
        return json.loads((self.root / out_rel / spot_campaign.RESULTS_NAME).read_text())

    def collected(self, exit_code: int = 0) -> Path:
        """Move the runner's output so the worker can only read it from the shard."""
        collected = self.root / "collected" / "s00"
        destination = collected / "files" / OUT_REL
        destination.parent.mkdir(parents=True)
        (self.root / OUT_REL).rename(destination)
        self.write_receipts(collected, exit_code)
        return collected

    def write_receipts(self, collected: Path, exit_code: int) -> None:
        """Write the run, status and group receipts for the same collected output."""
        state = "done" if exit_code == 0 else "failed"
        (collected / "run.json").write_text(
            json.dumps(
                {
                    "kind": "repo-script",
                    "repo": "o/r",
                    "commit": self.head,
                    "script": spot_campaign.ENTRY_POINT,
                    "shard": "s00",
                    "exit_code": exit_code,
                    "requirements_exit_code": 0,
                    "started_at": "2026-12-07T00:00:00Z",
                    "wall_seconds": 42,
                    "instance_type": "m6i.4xlarge",
                    "image_id": IMAGE_ID,
                    "retry_count": 0,
                    "input_sha256": {"source_tarball": TARBALL_SHA, "runner": RUNNER_SHA},
                    "outputs": {"found": [OUT_REL], "missing": []},
                }
            )
        )
        (collected / "status.json").write_text(
            json.dumps(
                {
                    "job_id": JOB,
                    "state": state,
                    "instance_id": "i-0fffffffffffffffff",
                    "instance_type": "m6i.4xlarge",
                    "availability_zone": "us-east-1a",
                    "ami_id": IMAGE_ID,
                    "lifecycle": "spot",
                    "spot": True,
                    "physical_cores": "8",
                    "vcpus": "16",
                    "exit_code": str(exit_code),
                    "cpu_busy_fraction": "0.12",
                    "started_at": "2026-12-07T00:00:00Z",
                    "updated_at": "2026-12-07T00:05:00Z",
                    "elapsed_seconds": 300,
                }
            )
        )
        (collected.parent / "group.json").write_text(
            json.dumps(
                {
                    "group": GROUP,
                    "shards": [
                        {
                            "job": JOB,
                            "state": state,
                            "ok": exit_code == 0,
                            "retry_count": 0,
                            "failure_reason": None,
                            "found_outputs": [OUT_REL],
                            "exit_code": exit_code,
                            "wall_seconds": 42,
                            "instance_type": "m6i.4xlarge",
                            "image_id": IMAGE_ID,
                            "missing_outputs": [],
                        }
                    ],
                }
            )
        )

    def write_stage(self) -> Path:
        """The shard's staged job folder, as ``repo-script-submit.py --dry-run``
        exports it (``job.json`` and ``inputs/spec.json``)."""
        stage = self.root / "stage" / JOB
        (stage / "inputs").mkdir(parents=True, exist_ok=True)
        (stage / "job.json").write_text(
            json.dumps(
                {
                    "tool": "repo-script",
                    "image_profile": "sim",
                    "cmd": f'RS_SRC_SHA256={TARBALL_SHA} bash "$EDA_INPUT_DIR/repo-script-run.sh"',
                    "timeout_seconds": 1200,
                    "capacity": "spot",
                    "repo_script": {
                        "group": GROUP,
                        "shard": "s00",
                        "script": spot_campaign.ENTRY_POINT,
                        "commit": self.head,
                        "source_sha256": TARBALL_SHA,
                    },
                    "repo": "o/r",
                    "issue": 254,
                }
            )
        )
        (stage / "inputs" / "spec.json").write_text(
            json.dumps(
                {
                    "script": spot_campaign.ENTRY_POINT,
                    "args": ["run", EXPERIMENT],
                    "outputs": [OUT_REL],
                    "requirements": "",
                    "pip": [],
                    "commit": self.head,
                    "repo": "o/r",
                    "shard": "s00",
                }
            )
        )
        return stage

    def write_start_record(self) -> Path:
        """The launch record the batch fleet's launcher writes for the job."""
        path = self.root / "ledger" / "start-20261207T000000Z.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "job": JOB,
                    "event": "start",
                    "emitted_at": "2026-12-07T00:00:00Z",
                    "instance_type": "m6i.4xlarge",
                    "capacity": "spot",
                    "spot": True,
                    "instances": 1,
                }
            )
        )
        return path

    def write_ledger_record(self) -> Path:
        """The completion record the batch fleet's reconcile writes later."""
        path = self.root / "ledger" / "end-20261207T000500Z.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "job": JOB,
                    "event": "end",
                    "instance": "i-0fffffffffffffffff",
                    "image": IMAGE_ID,
                    "ended_at": "2026-12-07T00:05:00Z",
                    "emitted_at": "2026-12-07T00:05:30Z",
                    "capacity": "spot",
                    "wall_clock_sec": 301,
                    "estimated_cost_usd": 0.0452,
                    "outcome": "pass",
                    "exit_code": 0,
                    "instance_type": "m6i.4xlarge",
                    "cpu_busy_fraction": 0.12,
                    "spot": True,
                }
            )
        )
        return path

    def record(self, collected: Path, *extra: str) -> tuple[int, str]:
        """``record`` with both streams captured; returns ``(exit code, output)``."""
        argv = [
            "record",
            EXPERIMENT,
            "--collected",
            str(collected),
            "--stage",
            str(self.stage),
            *extra,
        ]
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = spot_campaign.main(argv)
        return code, out.getvalue()

    def record_id(self) -> str:
        records = sorted((self.root / "sim" / EXPERIMENT / "records").glob("*.md"))
        self.assertEqual(len(records), 1, records)
        return records[0].stem

    def assert_nothing_written(self):
        self.assertFalse((self.root / "manifests").exists())
        for kind in ("records", "netlist-snapshots", "corners"):
            self.assertFalse((self.root / "sim" / EXPERIMENT / kind).exists(), kind)
        self.assertFalse(evidence_store.stage_dir(EXPERIMENT, "none").parent.exists())

    def lint_evidence(self) -> list:
        self.git("add", "-A")
        paths, _ = evidence_lint.list_evidence_paths(self.root)
        return evidence_lint.check_experiments(
            self.root, evidence_lint.collect_experiments(paths)
        )


class RunTests(CampaignCase):
    def setUp(self):
        # The job's HEAD is synthetic. Only the runner can supply the source commit.
        self._set_up_runner(make_temp_dir(self))
        self.head = "ef56" * 10
        os.environ.pop(evidence_store.ENV_BROKER, None)

    def test_run_refuses_outside_a_repo_script_job(self):
        code, _ = self.run_campaign({spot_campaign.ENV_RUNNER_MARKER: ""})
        self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT)
        self.assertEqual(self.grid_calls, 0)
        self.assertFalse((self.root / OUT_REL).exists())

    def test_run_writes_one_log_and_the_results_of_the_whole_matrix(self):
        env = self.runner_env()
        env[spot_campaign.ENV_COMMIT] = "ab78" * 10  # Distinct from RS_SOURCE_COMMIT.
        code, out = self.run_campaign(env)
        self.assertEqual(code, spot_campaign.EXIT_OK, out)
        payload = self.results()
        self.assertEqual(payload["schema_version"], spot_campaign.SCHEMA_VERSION)
        self.assertEqual(payload["kind"], spot_campaign.PAYLOAD_KIND)
        self.assertEqual(self.pinned_calls, [self.root / "sim"])
        self.assertEqual([p["corner_id"] for p in payload["points"]], GRID)
        self.assertEqual([r["corner_id"] for r in payload["results"]], GRID)
        self.assertTrue(all(r["status"] == "ok" for r in payload["results"]))
        # The grid launches the executable the banner was read from (issue
        # #2064); the receipt keeps the banner alone.
        self.assertEqual(payload["ngspice"], ENGINE.version)
        self.assertEqual(self.grid_engines, [ENGINE.executable])
        self.assertNotIn(ENGINE.executable, json.dumps(payload))
        self.assertEqual(
            payload["pdk"],
            {
                "path": str(self.root / "fake-pdk"),
                "variant": "gf180mcuD",
                "open_pdks_version": "unknown",
                "discovered_via": "test fixture",
            },
        )
        for key, value in report.runtime_metadata().items():
            self.assertEqual(payload[key], value, key)
        self.assertEqual(payload["runner"][spot_campaign.ENV_COMMIT], env[spot_campaign.ENV_COMMIT])
        self.assertEqual(payload["runner"][spot_campaign.ENV_SOURCE_COMMIT], self.head)
        self.assertEqual(payload["runner"][spot_campaign.ENV_SRC_SHA256], TARBALL_SHA)
        self.assertEqual(
            payload["image"],
            {
                "pin_digest": PIN_DIGEST,
                "built_at": "2026-12-01T00:00:00Z",
                "tools": {"ngspice": "47", "klt": "0.10.0"},
                "gf180mcu_open_pdks": "f6eeac7d",
            },
        )
        logs = sorted((self.root / OUT_REL / "logs").glob("*.log"))
        self.assertEqual([log.name for log in logs], sorted(f"{c}.log" for c in GRID))
        self.assertTrue(all(log.stat().st_size > 0 for log in logs))

    def test_run_keeps_results_when_the_optional_image_manifest_is_unusable(self):
        repeated = '{"tools": {"ngspice": "46", "ngspice": "47"}}'
        for index, text in enumerate((repeated, "[]", "{", None)):
            with self.subTest(manifest=text):
                if text is None:
                    self.image_manifest.unlink()
                else:
                    self.image_manifest.write_text(text)
                out = f"{OUT_REL}-{index}"
                code, console = self.run_campaign(None, "--out", out)
                self.assertEqual(code, spot_campaign.EXIT_OK, console)
                payload = self.results(out)
                self.assertEqual(payload["image"], {})
                self.assertEqual([r["corner_id"] for r in payload["results"]], GRID)

    def test_run_launches_every_point_with_the_engine_its_receipt_names(self):
        """Issue #2064: the real lookup, grid and launches against two stub
        engines. ``PATH`` names the first by a directory relative to the
        invoking one, which the scratch directory cannot see. The grid used
        to look the name up again there, so every point ran the second
        engine while the receipt named the first."""
        engine = shadowed_ngspice_engines(self)
        with (
            patch.object(runner, "find_ngspice", real_find_ngspice),
            patch.object(runner, "run_grid", real_run_grid),
            recorded_ngspice_launches() as (lookups, launches),
        ):
            code, out = self.run_campaign(None, "-j", "2")
        self.assertEqual(code, spot_campaign.EXIT_OK, out)

        # One lookup, and one executable for the version probe and every deck.
        self.assertEqual(lookups, ["ngspice"])
        self.assertEqual(launches, [engine.executable] * (1 + len(GRID)))

        payload = self.results()
        self.assertEqual(payload["ngspice"], engine.version)
        self.assertIn(f"ngspice   : {engine.version}\n", out)
        self.assertNotIn(engine.executable, json.dumps(payload))
        self.assertEqual([r["corner_id"] for r in payload["results"]], GRID)
        self.assertEqual(
            [r["measurements"] for r in payload["results"]], [{"vout": SELECTED_VOUT}] * len(GRID)
        )
        logs = sorted((self.root / OUT_REL / "logs").glob("*.log"))
        self.assertEqual(len(logs), len(GRID))
        for log in logs:
            self.assertIn("* simulated by ngspice-47\n", log.read_text())

    def test_run_refuses_a_subset_matrix(self):
        write_testbench(self.root, "thin", {**MANIFEST, "name": "thin", "temperatures_c": [27]})
        code, _ = run_quietly(spot_campaign.main, ["run", "thin"], self.runner_env())
        self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT)
        self.assertEqual(self.grid_calls, 0)

    def test_run_refuses_a_single_rail_as_a_subset_when_the_reference_range_overflows(self):
        manifest = {**MANIFEST, "name": "single", "nominal_supply_v": 1.7e308, "supply_tolerance": 0}
        write_testbench(self.root, "single", manifest)
        # A rail this high also spells a 309-digit supply label, so the
        # filename limit refuses the grid first. Lift it to reach the matrix.
        limit = corners_mod.MAX_BASENAME_BYTES
        for max_bytes, reasons in (
            (limit, (f"exceeding the {limit}-byte limit",)),
            (400, ("subset of the PVT matrix", "supply: missing", "overflow")),
        ):
            with (
                self.subTest(max_bytes=max_bytes),
                patch.object(corners_mod, "MAX_BASENAME_BYTES", max_bytes),
            ):
                code, out = run_quietly(spot_campaign.main, ["run", "single"], self.runner_env())
                self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT, out)
                for reason in reasons:
                    self.assertIn(reason, out)
                self.assertEqual(self.grid_calls, 0)
                self.assertFalse((self.root / spot_campaign.default_out("single")).exists())

    def test_run_refuses_a_grid_short_of_the_mos_corners(self):
        """Issue #832: three distinct corners on every other mandated axis is
        still a subset, and a campaign has no route to justify one."""
        manifest = {**MANIFEST, "name": "threecorner", "corners": ["tt", "ff", "ss"]}
        write_testbench(self.root, "threecorner", manifest)
        code, out = run_quietly(spot_campaign.main, ["run", "threecorner"], self.runner_env())
        self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT)
        self.assertIn("process: missing MOS corners fs, sf", out)
        self.assertEqual(self.grid_calls, 0)

    def test_run_refuses_a_grid_that_spells_one_log_twice_before_launch(self):
        """Issue #1959: 27 and 27.00001 C both print ``27c``, so this grid's
        60 points write 45 logs. Before the check the campaign ran every
        point and exited 2 on the inventory; it now exits 3 before launch."""
        manifest = {**MANIFEST, "name": "neardup", "temperatures_c": [-40, 27, 27.00001, 125]}
        write_testbench(self.root, "neardup", manifest)
        code, out = run_quietly(spot_campaign.main, ["run", "neardup"], self.runner_env())
        self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT)
        self.assertIn(
            "would write one log, tt_27c_2.97v.log: tt 27.0c 2.97v, tt 27.00001c 2.97v", out
        )
        self.assertEqual(self.grid_calls, 0)
        self.assertFalse((self.root / spot_campaign.default_out("neardup")).exists())

    def test_run_refuses_an_overlong_deck_name_before_launch(self):
        manifest = {**MANIFEST, "name": "longname", "temperatures_c": [-40, 27, 125, 1e-300]}
        write_testbench(self.root, "longname", manifest)
        code, out = run_quietly(spot_campaign.main, ["run", "longname"], self.runner_env())
        self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT)
        self.assertIn("1e-300c", out)
        self.assertIn("255", out)
        self.assertEqual(self.grid_calls, 0)
        self.assertFalse((self.root / spot_campaign.default_out("longname")).exists())

    def test_run_refuses_a_manifest_supply_override_without_a_receipt(self):
        manifest = self.root / "sim" / EXPERIMENT / "testbench" / "tb.json"
        manifest.write_text(json.dumps({**MANIFEST, "params": {"VDD_VAL": 3.3}}))
        simulated = CompletedProcess([], 0, stdout="m_vout = 1.0\n", stderr="")
        with (
            patch.object(runner, "run_grid", real_run_grid),
            patch.object(runner.subprocess, "run", return_value=simulated) as ngspice,
        ):
            code, out = self.run_campaign(None, "-j", "1")
        self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT, out)
        self.assertIn("already defines the swept parameter 'vdd_val'", out)
        ngspice.assert_not_called()
        self.assertFalse((self.root / OUT_REL / spot_campaign.RESULTS_NAME).exists())

    def test_run_refuses_a_manifest_nominal_supply_without_a_receipt(self):
        """Issue #2106: a manifest ``vdd_nom`` replaced the harness's nominal
        reference in every deck, so a supply ratio read 1.0 at the low rail."""
        manifest = self.root / "sim" / EXPERIMENT / "testbench" / "tb.json"
        manifest.write_text(json.dumps({**MANIFEST, "params": {" VDD_NOM ": 2.97}}))
        simulated = CompletedProcess([], 0, stdout="m_vout = 1.0\n", stderr="")
        with (
            patch.object(runner, "run_grid", real_run_grid),
            patch.object(runner.subprocess, "run", return_value=simulated) as ngspice,
        ):
            code, out = self.run_campaign(None, "-j", "1")
        self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT, out)
        self.assertIn("already defines the nominal supply parameter 'vdd_nom'", out)
        ngspice.assert_not_called()
        self.assertFalse((self.root / OUT_REL / spot_campaign.RESULTS_NAME).exists())

    def test_run_refuses_a_manifest_param_assigned_twice_without_a_receipt(self):
        """Issue #1997: ngspice keeps the last assignment of a name, so a
        second spelling set every deck's value by its position in ``params``."""
        manifest = self.root / "sim" / EXPERIMENT / "testbench" / "tb.json"
        manifest.write_text(json.dumps({**MANIFEST, "params": {"iload": "10u", " ILOAD ": "20u"}}))
        simulated = CompletedProcess([], 0, stdout="m_vout = 1.0\n", stderr="")
        with (
            patch.object(runner, "run_grid", real_run_grid),
            patch.object(runner.subprocess, "run", return_value=simulated) as ngspice,
        ):
            code, out = self.run_campaign(None, "-j", "1")
        self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT, out)
        self.assertIn("assigns 'iload' twice: 'iload' and ' ILOAD '", out)
        ngspice.assert_not_called()
        self.assertFalse((self.root / OUT_REL / spot_campaign.RESULTS_NAME).exists())

    def test_run_refuses_to_write_a_receipt_if_the_dut_changes(self):
        bench = self.root / "sim" / EXPERIMENT / "testbench"
        (bench / "tb.json").write_text(json.dumps({**MANIFEST, "dut": "dut.spice"}))
        dut = bench / "dut.spice"
        original = b".subckt dut\n* original\n.ends\n"
        edited = original.replace(b"original", b"edited")
        dut.write_bytes(original)

        def run_then_restore_dut(*args, **kwargs):
            dut.write_bytes(edited)
            simulated = CompletedProcess([], 0, stdout="m_vout = 1.0\n", stderr="")
            try:
                with patch.object(runner.subprocess, "run", return_value=simulated):
                    return real_run_grid(*args, **kwargs)
            finally:
                dut.write_bytes(original)

        with patch.object(runner, "run_grid", side_effect=run_then_restore_dut):
            code, out = self.run_campaign(None, "-j", "2")

        workdir = self.root / "sim" / ".work" / EXPERIMENT / spot_campaign.SCRATCH_DIRNAME
        decks = sorted(workdir.glob("*.spice"))
        self.assertEqual(len(decks), len(GRID))
        edited_digest = hashlib.sha256(edited).hexdigest()
        self.assertTrue(all(edited_digest in deck.read_text() for deck in decks))
        self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT, out)
        self.assertIn("DUT netlist", out)
        self.assertIn("changed during the run", out)
        self.assertIn(f"{len(GRID)} of {len(GRID)} points cite sha256 {edited_digest}", out)
        self.assertFalse((self.root / OUT_REL / spot_campaign.RESULTS_NAME).exists())

    def run_with_the_fragment_edited_after_the_grid(
        self, *, with_dut: bool, edited: bytes | None = None
    ) -> tuple[Path, str]:
        """``run`` on a bench whose fragment is rewritten once the grid has
        returned its readings (issue #1940): to ``edited``, or by default with
        its source at 2 V. Returns the fragment and the output."""
        bench = self.root / "sim" / EXPERIMENT / "testbench"
        if with_dut:
            (bench / "tb.json").write_text(json.dumps({**MANIFEST, "dut": "dut.spice"}))
            (bench / "dut.spice").write_bytes(b".subckt dut\n.ends\n")
        fragment = bench / "frag.spice"
        if edited is None:
            edited = fragment.read_bytes().replace(b"DC 1", b"DC 2")

        def run_then_edit_fragment(*args, **kwargs):
            results = self._fake_run_grid(*args, **kwargs)
            fragment.write_bytes(edited)
            return results

        with patch.object(runner, "run_grid", side_effect=run_then_edit_fragment):
            code, out = self.run_campaign()

        self.assertEqual(self.grid_calls, 1)
        self.assertEqual(fragment.read_bytes(), edited, "the edit is left in place")
        self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT, out)
        self.assertFalse((self.root / OUT_REL / spot_campaign.RESULTS_NAME).exists())
        return fragment, out

    def test_run_refuses_to_write_a_receipt_if_the_fragment_changes(self):
        fragment, out = self.run_with_the_fragment_edited_after_the_grid(with_dut=False)
        self.assertIn(f"the testbench netlist {fragment} changed during the run", out)
        self.assertIn("nothing recorded", out)

    def test_run_refuses_a_changed_fragment_on_a_bench_with_a_stable_dut(self):
        fragment, out = self.run_with_the_fragment_edited_after_the_grid(with_dut=True)
        self.assertIn(f"the testbench netlist {fragment} changed during the run", out)
        self.assertNotIn("DUT netlist", out)

    def test_run_refuses_a_fragment_replaced_with_bytes_it_cannot_decode(self):
        """The capture cannot read it as text, so nothing is compared or
        cited. The run stops with the environment code, not a traceback."""
        _, out = self.run_with_the_fragment_edited_after_the_grid(
            with_dut=False, edited=b"* regenerated with a Latin-1 comment: \xb5\n"
        )
        self.assertIn("error: ", out)
        self.assertNotIn("Traceback", out)

    def test_run_writes_the_receipt_of_a_bench_whose_dut_and_fragment_are_stable(self):
        bench = self.root / "sim" / EXPERIMENT / "testbench"
        (bench / "tb.json").write_text(json.dumps({**MANIFEST, "dut": "dut.spice"}))
        dut = b".subckt dut\n.ends\n"
        (bench / "dut.spice").write_bytes(dut)
        code, out = self.run_campaign()
        self.assertEqual(code, spot_campaign.EXIT_OK, out)
        testbench = self.results()["testbench"]
        self.assertEqual(testbench["dut_sha256"], hashlib.sha256(dut).hexdigest())
        self.assertEqual(
            testbench["netlist_sha256"],
            hashlib.sha256((bench / "frag.spice").read_bytes()).hexdigest(),
        )

    def test_run_exits_nonzero_and_keeps_the_results_when_a_point_fails(self):
        self.fail_points = {GRID[-1]}
        code, _ = self.run_campaign()
        self.assertEqual(code, spot_campaign.EXIT_SIM_ERROR)
        payload = self.results()
        self.assertEqual(payload["results"][-1]["status"], "failed")
        self.assertEqual(len(payload["results"]), len(GRID))

    def use_real_pdk_resolution(self, *variants: str) -> Path:
        """Resolve through the real ``harness.pdk`` against a fake PDK tree
        under the test root, with no host install and no exported PDK path
        or variant in reach. Returns the tree's root."""
        pdks = write_pdk_tree(self.root / "pdks", *variants)
        for name in ("GF180_PDK_PATH", "PDK_ROOT", "PDK"):
            os.environ.pop(name, None)
        self._swap(spot_campaign, find_pinned_pdk=pdk_mod.find_pinned_pdk)
        self._swap(pdk_mod, BUILTIN_SEARCH_ROOTS=())
        return pdks

    def test_run_startup_decks_and_receipt_cite_one_pdk_sample(self):
        """Issue #1129: the install changes while the grid runs."""
        pdk = metadata_pdk(self, NAMED_SOURCES)
        self._swap(spot_campaign, find_pinned_pdk=lambda sim_dir=None: pdk)

        def change_then_run(*args, **kwargs):
            (pdk.path / "SOURCES").write_text(LEGACY_SOURCES)
            simulated = CompletedProcess([], 0, stdout="m_vout = 1.0\n", stderr="")
            with patch.object(runner.subprocess, "run", return_value=simulated):
                return real_run_grid(*args, **kwargs)

        with (
            patch.object(runner, "run_grid", side_effect=change_then_run),
            counted_sources_reads() as reads,
        ):
            code, out = self.run_campaign()

        self.assertEqual(code, spot_campaign.EXIT_OK, out)
        self.assertEqual(len(reads), 1)
        workdir = self.root / "sim" / ".work" / EXPERIMENT / spot_campaign.SCRATCH_DIRNAME
        decks = sorted(workdir.glob("*.spice"))
        self.assertEqual(len(decks), len(GRID))
        for deck in decks:
            self.assertIn("pdk=gf180mcuD@9a8b7c6d", deck.read_text())
        self.assertIn("pdk       : gf180mcuD @ 9a8b7c6d", out)
        self.assertEqual(self.results()["pdk"]["open_pdks_version"], "9a8b7c6d")

    def test_run_resolves_the_committed_pin_from_the_local_search_root_with_one_read(self):
        """The image's exported ``PDK`` and the machine-local ``variant`` do
        not move the pin; the local ``search_roots`` still locate it, the
        receipt says where it came from, and ``sim/pdk.json`` is read once
        for the whole discovery."""
        pdks = self.use_real_pdk_resolution("gf180mcuC", "gf180mcuD")
        write_config(
            self.root / "sim" / pdk_mod.LOCAL_CONFIG,
            {"variant": "gf180mcuC", "search_roots": [str(pdks)]},
        )
        os.environ["PDK"] = "gf180mcuC"
        committed = self.root / "sim" / "pdk.json"
        with counted_reads(committed) as reads:
            code, out = self.run_campaign()
        self.assertEqual(code, spot_campaign.EXIT_OK, out)
        self.assertEqual(reads, [committed])
        self.assertEqual(self.pinned_calls, [])
        self.assertEqual(
            self.results()["pdk"],
            {
                "path": str(pdks / "gf180mcuD"),
                "variant": "gf180mcuD",
                "open_pdks_version": "unknown",
                "discovered_via": f"search_root:{pdks}",
            },
        )

    def test_run_refuses_a_pdk_that_is_not_the_pinned_variant(self):
        """A ``GF180_PDK_PATH`` naming another variant than the committed pin
        is refused before the grid starts."""
        pdks = self.use_real_pdk_resolution("gf180mcuC", "gf180mcuD")
        os.environ["GF180_PDK_PATH"] = str(pdks / "gf180mcuC")
        code, out = self.run_campaign()
        self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT, out)
        self.assertIn("resolved PDK variant 'gf180mcuC', not the pinned 'gf180mcuD'", out)
        self.assertEqual(self.grid_calls, 0)
        self.assertFalse((self.root / OUT_REL / spot_campaign.RESULTS_NAME).exists())

    def test_run_refuses_a_pinned_pdk_that_no_search_root_holds(self):
        pdks = self.use_real_pdk_resolution("gf180mcuC")
        write_config(self.root / "sim" / pdk_mod.LOCAL_CONFIG, {"search_roots": [str(pdks)]})
        code, out = self.run_campaign()
        self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT, out)
        self.assertIn(f"Looked for gf180mcu variant 'gf180mcuD' in:\n  {pdks / 'gf180mcuD'}", out)
        self.assertEqual(self.grid_calls, 0)

    def assert_config_refused(self, diagnostic: str) -> None:
        code, out = self.run_campaign()
        self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT, out)
        self.assertIn(diagnostic, out)
        self.assertEqual(self.grid_calls, 0)
        self.assertFalse((self.root / OUT_REL / spot_campaign.RESULTS_NAME).exists())

    def test_run_refuses_a_missing_committed_config(self):
        self.use_real_pdk_resolution("gf180mcuD")
        committed = self.root / "sim" / "pdk.json"
        committed.unlink()
        self.assert_config_refused(
            f"{committed} is missing: the committed config pins the PDK variant"
        )

    def test_run_refuses_a_committed_config_missing_at_read_time(self):
        """A lost pin must not start the grid on the available default."""
        os.environ["PDK_ROOT"] = str(self.use_real_pdk_resolution("gf180mcuC", "gf180mcuD"))
        committed = write_config(self.root / "sim" / "pdk.json", {"variant": "gf180mcuC"})
        read_text = Path.read_text

        def missing_pin(path, *args, **kwargs):
            if path == committed:
                raise FileNotFoundError(path)
            return read_text(path, *args, **kwargs)

        with patch.object(Path, "read_text", missing_pin):
            self.assert_config_refused(
                f"{committed} is missing: the committed config pins the PDK variant"
            )

    def test_run_refuses_a_malformed_config_file_by_name(self):
        os.environ["PDK_ROOT"] = str(self.use_real_pdk_resolution("gf180mcuC", "gf180mcuD"))
        sim = self.root / "sim"
        repeated = "is not valid JSON: object repeats key 'variant'"
        for name in (pdk_mod.LOCAL_CONFIG, pdk_mod.COMMITTED_CONFIG):
            path = sim / name
            for body, diagnostic in (
                ('{"variant": "gf180mcuD",', "is not valid JSON: "),
                ('{"variant":"gf180mcuC", "variant":"gf180mcuD"}', repeated),
                ('{"variant":"gf180mcuD", "variant":"gf180mcuC"}', repeated),
                ('{"variant":"gf180mcuD", "variant":"gf180mcuD"}', repeated),
                (r'{"variant":"gf180mcuC", "vari\u0061nt":"gf180mcuD"}', repeated),
                (
                    '{"search_roots":[], "search_roots":[]}',
                    "is not valid JSON: object repeats key 'search_roots'",
                ),
                ("[]", "is not a JSON object"),
                ("null", "is not a JSON object"),
                ('"gf180mcuD"', "is not a JSON object"),
            ):
                with self.subTest(file=name, body=body):
                    write_config(path, body)
                    self.assert_config_refused(f"{path} {diagnostic}")
            path.unlink()

    def test_run_refuses_an_output_outside_the_source_tree(self):
        for bad in ("/tmp/elsewhere", "sim/../../escape"):
            with self.subTest(out=bad):
                code, _ = self.run_campaign(None, "--out", bad)
                self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT)
        self.assertEqual(self.grid_calls, 0)


class PdkResolutionTests(unittest.TestCase):
    """Issue #738: ordinary discovery and the Spot pin share one resolver and
    read each config file once; they differ only in where the variant comes
    from. The configs are temporary files and the PDK a fake tree, with no
    host install and no exported path or variant in reach."""

    PINNED = "gf180mcuD"
    OTHER = "gf180mcuC"

    def setUp(self):
        environ = patch.dict(os.environ)
        environ.start()
        self.addCleanup(environ.stop)
        for name in ("GF180_PDK_PATH", "PDK_ROOT", "PDK"):
            os.environ.pop(name, None)
        self.sim_dir = make_temp_dir(self) / "sim"
        self.sim_dir.mkdir()
        self.committed = write_config(
            self.sim_dir / pdk_mod.COMMITTED_CONFIG,
            {"variant": self.PINNED, "search_roots": []},
        )
        self.local = self.sim_dir / pdk_mod.LOCAL_CONFIG
        self.pdks = write_pdk_tree(make_temp_dir(self) / "pdks", self.OTHER, self.PINNED)
        self.empty = make_temp_dir(self) / "no-pdks"
        for name, value in (("SIM_DIR", self.sim_dir), ("BUILTIN_SEARCH_ROOTS", ())):
            patcher = patch.object(pdk_mod, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def modes(self) -> dict:
        """The two ways in, by name."""
        return {
            "spot": lambda: pdk_mod.find_pinned_pdk(self.sim_dir),
            "ordinary": pdk_mod.find_pdk,
        }

    def local_config(self, body) -> None:
        write_config(self.local, body)

    def test_spot_takes_its_variant_from_one_read_of_the_committed_config(self):
        """The image's exported ``PDK`` and the machine-local ``variant``
        move ordinary discovery and leave the pin alone. Both modes read the
        committed config once, and the local ``search_roots`` serve both."""
        self.local_config({"variant": self.OTHER, "search_roots": [str(self.pdks)]})
        os.environ["PDK"] = self.OTHER

        with counted_reads(self.committed) as reads:
            pinned = pdk_mod.find_pinned_pdk(self.sim_dir)
        self.assertEqual(reads, [self.committed])
        self.assertEqual(
            (pinned.variant, pinned.path, pinned.source),
            (self.PINNED, self.pdks / self.PINNED, f"search_root:{self.pdks}"),
        )

        with counted_reads(self.committed) as reads:
            ordinary = pdk_mod.find_pdk()
        self.assertEqual(reads, [self.committed])
        self.assertEqual((ordinary.variant, ordinary.path), (self.OTHER, self.pdks / self.OTHER))

        del os.environ["PDK"]
        self.assertEqual(pdk_mod.find_pdk().variant, self.OTHER)

    def test_a_committed_config_without_a_variant_pins_the_default(self):
        write_config(self.committed, {"search_roots": [str(self.pdks)]})
        pinned = pdk_mod.find_pinned_pdk(self.sim_dir)
        self.assertEqual((pinned.variant, pinned.path), (self.PINNED, self.pdks / self.PINNED))

    def test_both_modes_search_the_committed_roots(self):
        write_config(self.committed, {"variant": self.PINNED, "search_roots": [str(self.pdks)]})
        for mode, find in self.modes().items():
            with self.subTest(mode=mode):
                self.assertEqual(find().source, f"search_root:{self.pdks}")

    def test_local_search_roots_replace_the_committed_ones_in_both_modes(self):
        write_config(self.committed, {"variant": self.PINNED, "search_roots": [str(self.pdks)]})
        self.local_config({"search_roots": [str(self.empty)]})
        for mode, find in self.modes().items():
            with self.subTest(mode=mode), self.assertRaises(pdk_mod.PdkNotFound) as caught:
                find()
            self.assertEqual(
                str(caught.exception).split("\n\n")[0],
                f"Looked for gf180mcu variant {self.PINNED!r} in:\n  {self.empty / self.PINNED}",
            )

    def test_environment_paths_serve_both_modes_and_a_foreign_direct_path_is_refused(self):
        os.environ["GF180_PDK_PATH"] = str(self.pdks / self.PINNED)
        for mode, find in self.modes().items():
            with self.subTest(mode=mode):
                self.assertEqual(
                    (find().variant, find().source), (self.PINNED, "GF180_PDK_PATH")
                )
        os.environ["GF180_PDK_PATH"] = str(self.pdks / self.OTHER)
        with self.assertRaises(pdk_mod.PdkNotFound) as caught:
            pdk_mod.find_pinned_pdk(self.sim_dir)
        self.assertEqual(
            str(caught.exception),
            f"resolved PDK variant {self.OTHER!r}, not the pinned {self.PINNED!r}",
        )
        self.assertEqual(pdk_mod.find_pdk().variant, self.OTHER)

        del os.environ["GF180_PDK_PATH"]
        os.environ["PDK_ROOT"] = str(self.pdks)
        self.local_config({"search_roots": [str(self.empty)]})
        for mode, find in self.modes().items():
            with self.subTest(mode=mode, path="PDK_ROOT"):
                self.assertEqual(find().source, "PDK_ROOT")

    def test_the_spot_pin_needs_the_committed_config_and_ordinary_discovery_does_not(self):
        self.committed.unlink()
        self.local_config({"search_roots": [str(self.pdks)]})
        with self.assertRaises(pdk_mod.PdkConfigError) as caught:
            pdk_mod.find_pinned_pdk(self.sim_dir)
        self.assertEqual(
            str(caught.exception),
            f"{self.committed} is missing: the committed config pins the PDK variant",
        )
        self.assertEqual(pdk_mod.find_pdk().variant, pdk_mod.DEFAULT_VARIANT)

    def test_malformed_json_is_refused_by_file_name_in_both_modes(self):
        self.local_config({"search_roots": [str(self.pdks)]})
        for name in (pdk_mod.COMMITTED_CONFIG, pdk_mod.LOCAL_CONFIG):
            path = write_config(self.sim_dir / name, '{"variant": "gf180mcuD",')
            for mode, find in self.modes().items():
                with self.subTest(file=name, mode=mode):
                    with self.assertRaises(pdk_mod.PdkConfigError) as caught:
                        find()
                    self.assertTrue(
                        str(caught.exception).startswith(f"{path} is not valid JSON: "),
                        str(caught.exception),
                    )
            path.unlink()
            if name == pdk_mod.COMMITTED_CONFIG:
                write_config(self.committed, {"variant": self.PINNED, "search_roots": []})


class PdkSearchOrderTests(unittest.TestCase):
    """Issue #906: a host can hold two installs of the variant at different
    open_pdks revisions. The harness reads the one ``klt pdk find`` reads
    (``~/.ciel`` ahead of ``~/.volare``) and names on stderr every install it
    passed over; one install reached twice is not passed over. The installs
    are stubs under a temporary ``HOME``, laid out as a worker's are (a
    symlink into a versions directory): no PDK, and klt is never called."""

    VARIANT = "gf180mcuD"
    CIEL_REV = "f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7"
    VOLARE_REV = "c6d73a35f524070e85faff4a6a9eef49553ebc2b"

    def setUp(self):
        environ = patch.dict(os.environ)
        environ.start()
        self.addCleanup(environ.stop)
        for name in ("GF180_PDK_PATH", "PDK_ROOT", "PDK"):
            os.environ.pop(name, None)
        self.home = make_temp_dir(self)
        os.environ["HOME"] = str(self.home)
        self.sim_dir = make_temp_dir(self) / "sim"
        self.sim_dir.mkdir()
        self.committed = write_config(
            self.sim_dir / pdk_mod.COMMITTED_CONFIG,
            {"variant": self.VARIANT, "search_roots": []},
        )
        self.local = self.sim_dir / pdk_mod.LOCAL_CONFIG
        # Resolution runs over the real built-in order, less the system
        # prefixes a host may fill.
        self.builtin_roots = pdk_mod.BUILTIN_SEARCH_ROOTS
        home_roots = tuple(root for root in self.builtin_roots if root.startswith("~"))
        for name, value in (("SIM_DIR", self.sim_dir), ("BUILTIN_SEARCH_ROOTS", home_roots)):
            patcher = patch.object(pdk_mod, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def install(self, root: Path, revision: str) -> Path:
        """A stub install of the variant under ``root``, placed as ciel and
        volare place one: ``root/<variant>`` is a symlink into a versions
        directory that holds the model file and a ``SOURCES`` naming
        ``revision``. Returns the symlink, which is what the resolver finds."""
        version_dir = root / "versions" / revision
        write_pdk_tree(version_dir, self.VARIANT)
        (version_dir / self.VARIANT / "SOURCES").write_text(f"open_pdks {revision}\n")
        link = root / self.VARIANT
        link.symlink_to(version_dir / self.VARIANT, target_is_directory=True)
        return link

    def install_ciel(self) -> tuple:
        """The ``~/.ciel`` install, as ``(path, revision, source)``."""
        path = self.install(self.home / ".ciel", self.CIEL_REV)
        return path, self.CIEL_REV, "search_root:~/.ciel"

    def install_ciel_and_volare(self) -> tuple[tuple, tuple]:
        """Both built-in installs, each as ``(path, revision, source)``."""
        path = self.install(self.home / ".volare", self.VOLARE_REV)
        return self.install_ciel(), (path, self.VOLARE_REV, "search_root:~/.volare")

    def modes(self) -> dict:
        """The two ways in, by name."""
        return {
            "ordinary": pdk_mod.find_pdk,
            "spot": lambda: pdk_mod.find_pinned_pdk(self.sim_dir),
        }

    def resolve(self, find) -> tuple[tuple, str]:
        """``find()`` as ``(path, revision, source)``, and what it wrote to
        stderr."""
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            pdk = find()
        return (pdk.path, pdk.version, pdk.source), err.getvalue()

    def warning(self, chosen: tuple, *shadowed: tuple) -> str:
        """What stderr carries when ``chosen`` passes ``shadowed`` over."""

        def described(path, revision, source) -> str:
            return f"{path} (open_pdks {revision}, via {source})"

        lines = [
            f"warning: found {1 + len(shadowed)} installs of {self.VARIANT}; "
            f"using {described(*chosen)}"
        ]
        lines += [
            f"warning: shadowed same-variant install: {described(*other)}" for other in shadowed
        ]
        return "".join(f"{line}\n" for line in lines)

    def assert_resolves(self, chosen: tuple, *shadowed: tuple) -> None:
        """Both modes pick ``chosen`` and report exactly ``shadowed``."""
        expected = self.warning(chosen, *shadowed) if shadowed else ""
        for mode, find in self.modes().items():
            with self.subTest(mode=mode):
                self.assertEqual(self.resolve(find), (chosen, expected))

    def test_both_modes_read_the_ciel_install_and_name_the_volare_one_it_shadows(self):
        ciel, volare = self.install_ciel_and_volare()
        self.assert_resolves(ciel, volare)

    def test_both_modes_refuse_repeated_local_search_roots(self):
        self.install(self.home / "first", self.CIEL_REV)
        self.install(self.home / "second", self.VOLARE_REV)
        write_config(self.local, '{"search_roots":["~/first"], "search_roots":["~/second"]}')
        for mode, find in self.modes().items():
            with self.subTest(mode=mode):
                with self.assertRaises(pdk_mod.PdkConfigError) as caught:
                    find()
                self.assertIn(str(self.local), str(caught.exception))
                self.assertIn("object repeats key 'search_roots'", str(caught.exception))

    def test_check_env_shows_the_warning(self):
        ciel, volare = self.install_ciel_and_volare()
        with patch.object(runner, "find_ngspice", return_value=fake_ngspice("ngspice-42")):
            code, out = run_quietly(cli_mod.main, ["--check-env"])
        self.assertEqual(code, cli_mod.EXIT_OK, out)
        self.assertIn(self.warning(ciel, volare), out)
        self.assertIn(
            f"PDK     : OK   {self.VARIANT} ({ciel[0]}, open_pdks {self.CIEL_REV}, "
            "via search_root:~/.ciel)\n",
            out,
        )

    def test_one_install_reached_twice_is_not_shadowed(self):
        """Resolved paths are what is compared: a root named twice, and two
        paths that lead into one versions directory, are one install."""
        ciel = self.install_ciel()
        path, revision, _ = ciel
        with self.subTest("a worker's symlinked install, found once"):
            self.assert_resolves(ciel)

        # The Spot image: PDK_ROOT names a directory that is also a built-in
        # root (there /opt/pdk; here the stub ~/.ciel).
        os.environ["PDK_ROOT"] = str(self.home / ".ciel")
        with self.subTest("PDK_ROOT is also a built-in root"):
            self.assert_resolves((path, revision, "PDK_ROOT"))
        del os.environ["PDK_ROOT"]

        versions = path.resolve().parent
        write_config(self.committed, {"variant": self.VARIANT, "search_roots": [str(versions)]})
        with self.subTest("a configured root is where the built-in symlink leads"):
            self.assert_resolves((versions / self.VARIANT, revision, f"search_root:{versions}"))
        write_config(self.committed, {"variant": self.VARIANT, "search_roots": []})

        volare = self.home / ".volare"
        volare.mkdir()
        (volare / self.VARIANT).symlink_to(path.resolve(), target_is_directory=True)
        with self.subTest("a second root's symlink leads to the same install"):
            self.assert_resolves(ciel)

    def test_named_installs_and_configured_roots_keep_precedence_over_the_builtin_roots(self):
        """Each layer of the resolution order still wins over the ones below
        it, with both built-in installs present, and what it passes over is
        reported in resolution order."""
        ciel, volare = self.install_ciel_and_volare()

        def elsewhere(revision: str, source: str | None = None) -> tuple:
            """One more install, outside the built-in roots."""
            path = self.install(make_temp_dir(self), revision)
            return path, revision, source or f"search_root:{path.parent}"

        committed = elsewhere("a" * 40)
        write_config(
            self.committed,
            {"variant": self.VARIANT, "search_roots": [str(committed[0].parent)]},
        )
        with self.subTest("search_roots of sim/pdk.json"):
            self.assert_resolves(committed, ciel, volare)

        local = elsewhere("b" * 40)
        write_config(self.local, {"search_roots": [str(local[0].parent)]})
        with self.subTest("sim/pdk.local.json replaces the committed roots"):
            self.assert_resolves(local, ciel, volare)

        by_root = elsewhere("c" * 40, "PDK_ROOT")
        os.environ["PDK_ROOT"] = str(by_root[0].parent)
        with self.subTest("PDK_ROOT"):
            self.assert_resolves(by_root, local, ciel, volare)

        direct = elsewhere("d" * 40, "GF180_PDK_PATH")
        os.environ["GF180_PDK_PATH"] = str(direct[0])
        with self.subTest("GF180_PDK_PATH"):
            self.assert_resolves(direct, by_root, local, ciel, volare)

    def test_a_shadowed_install_that_cannot_be_read_never_fails_the_resolution(self):
        """Looking past the chosen install is advisory. A later root that
        cannot be probed is skipped, and one whose ``SOURCES`` cannot be read
        is still reported, at an unknown revision."""
        ciel, volare = self.install_ciel_and_volare()
        denied = PermissionError(13, "Permission denied")

        def refusing(method: str, under: Path):
            real = getattr(Path, method)

            def spy(self, *args, **kwargs):
                if under in self.parents:
                    raise denied
                return real(self, *args, **kwargs)

            return patch.object(Path, method, spy)

        with refusing("is_file", volare[0]):
            self.assert_resolves(ciel)
        with refusing("read_text", volare[0]):
            self.assert_resolves(ciel, (volare[0], "unknown", volare[2]))

    def test_the_builtin_order_reads_the_same_wherever_it_is_written_down(self):
        """``BUILTIN_SEARCH_ROOTS`` is the order; the module docstring, the
        install hint, ``sim/harness/README.md`` and the ``_comment`` of
        ``sim/pdk.json`` each spell the whole of it, in that order."""
        self.assertEqual(self.builtin_roots[:2], ("~/.ciel", "~/.volare"))
        order = ", ".join(self.builtin_roots)

        def flat(text: str) -> str:
            return " ".join(text.replace("`", "").split())

        committed = json.loads((REPO_SIM_DIR / pdk_mod.COMMITTED_CONFIG).read_text())
        written_down = {
            "sim/harness/pdk.py docstring": pdk_mod.__doc__,
            "sim/harness/pdk.py INSTALL_HINT": pdk_mod.INSTALL_HINT,
            "sim/harness/README.md": (REPO_SIM_DIR / "harness" / "README.md").read_text(),
            "sim/pdk.json _comment": " ".join(committed["_comment"]),
        }
        for place, text in written_down.items():
            with self.subTest(place=place):
                self.assertIn(order, flat(text))


class RecordTests(CampaignCase):
    def finished(self, exit_code: int = 0) -> Path:
        code, out = self.run_campaign()
        self.assertEqual(code, spot_campaign.EXIT_OK, out)
        return self.collected(exit_code)

    def envelope(self, record_id: str) -> dict:
        return json.loads(
            (self.root / "sim" / EXPERIMENT / "records" / f"{record_id}.job.json").read_text()
        )

    def test_record_stores_the_logs_and_writes_every_committed_artifact(self):
        """The recorder collects the local testbench provenance once, to
        compare it with the receipt; the record cites that verified dict. It
        serializes the job envelope once: the public-safety scan checks that
        text, and the published file is those bytes plus a newline."""
        collected = self.finished()
        receipt = json.loads(
            (collected / "files" / OUT_REL / spot_campaign.RESULTS_NAME).read_text()
        )
        with (
            patch.object(
                tb_mod.Testbench,
                "provenance",
                autospec=True,
                side_effect=tb_mod.Testbench.provenance,
            ) as provenance,
            patch.object(report, "write_record", wraps=report.write_record) as write,
            patch.object(spot_campaign, "json", wraps=json) as serialized,
            patch.object(
                spot_campaign, "PUBLIC_SAFE_RE", wraps=spot_campaign.PUBLIC_SAFE_RE
            ) as scan,
        ):
            code, _ = self.record(collected, "--ledger-record", str(self.write_ledger_record()))
        self.assertEqual(code, spot_campaign.EXIT_OK)
        self.assertEqual(provenance.call_count, 1)
        self.assertEqual(write.call_args.args[0]["testbench"], receipt["testbench"])
        record_id = self.record_id()

        manifest_rel = f"manifests/artifacts/{EXPERIMENT}-{record_id}.manifest.json"
        manifest = json.loads((self.root / manifest_rel).read_text())
        self.assertEqual(
            sorted(e["name"] for e in manifest["entries"]),
            sorted(f"sim/{EXPERIMENT}/corners/{record_id}/{c}.log" for c in GRID),
        )
        self.assertTrue(all(e["uri"].startswith("artifact:") for e in manifest["entries"]))

        text = (self.root / "sim" / EXPERIMENT / "records" / f"{record_id}.md").read_text()
        self.assertIn(
            f"- Testbench netlist sha256: `{receipt['testbench']['netlist_sha256']}`", text
        )
        self.assertIn(f"- Manifest sha256: `{receipt['testbench']['manifest_sha256']}`", text)
        self.assertIn(f"Stored evidence manifest: `{manifest_rel}`", text)
        self.assertIn("## Stored evidence", text)
        self.assertIn("## Campaign", text)
        self.assertIn(f"- Job: `{JOB}` (group `{GROUP}`, shard `s00`)", text)
        self.assertIn(f"image `{IMAGE_ID}` (pin digest `{PIN_DIGEST}`)", text)
        self.assertIn(
            f"`{spot_campaign.ENTRY_POINT} run {EXPERIMENT}` at commit `{self.head}`", text
        )
        self.assertIn(
            f"Job envelope (public-safe): `sim/{EXPERIMENT}/records/{record_id}.job.json`",
            text,
        )
        self.assertIn("Written by `sim/run_spot_campaign.py record`.", text)
        self.assertNotIn("dirty", text)
        self.assertIn(f"- git: `{self.head}` on `{self.branch}` (clean)", text)
        self.assertIn("- ngspice: ngspice-47-test", text)
        self.assertIn(
            "45 point full-factorial grid (process × temperature × supply), 45 completed",
            text,
        )
        self.assertTrue(
            (self.root / "sim" / EXPERIMENT / "netlist-snapshots" / f"{record_id}.spice").is_file()
        )
        self.assertFalse((self.root / "sim" / EXPERIMENT / "corners").exists())

        envelope = self.envelope(record_id)
        self.assertEqual(envelope["job"], JOB)
        self.assertEqual(envelope["commit"], self.head)
        self.assertEqual(envelope["source_sha256"], TARBALL_SHA)
        self.assertEqual(envelope["image_profile"], "sim")
        self.assertEqual(envelope["issue"], 254)
        self.assertEqual(envelope["args"], ["run", EXPERIMENT])
        self.assertEqual(envelope["spend"]["estimated_cost_usd"], 0.0452)
        self.assertEqual(envelope["spend"]["wall_clock_sec"], 301)
        self.assertEqual(envelope["campaign"]["record_id"], record_id)
        self.assertEqual(envelope["campaign"]["points_ok"], len(GRID))
        self.assertNotIn("instance_id", envelope)
        self.assertNotIn("availability_zone", envelope)
        self.assertIsNone(spot_campaign.PUBLIC_SAFE_RE.search(json.dumps(envelope)))
        self.assertEqual(serialized.dumps.call_count, 1)
        (checked,) = [call.args[0] for call in scan.search.call_args_list]
        published = self.root / "sim" / EXPERIMENT / "records" / f"{record_id}.job.json"
        self.assertEqual(published.read_bytes(), (checked + "\n").encode("utf-8"))

        stage = evidence_store.stage_dir(EXPERIMENT, record_id)
        self.assertEqual(len(list(stage.glob("*.log"))), len(GRID))
        self.assertEqual(self.lint_evidence(), [])

    def test_unpriced_completion_records_the_known_wall_time(self):
        collected = self.finished()
        path = self.write_ledger_record()
        ledger = json.loads(path.read_text())
        del ledger["estimated_cost_usd"]
        path.write_text(json.dumps(ledger))
        code, out = self.record(collected, "--ledger-record", str(path))
        self.assertEqual(code, spot_campaign.EXIT_OK, out)
        self.assertIn("cost unknown", out)
        self.assertIn("301 s", out)
        spend = self.envelope(self.record_id())["spend"]
        self.assertNotIn("estimated_cost_usd", spend)
        self.assertEqual(spend["wall_clock_sec"], 301)

    def test_completion_without_duration_records_the_known_cost(self):
        collected = self.finished()
        path = self.write_ledger_record()
        ledger = json.loads(path.read_text())
        del ledger["wall_clock_sec"]
        path.write_text(json.dumps(ledger))
        code, out = self.record(collected, "--ledger-record", str(path))
        self.assertEqual(code, spot_campaign.EXIT_OK, out)
        self.assertIn("wall time unknown", out)
        self.assertIn("$0.0452", out)
        self.assertNotIn("wall_clock_sec", self.envelope(self.record_id())["spend"])

    def test_each_supplied_spend_receipt_must_identify_the_collected_job(self):
        collected = self.finished()
        for option, path in (("--ledger-record", self.write_ledger_record()),
                             ("--start-record", self.write_start_record())):
            original = json.loads(path.read_text())
            for job in (None, JOB + "-other"):
                with self.subTest(option=option, job=job):
                    receipt = original.copy()
                    if job is None:
                        del receipt["job"]
                    else:
                        receipt["job"] = job
                    path.write_text(json.dumps(receipt))
                    args = [option, str(path)]
                    if option == "--start-record":
                        args.extend(["--price-per-hour", "0.5"])
                    code, out = self.record(collected, *args)
                    self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT, out)
                    self.assert_nothing_written()

    def test_spend_receipts_must_have_the_expected_event(self):
        collected = self.finished()
        start = self.write_start_record()
        end = self.write_ledger_record()
        for args, expected in (
            (["--ledger-record", str(start)], "end"),
            (["--start-record", str(end), "--price-per-hour", "0.5"], "start"),
            (["--ledger-record", str(end), "--start-record", str(end)], "start"),
        ):
            with self.subTest(args=args):
                code, out = self.record(collected, *args)
                self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT, out)
                self.assertIn(expected, out)
                self.assert_nothing_written()

    def test_the_completion_record_is_authoritative_over_the_estimate(self):
        collected = self.finished()
        code, _ = self.record(
            collected,
            "--ledger-record",
            str(self.write_ledger_record()),
            "--start-record",
            str(self.write_start_record()),
            "--price-per-hour",
            "9",
        )
        self.assertEqual(code, spot_campaign.EXIT_OK)
        spend = self.envelope(self.record_id())["spend"]
        self.assertEqual(spend["wall_clock_sec"], 301)
        self.assertEqual(spend["estimated_cost_usd"], 0.0452)
        self.assertNotIn("price_usd_per_hour", spend)

    def test_record_estimates_the_spend_from_the_launch_record_and_the_price(self):
        collected = self.finished()
        code, out = self.record(
            collected,
            "--start-record",
            str(self.write_start_record()),
            "--price-per-hour",
            "0.5",
        )
        self.assertEqual(code, spot_campaign.EXIT_OK)
        spend = self.envelope(self.record_id())["spend"]
        self.assertEqual(spend["wall_clock_sec"], 300)
        self.assertEqual(spend["price_usd_per_hour"], 0.5)
        self.assertEqual(spend["estimated_cost_usd"], round(300 / 3600 * 0.5, 4))
        self.assertTrue(spend["source"].startswith("estimate"))
        self.assertIn("est. $", out)

    def test_an_estimated_spend_needs_the_launch_record_and_the_price(self):
        collected = self.finished()
        for extra in (("--price-per-hour", "0.5"), ("--start-record", "x"), ("--price-per-hour", "0")):
            with self.subTest(extra=extra):
                code, _ = self.record(collected, *extra)
                self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT)
        self.assert_nothing_written()

    def test_record_takes_its_environment_from_the_receipt(self):
        """``record`` runs on the submitting worker, where the job's PDK path
        is not: the record carries the runtime metadata the job collected
        (a distinct host and PDK version, no optional user) and the verified
        source commit, and no PDK is reconstructed and asked again. The
        submitting checkout's working tree is not scanned either: the record's
        clean flag follows the source commit, so an unrelated local edit is
        neither reported nor looked for."""
        collected = self.finished()
        path = collected / "files" / OUT_REL / spot_campaign.RESULTS_NAME
        payload = json.loads(path.read_text())
        payload["host"] = "ip-10-0-0-23"
        payload["pdk"]["open_pdks_version"] = "0f1e2d3c"
        del payload["user"]
        path.write_text(json.dumps(payload))
        (self.root / "notes.txt").write_text("left uncommitted on the submitting worker\n")
        self.assertTrue(report.working_tree_dirty(self.root))

        def refused(pdk):
            raise AssertionError("Pdk.provenance() was called on the submitting worker")

        with (
            patch.object(Pdk, "provenance", refused),
            patch.object(report, "_git", wraps=report._git) as git,
            patch.object(
                report,
                "working_tree_dirty",
                side_effect=AssertionError("the recorder scanned the submitting checkout's tree"),
            ),
            patch.object(report, "write_record", wraps=report.write_record) as write,
        ):
            code, out = self.record(collected)
        self.assertEqual(code, spot_campaign.EXIT_OK, out)
        git.assert_called_once_with(self.root, "rev-parse", "HEAD", "--abbrev-ref", "HEAD")
        env = write.call_args.args[0]["environment"]
        self.assertEqual(env["host"], "ip-10-0-0-23")
        self.assertIsNone(env["user"])
        self.assertEqual(env["pdk"], payload["pdk"])
        self.assertEqual(env["harness_version"], HARNESS_VERSION)
        self.assertEqual(
            env["git"],
            {"commit": self.head, "short": self.head[:7], "branch": self.branch, "dirty": False},
        )
        text = (self.root / "sim" / EXPERIMENT / "records" / f"{self.record_id()}.md").read_text()
        self.assertIn("open_pdks `0f1e2d3c`", text)
        self.assertIn(f"- git: `{self.head}` on `{self.branch}` (clean)", text)
        self.assertNotIn("dirty", text)

    def test_record_refuses_a_receipt_without_the_pdk_identity(self):
        collected = self.finished()
        path = collected / "files" / OUT_REL / spot_campaign.RESULTS_NAME
        payload = json.loads(path.read_text())
        for key in ("path", "variant", "discovered_via"):
            with self.subTest(key=key):
                pdk = dict(payload["pdk"])
                del pdk[key]
                path.write_text(json.dumps({**payload, "pdk": pdk}))
                code, out = self.record(collected)
                self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT, out)
                self.assert_nothing_written()

    def test_record_refuses_a_null_pdk_path(self):
        collected = self.finished()
        path = collected / "files" / OUT_REL / spot_campaign.RESULTS_NAME
        payload = json.loads(path.read_text())
        payload["pdk"]["path"] = None
        path.write_text(json.dumps(payload))

        code, out = self.record(collected)
        self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT, out)
        self.assertIn("pdk.path must be a string", out)
        self.assert_nothing_written()

    def test_record_accepts_a_receipt_without_an_open_pdks_version(self):
        collected = self.finished()
        path = collected / "files" / OUT_REL / spot_campaign.RESULTS_NAME
        payload = json.loads(path.read_text())
        del payload["pdk"]["open_pdks_version"]
        path.write_text(json.dumps(payload))

        code, out = self.record(collected)
        self.assertEqual(code, spot_campaign.EXIT_OK, out)
        record_id = self.record_id()
        record = self.root / "sim" / EXPERIMENT / "records" / f"{record_id}.md"
        self.assertIn("open_pdks `None`", record.read_text())
        self.assertIsNone(self.envelope(record_id)["campaign"]["open_pdks_version"])

    def test_record_refuses_a_checkout_that_is_not_the_commit_that_ran(self):
        collected = self.finished()
        (self.root / "late.txt").write_text("committed after the campaign ran\n")
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", "late")
        code, _ = self.record(collected)
        self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT)
        self.assert_nothing_written()

    def test_record_refuses_a_testbench_changed_since_the_run(self):
        collected = self.finished()
        (self.root / "sim" / EXPERIMENT / "testbench" / "frag.spice").write_text("* edited\n")
        code, _ = self.record(collected)
        self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT)
        self.assert_nothing_written()

    def test_record_refuses_a_campaign_whose_grid_spelled_one_log_twice(self):
        """Issue #1959: a campaign that ran at a commit without the check
        collected 60 points over 45 logs. Recording it would file two
        readings under one log, so ``record`` refuses before storing any."""
        self._set_manifest({**MANIFEST, "temperatures_c": [-40, 27, 27.00001, 125]})
        with patch.object(
            spot_campaign, "_distinct_points", side_effect=lambda grid: list(grid.points)
        ):
            code, out = self.run_campaign()
        self.assertEqual(code, spot_campaign.EXIT_SIM_ERROR, out)
        self.assertEqual(self.grid_calls, 1)
        logs = list((self.root / OUT_REL / "logs").glob("*.log"))
        self.assertEqual(len(logs), 45)
        collected = self.collected(code)
        code, out = self.record(collected)
        self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT)
        self.assertIn("would write one log, tt_27c_2.97v.log", out)
        self.assert_nothing_written()

    def test_record_refuses_a_manifest_changed_since_the_run(self):
        """A manifest-only edit after the run: the recorder's fresh load
        hashes the current bytes, which no longer match the receipt's, so
        nothing is recorded even though the edit changes no setting."""
        collected = self.finished()
        bench = self.root / "sim" / EXPERIMENT / "testbench"
        (bench / "tb.json").write_text(json.dumps(MANIFEST, indent=1))
        code, out = self.record(collected)
        self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT, out)
        self.assertIn("manifest_sha256", out)
        self.assert_nothing_written()

    def test_receipt_cites_the_manifest_bytes_the_loaded_settings_came_from(self):
        """Issue #704: the worker's receipt carries the SHA-256 of the
        manifest bytes ``load`` parsed, not of a later read. A manifest an
        edit replaces after the loader read it -- here while the grid runs --
        describes settings the campaign never used, so the receipt keeps the
        original digest next to the original settings, and the recorder's
        fresh load sees the edit and refuses."""
        bench = self.root / "sim" / EXPERIMENT / "testbench"
        original = (bench / "tb.json").read_bytes()
        loaded = []

        def edit_then_run(tb, pdk, points, workdir, **kwargs):
            loaded.append(tb)
            manifest = json.loads(original)
            (bench / "tb.json").write_text(json.dumps({**manifest, "params": {"vref": "2.5"}}))
            return self._fake_run_grid(tb, pdk, points, workdir, **kwargs)

        self._swap(runner, run_grid=edit_then_run)
        code, out = self.run_campaign()
        self.assertEqual(code, spot_campaign.EXIT_OK, out)

        edited = (bench / "tb.json").read_bytes()
        self.assertNotEqual(edited, original)
        [tb] = loaded
        self.assertEqual(tb.params, {}, "the campaign ran on the settings first loaded")
        receipt = self.results()["testbench"]
        self.assertEqual(receipt["manifest_sha256"], hashlib.sha256(original).hexdigest())
        self.assertNotEqual(receipt["manifest_sha256"], hashlib.sha256(edited).hexdigest())

        code, out = self.record(self.collected())
        self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT, out)
        self.assertIn("manifest_sha256", out)
        self.assert_nothing_written()

    def test_retry_cites_the_nested_fragment_and_keeps_the_receipt_basename(self):
        experiment = self.root / "sim" / EXPERIMENT
        fragment = experiment / "testbench" / "trial" / "frag.spice"
        fragment.parent.mkdir()
        fragment.write_text("* selected fragment\nV1 out 0 DC 1\n")
        self._set_manifest({**MANIFEST, "netlist": "trial/frag.spice"})
        collected = self.finished()
        receipt = json.loads(
            (collected / "files" / OUT_REL / spot_campaign.RESULTS_NAME).read_text()
        )["testbench"]
        digest = hashlib.sha256(fragment.read_bytes()).hexdigest()
        self.assertEqual(receipt["netlist"], "frag.spice")
        self.assertEqual(receipt["netlist_sha256"], digest)

        for _ in range(2):
            code, out = self.record(collected)
            self.assertEqual(code, spot_campaign.EXIT_OK, out)
        record_id = self.record_id()
        text = (experiment / "records" / f"{record_id}.md").read_text()
        frozen = (experiment / "netlist-snapshots" / f"{record_id}.spice").read_text()
        source = f"sim/{EXPERIMENT}/testbench/trial/frag.spice"
        self.assertIn(f"* source     : {source}\n* sha256     : {digest}\n", frozen)
        self.assertIn(fragment.read_text(), frozen)
        self.assertIn(f"- **Netlist provenance**: schematic (`{source}`)", text)
        self.assertIn(f"  - Testbench: `{source}`, `sim/{EXPERIMENT}/testbench/tb.json`", text)
        self.assertIn(f"- Testbench netlist sha256: `{digest}`", text)

    def test_record_and_snapshot_cite_the_inputs_the_receipt_check_read(self):
        """Issue #654: the recorder captures the fragment and the DUT once, to
        check them against the receipt; the Markdown cites that capture's
        digests and the snapshot freezes its text. A source replaced on disk
        after the check -- here while the artifact store is probed -- reaches
        neither output."""
        bench = self.root / "sim" / EXPERIMENT / "testbench"
        (bench / "frag.spice").write_text("* fragment as captured\nV1 in 0 DC 1\n")
        (bench / "dut.spice").write_text(".subckt dut\n* as captured\n.ends\n")
        manifest = json.loads((bench / "tb.json").read_text())
        (bench / "tb.json").write_text(json.dumps({**manifest, "dut": "dut.spice"}))
        collected = self.finished()
        sources = {
            bench / name: (bench / name).read_bytes() for name in ("frag.spice", "dut.spice")
        }
        receipt = json.loads(
            (collected / "files" / OUT_REL / spot_campaign.RESULTS_NAME).read_text()
        )["testbench"]
        self.assertEqual(
            [receipt["netlist_sha256"], receipt["dut_sha256"]],
            [hashlib.sha256(data).hexdigest() for data in sources.values()],
        )
        real_preflight = evidence_store.preflight

        def preflight(*args, **kwargs):
            real_preflight(*args, **kwargs)
            for path, data in sources.items():
                path.write_bytes(data.replace(b"as captured", b"REPLACED"))

        with patch.object(evidence_store, "preflight", side_effect=preflight):
            code, out = self.record(collected)
        self.assertEqual(code, spot_campaign.EXIT_OK, out)

        record_id = self.record_id()
        text = (self.root / "sim" / EXPERIMENT / "records" / f"{record_id}.md").read_text()
        self.assertIn(f"- Testbench netlist sha256: `{receipt['netlist_sha256']}`", text)
        self.assertIn(f"sha256 `{receipt['dut_sha256']}`", text)
        snapshot = self.root / "sim" / EXPERIMENT / "netlist-snapshots" / f"{record_id}.spice"
        frozen = snapshot.read_text()
        self.assertEqual(
            re.findall(r"^\* sha256     : ([0-9a-f]{64})$", frozen, re.MULTILINE),
            [receipt["netlist_sha256"], receipt["dut_sha256"]],
        )
        for path, data in sources.items():
            self.assertIn(b"REPLACED", path.read_bytes(), "the edit never landed")
            self.assertIn(data.decode(), frozen)
        self.assertNotIn("REPLACED", text)
        self.assertNotIn("REPLACED", frozen)

    def test_record_refuses_an_incomplete_grid(self):
        self.fail_points = {GRID[4]}
        code, out = self.run_campaign()
        self.assertEqual(code, spot_campaign.EXIT_SIM_ERROR, out)
        code, _ = self.record(self.collected(2))
        self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT)
        self.assert_nothing_written()

    def assert_grid_refused(self, collected, payload, array, *details):
        path = collected / "files" / OUT_REL / spot_campaign.RESULTS_NAME
        path.write_text(json.dumps(payload))
        with (
            patch.object(evidence_store, "preflight") as preflight,
            patch.object(evidence_store, "store_run") as upload,
        ):
            code, out = self.record(collected)
            preflight.assert_not_called()
            upload.assert_not_called()
        self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT, out)
        self.assertIn(f"results.json: {array} ", out)
        for detail in details:
            self.assertIn(detail, out)
        self.assert_nothing_written()

    def test_record_requires_one_row_per_point_in_both_arrays(self):
        collected = self.finished()
        path = collected / "files" / OUT_REL / spot_campaign.RESULTS_NAME
        payload = json.loads(path.read_text())
        for name in ("points", "results"):
            rows = payload[name]
            for invalid in (None, rows[:-1], rows + rows[:1], [None, *rows[1:]]):
                with self.subTest(array=name, count=len(invalid or [])):
                    self.assert_grid_refused(collected, {**payload, name: invalid}, name)

    def assert_point_fields_checked(self):
        collected = self.finished()
        path = collected / "files" / OUT_REL / spot_campaign.RESULTS_NAME
        original = path.read_text()
        points = json.loads(original)["points"]
        corner = points[0]["corner_id"]
        # The last point differs on every axis. Copy just one field, sometimes
        # into both rows so they agree with each other but disagree with the grid.
        changes = points[-1]
        changes.setdefault("rate_mbps", 270.0)
        for field, value in changes.items():
            for arrays in (("points",), ("results",), ("points", "results")):
                with self.subTest(arrays=arrays, field=field):
                    payload = json.loads(original)
                    for name in arrays:
                        payload[name][0][field] = value
                    self.assert_grid_refused(collected, payload, arrays[0], corner, field)

        for name in ("points", "results"):
            payload = json.loads(original)
            del payload[name][0]["corner_sections"]
            self.assert_grid_refused(collected, payload, name, corner, "corner_sections")

            payload = json.loads(original)
            if "rate_mbps" in points[0]:
                del payload[name][0]["rate_mbps"]
            else:
                payload[name][0]["rate_mbps"] = None
            self.assert_grid_refused(collected, payload, name, corner, "rate_mbps")

        payload = json.loads(original)
        payload["points"][0]["extra"] = 1
        payload["results"][0]["extra"] = 2
        path.write_text(json.dumps(payload))
        code, out = self.record(collected)
        self.assertEqual(code, spot_campaign.EXIT_OK, out)

    def test_record_checks_point_fields_without_a_rate_axis(self):
        self.assert_point_fields_checked()

    def test_record_checks_point_fields_with_a_rate_axis(self):
        self._set_manifest(TRANSIENT_MANIFEST)
        self.assert_point_fields_checked()

    def test_record_refuses_missing_unexpected_and_empty_logs_before_storage(self):
        collected = self.finished()
        logs = collected / "files" / OUT_REL / "logs"
        log = logs / f"{GRID[0]}.log"
        extra = logs / "unexpected.log"

        def assert_refused(message):
            with patch.object(evidence_store, "store_run") as upload:
                code, out = self.record(collected)
                upload.assert_not_called()
            self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT, out)
            self.assertIn(message, out)
            self.assert_nothing_written()

        inventory_error = "the collected logs are not one per grid point"
        # An unexpected empty log must trigger the filename check first.
        extra.touch()
        assert_refused(inventory_error)
        extra.unlink()
        log.write_bytes(b"")
        assert_refused("a collected log is empty")
        log.unlink()
        assert_refused(inventory_error)

    def test_rejects_inconsistent_shard_receipts_before_storage(self):
        collected = self.finished()
        run = collected / "run.json"
        status = collected / "status.json"
        group = collected.parent / "group.json"
        spec = self.stage / "inputs" / "spec.json"
        # Each receipt changes independently while the collected grid still passes.
        for path, keys, value in (
            (run, ("exit_code",), 2),
            (run, ("exit_code",), 1),
            (run, ("requirements_exit_code",), 1),
            (run, ("shard",), "s01"),
            (run, ("outputs", "missing"), ["other"]),
            (run, ("outputs", "found"), ["other"]),
            (spec, ("outputs",), ["other"]),
            (status, ("state",), "interrupted"),
            (status, ("exit_code",), "1"),
            (group, ("shards", 0, "ok"), False),
            (group, ("shards", 0, "state"), "failed"),
            (group, ("shards", 0, "failure_reason"), "launch_attempts_exhausted"),
            (group, ("shards", 0, "missing_outputs"), [OUT_REL]),
        ):
            with self.subTest(receipt=path.name, field=keys, value=value):
                original = path.read_text()
                obj = json.loads(original)
                parent = obj
                for key in keys[:-1]:
                    parent = parent[key]
                parent[keys[-1]] = value
                path.write_text(json.dumps(obj))
                try:
                    code, out = self.record(collected)
                    self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT, out)
                    self.assert_nothing_written()
                finally:
                    path.write_text(original)

    def second_declared_output(self, collected: Path) -> str:
        """Declare and collect a second output: a copy of the campaign's own
        directory whose first reading, in the result and in its log, is 1.75.
        The copy still records the staged run's ``out``."""
        other = str(Path(OUT_REL).with_name("retry"))
        files = collected / "files"
        shutil.copytree(files / OUT_REL, files / other)
        results_path = files / other / spot_campaign.RESULTS_NAME
        payload = json.loads(results_path.read_text())
        self.assertEqual(payload["out"], OUT_REL)
        payload["results"][0]["measurements"]["vout"] = 1.75
        results_path.write_text(json.dumps(payload))
        log = files / other / spot_campaign.LOGS_DIRNAME / f"{GRID[0]}.log"
        log.write_text(log.read_text().replace(f"{1.0:e}", f"{1.75:e}"))

        run_path = collected / "run.json"
        group_path = collected.parent / "group.json"
        spec_path = self.stage / "inputs" / "spec.json"
        run = json.loads(run_path.read_text())
        group = json.loads(group_path.read_text())
        spec = json.loads(spec_path.read_text())
        for declared in (
            run["outputs"]["found"], group["shards"][0]["found_outputs"], spec["outputs"]
        ):
            declared.append(other)
        run_path.write_text(json.dumps(run))
        group_path.write_text(json.dumps(group))
        spec_path.write_text(json.dumps(spec))
        return other

    def test_record_reads_only_the_output_the_staged_command_selected(self):
        """Issue #2034: the staged command and the declared outputs are checked
        against one directory, the one the readings come from. Another output
        the job also declared cannot supply the named run's readings."""
        collected = self.finished()
        other = self.second_declared_output(collected)
        message = (
            f"the recorded output {other!r} is not the output {OUT_REL!r} "
            "that the staged command wrote"
        )
        with (
            patch.object(
                spot_campaign, "build_envelope", wraps=spot_campaign.build_envelope
            ) as build,
            patch.object(evidence_store, "preflight") as preflight,
            patch.object(evidence_store, "store_run") as upload,
        ):
            code, out = self.record(collected, "--out", other)
            preflight.assert_not_called()
            upload.assert_not_called()
        self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT, out)
        self.assertIn(message, out)
        self.assert_nothing_written()

        # A direct call is bound the same way, through the unchanged signature.
        build.assert_called_once()
        call = inspect.signature(spot_campaign.build_envelope).bind(
            *build.call_args.args, **build.call_args.kwargs
        )
        self.assertEqual(call.arguments["out_rel"], other)
        with self.assertRaisesRegex(spot_campaign.CampaignError, re.escape(message)):
            spot_campaign.build_envelope(*call.args, **call.kwargs)

        # The other output stays declared; the staged run's own directory records.
        code, out = self.record(collected)
        self.assertEqual(code, spot_campaign.EXIT_OK, out)
        record_id = self.record_id()
        envelope = self.envelope(record_id)
        self.assertEqual(envelope["outputs"]["found"], [OUT_REL, other])
        self.assertIs(envelope["args_verified"], True)
        text = (self.root / "sim" / EXPERIMENT / "records" / f"{record_id}.md").read_text()
        self.assertIn(f"| `{GRID[0]}` | 1 | PASS |", text)
        self.assertNotIn("1.75", text)
        self.assertEqual(self.lint_evidence(), [])

    def test_record_compares_the_selected_and_staged_outputs_as_paths(self):
        """A staged ``--out`` spelled with a leading ``./`` or a trailing slash
        names the directory the stage declares, and still records."""
        staged_out = f"./{OUT_REL}/"
        code, out = self.run_campaign(None, "--out", staged_out)
        self.assertEqual(code, spot_campaign.EXIT_OK, out)
        collected = self.collected()
        results_path = collected / "files" / OUT_REL / spot_campaign.RESULTS_NAME
        self.assertEqual(json.loads(results_path.read_text())["out"], staged_out)
        spec_path = self.stage / "inputs" / "spec.json"
        spec = json.loads(spec_path.read_text())
        spec["args"] = ["run", EXPERIMENT, "--out", staged_out]
        self.assertEqual(spec["outputs"], [OUT_REL])
        spec_path.write_text(json.dumps(spec))

        code, out = self.record(collected)
        self.assertEqual(code, spot_campaign.EXIT_OK, out)
        envelope = self.envelope(self.record_id())
        self.assertEqual(envelope["args"], spec["args"])
        self.assertEqual(envelope["outputs"]["found"], [OUT_REL])
        self.assertEqual(self.lint_evidence(), [])

    def group_entry(self, collected: Path) -> dict:
        """The one entry the fixture's ``group.json`` lists for the job."""
        (entry,) = json.loads((collected.parent / "group.json").read_text())["shards"]
        return entry

    def list_group_shards(self, collected: Path, *shards: dict) -> None:
        (collected.parent / "group.json").write_text(
            json.dumps({"group": GROUP, "shards": list(shards)})
        )

    def assert_receipt_refused(self, collected: Path, message: str, *extra: str):
        with (
            patch.object(evidence_store, "preflight") as preflight,
            patch.object(evidence_store, "store_run") as upload,
        ):
            code, out = self.record(collected, *extra)
            preflight.assert_not_called()
            upload.assert_not_called()
        self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT, out)
        self.assertIn(message, out)
        self.assert_nothing_written()

    def test_rejects_repeated_receipt_keys_before_storage(self):
        """Issue #2216: a second exit_code of 0 used to hide a failed run.
        A repeated key is ambiguous even inside a point or a shard entry."""
        collected = self.finished()
        results = collected / "files" / OUT_REL / spot_campaign.RESULTS_NAME
        start, end = self.write_start_record(), self.write_ledger_record()
        args = ("--start-record", str(start), "--ledger-record", str(end))
        for path, key, good, bad in (
            (collected / "run.json", "exit_code", 0, 2),
            (collected / "status.json", "state", "done", "failed"),
            (collected.parent / "group.json", "ok", True, False),
            (results, "status", "ok", "failed"),
            (self.stage / "job.json", "capacity", "spot", "on-demand"),
            (self.stage / "inputs" / "spec.json", "shard", "s00", "s01"),
            (start, "event", "start", "end"),
            (end, "event", "end", "start"),
        ):
            original = path.read_text()
            member = f'"{key}": {json.dumps(good)}'
            conflict = f'"{key}": {json.dumps(bad)}'
            self.assertIn(member, original)
            pairs = (f"{conflict}, {member}", f"{member}, {conflict}", f"{member}, {member}")
            try:
                for pair in pairs:
                    with self.subTest(receipt=path.name, pair=pair):
                        path.write_text(original.replace(member, pair, 1))
                        self.assert_receipt_refused(
                            collected, f"{path}: object repeats key {key!r}", *args
                        )
            finally:
                path.write_text(original)

    def assert_conflicting_group_receipt_refused(self, collected: Path, conflict: dict):
        """One job, one output directory, two receipts: the one that disagrees
        is refused wherever ``group.json`` lists it."""
        agreeing = self.group_entry(collected)
        conflicting = {**agreeing, **conflict}
        for label, shards in (
            ("agreeing first", (agreeing, conflicting)),
            ("conflicting first", (conflicting, agreeing)),
            ("conflicting between", (agreeing, conflicting, agreeing)),
        ):
            with self.subTest(label):
                self.list_group_shards(collected, *shards)
                self.assert_receipt_refused(
                    collected, "group.json shard disagrees with the completed campaign"
                )

    def test_rejects_a_failed_group_receipt_for_the_job_in_either_order(self):
        self.assert_conflicting_group_receipt_refused(
            self.finished(),
            {
                "state": "failed",
                "ok": False,
                "exit_code": 2,
                "failure_reason": "launch_attempts_exhausted",
            },
        )

    def test_rejects_a_passing_group_receipt_for_a_measured_fail_in_either_order(self):
        self.out_of_spec = {GRID[0]}
        code, out = self.run_campaign()
        self.assertEqual(code, spot_campaign.EXIT_CHECK_FAILED, out)
        self.assert_conflicting_group_receipt_refused(
            self.collected(1), {"state": "done", "ok": True, "exit_code": 0}
        )

    def assert_agreeing_group_receipts_recorded(self, collected: Path, expected: int):
        """Repeats that agree, and another job's failure on either side of
        them, leave the record as one receipt would."""
        agreeing = self.group_entry(collected)
        other = {
            **agreeing,
            "job": f"{GROUP}-s01",
            "state": "failed",
            "ok": False,
            "exit_code": 2,
            "failure_reason": "launch_attempts_exhausted",
            "found_outputs": [],
            "missing_outputs": [OUT_REL],
        }
        self.list_group_shards(collected, other, agreeing, dict(agreeing), other)
        with patch.object(
            evidence_store, "store_run", wraps=evidence_store.store_run
        ) as upload:
            code, out = self.record(collected)
        self.assertEqual(code, expected, out)
        upload.assert_called_once()
        envelope = self.envelope(self.record_id())
        self.assertIs(envelope["shard_ok"], expected == spot_campaign.EXIT_OK)
        self.assertIsNone(envelope["failure_reason"])
        self.assertEqual(envelope["exit_code"], expected)
        self.assertEqual(self.lint_evidence(), [])

    def test_records_agreeing_group_receipts_beside_another_failed_job(self):
        self.assert_agreeing_group_receipts_recorded(self.finished(), spot_campaign.EXIT_OK)

    def test_records_a_measured_fail_with_agreeing_group_receipts(self):
        self.out_of_spec = {GRID[0]}
        code, out = self.run_campaign()
        self.assertEqual(code, spot_campaign.EXIT_CHECK_FAILED, out)
        self.assert_agreeing_group_receipts_recorded(
            self.collected(1), spot_campaign.EXIT_CHECK_FAILED
        )

    def test_rejects_a_group_receipt_that_does_not_list_the_job(self):
        collected = self.finished()
        other = {**self.group_entry(collected), "job": f"{GROUP}-s01"}
        for label, shards in (("no shards", ()), ("another job only", (other,))):
            with self.subTest(label):
                self.list_group_shards(collected, *shards)
                self.assert_receipt_refused(
                    collected, f"group.json lists no shard {JOB!r}"
                )

    def test_records_without_a_group_receipt(self):
        """``group.json`` is optional: without it the envelope still carries
        both group fields, as nulls."""
        collected = self.finished()
        (collected.parent / "group.json").unlink()
        code, out = self.record(collected)
        self.assertEqual(code, spot_campaign.EXIT_OK, out)
        envelope = self.envelope(self.record_id())
        self.assertIsNone(envelope["shard_ok"])
        self.assertIsNone(envelope["failure_reason"])
        self.assertEqual(self.lint_evidence(), [])

    def test_rejects_missing_or_invalid_required_measurements(self):
        collected = self.finished()
        path = collected / "files" / OUT_REL / spot_campaign.RESULTS_NAME
        payload = json.loads(path.read_text())
        for measurements in ({}, {"vout": None}, {"vout": "nan"}, {"vout": False}):
            with self.subTest(measurements=measurements):
                payload["results"][0]["measurements"] = measurements
                path.write_text(json.dumps(payload))
                code, out = self.record(collected)
                self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT, out)
                self.assertIn(GRID[0], out)
                self.assertIn("vout", out)
                self.assert_nothing_written()

    def test_collected_log_must_reproduce_the_reported_measurements(self):
        collected = self.finished()
        log = collected / "files" / OUT_REL / "logs" / (GRID[0] + ".log")
        original = log.read_bytes()
        # The receipt holds 1.0. Issue #1943: a complex pair or a truncated
        # exponent whose numeric prefix is 1.0 does not reproduce it -- the
        # log must hold the complete value.
        for content in (
            "m_vout = 3.000000e+00",
            "solver finished",
            "m_vout = 1.000000e+00,2.0",
            "m_vout = 1e-",
        ):
            with self.subTest(content=content):
                log.write_text(content)
                with patch.object(evidence_store, "store_run") as upload:
                    code, out = self.record(collected)
                    upload.assert_not_called()
                self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT, out)
                self.assertIn(GRID[0], out)
                self.assertIn("vout", out)
        log.write_bytes(original)
        code, out = self.record(collected)
        self.assertEqual(code, spot_campaign.EXIT_OK, out)

    def test_retry_after_snapshot_directory_becomes_available(self):
        collected = self.finished()
        snapshot_dir = self.root / "sim" / EXPERIMENT / report.SNAPSHOT_DIR
        snapshot_dir.write_text("occupied")
        code, out = self.record(collected)
        self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT, out)
        self.assertEqual(snapshot_dir.read_text(), "occupied")
        snapshot_dir.unlink()
        code, out = self.record(collected)
        self.assertEqual(code, spot_campaign.EXIT_OK, out)
        self.assertEqual(self.lint_evidence(), [])
        self.assertEqual(self.envelope(self.record_id())["job"], JOB)

    def test_retry_after_final_record_publication_is_interrupted(self):
        collected = self.finished()
        link = os.link

        def interrupt_record(source, destination):
            if Path(destination).suffix == ".md":
                raise OSError("interrupted at the final record")
            link(source, destination)

        with patch.object(os, "link", side_effect=interrupt_record):
            code, out = self.record(collected)
        self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT, out)
        self.assertIn("interrupted at the final record", out)
        bench = self.root / "sim" / EXPERIMENT
        paths = [
            *bench.glob("records/*.job.json"),
            *bench.glob("netlist-snapshots/*.spice"),
            *self.root.glob("manifests/artifacts/*.manifest.json"),
        ]
        self.assertEqual(len(paths), 3)
        self.assertFalse(list(bench.glob("records/*.md")))
        before = {p: (p.read_bytes(), p.stat().st_ino) for p in paths}

        envelope, = bench.glob("records/*.job.json")
        original = envelope.read_bytes()
        envelope.write_text('{"job":"different"}')
        code, out = self.record(collected)
        self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT, out)
        self.assertEqual(envelope.read_text(), '{"job":"different"}')
        self.assertFalse(list(bench.glob("records/*.md")))
        envelope.write_bytes(original)

        code, out = self.record(collected)
        self.assertEqual(code, spot_campaign.EXIT_OK, out)
        self.assertEqual({p: (p.read_bytes(), p.stat().st_ino) for p in paths}, before)
        record_id = self.record_id()
        self.assertCountEqual(
            [*bench.glob("records/*"), *bench.glob("netlist-snapshots/*"),
             *self.root.glob("manifests/artifacts/*")],
            [*paths, bench / "records" / f"{record_id}.md"],
        )
        self.assertEqual(self.envelope(record_id)["job"], JOB)
        self.assertEqual(self.lint_evidence(), [])

    def test_record_advances_past_another_job_with_the_same_start_and_commit(self):
        with frozen_clock() as started:
            collected = self.finished()
        records = self.root / "sim" / EXPERIMENT / report.RECORDS_DIR
        records.mkdir()
        first_id = report.format_record_id(self.head[:7], started)
        next_id = report.format_record_id(self.head[:7], started + _dt.timedelta(seconds=1))
        (records / f"{first_id}.md").write_text("- **Supersedes**: (none)\n")
        (records / f"{first_id}.job.json").write_text(json.dumps({"job": "another-job"}))

        code, out = self.record(collected)

        self.assertEqual(code, spot_campaign.EXIT_OK, out)
        self.assertCountEqual([p.stem for p in records.glob("*.md")], [first_id, next_id])
        self.assertEqual(self.envelope(first_id)["job"], "another-job")
        self.assertEqual(self.envelope(next_id)["job"], JOB)

    def test_retry_refuses_malformed_publication_metadata(self):
        collected = self.finished()
        code, out = self.record(collected)
        self.assertEqual(code, spot_campaign.EXIT_OK, out)
        original_id = self.record_id()
        records = self.root / "sim" / EXPERIMENT / report.RECORDS_DIR
        for path, invalid, error in (
            (records / f"{original_id}.job.json", "{", "cannot read job envelope"),
            (
                records / f"{original_id}.job.json",
                rf'{{"j\u006fb": "other", "job": "{JOB}"}}',
                "object repeats key 'job'",
            ),
            (records / f"{original_id}.md", "# No predecessor field\n", "missing its Supersedes field"),
        ):
            with self.subTest(error=error):
                original = path.read_bytes()
                path.write_text(invalid)
                with patch.object(evidence_store, "preflight") as preflight:
                    code, out = self.record(collected)
                path.write_bytes(original)
                preflight.assert_not_called()
                self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT, out)
                self.assertIn(error, out)
                self.assertEqual(self.record_id(), original_id)

    def test_replaying_a_completed_publication_preserves_its_id(self):
        collected = self.finished()
        code, out = self.record(collected)
        self.assertEqual(code, spot_campaign.EXIT_OK, out)
        original_id = self.record_id()
        code, out = self.record(collected)
        self.assertEqual(code, spot_campaign.EXIT_OK, out)
        self.assertEqual(self.record_id(), original_id)

        # An explicit correction of that record still receives a fresh ID.
        args = ("--supersedes", original_id, "--claim", "corrected claim")
        for _ in range(2):
            code, out = self.record(collected, *args)
            self.assertEqual(code, spot_campaign.EXIT_OK, out)
        records = sorted((self.root / "sim" / EXPERIMENT / "records").glob("*.md"))
        self.assertEqual(len(records), 2)
        self.assertIn("corrected claim", records[1].read_text())
        self.assertEqual(self.lint_evidence(), [])

    def test_replaying_a_padded_correction_preserves_its_id(self):
        """Issue #2177: the record keeps the predecessor as it was supplied
        and the reader strips it, so a retry compared against the raw text
        missed the record it had just written and published again."""
        collected = self.finished()
        code, out = self.record(collected)
        self.assertEqual(code, spot_campaign.EXIT_OK, out)
        original_id = self.record_id()
        bench = self.root / "sim" / EXPERIMENT

        def published() -> dict:
            paths = [
                *bench.glob("records/*"),
                *bench.glob("netlist-snapshots/*"),
                *self.root.glob("manifests/artifacts/*"),
            ]
            return {p: (p.read_bytes(), p.stat().st_ino) for p in paths}

        padded = "  " + original_id
        for continued in (padded, f"{padded}\n  corrects the claim"):
            with self.subTest(supersedes=continued):
                before = published()
                args = ("--supersedes", continued, "--claim", "corrected claim")
                code, out = self.record(collected, *args)
                self.assertEqual(code, spot_campaign.EXIT_OK, out)
                first = published()
                self.assertEqual(len(first), len(before) + 4)
                for _ in range(2):
                    code, out = self.record(collected, *args)
                    self.assertEqual(code, spot_campaign.EXIT_OK, out)
                    self.assertEqual(published(), first)
                # The record still holds the text as it was supplied.
                record, = (p for p in set(first) - set(before) if p.suffix == ".md")
                self.assertIn(f"- **Supersedes**: {continued}\n", record.read_text())

        # The same predecessor spelled another way, or with another claim, is
        # this publication with different bytes.
        settled = published()
        for supersedes, claim in ((original_id, "corrected claim"), (padded, "another claim")):
            with self.subTest(supersedes=supersedes, claim=claim):
                code, out = self.record(collected, "--supersedes", supersedes, "--claim", claim)
                self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT, out)
                self.assertIn("differs from the evidence being published", out)
                self.assertEqual(published(), settled)

        # A correction of the correction names another predecessor.
        latest = sorted(bench.glob("records/*.md"))[-1].stem
        code, out = self.record(collected, "--supersedes", latest, "--claim", "later claim")
        self.assertEqual(code, spot_campaign.EXIT_OK, out)
        self.assertEqual(len(published()), len(settled) + 4)
        self.assertEqual(len(list(bench.glob("records/*.md"))), 4)
        self.assertEqual(self.lint_evidence(), [])

    def test_broker_retry_publishes_one_complete_manifest_and_record(self):
        collected = self.finished()
        fake_klt_fault(self.klt, "fail-on", "tt_27c")
        code, out = self.record(collected)
        self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT, out)
        self.assertIn("broker unreachable", out)
        self.assertFalse((self.root / "manifests").exists())
        self.assertFalse((self.root / "sim" / EXPERIMENT / "records").exists())
        fake_klt_fault(self.klt, "fail-on", None)
        code, out = self.record(collected)
        self.assertEqual(code, spot_campaign.EXIT_OK, out)
        record_id = self.record_id()
        manifests = list((self.root / "manifests" / "artifacts").glob("*.json"))
        self.assertEqual([p.name for p in manifests], [f"{EXPERIMENT}-{record_id}.manifest.json"])
        names = [entry["name"] for entry in json.loads(manifests[0].read_text())["entries"]]
        self.assertCountEqual(names, [
            evidence_store.entry_name(EXPERIMENT, record_id, c + ".log") for c in GRID
        ])
        self.assertEqual(self.grid_calls, 1)

    def test_malformed_put_success_publishes_nothing_and_the_retry_reuses_the_grid(self):
        """Issue #2054: ``klt artifact put`` exits 0 and names every log, but
        one entry is not one the committed-manifest check accepts. A
        mismatched URI used to be recorded as a PASS; a missing size raised
        an uncaught ``KeyError`` while the record was rendered."""
        collected = self.finished()
        for fault, value, problem in (
            (
                "bad-entry",
                json.dumps({"uri": "artifact:evidence/o__r/" + "0" * 64}),
                "entries[0]: uri key does not end in the entry's sha256",
            ),
            ("bad-entry", json.dumps({"size": None}), "entries[0]: missing size"),
            # Issue #2118: a well-formed entry that is not about the staged log.
            ("bad-entry", json.dumps({"size": 1}), "reports size 1 and sha256"),
            (
                "bad-entry",
                json.dumps(
                    {"sha256": "0" * 64, "uri": "artifact:evidence/o__r/" + "0" * 64}
                ),
                "and sha256 000000000000... but the staged log",
            ),
            # Issue #2138: every key ends in the right digest and names the
            # broker, which the manifest check took for a logical key.
            (
                "uri-prefix",
                "artifact:https://broker.example.invalid/objects/",
                "names a storage location (s3://, http(s):// or arn:aws:)",
            ),
            # Issue #2165: a second ``name`` ahead of one entry's own. ``json``
            # kept the last, so the campaign was recorded under a manifest in
            # which a first-member reader finds another log name.
            (
                "repeat-key",
                f'"name": "sim/{EXPERIMENT}/corners/elsewhere/{GRID[-1]}.log"',
                "checks reject: object repeats key 'name'",
            ),
        ):
            with self.subTest(problem=problem):
                fake_klt_fault(self.klt, fault, value)
                code, out = self.record(collected)
                fake_klt_fault(self.klt, fault, None)
                self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT, out)
                self.assertIn(problem, out)
                self.assertFalse((self.root / "manifests").exists())
                for kind in ("records", "netlist-snapshots", "corners"):
                    self.assertFalse((self.root / "sim" / EXPERIMENT / kind).exists(), kind)
                staged = evidence_store.STAGE_ROOT.glob(f"{EXPERIMENT}/*/*.log")
                self.assertCountEqual([log.stem for log in staged], GRID)
        code, out = self.record(collected)
        self.assertEqual(code, spot_campaign.EXIT_OK, out)
        record_id = self.record_id()
        manifests = list((self.root / "manifests" / "artifacts").glob("*.json"))
        self.assertEqual([p.name for p in manifests], [f"{EXPERIMENT}-{record_id}.manifest.json"])
        names = [entry["name"] for entry in json.loads(manifests[0].read_text())["entries"]]
        self.assertCountEqual(names, [
            evidence_store.entry_name(EXPERIMENT, record_id, c + ".log") for c in GRID
        ])
        self.assertEqual(self.grid_calls, 1)
        self.assertEqual(self.lint_evidence(), [])

    def test_retry_refuses_staged_logs_that_differ_from_the_collection(self):
        collected = self.finished()
        fake_klt_fault(self.klt, "fail-on", "tt_27c")
        self.assertEqual(self.record(collected)[0], spot_campaign.EXIT_ENVIRONMENT)
        fake_klt_fault(self.klt, "fail-on", None)
        staged, = evidence_store.STAGE_ROOT.glob(f"{EXPERIMENT}/*/{GRID[0]}.log")
        staged.write_text("different log bytes")
        code, out = self.record(collected)
        self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT, out)
        self.assertIn("differs from the collected bytes", out)
        self.assertFalse((self.root / "manifests").exists())
        self.assertFalse((self.root / "sim" / EXPERIMENT / "records").exists())

    def test_record_refuses_a_shard_that_is_not_the_staged_job(self):
        collected = self.finished()
        job = json.loads((self.stage / "job.json").read_text())
        job["repo_script"]["source_sha256"] = "ef56" * 16
        (self.stage / "job.json").write_text(json.dumps(job))
        code, _ = self.record(collected)
        self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT)
        self.assert_nothing_written()

    def test_record_refuses_an_envelope_naming_a_storage_location(self):
        collected = self.finished()
        run = json.loads((collected / "run.json").read_text())
        for location in (
            "s3://some-bucket/should-not-be-named",
            "https://broker.example.invalid/should-not-be-named",
            "arn:aws:s3:::some-bucket/should-not-be-named",
            # In any letter case, as the manifests' rule reads it (#2138).
            "S3://some-bucket/should-not-be-named",
            "HTTP://broker.example.invalid/should-not-be-named",
        ):
            with self.subTest(location=location):
                run["image_id"] = location
                (collected / "run.json").write_text(json.dumps(run))
                code, out = self.record(collected)
                self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT)
                self.assertIn("the job envelope names", out)
                self.assert_nothing_written()

    def test_record_refuses_an_envelope_naming_an_account_id(self):
        collected = self.finished()
        run = json.loads((collected / "run.json").read_text())
        run["image_id"] = "x/221082181346/y"
        (collected / "run.json").write_text(json.dumps(run))
        code, out = self.record(collected)
        self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT)
        self.assertIn("the job envelope names", out)
        self.assert_nothing_written()

    def test_record_without_a_completion_record_omits_the_spend(self):
        collected = self.finished()
        code, _ = self.record(collected)
        self.assertEqual(code, spot_campaign.EXIT_OK)
        self.assertIsNone(self.envelope(self.record_id())["spend"])

    def test_record_fails_closed_without_a_broker(self):
        collected = self.finished()
        os.environ[evidence_store.ENV_BROKER] = ""
        code, _ = self.record(collected)
        self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT)
        self.assert_nothing_written()

    def _stale_stage(self, edit):
        """A dry-run stage that no longer matches the collected run (same
        commit, group and shard, so the tarball hash still agrees)."""
        collected = self.finished()
        job_path, spec_path = self.stage / "job.json", self.stage / "inputs" / "spec.json"
        job, spec = json.loads(job_path.read_text()), json.loads(spec_path.read_text())
        edit(job, spec)
        job_path.write_text(json.dumps(job))
        spec_path.write_text(json.dumps(spec))
        code, out = self.record(collected)
        self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT, out)
        self.assert_nothing_written()
        return out

    def test_record_refuses_a_stale_stage_naming_another_script(self):
        def edit(job, spec):
            job["repo_script"]["script"] = spec["script"] = "sim/run_corners.py"
            spec["args"] = ["--list"]
        self.assertIn("staged script", self._stale_stage(edit))

    def test_record_refuses_stale_stage_arguments(self):
        def edit(job, spec):
            spec["args"] = ["run", "esd-diode-clamp-cv"]
        self.assertIn("staged arguments", self._stale_stage(edit))

    def test_record_refuses_stage_arguments_that_change_the_run(self):
        def edit(job, spec):
            spec["args"] = ["run", EXPERIMENT, "--timeout", "1"]
        self.assertIn("staged arguments", self._stale_stage(edit))

    def test_record_refuses_a_dry_run_that_dropped_the_executed_jobs_flag(self):
        code, out = self.run_campaign(None, "-j", "3")
        self.assertEqual(code, spot_campaign.EXIT_OK, out)
        self.assertEqual(self.results()["requested_jobs"], 3)
        collected = self.collected()
        spec_path = self.stage / "inputs" / "spec.json"
        spec = json.loads(spec_path.read_text())
        for argv in (["run", EXPERIMENT], ["run", EXPERIMENT, "-j", "2"]):
            with self.subTest(argv=argv):
                spec["args"] = argv
                spec_path.write_text(json.dumps(spec))
                code, out = self.record(collected)
                self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT, out)
                self.assertIn("staged arguments", out)
                self.assert_nothing_written()

    def test_an_omitted_or_zero_jobs_flag_is_recorded_as_zero(self):
        for extra in ((), ("-j", "0")):
            with self.subTest(extra=extra):
                shutil.rmtree(self.root / OUT_REL, ignore_errors=True)
                code, out = self.run_campaign(None, *extra)
                self.assertEqual(code, spot_campaign.EXIT_OK, out)
                self.assertEqual(self.results()["requested_jobs"], 0)

    def test_a_legacy_payload_cannot_hide_more_workers_than_the_default(self):
        collected = self.finished()
        results_path = collected / "files" / OUT_REL / spot_campaign.RESULTS_NAME
        payload = json.loads(results_path.read_text())
        del payload["requested_jobs"]
        payload["jobs"] = spot_campaign.MAX_JOBS + 8
        results_path.write_text(json.dumps(payload))
        code, out = self.record(collected)
        self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT, out)
        self.assert_nothing_written()

    def _finished_with(self, *flags: str, instance_cpus: int = 16) -> tuple[Path, Path]:
        """A collected ``run EXPERIMENT *flags`` on an instance of that many
        CPUs, whose stage names the same flags; returns the shard and the
        ``results.json`` inside it."""
        with patch.object(runner.os, "cpu_count", return_value=instance_cpus):
            code, out = self.run_campaign(None, *flags)
        self.assertEqual(code, spot_campaign.EXIT_OK, out)
        spec_path = self.stage / "inputs" / "spec.json"
        spec = json.loads(spec_path.read_text())
        spec["args"] = ["run", EXPERIMENT, *flags]
        spec_path.write_text(json.dumps(spec))
        shutil.rmtree(self.root / "collected", ignore_errors=True)
        collected = self.collected()
        return collected, collected / "files" / OUT_REL / spot_campaign.RESULTS_NAME

    def _assert_counts_refused_before_storage(self, collected: Path, payload: dict) -> None:
        results_path = collected / "files" / OUT_REL / spot_campaign.RESULTS_NAME
        results_path.write_text(json.dumps(payload))
        with (
            patch.object(evidence_store, "preflight") as preflight,
            patch.object(evidence_store, "store_run") as upload,
        ):
            code, out = self.record(collected)
            preflight.assert_not_called()
            upload.assert_not_called()
        self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT, out)
        self.assertIn("staged arguments", out)
        self.assertIn(
            f"requested_jobs {payload.get('requested_jobs')!r}, jobs {payload.get('jobs')!r})",
            out,
        )
        self.assert_nothing_written()

    def test_record_refuses_a_worker_count_the_staged_jobs_flag_did_not_run(self):
        """Issue #2209: once ``requested_jobs`` matched the staged ``-j``, the
        worker count beside it was never read, so a ``-j 3`` run was recorded
        as verified on one worker and a default run on 16. The count is
        checked for both receipt formats, before anything is stored."""
        ceiling = spot_campaign.MAX_JOBS
        above = ceiling + 4
        missing = object()
        for flags, staged, wrong in (
            ((), 0, (ceiling + 8, ceiling + 1, 0, -1)),
            (("--jobs", "0"), 0, (ceiling + 8, 0)),
            (("-j", "1"), 1, (2, 0)),
            (("-j", "3"), 3, (1, 2, 4, ceiling)),
            (("-j", str(above)), above, (1, ceiling, above - 1, above + 1)),
        ):
            collected, results_path = self._finished_with(*flags)
            ran = json.loads(results_path.read_text())
            self.assertEqual(ran["requested_jobs"], staged)
            # Values that compare like a count this flag runs, but are not one.
            near = staged or 3
            not_a_count = (True, False, None, str(near), float(near), [near], missing)
            for legacy in (False, True):
                for workers in (*wrong, *not_a_count):
                    payload = dict(ran)
                    if legacy:
                        del payload["requested_jobs"]
                    if workers is missing:
                        del payload["jobs"]
                    else:
                        payload["jobs"] = workers
                    with self.subTest(
                        flags=flags, legacy=legacy, jobs=payload.get("jobs", "absent")
                    ):
                        self._assert_counts_refused_before_storage(collected, payload)

    def test_record_refuses_a_recorded_request_that_is_not_the_staged_count(self):
        """``requested_jobs`` is the staged ``-j`` as an integer. A value that
        only compares equal to it is not one, whatever the worker count."""
        for flags, staged in (((), 0), (("-j", "1"), 1), (("-j", "3"), 3)):
            collected, results_path = self._finished_with(*flags)
            ran = json.loads(results_path.read_text())
            for requested in (bool(staged), float(staged), str(staged), [staged], staged + 1):
                with self.subTest(flags=flags, requested_jobs=requested):
                    self._assert_counts_refused_before_storage(
                        collected, {**ran, "requested_jobs": requested}
                    )

    def _assert_records_workers(
        self, flags: tuple, workers: int, legacy: bool = False, instance_cpus: int = 16
    ) -> None:
        """The honest run of ``flags`` records, and says how many workers ran.
        The recorder takes the count from the receipt: it does not size a
        default from its own host, whose CPUs are not the instance's."""
        collected, results_path = self._finished_with(*flags, instance_cpus=instance_cpus)
        payload = json.loads(results_path.read_text())
        self.assertEqual(payload["jobs"], workers)
        if legacy:
            del payload["requested_jobs"]
            results_path.write_text(json.dumps(payload))
        with patch.object(
            runner, "default_local_jobs", side_effect=AssertionError("sized from this host")
        ):
            code, out = self.record(collected)
        self.assertEqual(code, spot_campaign.EXIT_OK, out)
        record_id = self.record_id()
        envelope = self.envelope(record_id)
        self.assertEqual(envelope["args"], ["run", EXPERIMENT, *flags])
        self.assertIs(envelope["args_verified"], not legacy)
        self.assertEqual(envelope["campaign"]["workers"], workers)
        text = (self.root / "sim" / EXPERIMENT / "records" / f"{record_id}.md").read_text()
        self.assertIn(f"s on {workers} worker(s))", text)
        self.assertEqual("arguments not verified" in text, legacy)
        self.assertEqual(self.lint_evidence(), [])

    def test_record_accepts_the_workers_an_explicit_jobs_flag_ran(self):
        self._assert_records_workers(("-j", "3"), 3)

    def test_record_accepts_an_explicit_jobs_flag_above_the_default_ceiling(self):
        above = spot_campaign.MAX_JOBS + 4
        self._assert_records_workers(("-j", str(above)), above)

    def test_record_accepts_a_legacy_payload_above_the_default_ceiling_with_its_flag(self):
        above = spot_campaign.MAX_JOBS + 4
        self._assert_records_workers(("-j", str(above)), above, legacy=True)

    def test_record_accepts_the_default_workers_of_a_zero_jobs_flag(self):
        self._assert_records_workers(("--jobs", "0"), spot_campaign.MAX_JOBS)

    def test_record_accepts_the_default_of_an_instance_smaller_than_the_ceiling(self):
        self._assert_records_workers((), 2, instance_cpus=2)

    def test_record_accepts_a_legacy_default_of_an_instance_smaller_than_the_ceiling(self):
        self._assert_records_workers((), 2, legacy=True, instance_cpus=2)

    def _retried(self, collected: Path, count: int = 1) -> None:
        path = collected / "run.json"
        run = json.loads(path.read_text())
        run["retry_count"] = count
        run["started_at"] = "2026-12-07T01:05:00Z"
        path.write_text(json.dumps(run))

    def test_a_receipt_for_an_interrupted_attempt_is_not_the_jobs_spend(self):
        collected = self.finished()
        self._retried(collected)
        end = self.write_ledger_record()
        receipt = json.loads(end.read_text())
        receipt["outcome"] = "interrupted"
        end.write_text(json.dumps(receipt))
        code, out = self.record(collected, "--ledger-record", str(end))
        self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT, out)
        self.assertIn("interrupted", out)
        self.assert_nothing_written()
        receipt["outcome"] = "pass"  # same segment, ended before the run began
        end.write_text(json.dumps(receipt))
        code, out = self.record(collected, "--ledger-record", str(end))
        self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT, out)
        self.assert_nothing_written()

    def test_a_launch_estimate_is_refused_for_a_retried_job(self):
        collected = self.finished()
        self._retried(collected)
        code, out = self.record(
            collected, "--start-record", str(self.write_start_record()), "--price-per-hour", "0.5"
        )
        self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT, out)
        self.assertIn("retried", out)
        self.assert_nothing_written()

    def test_a_final_attempt_receipt_is_labelled_as_one_segment(self):
        collected = self.finished()
        self._retried(collected)
        end = self.write_ledger_record()
        receipt = json.loads(end.read_text())
        receipt["ended_at"] = "2026-12-07T01:10:00Z"
        end.write_text(json.dumps(receipt))
        code, out = self.record(collected, "--ledger-record", str(end))
        self.assertEqual(code, spot_campaign.EXIT_OK, out)
        self.assertIn("final attempt only", self.envelope(self.record_id())["spend"]["scope"])
        self.assertIn("scope: final attempt only", out)

    def _unknown_attempts(self, collected: Path) -> None:
        path = collected / "run.json"
        run = json.loads(path.read_text())
        run["retry_count"] = None
        path.write_text(json.dumps(run))

    def test_a_launch_estimate_is_refused_when_the_attempt_count_is_unknown(self):
        collected = self.finished()
        self._unknown_attempts(collected)
        code, out = self.record(
            collected, "--start-record", str(self.write_start_record()), "--price-per-hour", "1"
        )
        self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT, out)
        self.assertIn("attempt count is unknown", out)
        self.assert_nothing_written()

    def test_a_completion_receipt_is_scoped_when_the_attempt_count_is_unknown(self):
        collected = self.finished()
        self._unknown_attempts(collected)
        end = self.write_ledger_record()
        code, out = self.record(collected, "--ledger-record", str(end))
        self.assertEqual(code, spot_campaign.EXIT_OK, out)
        self.assertIn("coverage unknown", self.envelope(self.record_id())["spend"]["scope"])
        self.assertIn("scope: attempt coverage unknown", out)

    def test_a_legacy_payload_does_not_publish_the_staged_arguments_as_executed(self):
        collected = self.finished()
        results_path = collected / "files" / OUT_REL / spot_campaign.RESULTS_NAME
        payload = json.loads(results_path.read_text())
        del payload["requested_jobs"]
        results_path.write_text(json.dumps(payload))
        code, out = self.record(collected)
        self.assertEqual(code, spot_campaign.EXIT_OK, out)
        record_id = self.record_id()
        self.assertIs(self.envelope(record_id)["args_verified"], False)
        text = (self.root / "sim" / EXPERIMENT / "records" / f"{record_id}.md").read_text()
        self.assertIn("arguments not verified", text)

    def test_a_nonfinite_price_is_refused_before_anything_is_written(self):
        collected = self.finished()
        start = self.write_start_record()
        for price in ("nan", "inf"):
            with self.subTest(price=price):
                code, out = self.record(
                    collected, "--start-record", str(start), "--price-per-hour", price
                )
                self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT, out)
                self.assert_nothing_written()

    def test_record_refuses_a_stale_stage_repository_and_capacity(self):
        def repo(job, spec):
            job["repo"] = spec["repo"] = "o/other"
        self.assertIn("staged repository", self._stale_stage(repo))

    def test_record_refuses_a_stage_capacity_the_job_did_not_run(self):
        def edit(job, spec):
            job["capacity"] = "on-demand"
        self.assertIn("capacity", self._stale_stage(edit))

    def test_record_refuses_a_stage_without_a_job_capacity(self):
        collected = self.finished()
        job_path = self.stage / "job.json"
        staged = json.loads(job_path.read_text())
        status = json.loads((collected / "status.json").read_text())
        observed = "spot" if status["spot"] else "on-demand"
        self.assertEqual(status["lifecycle"], observed)
        missing = f"job.json capacity None is not {observed!r}"
        other = "on-demand" if status["spot"] else "spot"
        conflict = f"status.json lifecycle says capacity {other!r}"
        for label, edit, lifecycle, expected in (
            ("missing", lambda job: job.pop("capacity"), observed, missing),
            ("null", lambda job: job.update(capacity=None), observed, missing),
            ("lifecycle first", lambda job: job.pop("capacity"), other, conflict),
        ):
            with self.subTest(label):
                job = dict(staged)
                edit(job)
                job_path.write_text(json.dumps(job))
                (collected / "status.json").write_text(
                    json.dumps({**status, "lifecycle": lifecycle})
                )
                code, out = self.record(collected)
                self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT, out)
                self.assertIn(expected, out)
                self.assert_nothing_written()

    def test_a_failed_check_is_recorded_as_a_fail_record(self):
        """A completed grid whose check fails is evidence (a disclosed FAIL):
        the job exits 1, the record is still written, and its verdict comes
        from the measurements, not from the job's exit code."""
        self.out_of_spec = {GRID[0]}
        code, out = self.run_campaign()
        self.assertEqual(code, spot_campaign.EXIT_CHECK_FAILED, out)
        code, _ = self.record(self.collected(1), "--claim", "spec/x#row")
        self.assertEqual(code, spot_campaign.EXIT_CHECK_FAILED)
        record_id = self.record_id()
        text = (self.root / "sim" / EXPERIMENT / "records" / f"{record_id}.md").read_text()
        self.assertIn("- **Claim**: spec/x#row", text)
        self.assertIn("- **Overall: FAIL**", text)
        self.assertIn("FAIL — vout max=2 (got 3)", text)
        self.assertEqual(self.envelope(record_id)["exit_code"], 1)

    def assert_agreeing_receipts_cannot_overrule_the_measurements(
        self, measured: int, claimed: int
    ):
        """The CLI and the envelope builder both reject a unanimous wrong exit code."""
        code, out = self.run_campaign()
        self.assertEqual(code, measured, out)
        collected = self.collected(claimed)
        message = (
            f"run.json exit_code {claimed} disagrees with the measurement verdict "
            f"(expected {measured})"
        )
        with patch.object(
            spot_campaign, "build_envelope", wraps=spot_campaign.build_envelope
        ) as build, patch.object(evidence_store, "store_run") as upload:
            code, out = self.record(collected)
            upload.assert_not_called()
        self.assertEqual(code, spot_campaign.EXIT_ENVIRONMENT, out)
        self.assertIn(message, out)
        self.assert_nothing_written()

        build.assert_called_once()
        signature = inspect.signature(spot_campaign.build_envelope)
        self.assertNotIn("expected_exit", signature.parameters)
        args, kwargs = build.call_args
        with self.assertRaisesRegex(spot_campaign.CampaignError, re.escape(message)):
            spot_campaign.build_envelope(*args, **kwargs)

        # The CLI refuses incomplete grids earlier. A direct call still has
        # to distinguish an error verdict from a pass or a failed check.
        call = signature.bind(*args, **kwargs)
        call.arguments["record"] = {**call.arguments["record"], "status": "error"}
        with self.assertRaisesRegex(spot_campaign.CampaignError, r"expected 2\)"):
            spot_campaign.build_envelope(*call.args, **call.kwargs)

        # The same call builds the envelope once the receipts report the verdict.
        self.write_receipts(collected, measured)
        envelope, _ = spot_campaign.build_envelope(*args, **kwargs)
        self.assertEqual(envelope["exit_code"], measured)

    def test_receipts_all_claiming_exit_1_cannot_fail_an_in_spec_grid(self):
        self.assert_agreeing_receipts_cannot_overrule_the_measurements(
            spot_campaign.EXIT_OK, spot_campaign.EXIT_CHECK_FAILED
        )

    def test_receipts_all_claiming_exit_0_cannot_pass_an_out_of_spec_grid(self):
        self.out_of_spec = {GRID[0]}
        self.assert_agreeing_receipts_cannot_overrule_the_measurements(
            spot_campaign.EXIT_CHECK_FAILED, spot_campaign.EXIT_OK
        )


class DefaultGridTests(unittest.TestCase):
    def test_the_esd_clamp_cv_default_grid_is_the_full_45_point_matrix(self):
        tb = tb_mod.load(REPO_SIM_DIR / "esd-clamp-cv")
        points = spot_campaign.default_grid(tb)
        self.assertEqual(len(points), 45)
        self.assertEqual(len({p.corner_id for p in points}), 45)
        self.assertTrue(report.matrix_conformance(tb, points)["full"])
        self.assertEqual(sorted({p.corner.name for p in points}), ["ff", "fs", "sf", "ss", "tt"])
        self.assertEqual(sorted({p.temp_c for p in points}), [-40.0, 27.0, 125.0])
        self.assertEqual(sorted({p.vdd for p in points}), [2.97, 3.3, 3.63])

    def test_cli_dry_run_and_spot_default_grid_agree_for_all_checked_in_manifests(self):
        manifests = sorted(REPO_SIM_DIR.glob("*/testbench/tb.json"))
        rated = set()
        for manifest in manifests:
            slug = manifest.parent.parent.name
            tb = tb_mod.load(manifest.parent)
            spot_points = spot_campaign.default_grid(tb)
            resolved = corners_mod.resolve_grid(tb)
            captured: dict[str, list[corners_mod.PvtPoint]] = {}

            def fake_dry_run(
                tb_,
                pdk_,
                points_,
                timeout_,
                stage_model_inputs=False,
                max_concurrent_jobs=None,
                _captured=captured,
            ):
                _captured["points"] = list(points_)
                return "", 0

            with (
                patch.object(cli_mod, "find_pdk", return_value=fake_pdk()),
                patch.object(batch_mod, "dry_run_swept_text", side_effect=fake_dry_run),
                contextlib.redirect_stdout(io.StringIO()),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                rc = cli_mod.main([slug, "--backend", "batch", "--dry-run"])

            with self.subTest(experiment=slug):
                self.assertEqual(rc, cli_mod.EXIT_OK)
                self.assertEqual(captured["points"], spot_points)
                self.assertEqual(list(resolved.points), spot_points)
                self.assertTrue(report.matrix_conformance(tb, spot_points)["full"])
                rated.add(bool(tb.rates_mbps))
                self.assertEqual(len(spot_points), 45 * len(tb.rates_mbps or (None,)))
        self.assertEqual(rated, {True, False})

    def _record(self) -> dict:
        tb = load_testbench(
            self,
            {"netlist": "frag.spice", "measure": {"vout": "v(out)"}, "analyses": ["op"]},
        )
        point = make_point()
        ok = PointResult(point=point, status="ok", measurements={"vout": 1.0})
        record = report.build_record(
            tb=tb,
            points=[point],
            results=[ok],
            env=report.environment(
                fake_pdk(),
                "ngspice-47",
                SIM_DIR,
                {"commit": "861c7a8", "short": "861c7a8", "branch": "main", "dirty": False},
            ),
            record_id="20260731-112754-861c7a8",
            started_utc="2026-07-31T11:27:54+00:00",
            wall_seconds=1.0,
        )
        record["stored_evidence"] = {"manifest": "m", "entries": []}
        return record

    def test_a_plain_record_renders_exactly_as_before(self):
        text = report.render_record(self._record(), "exp")
        self.assertNotIn("## Campaign", text)
        self.assertIn("Written by `sim/run_corners.py`.", text)

    def test_a_campaign_record_renders_its_job_and_its_writer(self):
        record = self._record()
        record["campaign"] = {
            "envelope": {
                "job": "rs-g-s00",
                "group": "rs-g",
                "shard": "s00",
                "image_profile": "sim",
                "image_id": IMAGE_ID,
                "image_pin_digest": None,
                "instance_type": "m6i.4xlarge",
                "capacity": "spot",
                "script": spot_campaign.ENTRY_POINT,
                "args": ["run", "exp"],
                "commit": "861c7a8",
                "source_sha256": TARBALL_SHA,
                "exit_code": 0,
                "wall_seconds": 42,
                "campaign": {"grid_wall_seconds": 9.5, "workers": 8},
                "retry_count": None,
            },
            "envelope_rel": "sim/exp/records/20260731-112754-861c7a8.job.json",
        }
        record["written_by"] = "sim/run_spot_campaign.py record"
        text = report.render_record(record, "exp")
        self.assertIn("## Campaign", text)
        self.assertIn("- Job: `rs-g-s00` (group `rs-g`, shard `s00`)", text)
        self.assertIn("image `ami-0123456789abcdef0`\n", text)
        self.assertIn("(grid 9.5 s on 8 worker(s)); retries unknown", text)
        self.assertLess(text.index("## Campaign"), text.index("\n---\n"))
        self.assertIn("Written by `sim/run_spot_campaign.py record`.", text)


class ConsoleSummaryParityTests(CampaignCase):
    HEADER = f"  {'measurement':<16}{'min':>16}{'max':>16}{'mean':>16}{'spread %':>12}"

    def setUp(self):
        super().setUp()
        self._swap(
            cli_mod,
            REPO_ROOT=self.root,
            SIM_DIR=self.root / "sim",
            WORK_DIR=self.root / "sim" / ".work",
            find_pdk=self._fake_find_pdk,
        )

    def _fake_short_grid(self, *args, **kwargs):
        return self._fake_run_grid(*args, **kwargs)[:-1]

    def _capture(self, main_fn, argv, env=None) -> tuple[int, str, str]:
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            code, stdout = run_cli(main_fn, argv, env)
        return code, stdout, stderr.getvalue()

    def _run_corner_cli(self, *extra: str) -> tuple[int, str, str]:
        return self._capture(cli_mod.main, [EXPERIMENT, "--no-write", *extra])

    def _run_spot(self, *extra: str) -> tuple[int, str, str]:
        return self._capture(
            spot_campaign.main, ["run", EXPERIMENT, *extra], self.runner_env()
        )

    def _run_record(self, collected: Path, *extra: str) -> tuple[int, str, str]:
        return self._capture(
            spot_campaign.main,
            [
                "record",
                EXPERIMENT,
                "--collected",
                str(collected),
                "--stage",
                str(self.stage),
                *extra,
            ],
        )

    def _summary_block(self, stdout: str) -> tuple[str, list[str]]:
        lines = stdout.splitlines()
        indices = [i for i, line in enumerate(lines) if line.startswith("summary (")]
        self.assertEqual(len(indices), 1, stdout)
        start = indices[0]
        body: list[str] = []
        for line in lines[start + 1 :]:
            if line == "" or line.startswith("results   :"):
                break
            body.append(line)
        return lines[start], body

    def _progress_rows(self, stdout: str) -> list[str]:
        return [line for line in stdout.splitlines() if line.startswith("[")]

    def _run_spot_recording_writes(self) -> tuple[int, str, list[str]]:
        """``_run_spot`` against a stdout that records every ``write`` call.

        ``run_cli`` redirects to a plain ``StringIO``, which hides the write
        boundary the Spot callback depends on.
        """
        writes: list[str] = []

        class _Recorder(io.StringIO):
            def write(self, text: str) -> int:
                writes.append(text)
                return super().write(text)

        out = _Recorder()
        with patch.dict(os.environ, self.runner_env()), contextlib.redirect_stdout(out):
            with contextlib.redirect_stderr(io.StringIO()):
                code = spot_campaign.main(["run", EXPERIMENT])
        return code, out.getvalue(), writes

    def test_corner_and_spot_exit_codes(self):
        for module in (cli_mod, spot_campaign):
            with self.subTest(module=module.__name__):
                self.assertEqual(module.EXIT_OK, 0)
                self.assertEqual(module.EXIT_CHECK_FAILED, 1)
                self.assertEqual(module.EXIT_SIM_ERROR, 2)
                self.assertEqual(module.EXIT_ENVIRONMENT, 3)

    def test_passing_grid_matches_across_cli_quiet_spot_run_and_record(self):
        expected_rows = [f"  {'vout':<16}{'1':>16}{'1':>16}{'1':>16}{'0':>12}"]
        with patch.object(
            report, "console_summary_lines", wraps=report.console_summary_lines
        ) as spy:
            cli_code, cli_out, cli_err = self._run_corner_cli()
            quiet_code, quiet_out, quiet_err = self._run_corner_cli("--quiet")
            run_code, run_out, run_err = self._run_spot()
            rec_code, rec_out, rec_err = self._run_record(self.collected(0))

        self.assertEqual(spy.call_count, 4)
        self.assertEqual(cli_code, cli_mod.EXIT_OK, cli_out + cli_err)
        self.assertEqual(quiet_code, cli_mod.EXIT_OK, quiet_out + quiet_err)
        self.assertEqual(run_code, spot_campaign.EXIT_OK, run_out + run_err)
        self.assertEqual(rec_code, spot_campaign.EXIT_OK, rec_out + rec_err)
        self.assertEqual(cli_err, "")
        self.assertEqual(quiet_err, "")
        self.assertEqual(run_err, "")
        self.assertEqual(rec_err, "")

        cli_heading, cli_body = self._summary_block(cli_out)
        quiet_heading, quiet_body = self._summary_block(quiet_out)
        run_heading, run_body = self._summary_block(run_out)
        rec_heading, rec_body = self._summary_block(rec_out)

        timed = re.compile(r"^summary \(45/45 points ok, \d+\.\ds\):$")
        self.assertRegex(cli_heading, timed)
        self.assertRegex(quiet_heading, timed)
        self.assertRegex(run_heading, timed)
        self.assertEqual(rec_heading, "summary (45/45 points ok):")

        self.assertEqual(cli_body, [self.HEADER, *expected_rows])
        self.assertEqual(quiet_body, cli_body)
        self.assertEqual(run_body, cli_body)
        self.assertEqual(rec_body, expected_rows)

        self.assertIn("[  1/45]", cli_out)
        self.assertNotIn("[  1/45]", quiet_out)
        self.assertIn("evidence  : not recorded (--no-write)", quiet_out)
        self.assertIn("status    : PASS", quiet_out)
        self.assertIn(f"results   : {self.root / OUT_REL / spot_campaign.RESULTS_NAME}", run_out)
        self.assertIn("status    : PASS", rec_out)

    def test_failures_and_undefined_spread_match_across_cli_quiet_spot_run_and_record(self):
        self._set_manifest(
            {
                **MANIFEST,
                "measure": {"vout": "v(out)", "vdiff": "v(diff)"},
                "checks": {
                    "vout": {"min": 0.5, "max": 2.0, "max_spread_pct": 10.0},
                    "vdiff": {"min_spread_pct": 5.0},
                },
            }
        )

        def measurements(corner_id: str, _tb) -> dict[str, float]:
            if corner_id == GRID[0]:
                return {"vout": 2.5, "vdiff": -1.0}
            if corner_id == GRID[1]:
                return {"vout": 0.25, "vdiff": 1.0}
            if corner_id == GRID[2]:
                return {"vout": 0.25, "vdiff": 0.0}
            return {"vout": 1.0, "vdiff": 0.0}

        self.measurements_for = measurements
        expected_rows = [
            f"  {'vout':<16}{'0.25':>16}{'2.5':>16}{'1':>16}{'225':>12}",
            f"  {'vdiff':<16}{'-1':>16}{'1':>16}{'0':>16}{'n/a':>12}",
            f"  CHECK FAIL vout max=2 got 2.5 at {GRID[0]}",
            f"  CHECK FAIL vout min=0.5 got 0.25 at {GRID[1]}",
            f"  CHECK FAIL vout min=0.5 got 0.25 at {GRID[2]}",
            "  CHECK FAIL vout max_spread_pct=10 got 225 at grid",
            "  CHECK FAIL vdiff min_spread_pct=5 got n/a at grid",
        ]

        with patch.object(
            report, "console_summary_lines", wraps=report.console_summary_lines
        ) as spy:
            cli_code, cli_out, cli_err = self._run_corner_cli()
            quiet_code, quiet_out, quiet_err = self._run_corner_cli("--quiet")
            run_code, run_out, run_err = self._run_spot()
            rec_code, rec_out, rec_err = self._run_record(self.collected(1))

        self.assertEqual(spy.call_count, 4)
        self.assertEqual(cli_code, cli_mod.EXIT_CHECK_FAILED)
        self.assertEqual(quiet_code, cli_mod.EXIT_CHECK_FAILED)
        self.assertEqual(run_code, spot_campaign.EXIT_CHECK_FAILED)
        self.assertEqual(rec_code, spot_campaign.EXIT_CHECK_FAILED)
        self.assertEqual((cli_err, quiet_err, run_err, rec_err), ("", "", "", ""))

        _, cli_body = self._summary_block(cli_out)
        _, quiet_body = self._summary_block(quiet_out)
        _, run_body = self._summary_block(run_out)
        rec_heading, rec_body = self._summary_block(rec_out)

        self.assertEqual(rec_heading, "summary (45/45 points ok):")
        self.assertEqual(cli_body, [self.HEADER, *expected_rows])
        self.assertEqual(quiet_body, cli_body)
        self.assertEqual(run_body, cli_body)
        self.assertEqual(rec_body, expected_rows)
        self.assertIn("status    : FAIL", cli_out)
        self.assertIn("status    : FAIL", rec_out)

    def test_cli_spot_run_and_record_decide_their_verdict_through_one_evaluator(self):
        """``report.evaluate_results`` is the one verdict: the corner CLI, the
        Spot ``run`` and the Spot ``record`` each ask it once, for the whole
        requested grid, and agree on what it says."""
        with patch.object(
            report, "evaluate_results", wraps=report.evaluate_results
        ) as spy:
            cli_code, cli_out, cli_err = self._run_corner_cli()
            run_code, run_out, run_err = self._run_spot()
            rec_code, rec_out, rec_err = self._run_record(self.collected(0))

        self.assertEqual(cli_code, cli_mod.EXIT_OK, cli_out + cli_err)
        self.assertEqual(run_code, spot_campaign.EXIT_OK, run_out + run_err)
        self.assertEqual(rec_code, spot_campaign.EXIT_OK, rec_out + rec_err)
        self.assertEqual((cli_err, run_err, rec_err), ("", "", ""))
        self.assertIn("status    : PASS", cli_out)
        self.assertIn("status    : PASS", rec_out)
        self.assertEqual(spy.call_count, 3)
        cli, spot_run, record = spy.call_args_list
        self.assertNotIn("expected_points", cli.kwargs)
        self.assertEqual(spot_run.kwargs["expected_points"], len(GRID))
        self.assertNotIn("expected_points", record.kwargs)

    def _run_cli_counting_report_calls(self, *argv: str):
        """The corner CLI on ``argv``, with the ``report`` calls a run may make
        once its grid is back counted: ``evaluate_results``, ``environment``
        and ``build_record``."""
        with (
            patch.object(report, "evaluate_results", wraps=report.evaluate_results) as verdict,
            patch.object(report, "environment", wraps=report.environment) as environment,
            patch.object(report, "build_record", wraps=report.build_record) as build_record,
        ):
            code, out, err = self._capture(cli_mod.main, [EXPERIMENT, *argv])
        return code, out, err, verdict, environment, build_record

    @contextlib.contextmanager
    def _trace_scan_and_grid(self):
        """Count the working-tree scans a run takes and note, in ``order``,
        whether it took one before the grid ran. Both call through."""
        order: list[str] = []
        real_scan, real_grid = report.working_tree_dirty, runner.run_grid

        def traced(name, real):
            def call(*args, **kwargs):
                order.append(name)
                return real(*args, **kwargs)

            return call

        with (
            patch.object(
                report, "working_tree_dirty", side_effect=traced("scan", real_scan)
            ) as scan,
            patch.object(runner, "run_grid", side_effect=traced("grid", real_grid)),
        ):
            yield scan, order

    def test_no_write_run_decides_through_the_evaluator_without_building_a_record(self):
        """A ``--no-write`` run reaches its verdict through
        ``report.evaluate_results`` alone -- once, for the results the grid
        returned. The commit identity alone names its record id and work
        directory, so it skips the environment probe, working tree scan and
        record construction. Its summary, trailing lines and exit
        code are those of a record-writing run."""
        complete = len(GRID)
        passing = [self.HEADER, f"  {'vout':<16}{'1':>16}{'1':>16}{'1':>16}{'0':>12}"]

        def debug_run(name, **overrides):
            return {
                "name": name,
                "argv": [],
                "code": cli_mod.EXIT_OK,
                "returned": complete,
                "n_ok": complete,
                "rows": complete,
                "status": "PASS",
                "body": passing,
                **overrides,
            }

        cases = [
            debug_run("verbose"),
            debug_run("quiet", argv=["--quiet"], rows=0),
            debug_run(
                "failed check",
                out_of_spec={GRID[1]},
                code=cli_mod.EXIT_CHECK_FAILED,
                status="FAIL",
                body=[
                    self.HEADER,
                    f"  {'vout':<16}{'1':>16}{'3':>16}{'1.04444':>16}{'191.489':>12}",
                    f"  CHECK FAIL vout max=2 got 3 at {GRID[1]}",
                ],
            ),
            debug_run(
                "simulation error",
                fail_points={GRID[3]},
                code=cli_mod.EXIT_SIM_ERROR,
                n_ok=complete - 1,
                status="ERROR",
            ),
            debug_run(
                "short result list", short_grid=True, returned=complete - 1, n_ok=complete - 1
            ),
        ]
        for expected in cases:
            with self.subTest(case=expected["name"]):
                self.out_of_spec = expected.get("out_of_spec", set())
                self.fail_points = expected.get("fail_points", set())
                runner_patch = (
                    patch.object(runner, "run_grid", self._fake_short_grid)
                    if expected.get("short_grid")
                    else contextlib.nullcontext()
                )
                with runner_patch, self._trace_scan_and_grid() as (scan, order):
                    code, out, err, verdict, environment, build_record = (
                        self._run_cli_counting_report_calls("--no-write", *expected["argv"])
                    )
                self.assertEqual(code, expected["code"], out + err)
                self.assertEqual(err, "")
                self.assertEqual((environment.call_count, build_record.call_count), (0, 0))
                self.assertEqual((scan.call_count, order), (0, ["grid"]))
                self.assertEqual(verdict.call_count, 1)
                self.assertNotIn("expected_points", verdict.call_args.kwargs)
                self.assertEqual(verdict.call_args.args[0].experiment, EXPERIMENT)
                self.assertEqual(
                    [r.point.corner_id for r in verdict.call_args.args[1]],
                    GRID[: expected["returned"]],
                )
                heading, body = self._summary_block(out)
                self.assertRegex(
                    heading, rf"^summary \({expected['n_ok']}/{complete} points ok, \d+\.\ds\):$"
                )
                self.assertEqual(body, expected["body"])
                self.assertEqual(len(self._progress_rows(out)), expected["rows"])
                self.assertIn("evidence  : not recorded (--no-write)", out)
                workdir = next(line for line in out.splitlines() if line.startswith("work dir  : "))
                self.assertRegex(
                    workdir,
                    rf"^work dir  : {re.escape(str(self.root / 'sim' / '.work' / EXPERIMENT))}"
                    rf"/\d{{8}}-\d{{6}}-{self.head[:7]}$",
                )
                self.assertIn(f"status    : {expected['status']}", out)
                for kind in ("records", "netlist-snapshots", "corners"):
                    self.assertFalse((self.root / "sim" / EXPERIMENT / kind).exists(), kind)
                self.assertFalse((self.root / "manifests").exists())

    def test_recording_run_builds_the_record_with_its_environment_and_every_point(self):
        """Without ``--no-write`` the run still assembles the evidence record:
        ``report.environment`` is sampled once, from the PDK, the ngspice
        version and the git provenance taken before the grid ran -- the
        working tree is scanned once, before any worker starts -- and
        ``report.build_record`` is called once with it and reaches the same
        evaluator. The record on disk carries that environment and one result
        row per point, and its console summary is a ``--no-write`` run's."""
        provenance = report.git_provenance(self.root)
        with self._trace_scan_and_grid() as (scan, order):
            code, out, err, verdict, environment, build_record = self._run_cli_counting_report_calls()
        self.assertEqual(code, cli_mod.EXIT_OK, out + err)
        self.assertEqual(err, "")
        self.assertEqual((scan.call_count, order), (1, ["scan", "grid"]))
        self.assertEqual(
            (environment.call_count, build_record.call_count, verdict.call_count), (1, 1, 1)
        )
        self.assertNotIn("expected_points", verdict.call_args.kwargs)

        pdk, ngspice, repo_root, git = environment.call_args.args
        self.assertEqual(pdk.path, self.root / "fake-pdk")
        self.assertEqual((ngspice, repo_root), ("ngspice-47-test", self.root))
        self.assertEqual(git, provenance)
        built = build_record.call_args.kwargs
        self.assertEqual(built["env"], report.environment(pdk, ngspice, repo_root, provenance))
        self.assertEqual([r.point.corner_id for r in built["results"]], GRID)
        self.assertEqual([p.corner_id for p in built["points"]], GRID)
        self.assertEqual(built["backend"], "local")

        lines = out.splitlines()
        record_id = next(line for line in lines if line.startswith("record id : "))
        record_id = record_id.split("record id : ", 1)[1]
        self.assertEqual(built["record_id"], record_id)
        record_path = next(line for line in lines if line.startswith("record    : "))
        record_path = Path(record_path.split("record    : ", 1)[1])
        self.assertEqual(
            record_path, self.root / "sim" / EXPERIMENT / "records" / f"{record_id}.md"
        )
        text = record_path.read_text()
        user = report.runtime_metadata()["user"]
        self.assertRegex(
            text,
            rf"(?m)^- \*\*Timestamp / author\*\*: [^,\n]+, {re.escape(user)}$",
        )
        for line in (
            "## Environment",
            f"- PDK: {pdk.variant} @ open_pdks `unknown` ({self.root / 'fake-pdk'}, "
            "found via test fixture)",
            "- ngspice: ngspice-47-test",
            f"- Harness: sim/harness {HARNESS_VERSION}, python {sys.version.split()[0]}",
            f"- git: `{provenance['commit']}` on `{provenance['branch']}`"
            f" ({'dirty' if provenance['dirty'] else 'clean'})",
        ):
            self.assertIn(line, text)
        header = "  | corner-id | vout | pass/fail |\n  |---|---|---|\n"
        rows = text.split(header, 1)[1].split("\n\n", 1)[0].splitlines()
        self.assertEqual(rows, [f"  | `{cid}` | 1 | PASS |" for cid in GRID])
        self.assertIn("  - **Overall: PASS**", text)
        manifest = self.root / "manifests" / "artifacts" / f"{EXPERIMENT}-{record_id}.manifest.json"
        self.assertTrue(manifest.is_file(), manifest)

        _, body = self._summary_block(out)
        _, debug_body = self._summary_block(self._run_corner_cli()[1])
        self.assertEqual(body, debug_body)
        self.assertNotIn("not recorded", out)
        self.assertIn(f"record    : {record_path}", out)
        self.assertIn("status    : PASS", out)

    def test_missing_data_matches_across_cli_quiet_and_spot_run(self):
        self._set_manifest(
            {
                **MANIFEST,
                "measure": {"vout": "v(out)", "vmissing": "v(missing)"},
                "checks": {
                    "vout": {"min": 0, "max": 2},
                    "vmissing": {"max_spread_pct": 10.0},
                },
            }
        )

        with self.subTest(case="all_points_failed"):
            self.fail_points = set(GRID)
            cli_code, cli_out, cli_err = self._run_corner_cli()
            quiet_code, quiet_out, quiet_err = self._run_corner_cli("--quiet")
            run_code, run_out, run_err = self._run_spot(
                "--out", "sim/.work/spot-campaign/all-failed"
            )
            expected = [
                self.HEADER,
                f"  {'vout':<16}{'no data':>16}",
                f"  {'vmissing':<16}{'no data':>16}",
                "  CHECK FAIL vmissing max_spread_pct=10 got n/a at grid",
            ]
            self.assertEqual(cli_code, cli_mod.EXIT_SIM_ERROR)
            self.assertEqual(quiet_code, cli_mod.EXIT_SIM_ERROR)
            self.assertEqual(run_code, spot_campaign.EXIT_SIM_ERROR)
            self.assertEqual((cli_err, quiet_err, run_err), ("", "", ""))
            cli_heading, cli_body = self._summary_block(cli_out)
            _, quiet_body = self._summary_block(quiet_out)
            run_heading, run_body = self._summary_block(run_out)
            timed = re.compile(r"^summary \(0/45 points ok, \d+\.\ds\):$")
            self.assertRegex(cli_heading, timed)
            self.assertRegex(run_heading, timed)
            self.assertEqual(cli_body, expected)
            self.assertEqual(quiet_body, expected)
            self.assertEqual(run_body, expected)

        with self.subTest(case="missing_one_measurement_on_ok_points"):
            self.fail_points = set()
            self.measurements_for = lambda _cid, _tb: {"vout": 1.0}
            cli_code, cli_out, cli_err = self._run_corner_cli()
            quiet_code, quiet_out, quiet_err = self._run_corner_cli("--quiet")
            run_code, run_out, run_err = self._run_spot(
                "--out", "sim/.work/spot-campaign/one-missing"
            )
            expected = [
                self.HEADER,
                f"  {'vout':<16}{'1':>16}{'1':>16}{'1':>16}{'0':>12}",
                f"  {'vmissing':<16}{'no data':>16}",
                "  CHECK FAIL vmissing max_spread_pct=10 got n/a at grid",
            ]
            self.assertEqual(cli_code, cli_mod.EXIT_CHECK_FAILED)
            self.assertEqual(quiet_code, cli_mod.EXIT_CHECK_FAILED)
            self.assertEqual(run_code, spot_campaign.EXIT_CHECK_FAILED)
            self.assertEqual((cli_err, quiet_err, run_err), ("", "", ""))
            _, cli_body = self._summary_block(cli_out)
            _, quiet_body = self._summary_block(quiet_out)
            _, run_body = self._summary_block(run_out)
            self.assertEqual(cli_body, expected)
            self.assertEqual(quiet_body, expected)
            self.assertEqual(run_body, expected)

    def test_spot_run_preserves_missing_and_empty_log_warnings_on_stderr(self):
        expected_table = [
            self.HEADER,
            f"  {'vout':<16}{'1':>16}{'1':>16}{'1':>16}{'0':>12}",
        ]
        with self.subTest(case="missing_log"):
            self.skip_logs = {GRID[0]}
            self.empty_logs = set()
            code, stdout, stderr = self._run_spot(
                "--out", "sim/.work/spot-campaign/missing-log"
            )
            self.assertEqual(code, spot_campaign.EXIT_SIM_ERROR)
            self.assertIn(f"  MISSING LOGS: ['{GRID[0]}.log']", stderr)
            self.assertNotIn("MISSING LOGS", stdout)
            _, body = self._summary_block(stdout)
            self.assertEqual(body, expected_table)
            self.assertIn("results   :", stdout)

        with self.subTest(case="empty_log"):
            self.skip_logs = set()
            self.empty_logs = {GRID[-1]}
            code, stdout, stderr = self._run_spot(
                "--out", "sim/.work/spot-campaign/empty-log"
            )
            self.assertEqual(code, spot_campaign.EXIT_SIM_ERROR)
            self.assertIn(
                f"  EMPTY LOGS (the store holds non-empty objects): ['{GRID[-1]}.log']",
                stderr,
            )
            self.assertNotIn("EMPTY LOGS", stdout)
            _, body = self._summary_block(stdout)
            self.assertEqual(body, expected_table)
            self.assertIn("results   :", stdout)

    def test_spot_run_rejects_an_extra_log_even_when_no_logs_are_missing(self):
        def grid_with_extra_log(*args, **kwargs):
            (kwargs["log_dir"] / "unexpected.log").write_text("extra\n")
            return self._fake_run_grid(*args, **kwargs)

        self._swap(runner, run_grid=grid_with_extra_log)
        code, stdout, stderr = self._run_spot()
        self.assertEqual(code, spot_campaign.EXIT_SIM_ERROR, stdout + stderr)
        self.assertEqual(stderr.strip(), "MISSING LOGS: []")

    def test_spot_run_log_problems_outrank_a_failed_check(self):
        """The wrapper's missing/empty log checks keep their exit precedence
        over the measurement verdict: a failed check never turns a run with a
        bad log into exit 1."""
        self.skip_logs = {GRID[0]}
        self.out_of_spec = {GRID[1]}
        code, stdout, stderr = self._run_spot(
            "--out", "sim/.work/spot-campaign/missing-log-failed-check"
        )
        self.assertEqual(code, spot_campaign.EXIT_SIM_ERROR, stdout + stderr)
        self.assertIn(f"  MISSING LOGS: ['{GRID[0]}.log']", stderr)
        _, body = self._summary_block(stdout)
        self.assertIn(f"  CHECK FAIL vout max=2 got 3 at {GRID[1]}", body)

    def test_spot_run_is_judged_against_the_requested_grid(self):
        """The ``run`` verdict counts the requested grid, not the results the
        runner happened to return: with every log present and non-empty, a
        short result list alone makes the exit a simulation error."""

        self._swap(runner, run_grid=self._fake_short_grid)
        out = "sim/.work/spot-campaign/short-grid"
        code, stdout, stderr = self._run_spot("--out", out)
        self.assertEqual(code, spot_campaign.EXIT_SIM_ERROR, stdout + stderr)
        self.assertEqual(stderr, "")
        run_heading, _ = self._summary_block(stdout)
        self.assertRegex(run_heading, r"^summary \(44/45 points ok, \d+\.\ds\):$")
        payload = json.loads((self.root / out / spot_campaign.RESULTS_NAME).read_text())
        self.assertEqual(len(payload["results"]), len(GRID) - 1)

    def test_progress_rows_match_across_cli_and_spot_run_and_quiet_cli_is_silent(self):
        self._set_manifest(
            {
                **MANIFEST,
                "measure": {"vout": "v(out)", "vdiff": "v(diff)"},
                "checks": {"vout": {"min": 0, "max": 2}, "vdiff": {"min": 0, "max": 2}},
            }
        )
        self.fail_points = {GRID[3]}
        self.measurements_for = lambda _cid, _tb: {"vdiff": 0.5, "vout": 1.0}

        def row(index: int) -> str:
            cid = GRID[index - 1]
            flag, detail = (
                ("FAIL", "Error: fixture failure")
                if cid in self.fail_points
                else ("ok  ", "vout=1  vdiff=0.5")
            )
            return f"[{index:>3}/{len(GRID)}] {flag} {cid:<32} {detail}"

        expected_rows = [row(index) for index in range(1, len(GRID) + 1)]

        with patch.object(
            report, "console_progress_row", wraps=report.console_progress_row
        ) as spy:
            cli_code, cli_out, cli_err = self._run_corner_cli()
            self.assertEqual(spy.call_count, len(GRID))
            quiet_code, quiet_out, quiet_err = self._run_corner_cli("--quiet")
            self.assertEqual(spy.call_count, len(GRID))
            run_code, run_out, run_err = self._run_spot()
        self.assertEqual(spy.call_count, 2 * len(GRID))

        self.assertEqual(cli_code, cli_mod.EXIT_SIM_ERROR, cli_out + cli_err)
        self.assertEqual(quiet_code, cli_mod.EXIT_SIM_ERROR, quiet_out + quiet_err)
        self.assertEqual(run_code, spot_campaign.EXIT_SIM_ERROR, run_out + run_err)
        self.assertEqual((cli_err, quiet_err, run_err), ("", "", ""))

        self.assertEqual(self._progress_rows(cli_out), expected_rows)
        self.assertEqual(self._progress_rows(run_out), expected_rows)
        self.assertEqual(self._progress_rows(quiet_out), [])

    def test_spot_run_writes_each_progress_row_once_with_its_newline(self):
        self.fail_points = {GRID[3]}
        code, stdout, writes = self._run_spot_recording_writes()
        self.assertEqual(code, spot_campaign.EXIT_SIM_ERROR, stdout)
        rows = self._progress_rows(stdout)
        self.assertEqual(len(rows), len(GRID))
        self.assertEqual([w for w in writes if "[" in w], [row + "\n" for row in rows])

    def _around_grid_block(self, stdout: str) -> tuple[str, list[str], str]:
        """The startup grid rows with the line before and the line after them."""
        lines = stdout.splitlines()
        starts = [i for i, line in enumerate(lines) if line.startswith("corners   :")]
        self.assertEqual(len(starts), 1, stdout)
        first = starts[0]
        last = next(i for i in range(first, len(lines)) if lines[i].startswith("points    :"))
        return lines[first - 1], lines[first : last + 1], lines[last + 1]

    def test_startup_grid_block_comes_from_one_formatter_in_cli_and_spot_run(self):
        with patch.object(
            report, "console_grid_lines", wraps=report.console_grid_lines
        ) as spy:
            cli_code, cli_out, cli_err = self._run_corner_cli("-j", "2")
            quiet_code, quiet_out, quiet_err = self._run_corner_cli("--quiet")
            run_code, run_out, run_err = self._run_spot("-j", "3")

        self.assertEqual(spy.call_count, 2)
        self.assertEqual(cli_code, cli_mod.EXIT_OK, cli_out + cli_err)
        self.assertEqual(quiet_code, cli_mod.EXIT_OK, quiet_out + quiet_err)
        self.assertEqual(run_code, spot_campaign.EXIT_OK, run_out + run_err)
        self.assertEqual((cli_err, quiet_err, run_err), ("", "", ""))

        # Each command hands the formatter the grid it runs and its own worker count.
        mandated = spot_campaign.default_grid(spot_campaign.load_experiment(EXPERIMENT))
        cli_call, run_call = spy.call_args_list
        for call, jobs in ((cli_call, 2), (run_call, 3)):
            self.assertIsInstance(call.args[0], corners_mod.ResolvedGrid)
            self.assertEqual(list(call.args[0].points), mandated)
            self.assertEqual(call.args[1:], (jobs,))
        self.assertEqual(cli_call.kwargs, {})
        self.assertEqual(run_call.kwargs, {"sort_corners_and_supplies": True})

        shared = [
            "temps (C) : -40, 27, 125",
            "supply (V): 2.97, 3.3, 3.63 (nominal 3.3 +/-10%)",
        ]
        cli_before, cli_block, cli_after = self._around_grid_block(cli_out)
        run_before, run_block, run_after = self._around_grid_block(run_out)
        self.assertEqual(
            cli_block, ["corners   : tt, ff, ss, fs, sf", *shared, "points    : 45  (jobs=2)"]
        )
        self.assertEqual(
            run_block, ["corners   : ff, fs, sf, ss, tt", *shared, "points    : 45  (jobs=3)"]
        )
        self.assertNotIn("corners   :", quiet_out)

        # Each command keeps its own provenance lines around the shared rows,
        # which open the run, ahead of the first progress row.
        self.assertEqual(cli_before, "ngspice   : ngspice-47-test")
        self.assertEqual(run_before, "ngspice   : ngspice-47-test")
        self.assertTrue(cli_after.startswith("record id : "), cli_after)
        self.assertRegex(
            run_after, r"^source    : commit [0-9a-f]{40}; tarball sha256 [0-9a-f]{64}$"
        )
        self.assertLess(cli_out.index("points    :"), cli_out.index("[  1/45]"))
        self.assertLess(run_out.index("points    :"), run_out.index("[  1/45]"))

    def test_startup_grid_block_keeps_each_commands_corner_order_and_the_rate_row(self):
        self._set_manifest(
            {
                **TRANSIENT_MANIFEST,
                "corners": ["ss", "sf", "tt", "fs", "ff"],
                "temperatures_c": [27, -40, 125],
            }
        )
        cli_code, cli_out, cli_err = self._run_corner_cli("-j", "2")
        run_code, run_out, run_err = self._run_spot("-j", "4")

        self.assertEqual(cli_code, cli_mod.EXIT_OK, cli_out + cli_err)
        self.assertEqual(run_code, spot_campaign.EXIT_OK, run_out + run_err)
        self.assertEqual((cli_err, run_err), ("", ""))
        shared = [
            "temps (C) : 27, -40, 125",
            "supply (V): 2.97, 3.3, 3.63 (nominal 3.3 +/-10%)",
            "rate (Mbps/lane): 742.5, 270",
        ]
        self.assertEqual(
            self._around_grid_block(cli_out)[1],
            ["corners   : ss, sf, tt, fs, ff", *shared, "points    : 90  (jobs=2)"],
        )
        self.assertEqual(
            self._around_grid_block(run_out)[1],
            ["corners   : ff, fs, sf, ss, tt", *shared, "points    : 90  (jobs=4)"],
        )


if __name__ == "__main__":
    unittest.main()
