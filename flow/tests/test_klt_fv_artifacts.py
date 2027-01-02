#!/usr/bin/env python3
"""Tests that each encoder verification leg keeps its own run artifacts
(issue #2245).

Stdlib ``unittest``, no PDK, no real ``klt`` -- run by
``python3 -m unittest discover -s flow/tests`` locally and by CI's PDK-free
``test`` job.

Each envelope names its results XML and logs by SHA-256. Both legs used to
write them at one path, so the SDF leg replaced the files the zero-delay
envelope cites. A stub ``klt`` reads the request from stdin, writes one
artifact under ``--outdir`` and reports its path relative to ``--base-dir``.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from flow import klt_fv_tmds_encoder as fv  # noqa: E402

STUB_KLT = f"""\
#!{sys.executable}
import argparse, hashlib, json, sys
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("verb", choices=["functional-verification"])
parser.add_argument("request", choices=["-"])
parser.add_argument("--base-dir", type=Path, required=True)
parser.add_argument("--outdir", type=Path, required=True)
parser.add_argument("--format", choices=["json"], required=True)
args = parser.parse_args()
request = json.load(sys.stdin)
args.outdir.mkdir(parents=True, exist_ok=True)
results = args.outdir / "results_icarus.xml"
results.write_text(json.dumps(request))
relative = results.relative_to(args.base_dir)
digest = hashlib.sha256(results.read_bytes()).hexdigest()
print(json.dumps({{
    "status": "pass", "passed_count": 1, "test_count": 1, "request": request,
    "environment": {{"results_xml": {{"path": str(relative), "sha256": digest}}}},
}}))
"""


class SeparateArtifactsTest(unittest.TestCase):
    def test_both_envelopes_match_their_artifacts_after_both_legs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            klt = root / "klt"
            klt.write_text(STUB_KLT)
            klt.chmod(0o755)
            build, out = root / "build", root / "out"
            out.mkdir()
            requests = {
                "zero_delay": fv._request([root / "rtl.v"]),
                "sdf": fv._request([root / "pnr.v"], root / "typ.sdf"),
            }
            with (
                mock.patch.object(fv, "REPO_ROOT", root),
                mock.patch.object(fv, "BUILD_DIR", build),
                mock.patch.object(fv, "FLOW_DIR", out),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                for name, request in requests.items():
                    self.assertEqual(fv.run(str(klt), name, request, dict(os.environ)), 0)

            for name, request in requests.items():
                with self.subTest(leg=name):
                    envelope = json.loads((out / f"klt_fv_{name}.json").read_text())
                    self.assertEqual(envelope["request"], request)
                    cited = envelope["environment"]["results_xml"]
                    actual = hashlib.sha256((root / cited["path"]).read_bytes()).hexdigest()
                    self.assertEqual(actual, cited["sha256"])
            self.assertEqual(list(build.rglob("*.request.json")), [])


if __name__ == "__main__":
    unittest.main()
