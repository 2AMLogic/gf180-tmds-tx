"""Harness unit tests -- no PDK, no ngspice required.

    python3 -m unittest discover -s sim/tests -v

Covers this repo's adaptation of the ported `2AMLogic/gf180-bandgap` harness
(issue #8): the bit-rate axis (`sim/harness/corners.py`), the paired
`rates_mbps`/`transient` manifest validation (`sim/harness/testbench.py`),
the extended corner-id grammar and the Operating point / Transient settings
cross-check (`sim/harness/evidence_lint.py`), and the rate-aware matrix
conformance check (`sim/harness/report.py`). Not a re-port of
gf180-bandgap's full ~2000-line self-test suite -- scoped to what this repo
actually adapted, plus a smoke check that the un-adapted DC/op-point path
still behaves identically to the source harness.
"""

from __future__ import annotations

import ast
import contextlib
import dataclasses
import datetime as _dt
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import unittest
from pathlib import Path, PurePosixPath
from unittest import mock

SIM_DIR = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
for _dir in (SIM_DIR, TESTS_DIR):
    if str(_dir) not in sys.path:
        sys.path.insert(0, str(_dir))

from _harness_fixtures import (  # noqa: E402
    DEFAULT_TRAN_LINE,
    FROZEN_UTC,
    LEGACY_SOURCES,
    NAMED_SOURCES,
    SHORT_TRAN_LINE,
    both_options_lines,
    counted_byte_reads,
    counted_sources_reads,
    dut_testbench,
    fake_pdk,
    frozen_clock,
    init_git_repo,
    load_run_mc,
    load_testbench,
    make_point,
    make_temp_dir,
    metadata_pdk,
    options_testbench,
    per_rate_testbench,
)
from harness import batch as batch_mod  # noqa: E402
from harness import cli as cli_mod  # noqa: E402
from harness import corners as corners_mod  # noqa: E402
from harness import evidence_lint as lint_mod  # noqa: E402
from harness import evidence_store as evidence_store_mod  # noqa: E402
from harness import klt_envelope as envelope_mod  # noqa: E402
from harness import pdk as pdk_mod  # noqa: E402
from harness import report as report_mod  # noqa: E402
from harness import runner as runner_mod  # noqa: E402
from harness import testbench as tb_mod  # noqa: E402


@contextlib.contextmanager
def counted_preparations():
    """Count the control-command preparations ``runner`` makes inside the
    block: one per nonempty grid, one per standalone call (issue #656)."""
    with mock.patch.object(
        runner_mod, "_control_commands", wraps=runner_mod._control_commands
    ) as prepared:
        yield prepared


class CornerIdRateAxisTests(unittest.TestCase):
    def test_corner_id_without_rate_matches_unadapted_grammar(self):
        corner = corners_mod.CORNERS["tt"]
        point = corners_mod.PvtPoint(corner=corner, temp_c=27.0, vdd=3.3)
        self.assertEqual(point.corner_id, "tt_27c_3.30v")

    def test_corner_id_with_rate_appends_token(self):
        corner = corners_mod.CORNERS["tt"]
        point = corners_mod.PvtPoint(corner=corner, temp_c=27.0, vdd=3.3, rate_mbps=742.5)
        self.assertEqual(point.corner_id, "tt_27c_3.30v_742p5mbps")

    def test_corner_id_integer_rate_drops_trailing_zero(self):
        corner = corners_mod.CORNERS["tt"]
        point = corners_mod.PvtPoint(corner=corner, temp_c=-40.0, vdd=2.97, rate_mbps=270.0)
        self.assertEqual(point.corner_id, "tt_-40c_2.97v_270mbps")

    def test_shared_formatter_renders_the_rateless_id(self):
        for process, temp_c, vdd, expected in (
            ("tt", 27.0, 3.3, "tt_27c_3.30v"),
            ("ss", -40.0, 2.97, "ss_-40c_2.97v"),
            ("res_ff", 125.0, 3.63, "res_ff_125c_3.63v"),
            ("tt_mc001", 27.0, 3.3, "tt_mc001_27c_3.30v"),
        ):
            with self.subTest(expected=expected):
                self.assertEqual(
                    corners_mod.format_corner_id(process, temp_c, vdd), expected
                )

    def test_corner_id_takes_its_rateless_fields_from_the_shared_formatter(self):
        rateless = make_point("ss", -40.0, 2.97)
        rated = make_point("tt", 27.0, 3.3, rate_mbps=742.5)
        formatter = corners_mod.format_corner_id

        with mock.patch.object(
            corners_mod, "format_corner_id", wraps=formatter
        ) as formatted:
            ids = [rateless.corner_id, rated.corner_id]

        self.assertEqual(
            formatted.call_args_list,
            [mock.call("ss", -40.0, 2.97), mock.call("tt", 27.0, 3.3)],
        )
        self.assertEqual(ids, ["ss_-40c_2.97v", "tt_27c_3.30v_742p5mbps"])

    def test_corner_id_is_formatted_once_and_reused_per_point(self):
        rateless = make_point("tt", 27.0, 3.3)
        rated = make_point("tt", 27.0, 3.3, rate_mbps=742.5)
        formatter = corners_mod.PvtPoint.corner_id.func

        with mock.patch.object(
            corners_mod.PvtPoint.corner_id, "func", wraps=formatter
        ) as formatted:
            ids = {
                point: [point.corner_id for _ in range(3)]
                for point in (rateless, rated)
            }

        self.assertEqual(
            formatted.call_args_list, [mock.call(rateless), mock.call(rated)]
        )
        for point, expected in (
            (rateless, "tt_27c_3.30v"),
            (rated, "tt_27c_3.30v_742p5mbps"),
        ):
            with self.subTest(expected=expected):
                self.assertEqual(ids[point], [expected] * 3)
                self.assertTrue(all(value is ids[point][0] for value in ids[point]))

    def test_replace_after_reading_the_id_derives_the_replacements_own_id(self):
        point = make_point("tt", 27.0, 3.3)
        self.assertEqual(point.corner_id, "tt_27c_3.30v")

        rated = dataclasses.replace(point, rate_mbps=742.5)
        self.assertEqual(rated.corner_id, "tt_27c_3.30v_742p5mbps")
        retimed = dataclasses.replace(rated, rate_mbps=270.0)
        self.assertEqual(retimed.corner_id, "tt_27c_3.30v_270mbps")
        unrated = dataclasses.replace(retimed, rate_mbps=None)
        self.assertEqual(unrated.corner_id, "tt_27c_3.30v")

        self.assertEqual(point.corner_id, "tt_27c_3.30v")
        self.assertEqual(rated.corner_id, "tt_27c_3.30v_742p5mbps")

    def test_reading_the_id_leaves_equality_hash_and_the_dict_unchanged(self):
        rated = make_point("tt", 27.0, 3.3, rate_mbps=270.0)
        fresh_rated = make_point("tt", 27.0, 3.3, rate_mbps=270.0)
        rateless = make_point("ss", -40.0, 2.97)
        fresh_rateless = make_point("ss", -40.0, 2.97)
        self.assertEqual(rated.corner_id, "tt_27c_3.30v_270mbps")
        self.assertEqual(rateless.corner_id, "ss_-40c_2.97v")

        self.assertEqual(rated, fresh_rated)
        self.assertEqual(hash(rated), hash(fresh_rated))
        self.assertEqual(rateless, fresh_rateless)
        self.assertEqual(hash(rateless), hash(fresh_rateless))
        self.assertNotEqual(rated, rateless)
        self.assertEqual(
            {rated, fresh_rated, rateless, fresh_rateless}, {rated, rateless}
        )
        self.assertEqual(dataclasses.asdict(rated), dataclasses.asdict(fresh_rated))
        self.assertEqual(rated.as_dict(), fresh_rated.as_dict())
        self.assertEqual(rateless.as_dict(), fresh_rateless.as_dict())

        self.assertEqual(
            rated.as_dict(),
            {
                "corner": "tt",
                "corner_sections": [
                    "typical", "res_typical", "bjt_typical", "diode_typical",
                    "moscap_typical", "mimcap_typical",
                ],
                "temp_c": 27.0,
                "vdd": 3.3,
                "corner_id": "tt_27c_3.30v_270mbps",
                "rate_mbps": 270.0,
            },
        )
        self.assertEqual(
            rateless.as_dict(),
            {
                "corner": "ss",
                "corner_sections": list(corners_mod.CORNERS["ss"].sections),
                "temp_c": -40.0,
                "vdd": 2.97,
                "corner_id": "ss_-40c_2.97v",
            },
        )
        self.assertEqual(
            dataclasses.asdict(rated),
            {
                "corner": dataclasses.asdict(rated.corner),
                "temp_c": 27.0,
                "vdd": 3.3,
                "rate_mbps": 270.0,
            },
        )

    def test_build_grid_without_rates_matches_unadapted_point_count(self):
        corners = corners_mod.resolve_corners(["mos"])
        points = corners_mod.build_grid(corners, [27.0], [3.3])
        self.assertEqual(len(points), 5)
        self.assertTrue(all(p.rate_mbps is None for p in points))

    def test_build_grid_with_rates_cross_products(self):
        corners = corners_mod.resolve_corners(["mos"])
        points = corners_mod.build_grid(corners, [-40.0, 27.0, 125.0], [2.97, 3.3, 3.63], [742.5, 270.0])
        self.assertEqual(len(points), 5 * 3 * 3 * 2)
        rates = {p.rate_mbps for p in points}
        self.assertEqual(rates, {742.5, 270.0})

    def test_build_grid_rejects_empty_rates_list(self):
        corners = corners_mod.resolve_corners(["tt"])
        with self.assertRaises(ValueError):
            corners_mod.build_grid(corners, [27.0], [3.3], [])


class EvidenceLintCornerIdTests(unittest.TestCase):
    def test_parses_dc_corner_id(self):
        self.assertIsNone(lint_mod.parse_corner_id("tt_27c_3.30v"))
        self.assertIsNone(lint_mod.parse_corner_id("ss_-40c_2.97v"))
        self.assertIsNone(lint_mod.parse_corner_id("bjt_ff_125c_3.63v"))
        self.assertIsNone(lint_mod.parse_corner_id("res_typical_27c_nosupply"))

    def test_parses_rate_bearing_corner_id(self):
        self.assertIsNone(lint_mod.parse_corner_id("tt_27c_3.30v_742p5mbps"))
        self.assertIsNone(lint_mod.parse_corner_id("tt_27c_3.30v_270mbps"))
        self.assertIsNone(lint_mod.parse_corner_id("bjt_ff_-40c_2.97v_742p5mbps"))

    def test_rejects_malformed_rate_field(self):
        # "742p5" with no trailing "mbps" does not match _RATE_RE, so this
        # falls back to being parsed as a (malformed) <supply> field.
        reason = lint_mod.parse_corner_id("tt_27c_3.30v_742p5")
        self.assertIsNotNone(reason)

    def test_rejects_missing_temp_field(self):
        reason = lint_mod.parse_corner_id("tt_3.30v")
        self.assertIsNotNone(reason)

    def test_internal_parse_returns_the_rate_of_an_id_that_parses(self):
        self.assertEqual(
            lint_mod._parse_corner_id("tt_27c_3.30v_742p5mbps"), (None, "742p5mbps")
        )
        self.assertEqual(lint_mod._parse_corner_id("tt_27c_3.30v"), (None, None))

    def test_internal_parse_names_the_first_failing_field_and_lends_no_rate(self):
        for corner_id, field in (
            ("TT_27c_3.30v_742p5mbps", "process field 'TT'"),
            ("tt_hot_3.30v_742p5mbps", "temperature field 'hot'"),
            ("tt_27c_nominal_742p5mbps", "supply field 'nominal'"),
        ):
            with self.subTest(corner_id=corner_id):
                reason, rate_token = lint_mod._parse_corner_id(corner_id)
                self.assertIn(field, reason)
                self.assertIsNone(rate_token)

    def test_a_three_field_id_keeps_its_last_field_as_the_supply(self):
        """The optional ``<rate>`` exists only as a fourth field: a three-field
        id's last field is its supply, however much it looks like a rate."""
        reason, rate_token = lint_mod._parse_corner_id("tt_27c_742p5mbps")
        self.assertIn("supply field '742p5mbps'", reason)
        self.assertIsNone(rate_token)

    def test_public_validator_returns_the_internal_parses_diagnostic(self):
        for corner_id in (
            "tt_27c_3.30v",
            "tt_27c_3.30v_742p5mbps",
            "tt_27c_742p5mbps",
            "tt_27c_nominal_742p5mbps",
            "tt",
        ):
            with self.subTest(corner_id=corner_id):
                self.assertEqual(
                    lint_mod.parse_corner_id(corner_id),
                    lint_mod._parse_corner_id(corner_id)[0],
                )

    def test_decode_rate_token_round_trip(self):
        self.assertEqual(lint_mod.decode_rate_token("742p5mbps"), 742.5)
        self.assertEqual(lint_mod.decode_rate_token("270mbps"), 270.0)


class _Field:
    """Minimal stand-in for evidence_lint.RecordField in these unit tests."""

    def __init__(self, value: str):
        self.value = value


class OperatingPointCheckTests(unittest.TestCase):
    def test_dc_record_skips_check_entirely(self):
        problems = lint_mod._check_operating_point("path", {}, rate_tokens=set())
        self.assertEqual(problems, [])

    def test_missing_both_fields_on_rate_bearing_record(self):
        problems = lint_mod._check_operating_point("path", {}, rate_tokens={"742p5mbps"})
        self.assertEqual(len(problems), 2)
        messages = " ".join(p.message for p in problems)
        self.assertIn("Operating point", messages)
        self.assertIn("Transient settings", messages)

    def test_operating_point_matches_logged_rate(self):
        fields = {
            "Operating point": _Field("742.5 Mbps/lane (target (720p60))"),
            "Transient settings": _Field("tstep=2e-12s tstop=2e-08s"),
        }
        problems = lint_mod._check_operating_point("path", fields, rate_tokens={"742p5mbps"})
        self.assertEqual(problems, [])

    def test_operating_point_mismatch_is_flagged(self):
        """A record covering only the 480p fallback cannot pass lint while
        its Operating point field claims the 720p60 target row -- this is
        the acceptance-criterion scenario from issue #8, exercised directly.
        """
        fields = {
            "Operating point": _Field("742.5 Mbps/lane (target (720p60))"),
            "Transient settings": _Field("tstep=2e-12s tstop=2e-08s"),
        }
        problems = lint_mod._check_operating_point("path", fields, rate_tokens={"270mbps"})
        self.assertEqual(len(problems), 1)
        self.assertIn("declares", problems[0].message)
        self.assertIn("270.0", problems[0].message)

    def test_operating_point_covering_both_rates_is_accepted(self):
        fields = {
            "Operating point": _Field(
                "270 Mbps/lane (fallback (480p)), 742.5 Mbps/lane (target (720p60))"
            ),
            "Transient settings": _Field("tstep=2e-12s tstop=2e-08s"),
        }
        problems = lint_mod._check_operating_point(
            "path", fields, rate_tokens={"270mbps", "742p5mbps"}
        )
        self.assertEqual(problems, [])

    def test_empty_transient_settings_field_is_flagged(self):
        fields = {
            "Operating point": _Field("270 Mbps/lane (fallback (480p))"),
            "Transient settings": _Field(""),
        }
        problems = lint_mod._check_operating_point("path", fields, rate_tokens={"270mbps"})
        self.assertEqual(len(problems), 1)
        self.assertIn("Transient settings", problems[0].message)


class TestbenchTransientValidationTests(unittest.TestCase):
    def test_rates_without_transient_is_rejected(self):
        with self.assertRaises(ValueError):
            load_testbench(
                self,
                {
                    "netlist": "frag.spice",
                    "measure": {"x": "v(x)"},
                    "rates_mbps": [742.5],
                },
            )

    def test_transient_without_rates_is_rejected(self):
        with self.assertRaises(ValueError):
            load_testbench(
                self,
                {
                    "netlist": "frag.spice",
                    "measure": {"x": "v(x)"},
                    "transient": {"tstep_s": 2e-12, "tstop_s": 20e-9},
                    "analyses": ["tran 2e-12 20e-9"],
                },
            )

    def test_transient_missing_required_key_is_rejected(self):
        with self.assertRaises(ValueError):
            load_testbench(
                self,
                {
                    "netlist": "frag.spice",
                    "measure": {"x": "v(x)"},
                    "rates_mbps": [742.5],
                    "transient": {"tstop_s": 20e-9},
                    "analyses": ["tran 2e-12 20e-9"],
                },
            )

    def test_transient_with_no_tran_analysis_is_rejected(self):
        with self.assertRaises(ValueError):
            load_testbench(
                self,
                {
                    "netlist": "frag.spice",
                    "measure": {"x": "v(x)"},
                    "rates_mbps": [742.5],
                    "transient": {"tstep_s": 2e-12, "tstop_s": 20e-9},
                    "analyses": ["op"],
                },
            )

    def test_transient_settings_disagreeing_with_tran_line_is_rejected(self):
        with self.assertRaises(ValueError):
            load_testbench(
                self,
                {
                    "netlist": "frag.spice",
                    "measure": {"x": "v(x)"},
                    "rates_mbps": [742.5],
                    "transient": {"tstep_s": 2e-12, "tstop_s": 99e-9},
                    "analyses": ["tran 2e-12 20e-9"],
                },
            )

    def test_valid_transient_testbench_loads(self):
        tb = load_testbench(
            self,
            {
                "netlist": "frag.spice",
                "measure": {"x": "v(x)"},
                "rates_mbps": [742.5, 270.0],
                "transient": {
                    "tstep_s": 2e-12,
                    "tstop_s": 20e-9,
                    "reltol": 1e-6,
                },
                "analyses": ["tran 2e-12 20e-9"],
            },
        )
        self.assertEqual(tb.rates_mbps, (742.5, 270.0))
        self.assertEqual(tb.transient["reltol"], 1e-6)

    def test_dc_testbench_with_no_rate_axis_loads_unchanged(self):
        """A manifest with neither `rates_mbps` nor `transient` behaves
        exactly like the un-adapted gf180-bandgap harness."""
        tb = load_testbench(
            self,
            {
                "netlist": "frag.spice",
                "measure": {"x": "v(x)"},
            },
        )
        self.assertEqual(tb.rates_mbps, ())
        self.assertEqual(tb.transient, {})


class TestbenchNetlistTextTests(unittest.TestCase):
    """Issue #689: ``load`` keeps the fragment text it validated on the
    ``Testbench`` (``netlist_text``), so a caller that renders the fragment
    uses what was checked instead of reading the file again."""

    def test_loaded_testbench_carries_the_text_that_was_validated(self):
        tb = load_testbench(
            self, {"netlist": "frag.spice", "measure": {"x": "v(x)"}}, "V1 in 0 DC 1\n"
        )
        self.assertEqual(tb.netlist_text, "V1 in 0 DC 1\n")

    def test_forbidden_directive_is_rejected_with_its_line(self):
        with self.assertRaises(ValueError) as ctx:
            load_testbench(
                self,
                {"netlist": "frag.spice", "measure": {"x": "v(x)"}},
                "V1 in 0 DC 1\n.temp 27\n.END\n",
            )
        message = str(ctx.exception)
        self.assertIn("netlist fragments must not contain", message)
        self.assertIn("line 2: .temp 27", message)
        self.assertIn("line 3: .END", message)


class TestbenchManifestDigestTests(unittest.TestCase):
    """Issue #704: ``load`` parses the manifest and derives its digest from
    the same bytes, keeping the digest on the ``Testbench`` for
    ``provenance``. The settings a loaded testbench carries and the digest it
    cites therefore describe one read, whatever an edit does to the file
    afterwards; the ``manifest_sha256`` property stays the live file's
    digest, and a fresh load sees the edit."""

    CRLF_MANIFEST = (
        b'{\r\n  "netlist": "frag.spice",\r\n  "measure": {"x": "v(x)"},\r\n'
        b'  "nominal_supply_v": 3.3\r\n}\r\n'
    )

    def _load(self, data: bytes) -> tuple[tb_mod.Testbench, Path]:
        directory = make_temp_dir(self) / "exp" / "testbench"
        directory.mkdir(parents=True)
        (directory / "frag.spice").write_text("* fragment\nV1 in 0 DC 1\n")
        manifest_path = directory / tb_mod.MANIFEST_NAME
        manifest_path.write_bytes(data)
        return tb_mod.load(directory), manifest_path

    def test_loaded_testbench_cites_the_bytes_its_settings_were_parsed_from(self):
        original = hashlib.sha256(self.CRLF_MANIFEST).hexdigest()
        tb, manifest_path = self._load(self.CRLF_MANIFEST)
        self.assertEqual(tb.nominal_supply_v, 3.3)
        self.assertEqual(tb.provenance()["manifest_sha256"], original)
        # The digest is of the bytes on disk, CRLF included -- not of the
        # newline-normalised text the parse saw.
        lf_only = self.CRLF_MANIFEST.replace(b"\r\n", b"\n")
        self.assertNotEqual(tb.provenance()["manifest_sha256"], hashlib.sha256(lf_only).hexdigest())

        edited = self.CRLF_MANIFEST.replace(b"3.3", b"5.0")
        manifest_path.write_bytes(edited)

        self.assertEqual(tb.nominal_supply_v, 3.3)
        self.assertEqual(tb.provenance()["manifest_sha256"], original)
        self.assertEqual(tb.manifest_sha256, hashlib.sha256(edited).hexdigest())

        reloaded = tb_mod.load(manifest_path)
        self.assertEqual(reloaded.nominal_supply_v, 5.0)
        self.assertEqual(reloaded.provenance()["manifest_sha256"], tb.manifest_sha256)

    def test_provenance_hashes_the_live_manifest_for_a_testbench_built_directly(self):
        directory = make_temp_dir(self) / "exp" / "testbench"
        directory.mkdir(parents=True)
        netlist = directory / "frag.spice"
        netlist.write_text("* fragment\n")
        manifest_path = directory / tb_mod.MANIFEST_NAME
        data = b'{"netlist": "frag.spice", "measure": {"x": "v(x)"}}\n'
        manifest_path.write_bytes(data)
        tb = tb_mod.Testbench(directory=directory, name="exp", netlist=netlist)
        self.assertEqual(tb.provenance()["manifest_sha256"], hashlib.sha256(data).hexdigest())

        edited = data.replace(b"v(x)", b"v(y)")
        manifest_path.write_bytes(edited)
        self.assertEqual(tb.provenance()["manifest_sha256"], hashlib.sha256(edited).hexdigest())


class PerRateTransientWindowTests(unittest.TestCase):
    """Issue #405: a transient bench may map individual rates to their own
    ``.tran`` window (one ``tstop`` sized for the 270 Mbps fallback simulates
    dead time at 742.5 Mbps that Linux ngspice-47 aborts inside). The mapped
    line must reach the composed deck for that rate's points, leave every
    unmapped rate / DC point on the default ``analyses``, and stay
    cross-checked against ``transient`` exactly as the default line is.
    """

    def _tb(self, **extra) -> tb_mod.Testbench:
        return per_rate_testbench(self, **extra)

    def _deck(self, tb, rate_mbps=None) -> list[str]:
        return runner_mod.compose_deck(
            tb, fake_pdk(), make_point(rate_mbps=rate_mbps)
        ).splitlines()

    def test_mapped_rate_runs_its_own_window_in_the_deck(self):
        deck = self._deck(self._tb(), rate_mbps=742.5)
        self.assertIn(f"  {SHORT_TRAN_LINE}", deck)
        self.assertNotIn(f"  {DEFAULT_TRAN_LINE}", deck)

    def test_unmapped_rate_runs_the_default_window(self):
        deck = self._deck(self._tb(), rate_mbps=270.0)
        self.assertIn(f"  {DEFAULT_TRAN_LINE}", deck)
        self.assertNotIn(f"  {SHORT_TRAN_LINE}", deck)

    def test_rateless_point_runs_the_default_window(self):
        deck = self._deck(self._tb(), rate_mbps=None)
        self.assertIn(f"  {DEFAULT_TRAN_LINE}", deck)

    def test_real_eye_mask_manifest_windows(self):
        # The bench this scheme exists for: 742.5 Mbps gets the bit-count
        # derived 205e-9 window (Linux ngspice-47 aborts inside the dead
        # time of the old 560e-9 one), 270 Mbps keeps 560e-9 byte-identical
        # so its committed records stay reproducible (issue #405).
        tb = tb_mod.load(SIM_DIR / "cml-driver-eye-mask")
        self.assertEqual(
            tb.analyses_for_rate(742.5), ("tran 20e-12 205e-9 0 40e-12",)
        )
        self.assertEqual(
            tb.analyses_for_rate(270.0), ("tran 20e-12 560e-9 0 40e-12",)
        )
        self.assertEqual(tb.analyses, ("tran 20e-12 560e-9 0 40e-12",))

    def test_mapped_tstop_disagreeing_with_the_tran_line_is_rejected(self):
        with self.assertRaises(ValueError):
            self._tb(
                transient={"tstep_s": 2e-12, "tstop_s": 20e-9},
            )

    def test_orphan_rate_key_is_rejected(self):
        with self.assertRaises(ValueError):
            self._tb(
                analyses_by_rate={
                    "742.5": SHORT_TRAN_LINE,
                    "148.5": SHORT_TRAN_LINE,
                },
                transient={
                    "tstep_s": 2e-12,
                    "tstop_s": 20e-9,
                    "tstop_s_by_rate": {"742.5": 5e-9, "148.5": 5e-9},
                },
            )

    def test_analyses_by_rate_without_a_rate_axis_is_rejected(self):
        with self.assertRaises(ValueError):
            load_testbench(
                self,
                {
                    "netlist": "frag.spice",
                    "measure": {"x": "v(x)"},
                    "analyses": [DEFAULT_TRAN_LINE],
                    "analyses_by_rate": {"742.5": SHORT_TRAN_LINE},
                },
            )

    def test_tstop_s_by_rate_entry_without_a_matching_line_is_rejected(self):
        # A per-rate tstop with no analyses_by_rate entry for that rate is a
        # manifest that declares a window nothing runs -- same drift class
        # the default cross-check exists to catch.
        with self.assertRaises(ValueError):
            self._tb(
                transient={
                    "tstep_s": 2e-12,
                    "tstop_s": 20e-9,
                    "tstop_s_by_rate": {"742.5": 5e-9, "270": 9e-9},
                },
            )

    def test_record_transient_settings_spell_out_per_rate_tstops(self):
        lines = report_mod._operating_point_lines(
            {
                "grid": {"rates_mbps": [742.5, 270.0]},
                "testbench": {
                    "transient": {
                        "tstep_s": 20e-12,
                        "tstop_s": 560e-9,
                        "tstop_s_by_rate": {"742.5": 205e-9, "270": 560e-9},
                    }
                },
            }
        )
        settings = [ln for ln in lines if ln.startswith("- **Transient settings**")][0]
        self.assertIn("tstop=5.600000e-07s", settings)
        self.assertIn("2.050000e-07s@742.5 Mbps", settings)
        self.assertIn("5.600000e-07s@270 Mbps", settings)


class MatrixConformanceRateAxisTests(unittest.TestCase):
    def _tb(self, rates_mbps=()):
        manifest = {"netlist": "frag.spice", "measure": {"x": "v(x)"}}
        if rates_mbps:
            manifest["rates_mbps"] = list(rates_mbps)
            manifest["transient"] = {"tstep_s": 2e-12, "tstop_s": 20e-9}
            manifest["analyses"] = ["tran 2e-12 20e-9"]
        return load_testbench(self, manifest)

    def test_full_dc_matrix_has_no_missing_axes(self):
        tb = self._tb()
        corners = corners_mod.resolve_corners(["mos"])
        points = corners_mod.build_grid(
            corners, list(corners_mod.DEFAULT_TEMPERATURES_C), corners_mod.supply_points()
        )
        conformance = report_mod.matrix_conformance(tb, points)
        self.assertTrue(conformance["full"], conformance["missing"])

    def test_rate_bearing_matrix_missing_a_rate_is_flagged(self):
        tb = self._tb(rates_mbps=(742.5, 270.0))
        corners = corners_mod.resolve_corners(["mos"])
        # Only the target rate was actually run -- 270 Mbps/lane is missing.
        points = corners_mod.build_grid(
            corners,
            list(corners_mod.DEFAULT_TEMPERATURES_C),
            corners_mod.supply_points(),
            [742.5],
        )
        conformance = report_mod.matrix_conformance(tb, points)
        self.assertFalse(conformance["full"])
        self.assertTrue(any("rate" in m for m in conformance["missing"]))

    def test_rate_bearing_matrix_with_both_rates_is_full(self):
        tb = self._tb(rates_mbps=(742.5, 270.0))
        corners = corners_mod.resolve_corners(["mos"])
        points = corners_mod.build_grid(
            corners,
            list(corners_mod.DEFAULT_TEMPERATURES_C),
            corners_mod.supply_points(),
            [742.5, 270.0],
        )
        conformance = report_mod.matrix_conformance(tb, points)
        self.assertTrue(conformance["full"], conformance["missing"])

    def test_loaded_fixture_files_stay_readable_until_cleanup(self):
        # Issue #394: the fixture helper must not return from inside a
        # TemporaryDirectory context manager -- the loaded Testbench's
        # netlist file and both content hashes must stay readable through
        # the assertions that use the fixture.
        tb = self._tb(rates_mbps=(742.5,))
        self.assertTrue(tb.netlist.exists())
        self.assertTrue(tb.netlist_sha256)
        self.assertTrue(tb.manifest_sha256)


class MatrixConformanceSupplyRailTests(unittest.TestCase):
    def _tb(self, supply_tolerance: float) -> tb_mod.Testbench:
        return load_testbench(
            self,
            {
                "netlist": "frag.spice",
                "measure": {"x": "v(x)"},
                "nominal_supply_v": 3.3,
                "supply_tolerance": supply_tolerance,
            },
        )

    def test_narrower_requested_tolerance_leaves_the_ratified_rails_missing(self):
        tb = self._tb(supply_tolerance=0.05)
        grid = corners_mod.resolve_grid(tb)
        self.assertEqual(grid.supplies, (3.135, 3.3, 3.465))
        conformance = report_mod.matrix_conformance(tb, list(grid.points))
        self.assertFalse(conformance["full"])
        self.assertEqual(conformance["missing"], ["supply: missing 2.97 V, 3.63 V"])

    def test_ratified_tolerance_grid_for_the_same_bench_is_full(self):
        tb = self._tb(supply_tolerance=0.05)
        grid = corners_mod.resolve_grid(tb, supply_tolerance=0.10)
        self.assertEqual(grid.supplies, (2.97, 3.3, 3.63))
        conformance = report_mod.matrix_conformance(tb, list(grid.points))
        self.assertTrue(conformance["full"], conformance["missing"])


class MatrixConformanceProcessCornerTests(unittest.TestCase):
    """Issue #832: the process axis is full only when the selection holds
    every corner of the ``mos`` set, the minimum DR-0013 ratifies for a
    recorded result. Which corners ran decides it, not how many: three
    distinct names used to read as the full matrix."""

    FS_SF = "process: missing MOS corners fs, sf"
    ALL_BUT_TT = "process: missing MOS corners ff, ss, fs, sf"

    def _conformance(self, tb: tb_mod.Testbench, corners: list[str]) -> dict:
        grid = corners_mod.resolve_grid(tb, corners=corners)
        return report_mod.matrix_conformance(tb, list(grid.points))

    def _tb(self) -> tb_mod.Testbench:
        return load_testbench(self, {"netlist": "frag.spice", "measure": {"x": "v(x)"}})

    def test_the_required_corners_are_the_ratified_mos_set(self):
        self.assertEqual(report_mod.REQUIRED_PROCESS_CORNERS, corners_mod.CORNER_SETS["mos"])
        # spec/decisions/0013-operating-conditions.md, "The PVT matrix".
        self.assertEqual(report_mod.REQUIRED_PROCESS_CORNERS, ("tt", "ff", "ss", "fs", "sf"))

    def test_the_mos_set_and_its_supersets_with_passive_skews_are_full(self):
        tb = self._tb()
        for corners in (
            ["mos"],
            ["full"],
            ["mos", "res_ff", "res_ss"],
            ["sf", "fs", "ss", "ff", "tt"],
        ):
            with self.subTest(corners=corners):
                self.assertEqual(self._conformance(tb, corners), {"full": True, "missing": []})

    def test_a_selection_short_of_the_mos_set_names_each_missing_corner(self):
        tb = self._tb()
        for corners, gap in (
            (["tt", "ff", "ss"], self.FS_SF),
            (["tt", "res_ff", "res_ss"], self.ALL_BUT_TT),
            (["tt", "ff", "ss", "fs"], "process: missing MOS corner sf"),
            (["tt"], self.ALL_BUT_TT),
            (
                ["ff", "res_ff", "res_ss", "bjt_ff", "bjt_ss"],
                "process: missing MOS corners tt, ss, fs, sf",
            ),
        ):
            with self.subTest(corners=corners):
                self.assertEqual(self._conformance(tb, corners), {"full": False, "missing": [gap]})

    def test_a_missing_corner_is_reported_beside_the_other_axes_gaps(self):
        tb = self._tb()
        grid = corners_mod.resolve_grid(tb, corners=["tt", "ff", "ss"], temperatures_c=[27.0])
        conformance = report_mod.matrix_conformance(tb, list(grid.points))
        self.assertEqual(conformance["missing"], ["temperature: missing -40 C, 125 C", self.FS_SF])

    def test_the_checked_in_clamp_and_eye_benches_classify_by_corner_names(self):
        """The two grids #222 re-runs, every other axis as the bench declares
        it: 45 clamp C-V points and 90 eye points over the ``mos`` set."""
        for slug, per_corner in (("esd-diode-clamp-cv", 9), ("cml-driver-eye", 18)):
            tb = tb_mod.load(SIM_DIR / slug / "testbench")
            for corners, missing in (
                (["tt", "ff", "ss", "fs", "sf"], []),
                (["tt", "ff", "ss"], [self.FS_SF]),
                (["tt", "res_ff", "res_ss"], [self.ALL_BUT_TT]),
            ):
                with self.subTest(experiment=slug, corners=corners):
                    grid = corners_mod.resolve_grid(tb, corners=corners)
                    self.assertEqual(len(grid.points), per_corner * len(corners))
                    self.assertEqual(
                        report_mod.matrix_conformance(tb, list(grid.points)),
                        {"full": not missing, "missing": missing},
                    )


class CliCoverageCheckTests(unittest.TestCase):
    """The corner CLI checks matrix coverage once, before a recording run's
    grid runs, and that one result is the record's ``matrix`` field (issue
    #594); a ``--no-write`` debug run makes no coverage check (issue #685)."""

    REASON = "debugging one corner; not a full-matrix claim"

    def _transient_tb(self) -> tb_mod.Testbench:
        return load_testbench(
            self,
            {
                "netlist": "frag.spice",
                "analyses": [DEFAULT_TRAN_LINE],
                "measure": {"vout": "v(out)"},
                "rates_mbps": [742.5, 270.0],
                "transient": {"tstep_s": 2e-12, "tstop_s": 20e-9},
            },
        )

    def _cli(
        self, tb: tb_mod.Testbench, *extra: str, netlist_after_grid: bytes | None = None
    ) -> dict:
        """The real CLI on ``tb``'s directory with every backend stubbed: the
        PDK lookup, ngspice, both grid runners and the evidence preflight,
        store and writers. Returns the exit code and captured output, every
        ``matrix_conformance`` result in call order, the record
        ``build_record`` returned (``None`` when none was built), and
        whether the grid ran and evidence was stored."""
        seen = {"conformance": [], "record": None, "dispatched": False}
        conformance = report_mod.matrix_conformance
        build_record = report_mod.build_record

        def check(*args, **kwargs):
            seen["conformance"].append(conformance(*args, **kwargs))
            return seen["conformance"][-1]

        def build(*args, **kwargs):
            seen["record"] = build_record(*args, **kwargs)
            return seen["record"]

        def grid(tb_, pdk_, points_, workdir_, **kwargs):
            seen["dispatched"] = True
            if netlist_after_grid is not None:
                tb_.netlist.write_bytes(netlist_after_grid)
            return [
                runner_mod.PointResult(point=p, status="ok", measurements={"vout": 1.0})
                for p in points_
            ]

        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(cli_mod, "find_pdk", return_value=fake_pdk()),
            mock.patch.object(runner_mod, "ngspice_version", return_value="ngspice-47"),
            mock.patch.object(runner_mod, "run_grid", side_effect=grid),
            mock.patch.object(batch_mod, "run_grid", side_effect=grid),
            mock.patch.object(report_mod, "matrix_conformance", side_effect=check),
            mock.patch.object(report_mod, "build_record", side_effect=build),
            mock.patch.object(evidence_store_mod, "preflight") as preflight,
            mock.patch.object(
                evidence_store_mod, "store_run", return_value={"manifest": "m"}
            ) as store,
            mock.patch.object(report_mod, "write_netlist_snapshot", return_value=Path("s")),
            mock.patch.object(report_mod, "write_record", return_value=Path("r")),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = cli_mod.main([str(tb.directory), "--quiet", *extra])
        return {
            "code": code,
            "out": out.getvalue(),
            "err": err.getvalue(),
            "conformance": seen["conformance"],
            "record": seen["record"],
            "dispatched": seen["dispatched"],
            "preflighted": preflight.called,
            "stored": store.called,
        }

    def test_a_full_matrix_run_checks_coverage_once_and_records_that_result(self):
        tb = self._transient_tb()
        run = self._cli(tb)
        self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
        self.assertEqual(run["conformance"], [{"full": True, "missing": []}])
        self.assertEqual(run["record"]["grid"]["points"], 90)
        self.assertIs(run["record"]["matrix"], run["conformance"][0])
        self.assertEqual(run["record"]["subset_reason"], "")
        self.assertTrue(run["dispatched"])
        self.assertTrue(run["stored"])

    def test_a_justified_subset_checks_coverage_once_and_keeps_its_reason(self):
        tb = self._transient_tb()
        run = self._cli(tb, "--corners", "tt", "--temps", "27", "--subset-reason", self.REASON)
        self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
        [conformance] = run["conformance"]
        self.assertEqual(
            conformance["missing"],
            [
                "temperature: missing -40 C, 125 C",
                "process: missing MOS corners ff, ss, fs, sf",
            ],
        )
        self.assertIs(run["record"]["matrix"], conformance)
        self.assertEqual(run["record"]["subset_reason"], self.REASON)
        self.assertEqual(run["record"]["grid"]["points"], 6)
        self.assertTrue(run["dispatched"])
        self.assertTrue(run["stored"])

    def test_a_selection_short_of_the_mos_corners_is_refused_without_a_reason(self):
        """Issue #832: three distinct corner names are not the full matrix.
        Every temperature, supply and declared rate is kept, so the process
        axis is the only gap."""
        tb = self._transient_tb()
        for corners, gap in (
            (("tt", "ff", "ss"), "process: missing MOS corners fs, sf"),
            (("tt", "res_ff", "res_ss"), "process: missing MOS corners ff, ss, fs, sf"),
        ):
            with self.subTest(corners=corners):
                run = self._cli(tb, "--corners", *corners)
                self.assertEqual(run["code"], cli_mod.EXIT_ENVIRONMENT)
                self.assertIn(
                    "this run is a subset of the PVT matrix CLAUDE.md mandates:\n  - " + gap,
                    run["err"],
                )
                self.assertIn("--subset-reason", run["err"])
                self.assertEqual(run["conformance"], [{"full": False, "missing": [gap]}])
                self.assertFalse(run["dispatched"])
                self.assertFalse(run["preflighted"])
                self.assertFalse(run["stored"])
                self.assertIsNone(run["record"])

    def test_a_justified_process_subset_records_its_missing_mos_corners(self):
        tb = self._transient_tb()
        gap = "process: missing MOS corners fs, sf"
        run = self._cli(tb, "--corners", "tt", "ff", "ss", "--subset-reason", self.REASON)
        self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
        [conformance] = run["conformance"]
        self.assertEqual(conformance, {"full": False, "missing": [gap]})
        record = run["record"]
        self.assertIs(record["matrix"], conformance)
        self.assertEqual(record["subset_reason"], self.REASON)
        self.assertEqual(record["grid"]["points"], 54)
        lines = report_mod._corner_matrix_lines(record)
        self.assertIn("  - Process: tt, ff, ss", lines)
        self.assertIn(f"  - **Subset of the mandated PVT matrix.** Gaps: {gap}.", lines)
        self.assertIn("  - Justification: " + self.REASON, lines)
        self.assertFalse([line for line in lines if "Full PVT matrix" in line])
        self.assertTrue(run["dispatched"])
        self.assertTrue(run["stored"])

    def test_the_mos_set_with_passive_skews_records_as_the_full_matrix(self):
        tb = self._transient_tb()
        run = self._cli(tb, "--corner-set", "full")
        self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
        self.assertEqual(run["conformance"], [{"full": True, "missing": []}])
        record = run["record"]
        self.assertEqual(record["subset_reason"], "")
        self.assertEqual(record["grid"]["points"], 162)
        lines = report_mod._corner_matrix_lines(record)
        self.assertTrue([line for line in lines if "Full PVT matrix" in line])
        self.assertFalse([line for line in lines if "Subset of the mandated" in line])

    def test_an_unjustified_subset_is_refused_before_the_grid_runs(self):
        tb = self._transient_tb()
        run = self._cli(tb, "--corners", "tt", "--temps", "27")
        self.assertEqual(run["code"], cli_mod.EXIT_ENVIRONMENT)
        self.assertIn("this run is a subset of the PVT matrix CLAUDE.md mandates", run["err"])
        self.assertIn("temperature: missing -40 C, 125 C", run["err"])
        self.assertIn("--subset-reason", run["err"])
        self.assertEqual(len(run["conformance"]), 1)
        self.assertFalse(run["dispatched"])
        self.assertFalse(run["preflighted"])
        self.assertIsNone(run["record"])

    def test_a_no_write_subset_runs_without_a_reason_and_stores_nothing(self):
        tb = self._transient_tb()
        run = self._cli(tb, "--corners", "tt", "--temps", "27", "--no-write")
        self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
        self.assertEqual(run["conformance"], [])
        self.assertIsNone(run["record"])
        self.assertTrue(run["dispatched"])
        self.assertFalse(run["preflighted"])
        self.assertFalse(run["stored"])
        self.assertIn("summary (6/6 points ok", run["out"])
        self.assertIn("evidence  : not recorded (--no-write)", run["out"])

    def test_no_write_summarizes_a_run_after_the_netlist_changes_to_non_utf8(self):
        tb = self._transient_tb()
        replacement = b"* regenerated with a Latin-1 comment: \xb5\n"
        run = self._cli(
            tb,
            "--corners",
            "tt",
            "--temps",
            "27",
            "--no-write",
            netlist_after_grid=replacement,
        )
        self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
        self.assertEqual(tb.netlist.read_bytes(), replacement)
        self.assertIn("summary (6/6 points ok", run["out"])
        self.assertIsNone(run["record"])
        self.assertFalse(run["stored"])

    def test_a_batch_preview_prints_its_requests_without_checking_coverage(self):
        tb = self._transient_tb()
        run = self._cli(tb, "--backend", "batch", "--dry-run", "--corners", "tt", "--temps", "27")
        self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
        self.assertEqual(run["conformance"], [])
        grid = corners_mod.resolve_grid(tb, corners=["tt"], temperatures_c=[27.0])
        self.assertEqual(run["out"], batch_mod.dry_run_text(tb, fake_pdk(), list(grid.points)))
        self.assertIn("# 6 request(s); nothing submitted", run["err"])
        self.assertFalse(run["dispatched"])
        self.assertIsNone(run["record"])


class CliDutDriftTests(unittest.TestCase):
    """Issue #710: a recording run refuses to publish when the DUT its
    netlists cited no longer hashes to the file at publication.

    Both grids compose every deck and body from one read of the DUT, but
    ngspice and ``klt sim`` open the included file by path to simulate, so
    an edit landing between that read and a point's run is simulated under
    bytes no deck names. The CLI compares the digest each result carries
    (``PointResult.dut_sha256``) with the capture its record and snapshot
    are written from and stops before anything is stored. The real CLI runs
    on the bench's directory with every backend stubbed -- the PDK lookup,
    ngspice, both grid runners and the evidence preflight, store and
    writers. The stubbed grid stamps its results the way the real one does,
    with the DUT's digest as the grid read it, and may edit the DUT
    afterwards, the way a mid-run edit would land.
    """

    REASON = "one point exercises the publication path; not a full-matrix claim"
    EDITED = ".subckt dut_under_test\n* edited while the grid ran\n.ends\n"

    def _cli(self, tb, dut, *extra, edit_after_grid=None, cites=None) -> dict:
        """Run the CLI on ``tb``'s one-point grid. ``edit_after_grid``
        rewrites the DUT once the stubbed grid returns; ``cites`` overrides
        the digest the stubbed results carry (default: the DUT's digest as
        it stands when the grid runs). Returns the exit code, captured
        output, whether a record was built and whether evidence was stored
        or written."""
        seen = {"record": None}
        build_record = report_mod.build_record

        def build(*args, **kwargs):
            seen["record"] = build_record(*args, **kwargs)
            return seen["record"]

        def grid(tb_, pdk_, points_, workdir_, **kwargs):
            cited = tb_.dut_sha256 if cites is None else cites
            results = [
                runner_mod.PointResult(
                    point=p, status="ok", measurements={"vout": 1.0}, dut_sha256=cited
                )
                for p in points_
            ]
            if edit_after_grid is not None:
                dut.write_text(edit_after_grid)
            return results

        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(cli_mod, "find_pdk", return_value=fake_pdk()),
            mock.patch.object(runner_mod, "ngspice_version", return_value="ngspice-47"),
            mock.patch.object(runner_mod, "run_grid", side_effect=grid),
            mock.patch.object(batch_mod, "run_grid", side_effect=grid),
            mock.patch.object(report_mod, "build_record", side_effect=build),
            mock.patch.object(evidence_store_mod, "preflight") as preflight,
            mock.patch.object(
                evidence_store_mod, "store_run", return_value={"manifest": "m"}
            ) as store,
            mock.patch.object(
                report_mod, "write_netlist_snapshot", return_value=Path("s")
            ) as snapshot,
            mock.patch.object(report_mod, "write_record", return_value=Path("r")) as write,
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = cli_mod.main(
                [
                    str(tb.directory), "--quiet", "--corners", "tt", "--temps", "27",
                    "--supply-tol", "0", "--subset-reason", self.REASON, *extra,
                ]
            )
        return {
            "code": code,
            "out": out.getvalue(),
            "err": err.getvalue(),
            "record": seen["record"],
            "preflighted": preflight.called,
            "stored": store.called,
            "snapshotted": snapshot.called,
            "written": write.called,
        }

    def assert_nothing_published(self, run: dict) -> None:
        self.assertEqual(run["code"], cli_mod.EXIT_ENVIRONMENT, run["err"])
        self.assertIsNone(run["record"])
        self.assertTrue(run["preflighted"], "the coverage check and preflight ran first")
        self.assertFalse(run["stored"])
        self.assertFalse(run["snapshotted"])
        self.assertFalse(run["written"])

    def test_a_dut_edited_while_the_grid_ran_stops_publication_on_both_backends(self):
        tb, dut = dut_testbench(self)
        cited = hashlib.sha256(dut.read_bytes()).hexdigest()
        for backend in ("local", "batch"):
            with self.subTest(backend=backend):
                dut.write_text(".subckt dut_under_test\n* as prepared\n.ends\n")
                extra = ("--backend", "batch") if backend == "batch" else ()
                run = self._cli(tb, dut, *extra, edit_after_grid=self.EDITED)
                self.assert_nothing_published(run)
                self.assertIn(f"the DUT netlist {tb.dut_path} changed during the run", run["err"])
                self.assertIn(f"1 of 1 points cite sha256 {cited}", run["err"])
                self.assertIn("nothing recorded", run["err"])
                self.assertNotIn("record    :", run["out"])
        self.assertEqual(dut.read_text(), self.EDITED, "the edit is left in place")

    def test_an_unchanged_dut_is_recorded_with_the_digest_its_deck_cited(self):
        tb, dut = dut_testbench(self)
        cited = hashlib.sha256(dut.read_bytes()).hexdigest()
        for backend in ("local", "batch"):
            with self.subTest(backend=backend):
                extra = ("--backend", "batch") if backend == "batch" else ()
                run = self._cli(tb, dut, *extra)
                self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
                self.assertEqual(run["record"]["testbench"]["dut_sha256"], cited)
                self.assertEqual(run["record"]["grid"]["points_ok"], 1)
                self.assertTrue(run["stored"])
                self.assertTrue(run["snapshotted"])
                self.assertTrue(run["written"])
                self.assertIn("record    : r", run["out"])

    def test_a_result_citing_no_digest_on_a_dut_bench_is_refused(self):
        """Nothing vouches for the bytes such a point's simulator read, so
        it counts as a mismatch rather than being waved through."""
        tb, dut = dut_testbench(self)
        run = self._cli(tb, dut, cites="")
        self.assert_nothing_published(run)
        self.assertIn("changed during the run", run["err"])
        self.assertIn("cite sha256 <none>", run["err"])

    def test_a_no_write_run_summarizes_without_consulting_the_dut(self):
        """A debugging run publishes nothing, so a mid-run edit has no
        record to misdescribe and the summary still prints."""
        tb, dut = dut_testbench(self)
        run = self._cli(tb, dut, "--no-write", edit_after_grid=self.EDITED)
        self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
        self.assertIn("summary (1/1 points ok", run["out"])
        self.assertIn("evidence  : not recorded (--no-write)", run["out"])
        self.assertIsNone(run["record"])
        self.assertFalse(run["preflighted"])
        self.assertFalse(run["stored"])

    def test_drift_reports_the_stale_results_in_grid_order_and_nothing_else(self):
        """``report.dut_digest_drift`` keeps grid order, passes the results
        that cite the capture and, for a testbench with no DUT, passes the
        results that cite nothing."""
        tb, dut = dut_testbench(self)
        stale = "f" * 64
        points = [make_point(temp_c=t) for t in (-40.0, 27.0, 125.0)]
        current = hashlib.sha256(dut.read_bytes()).hexdigest()
        results = [
            runner_mod.PointResult(point=points[0], status="ok", dut_sha256=stale),
            runner_mod.PointResult(point=points[1], status="ok", dut_sha256=current),
            runner_mod.PointResult(point=points[2], status="error", dut_sha256=""),
        ]
        drift = report_mod.dut_digest_drift(results, report_mod.capture_inputs(tb))
        self.assertEqual([r.point for r in drift], [points[0], points[2]])
        self.assertEqual(
            report_mod.dut_digest_drift(
                [runner_mod.PointResult(point=points[0], status="ok", dut_sha256="")],
                report_mod.capture_inputs(options_testbench(self)),
            ),
            [],
        )


class PdkConfigRefusalTests(unittest.TestCase):
    """Issue #745: a PDK config file that cannot be read or is not JSON is
    the harness's environment refusal on every ``find_pdk`` path outside
    the Spot campaign, never a traceback.

    The resolver names that failure ``PdkConfigError`` (#738) and the Spot
    campaign maps it to exit 3, but the corner CLI and the mismatch sweep
    caught ``PdkNotFound`` alone -- so a typo in the hand-edited,
    git-ignored ``sim/pdk.local.json`` escaped ``main()`` as exit 1 and a
    traceback. The resolver's ``SIM_DIR`` is pointed at a temporary ``sim``
    directory holding a malformed ``pdk.local.json``; ngspice is stubbed
    healthy, so the config error alone must produce exit 3, name the file
    and the parser error, and nothing else."""

    PDK_ENV = ("GF180_PDK_PATH", "PDK_ROOT", "PDK")

    def setUp(self):
        environ = mock.patch.dict(os.environ)
        environ.start()
        self.addCleanup(environ.stop)
        for name in self.PDK_ENV:
            os.environ.pop(name, None)
        self.sim_dir = make_temp_dir(self) / "sim"
        self.sim_dir.mkdir()
        self.bad_config = self.sim_dir / pdk_mod.LOCAL_CONFIG
        self.bad_config.write_text("{")
        sim_dir = mock.patch.object(pdk_mod, "SIM_DIR", self.sim_dir)
        sim_dir.start()
        self.addCleanup(sim_dir.stop)
        #: What the resolver says: the file, then the parser's message.
        self.diagnostic = f"{self.bad_config} is not valid JSON: "

    def _main(self, argv: list[str]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli_mod.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_print_env_refuses_a_malformed_local_config_by_name(self):
        code, out, err = self._main(["--print-env"])
        self.assertEqual(code, cli_mod.EXIT_ENVIRONMENT, err)
        self.assertTrue(err.startswith(f"# gf180mcu PDK not found\n# {self.diagnostic}"), err)
        self.assertEqual(err.count("\n"), 2, err)
        self.assertEqual(out, "")

    def test_check_env_refuses_a_malformed_local_config_by_name(self):
        with mock.patch.object(runner_mod, "ngspice_version", return_value="ngspice-47"):
            code, out, err = self._main(["--check-env"])
        self.assertEqual(code, cli_mod.EXIT_ENVIRONMENT, out)
        self.assertIn(f"PDK     : MISSING\n{self.diagnostic}", out)
        self.assertEqual(err, "")

    def test_run_refuses_a_malformed_local_config_by_name(self):
        """The lookup comes first: no ngspice probe, no grid, on either backend."""
        exp, _bench, _manifest = _experiment(self, name="exp")
        with (
            mock.patch.object(runner_mod, "ngspice_version") as ngspice,
            mock.patch.object(runner_mod, "run_grid") as grid,
            mock.patch.object(batch_mod, "run_grid") as batch_grid,
        ):
            code, out, err = self._main([str(exp)])
        self.assertEqual(code, cli_mod.EXIT_ENVIRONMENT, err)
        self.assertTrue(err.startswith(f"error: {self.diagnostic}"), err)
        self.assertEqual(err.count("\n"), 1, err)
        self.assertEqual(out, "")
        ngspice.assert_not_called()
        grid.assert_not_called()
        batch_grid.assert_not_called()

    def test_run_mc_refuses_a_malformed_local_config_by_name(self):
        run_mc = load_run_mc("cml_driver_mismatch_run_mc_pdk_config")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = run_mc.main(["--n-samples", "2", "--no-write"])
        self.assertEqual(code, 3, err.getvalue())
        self.assertTrue(err.getvalue().startswith(self.diagnostic), err.getvalue())
        self.assertEqual(err.getvalue().count("\n"), 1, err.getvalue())
        self.assertEqual(out.getvalue(), "")

    def test_print_env_run_as_a_script_emits_no_traceback(self):
        """The way ``sim/run_corners.py`` runs it -- ``raise SystemExit(main())``
        -- with the resolver's config directory redirected, the one hook a
        real invocation has no flag for."""
        script = (
            "import sys\n"
            "from pathlib import Path\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "from harness import cli, pdk\n"
            "pdk.SIM_DIR = Path(sys.argv[2])\n"
            "sys.exit(cli.main(sys.argv[3:]))\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", script, str(SIM_DIR), str(self.sim_dir), "--print-env"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, cli_mod.EXIT_ENVIRONMENT, proc.stderr)
        self.assertIn(f"# {self.diagnostic}", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertEqual(proc.stdout, "")


class PdkNgspicePathTests(unittest.TestCase):
    """Issue #775: the model library and the design include are spelled
    once, in ``harness.pdk``, and the install probe, its diagnostic, the
    ``Pdk`` properties and every ``klt sim`` request writer name those two
    definitions.

    The probe, the item 5 signoff writer and the PEX generator each carried
    their own copy of one or both paths, so a correction to ``Pdk.model_lib``
    would have reached batch PVT and PEX while leaving install validation
    and the signoff writer on the previous library.

    Issue #804: the offline ``Pdk`` stand-in those request writers build a
    committed request against is defined in this one module too, beside the
    two paths it names.
    """

    PDK_ENV = ("GF180_PDK_PATH", "PDK_ROOT", "PDK")

    def setUp(self):
        environ = mock.patch.dict(os.environ)
        environ.start()
        self.addCleanup(environ.stop)
        for name in self.PDK_ENV:
            os.environ.pop(name, None)
        sim_dir = mock.patch.object(pdk_mod, "SIM_DIR", make_temp_dir(self))
        sim_dir.start()
        self.addCleanup(sim_dir.stop)

    def test_install_probe_diagnostic_and_properties_name_the_same_files(self):
        root = make_temp_dir(self)
        os.environ["GF180_PDK_PATH"] = str(root)
        with self.assertRaises(pdk_mod.PdkNotFound) as ctx:
            pdk_mod.find_pdk()
        self.assertIn(f"expected {root}/{pdk_mod.GF180_NGSPICE_MODEL_LIB}", str(ctx.exception))
        model_lib = root / pdk_mod.GF180_NGSPICE_MODEL_LIB
        model_lib.parent.mkdir(parents=True)
        model_lib.write_text("* models\n")
        pdk = pdk_mod.find_pdk()
        self.assertEqual(
            (pdk.model_lib, pdk.design_include),
            (root / pdk_mod.GF180_NGSPICE_MODEL_LIB, root / pdk_mod.GF180_NGSPICE_DESIGN_INCLUDE),
        )

    def test_only_the_resolver_spells_either_path(self):
        paths = (pdk_mod.GF180_NGSPICE_MODEL_LIB, pdk_mod.GF180_NGSPICE_DESIGN_INCLUDE)
        spellings = set(paths) | {PurePosixPath(path).name for path in paths}
        spelled = []
        repo_root = SIM_DIR.parent
        sim_paths, _ = lint_mod.list_evidence_paths(repo_root)
        for name in sim_paths:
            path = repo_root / name
            if path.suffix != ".py" or not path.is_file():
                continue
            if path == SIM_DIR / "harness" / "pdk.py" or TESTS_DIR in path.parents:
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in spellings:
                    spelled.append(f"{path.relative_to(SIM_DIR).as_posix()}:{node.lineno}")
        self.assertEqual(spelled, [])

    def test_the_offline_stand_in_names_the_default_variant_and_the_same_files(self):
        """Issue #804: every committed ``klt sim`` request -- the item 5
        envelope, the PEX generator's and the item 6 yield writer's -- is
        written against the one offline ``PINNED_PDK``, so no writer looks
        an install up and each names the ratified variant and the same two
        files, PDK-relative."""
        pdk = pdk_mod.PINNED_PDK
        self.assertEqual(
            (pdk.variant, pdk.path.name, pdk.source),
            ("gf180mcuD", "gf180mcuD", "pinned"),
        )
        self.assertEqual(
            (pdk.model_lib.relative_to(pdk.path).as_posix(), pdk.design_include.relative_to(pdk.path).as_posix()),
            (pdk_mod.GF180_NGSPICE_MODEL_LIB, pdk_mod.GF180_NGSPICE_DESIGN_INCLUDE),
        )
        request = batch_mod.build_mc_request(
            pdk, [], "b.spice", measurements=[], temp_c=27.0, param_file=pdk.design_include
        )
        self.assertEqual(
            request["models"],
            {
                "pdk": "gf180mcuD",
                "lib": "libs.tech/ngspice/sm141064.ngspice",
                "param_file": "libs.tech/ngspice/design.ngspice",
            },
        )


class GitProvenanceTests(unittest.TestCase):
    """Smoke coverage for ``report.git_provenance``/``git_identity``/
    ``working_tree_dirty``.

    These wrap ``evidence_lint._git`` (issue #55's dedup target) and had no
    dedicated tests before that refactor; this locks in the pre-refactor
    behavior on a real git checkout plus the non-git-directory fallback.
    """

    def setUp(self):
        self.root, self.git = init_git_repo(self)
        self.git("config", "--local", "status.showUntrackedFiles", "normal")
        (self.root / "README.md").write_text("seed\n")
        # Pre-track the evidence directory itself (empty via .gitkeep) so a
        # later *new file inside it* is reported by git as an individual
        # untracked path, not folded into a single "new directory" line --
        # matching how sim/README.md's evidence tree is actually populated
        # incrementally by successive runs.
        evidence_dir = self.root / "sim" / "output-voltage-tc" / "records"
        evidence_dir.mkdir(parents=True)
        (evidence_dir / ".gitkeep").write_text("")
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", "seed")

    def test_git_provenance_reports_clean_tree_at_head(self):
        expected_commit = self.git("rev-parse", "HEAD").stdout.strip()
        prov = report_mod.git_provenance(self.root)
        self.assertEqual(prov["commit"], expected_commit)
        self.assertEqual(prov["short"], expected_commit[:7])
        self.assertFalse(prov["dirty"])
        self.assertNotEqual(prov["branch"], "unknown")

    def test_working_tree_dirty_true_for_a_tracked_edit(self):
        (self.root / "README.md").write_text("changed\n")
        self.assertTrue(report_mod.working_tree_dirty(self.root))

    def test_working_tree_dirty_false_when_only_evidence_paths_changed(self):
        evidence_dir = self.root / "sim" / "output-voltage-tc" / "records"
        (evidence_dir / "new-record.md").write_text("# new record\n")
        self.assertFalse(report_mod.working_tree_dirty(self.root))

    def test_working_tree_dirty_false_for_collapsed_untracked_output_directories(self):
        # Git lists an entirely untracked directory once, as its bare path
        # with a trailing slash and no filename. Provenance must ignore the
        # whole directory in that form too, not only files named below it.
        # Git collapses an untracked tree to its topmost untracked directory;
        # track manifests/ first so the artifact directory is the unit it
        # names (sim/ already has tracked content from setUp).
        manifests = self.root / "manifests"
        manifests.mkdir()
        (manifests / "README.md").write_text("manifests\n")
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", "add the manifests directory")

        experiment = self.root / "sim" / "output-voltage-tc"
        record_id = "20260731-112754-861c7a8"
        log = experiment / "corners" / record_id / "tt_27c_3.30v.log"
        log.parent.mkdir(parents=True)
        log.write_text("* log\n")
        snapshot = experiment / "netlist-snapshots" / f"{record_id}.spice"
        snapshot.parent.mkdir()
        snapshot.write_text("* netlist\n")
        manifest = manifests / "artifacts" / f"output-voltage-tc-{record_id}.manifest.json"
        manifest.parent.mkdir()
        manifest.write_text("{}\n")
        self.assertEqual(
            self.git("status", "--porcelain").stdout.splitlines(),
            [
                "?? manifests/artifacts/",
                "?? sim/output-voltage-tc/corners/",
                "?? sim/output-voltage-tc/netlist-snapshots/",
            ],
        )
        self.assertFalse(report_mod.working_tree_dirty(self.root))

        # Control: a sibling directory sharing only a name prefix is output
        # this pattern does not own, so it still counts as a dirty input.
        archive = experiment / "records-archive"
        archive.mkdir()
        (archive / f"{record_id}.md").write_text("# archived\n")
        status = self.git("status", "--porcelain").stdout
        self.assertIn("?? sim/output-voltage-tc/records-archive/", status)
        self.assertTrue(report_mod.working_tree_dirty(self.root))

    def test_working_tree_dirty_ignores_a_non_manifest_artifact_path(self):
        # Provenance ignores the artifact directory whole, so a changed
        # non-manifest file under it is not a modified input either (the
        # linter's manifest rule protects only *.manifest.json -- a different
        # scope, deliberately).
        artifacts = self.root / "manifests" / "artifacts"
        artifacts.mkdir(parents=True)
        (artifacts / "README.md").write_text("v1\n")
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", "add the artifact directory")
        (artifacts / "README.md").write_text("v2\n")
        (artifacts / "output-voltage-tc-20260731-112754-861c7a8.manifest.json").write_text("{}\n")
        self.assertEqual(
            self.git("status", "--porcelain").stdout.splitlines(),
            [
                " M manifests/artifacts/README.md",
                "?? manifests/artifacts/output-voltage-tc-20260731-112754-861c7a8.manifest.json",
            ],
        )
        self.assertFalse(report_mod.working_tree_dirty(self.root))

        # Control: a sibling of the artifact directory is not covered.
        sibling = self.root / "manifests" / "artifacts-extra"
        sibling.mkdir()
        (sibling / "thing.bin").write_text("bytes\n")
        status = self.git("status", "--porcelain").stdout
        self.assertIn("?? manifests/artifacts-extra/", status)
        self.assertTrue(report_mod.working_tree_dirty(self.root))

    def test_working_tree_dirty_ignore_matches_leading_space_first_line(self):
        # Issue #100: an unstaged ` M` entry sorting first must keep its
        # leading space, or `line[3:]` is off by one and the ignore misses.
        out = self.root / "flow" / "out"
        out.mkdir(parents=True)
        (out / "a.v").write_text("v1\n")
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", "add flow output")
        (out / "a.v").write_text("v2\n")
        ignore = re.compile(r"^flow/out/")
        self.assertFalse(report_mod.working_tree_dirty(self.root, ignore=ignore))
        (self.root / "README.md").write_text("changed\n")
        self.assertTrue(report_mod.working_tree_dirty(self.root, ignore=ignore))

    def test_git_provenance_falls_back_to_unknown_outside_a_git_checkout(self):
        outside = make_temp_dir(self)
        prov = report_mod.git_provenance(outside)
        self.assertEqual(prov["commit"], "unknown")
        self.assertEqual(prov["short"], "unknown")
        self.assertEqual(prov["branch"], "unknown")
        self.assertFalse(prov["dirty"])

    def test_git_identity_is_the_provenance_without_the_working_tree_scan(self):
        expected_commit = self.git("rev-parse", "HEAD").stdout.strip()
        (self.root / "README.md").write_text("changed\n")
        with mock.patch.object(report_mod, "working_tree_dirty") as scan:
            identity = report_mod.git_identity(self.root)
        scan.assert_not_called()
        prov = report_mod.git_provenance(self.root)
        self.assertEqual(identity, {key: prov[key] for key in ("commit", "short", "branch")})
        self.assertEqual(identity["commit"], expected_commit)
        self.assertTrue(prov["dirty"])

    def test_git_identity_falls_back_to_unknown_outside_a_git_checkout(self):
        outside = make_temp_dir(self)
        self.assertEqual(
            report_mod.git_identity(outside),
            {"commit": "unknown", "short": "unknown", "branch": "unknown"},
        )


class AllocateRecordIdTests(unittest.TestCase):
    """``report.allocate_record_id`` is the one record-id loop every
    writer shares (issue #779): the clock advances a second per occupied
    id, the caller's occupancy rule decides what "occupied" means, and an
    allocation that only mints an id never pays for the working-tree scan
    -- ``git status`` had nothing to feed, since the id carries the sha
    alone and the dirty flag lives in the record body a *recording* caller
    serializes.
    """

    def setUp(self):
        self.root, self.git = init_git_repo(self)
        (self.root / "README.md").write_text("seed\n")
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", "seed")
        self.short = self.git("rev-parse", "HEAD").stdout.strip()[:7]
        self.records = self.root / "sim" / "x" / "records"
        self.records.mkdir(parents=True)

    def id_at(self, seconds: int = 0) -> str:
        """The id an allocation mints ``seconds`` after the frozen clock."""
        return report_mod.format_record_id(self.short, FROZEN_UTC + _dt.timedelta(seconds=seconds))

    def test_default_allocation_skips_the_working_tree_scan(self):
        # Control: the tree *is* dirty, so a scan would have had an answer.
        (self.root / "README.md").write_text("changed\n")
        self.assertTrue(report_mod.working_tree_dirty(self.root))
        with (
            frozen_clock(),
            mock.patch.object(report_mod, "_git", wraps=report_mod._git) as git,
            mock.patch.object(report_mod, "working_tree_dirty") as scan,
        ):
            record_id = report_mod.allocate_record_id(self.root, self.records)
        self.assertEqual(record_id, self.id_at(0))
        scan.assert_not_called()
        # git_identity's two lookups, and nothing else: no ``status``.
        self.assertEqual([call.args[1] for call in git.call_args_list], ["rev-parse", "rev-parse"])

    def test_default_allocation_advances_past_occupied_markdown_records(self):
        for seconds in (0, 1):
            (self.records / f"{self.id_at(seconds)}.md").write_text("# taken\n")
        with frozen_clock():
            record_id = report_mod.allocate_record_id(self.root, self.records)
        self.assertEqual(record_id, self.id_at(2))

    def test_default_rule_ignores_artifacts_that_are_not_markdown_records(self):
        # A ``klt`` envelope (``<id>.*`` files) or yield campaign (``<id>/``)
        # of the same id is not a Markdown record: the harness's default
        # rule leaves that id to whichever writer owns those files.
        (self.records / f"{self.id_at(0)}.request.json").write_text("{}\n")
        (self.records / self.id_at(0)).mkdir()
        with frozen_clock():
            record_id = report_mod.allocate_record_id(self.root, self.records)
        self.assertEqual(record_id, self.id_at(0))

    def test_the_callers_occupied_rule_decides_the_collision(self):
        (self.records / self.id_at(0)).mkdir()
        (self.records / f"{self.id_at(1)}.md").write_text("# taken\n")

        def campaign_exists(directory, record_id):
            return (directory / record_id).exists()

        with frozen_clock():
            own_rule = report_mod.allocate_record_id(self.root, self.records, occupied=campaign_exists)
            default_rule = report_mod.allocate_record_id(self.root, self.records)
        # The directory at +0s is occupied for the caller's rule alone; the
        # Markdown record at +1s for the default rule alone.
        self.assertEqual(own_rule, self.id_at(1))
        self.assertEqual(default_rule, self.id_at(0))

    def test_explicit_inputs_allocate_without_touching_git_or_the_clock(self):
        git = {"commit": "c" * 40, "short": "abc1234", "branch": "main", "dirty": True}
        with (
            mock.patch.object(report_mod, "_git") as git_calls,
            mock.patch.object(report_mod._dt, "datetime") as clock,
        ):
            record_id = report_mod.allocate_record_id(
                self.root, self.records, when=FROZEN_UTC, git=git
            )
        git_calls.assert_not_called()
        clock.now.assert_not_called()
        self.assertEqual(record_id, "20261221-060000-abc1234")

    def test_allocation_falls_back_to_unknown_outside_a_git_checkout(self):
        outside = make_temp_dir(self)
        with frozen_clock():
            record_id = report_mod.allocate_record_id(outside, outside)
        self.assertEqual(record_id, "20261221-060000-unknown")


class EvidenceLayoutContractTests(unittest.TestCase):
    """The writer and the checker share one ``sim/`` evidence layout.

    ``report.py``'s provenance ignore pattern and ``evidence_lint.py``'s
    capture pattern are both derived from the linter's directory constants,
    so a directory change cannot make a run's own outputs count as modified
    inputs, or make the writer emit paths the linter skips. The match scopes
    stay different on purpose: the linter needs the path *below* the
    directory to validate it, while provenance must also accept the bare
    directory ``git status --porcelain`` prints for untracked output.
    """

    def test_report_reuses_the_linter_layout_constants(self):
        for name in ("RECORDS_DIR", "SNAPSHOT_DIR", "CORNERS_DIR", "MANIFEST_DIR"):
            with self.subTest(constant=name):
                self.assertIs(getattr(report_mod, name), getattr(lint_mod, name))

    def test_both_path_patterns_derive_from_the_shared_directory_prefix(self):
        evidence_dirs = (lint_mod.RECORDS_DIR, lint_mod.SNAPSHOT_DIR, lint_mod.CORNERS_DIR)
        expected_prefix = r"sim/(?P<slug>[^/]+)/(?P<kind>%s)/" % "|".join(
            re.escape(d) for d in evidence_dirs
        )
        self.assertEqual(lint_mod.EVIDENCE_DIR_PREFIX, expected_prefix)
        self.assertEqual(lint_mod.EVIDENCE_PATH_RE.pattern, rf"^{expected_prefix}(?P<rest>.+)$")
        self.assertEqual(
            report_mod._EVIDENCE_PATH_RE.pattern,
            rf"^(?:{expected_prefix}|{re.escape(lint_mod.MANIFEST_DIR)}/)",
        )

    def test_provenance_and_linter_agree_on_which_paths_are_evidence(self):
        # path, directory the linter validates below (None: not captured),
        # whether provenance ignores it, whether the manifest rule protects it
        record_id = "20260731-112754-861c7a8"
        cases = [
            (f"sim/x/records/{record_id}.md", "records", True, False),
            (f"sim/x/records/{record_id}.job.json", "records", True, False),
            (f"sim/x/netlist-snapshots/{record_id}.spice", "netlist-snapshots", True, False),
            (f"sim/x/corners/{record_id}/tt_27c_3.30v.log", "corners", True, False),
            (f"sim/x/records/nested/{record_id}.md", "records", True, False),
            # An untracked directory as git collapses it: no filename below.
            ("sim/x/records/", None, True, False),
            ("sim/x/netlist-snapshots/", None, True, False),
            ("sim/x/corners/", None, True, False),
            ("manifests/artifacts/", None, True, False),
            # Under the artifact directory only a manifest is protected.
            (f"manifests/artifacts/x-{record_id}.manifest.json", None, True, True),
            ("manifests/artifacts/README.md", None, True, False),
            ("manifests/artifacts/extra/thing.bin", None, True, False),
            # Neighbours sharing only a name prefix are inputs like any other.
            ("sim/x/testbench/tb.json", None, False, False),
            (f"sim/x/records-archive/{record_id}.md", None, False, False),
            ("sim/x/corners-old/tt_27c_3.30v.log", None, False, False),
            ("sim/harness/report.py", None, False, False),
            ("sim/README.md", None, False, False),
            ("manifests/artifacts-extra/x.manifest.json", None, False, False),
            ("manifests/README.md", None, False, False),
            (f"flow/tmds_encoder/records/{record_id}.md", None, False, False),
            (f"records/{record_id}.md", None, False, False),
        ]
        for path, kind, ignored, protected in cases:
            with self.subTest(path=path):
                match = lint_mod.EVIDENCE_PATH_RE.match(path)
                self.assertEqual(match.group("kind") if match else None, kind)
                if match:
                    self.assertEqual(
                        f"sim/{match.group('slug')}/{match.group('kind')}/{match.group('rest')}",
                        path,
                    )
                self.assertEqual(bool(report_mod._EVIDENCE_PATH_RE.match(path)), ignored)
                self.assertEqual(bool(lint_mod.MANIFEST_PATH_RE.match(path)), protected)


class ComposeDeckSaveLineTests(unittest.TestCase):
    """Issue #154: ``compose_deck`` emits an explicit ``.save`` line naming
    only the vectors ``tb.measure``'s expressions actually reference,
    instead of relying on ngspice's default of saving every node -- see
    ``sim/harness/runner.py``'s own module docstring for why (the "memory
    required ... is more than memory available" allocation guard on a
    large post-layout-extracted DUT). No PDK, no ngspice: ``compose_deck``
    only renders text, it does not invoke ngspice or read the netlist
    fragment/PDK files it names.
    """

    def _tb(self, measure: dict) -> tb_mod.Testbench:
        return load_testbench(
            self, {"netlist": "frag.spice", "measure": measure, "analyses": ["op"]}
        )

    def test_measure_vector_refs_collects_let_expression_vectors(self):
        tb = self._tb({"swing": "vecmax(v(outp))-vecmin(v(outn))", "icc": "i(vsens)"})
        self.assertEqual(
            runner_mod._measure_vector_refs(tb), ["v(outp)", "v(outn)", "i(vsens)"]
        )

    def test_measure_vector_refs_collects_raw_meas_fragment_vectors(self):
        # A "TRIG ... TARG ..." raw meas fragment (rise/fall time), not a
        # `let` vector expression -- both forms must be scanned.
        tb = self._tb(
            {"trise": "TRIG v(vdiff) VAL=-0.4 RISE=1 TARG v(vdiff) VAL=0.4 RISE=1"}
        )
        self.assertEqual(runner_mod._measure_vector_refs(tb), ["v(vdiff)"])

    def test_measure_vector_refs_deduplicates_in_first_seen_order(self):
        tb = self._tb(
            {
                "a": "v(x)-v(y)",
                "b": "v(y)-v(x)",
                "c": "v(z)",
            }
        )
        self.assertEqual(runner_mod._measure_vector_refs(tb), ["v(x)", "v(y)", "v(z)"])

    def test_measure_vector_refs_is_case_insensitive_and_comma_tolerant(self):
        # A differential two-terminal probe V(a,b) must be captured whole,
        # not split into two single-terminal refs, and V()/I() in any case
        # must both be recognized.
        tb = self._tb({"vdiff": "V(a,b)", "icc": "I(Vsens)"})
        self.assertEqual(runner_mod._measure_vector_refs(tb), ["V(a,b)", "I(Vsens)"])

    def test_compose_deck_emits_save_line_naming_every_referenced_vector(self):
        tb = self._tb({"swing": "v(outp)-v(outn)"})
        deck = runner_mod.compose_deck(tb, fake_pdk(), make_point())
        self.assertIn("save v(outp) v(outn)", deck)

    def test_compose_deck_save_line_precedes_the_analysis_line(self):
        # ngspice's `save` must be issued before the `.tran`/`.op`/etc.
        # analysis it applies to, or nothing is actually restricted.
        tb = self._tb({"swing": "v(outp)-v(outn)"})
        deck = runner_mod.compose_deck(tb, fake_pdk(), make_point())
        lines = deck.splitlines()
        save_idx = next(i for i, line in enumerate(lines) if line.strip().startswith("save "))
        op_idx = next(i for i, line in enumerate(lines) if line.strip() == "op")
        self.assertLess(save_idx, op_idx)

    def test_compose_deck_save_line_does_not_change_which_measurements_are_printed(self):
        # The optimization must be invisible to every downstream `let`/`meas`
        # line -- same measure keys, same `print m_<name>` lines, regardless
        # of whether `.save` narrows what ngspice additionally stores.
        tb = self._tb(
            {
                "swing": "v(outp)-v(outn)",
                "trise": "TRIG v(vdiff) VAL=-0.4 RISE=1 TARG v(vdiff) VAL=0.4 RISE=1",
            }
        )
        deck = runner_mod.compose_deck(tb, fake_pdk(), make_point())
        self.assertIn("let m_swing = v(outp)-v(outn)", deck)
        self.assertIn(
            "meas tran m_trise TRIG v(vdiff) VAL=-0.4 RISE=1 TARG v(vdiff) VAL=0.4 RISE=1",
            deck,
        )
        self.assertIn("print m_swing", deck)
        # trise is a raw `meas` fragment -- it prints via `meas` itself, no
        # separate `print` line (see compose_deck's own comment).
        self.assertNotIn("print m_trise", deck)


class ComposeDeckMeasurementOrderTests(unittest.TestCase):
    """Issue #609: ``compose_deck`` classifies each ``tb.measure`` entry once.

    An entry is either a raw ``meas`` fragment (``TRIG ...``, which prints its
    own ``m_<name>`` result) or a ``let`` vector expression (which needs a
    following ``print m_<name>``). The deck keeps its two-block layout --
    every declaration in manifest order, then every ``print`` in manifest
    order -- but one pass over ``tb.measure`` now decides both halves: the
    branch that emits a ``let`` also collects its ``print``. These tests pin
    the rendered control block so the single pass stays byte-identical to the
    two-pass deck it replaced, and count the classifications.

    Text-only: ``compose_deck`` renders a string, it does not invoke ngspice
    or read the PDK/netlist files it names.
    """

    RAW_TRISE = "TRIG v(vdiff) VAL=-0.4 RISE=1 TARG v(vdiff) VAL=0.4 RISE=1"
    RAW_TFALL = "trig v(vd) VAL=0.4 FALL=1 TARG v(vd) VAL=-0.4 FALL=1"

    def _tb(self, analyses: list, measure: dict) -> tb_mod.Testbench:
        return load_testbench(
            self, {"netlist": "frag.spice", "measure": measure, "analyses": analyses}
        )

    def _mixed_tb(self) -> tb_mod.Testbench:
        # Raw and vector entries interleaved, a raw entry first: the deck must
        # keep manifest order for the declarations and print only the vectors.
        return self._tb(
            ["tran 2e-12 20e-9"],
            {
                "trise": self.RAW_TRISE,
                "swing": "vecmax(v(outp))-vecmin(v(outn))",
                "tfall": self.RAW_TFALL,
                "icc": "i(vsens)",
            },
        )

    def _vector_only_tb(self) -> tb_mod.Testbench:
        return self._tb(
            ["op"], {"vout": "v(out)", "icc": "i(vsens)", "vdiff": "V(a,b)"}
        )

    @staticmethod
    def _control_block(deck: str) -> list[str]:
        lines = deck.splitlines()
        return lines[lines.index(".control") : lines.index(".endc") + 1]

    def test_mixed_bench_renders_each_declaration_then_each_print(self):
        deck = runner_mod.compose_deck(self._mixed_tb(), fake_pdk(), make_point())
        self.assertEqual(
            self._control_block(deck),
            [
                ".control",
                "set numdgt=10",
                "set noaskquit",
                "  save v(vdiff) v(outp) v(outn) v(vd) i(vsens)",
                "  tran 2e-12 20e-9",
                f"  meas tran m_trise {self.RAW_TRISE}",
                "  let m_swing = vecmax(v(outp))-vecmin(v(outn))",
                f"  meas tran m_tfall {self.RAW_TFALL}",
                "  let m_icc = i(vsens)",
                "  print m_swing",
                "  print m_icc",
                ".endc",
            ],
        )

    def test_vector_only_bench_renders_each_let_then_each_print(self):
        deck = runner_mod.compose_deck(self._vector_only_tb(), fake_pdk(), make_point())
        self.assertEqual(
            self._control_block(deck),
            [
                ".control",
                "set numdgt=10",
                "set noaskquit",
                "  save v(out) i(vsens) V(a,b)",
                "  op",
                "  let m_vout = v(out)",
                "  let m_icc = i(vsens)",
                "  let m_vdiff = V(a,b)",
                "  print m_vout",
                "  print m_icc",
                "  print m_vdiff",
                ".endc",
            ],
        )

    def test_raw_only_bench_emits_no_print_line(self):
        # A `meas` prints "m_<name> = ..." itself; with no vector entry in the
        # manifest the deck must carry no `print` command at all.
        tfall = "TRIG v(vdiff) VAL=0.4 FALL=1 TARG v(vdiff) VAL=-0.4 FALL=1"
        tb = self._tb(["tran 2e-12 20e-9"], {"trise": self.RAW_TRISE, "tfall": tfall})
        block = self._control_block(
            runner_mod.compose_deck(tb, fake_pdk(), make_point())
        )
        self.assertEqual(
            [line for line in block if line.startswith("  meas ")],
            [f"  meas tran m_trise {self.RAW_TRISE}", f"  meas tran m_tfall {tfall}"],
        )
        self.assertEqual([line for line in block if line.startswith("  print ")], [])

    def test_every_print_follows_every_declaration(self):
        # A `let` must be able to read any vector an earlier declaration made,
        # and a `print` must see its own `let`: all declarations first, then
        # all prints, whatever the manifest's interleaving.
        for tb in (self._mixed_tb(), self._vector_only_tb()):
            with self.subTest(measure=list(tb.measure)):
                deck = runner_mod.compose_deck(tb, fake_pdk(), make_point())
                commands = [
                    line
                    for line in deck.splitlines()
                    if line.startswith(("  let ", "  meas ", "  print "))
                ]
                prints = [
                    i for i, line in enumerate(commands) if line.startswith("  print ")
                ]
                self.assertEqual(
                    prints,
                    list(range(len(commands) - len(prints), len(commands))),
                )

    def test_each_expression_is_classified_once(self):
        # The composer used to walk `tb.measure` twice -- once to choose the
        # declaration, once to decide on a `print` -- re-classifying every
        # expression. One pass must classify each entry exactly once, in
        # manifest order.
        tb = self._mixed_tb()
        with mock.patch.object(
            runner_mod, "_is_raw_meas_expr", wraps=runner_mod._is_raw_meas_expr
        ) as classify:
            runner_mod.compose_deck(tb, fake_pdk(), make_point())
        expected = [mock.call(expr) for expr in tb.measure.values()]
        self.assertEqual(classify.call_args_list, expected)


class NoinitOptionTests(unittest.TestCase):
    """Issue #305: both netlist-assembly paths emit ``.options noinit`` so
    ngspice stops printing its operating-point node table into every log --
    76.8 MB of the 92.7 MB this repo's 1211 committed logs hold, a table
    nothing in the tree reads. ``runner.compose_deck`` (local) and
    ``batch.compose_body`` (batch) must agree, and a testbench must be able
    to keep the table.

    Text-only: ``compose_deck``/``compose_body`` render strings, they do not
    invoke ngspice or read the PDK/netlist files they name.
    """

    def test_both_backends_emit_noinit_by_default(self):
        deck_opts, body_opts = both_options_lines(self)
        self.assertIn(".options noinit", deck_opts)
        self.assertIn(".options noinit", body_opts)

    def test_both_backends_emit_the_same_options_block(self):
        # The anti-drift assertion: one helper feeds both paths, so a deck and
        # a batch body can never disagree about what they ask ngspice for.
        deck_opts, body_opts = both_options_lines(self, 
            rates_mbps=[742.5],
            transient={
                "tstep_s": 1e-11,
                "tstop_s": 6.1e-08,
                "tmax_s": 2e-11,
                "reltol": 1e-06,
                "abstol": 1e-09,
                "vntol": 1e-06,
            },
            analyses=["tran 10e-12 61e-9 0 20e-12"],
        )
        self.assertEqual(deck_opts, body_opts)

    def test_noinit_follows_the_declared_transient_tolerances(self):
        # The directive is appended after the tolerances, so the existing
        # reltol/abstol/vntol provenance lines are unchanged and still present.
        deck_opts, body_opts = both_options_lines(self, 
            rates_mbps=[742.5],
            transient={
                "tstep_s": 1e-11,
                "tstop_s": 6.1e-08,
                "tmax_s": 2e-11,
                "reltol": 1e-06,
                "abstol": 1e-09,
                "vntol": 1e-06,
            },
            analyses=["tran 10e-12 61e-9 0 20e-12"],
        )
        for opts in (deck_opts, body_opts):
            self.assertEqual(
                opts,
                [
                    ".options reltol=1e-06",
                    ".options abstol=1e-09",
                    ".options vntol=1e-06",
                    ".options noinit",
                ],
            )

    def test_a_manifest_options_entry_keeps_its_place_and_wording(self):
        deck_opts, body_opts = both_options_lines(self, options=["gmin=1e-13", "method=gear"])
        for opts in (deck_opts, body_opts):
            self.assertEqual(
                opts,
                [".options gmin=1e-13", ".options method=gear", ".options noinit"],
            )

    def test_noinit_zero_manifest_entry_keeps_the_op_point_table(self):
        # ngspice's `noinit` is a presence-only flag -- `.options noinit=0`
        # suppresses the table exactly as `.options noinit` does -- so the
        # opt-out has to be consumed by the harness, never passed through.
        deck_opts, body_opts = both_options_lines(self, options=["noinit=0"])
        for opts in (deck_opts, body_opts):
            self.assertEqual(opts, [])

    def test_noinit_zero_opt_out_is_whitespace_and_case_insensitive(self):
        deck_opts, body_opts = both_options_lines(self, options=[" NoInit = 0 "])
        for opts in (deck_opts, body_opts):
            self.assertEqual(opts, [])

    def test_noinit_zero_opt_out_leaves_other_declared_options_alone(self):
        deck_opts, body_opts = both_options_lines(self, options=["gmin=1e-13", "noinit=0"])
        for opts in (deck_opts, body_opts):
            self.assertEqual(opts, [".options gmin=1e-13"])

    def test_a_testbench_wording_noinit_itself_is_not_given_a_second_one(self):
        deck_opts, body_opts = both_options_lines(self, options=["noinit"])
        for opts in (deck_opts, body_opts):
            self.assertEqual(opts, [".options noinit"])

    def test_an_explicitly_worded_noinit_keeps_its_place_and_wording(self):
        deck_opts, body_opts = both_options_lines(
            self, options=["gmin=1e-13", "NoInit", "method=gear"]
        )
        for opts in (deck_opts, body_opts):
            self.assertEqual(
                opts,
                [".options gmin=1e-13", ".options NoInit", ".options method=gear"],
            )

    def test_each_option_is_normalized_once(self):
        options = ["method=gear", "maxord=2", " REFTRACE = 1 "]
        tb = options_testbench(self, options=options)
        with mock.patch.object(
            runner_mod, "_normalized_option", wraps=runner_mod._normalized_option
        ) as normalize:
            runner_mod.compose_deck(tb, fake_pdk(), make_point())
        expected = [mock.call(option) for option in options]
        self.assertEqual(normalize.call_args_list, expected)

    def test_noinit_does_not_change_which_measurements_are_printed(self):
        # The suppression must be invisible to every `let`/`print`/`meas`
        # line -- the `m_*` lines are what `_MEASURE_RE` parses out of the log.
        tb = options_testbench(
            self,
            measure={
                "swing": "v(outp)-v(outn)",
                "trise": "TRIG v(vd) VAL=-0.4 RISE=1 TARG v(vd) VAL=0.4 RISE=1",
            },
        )
        deck = runner_mod.compose_deck(tb, fake_pdk(), make_point())
        self.assertIn("let m_swing = v(outp)-v(outn)", deck)
        self.assertIn("print m_swing", deck)
        self.assertIn(
            "meas tran m_trise TRIG v(vd) VAL=-0.4 RISE=1 TARG v(vd) VAL=0.4 RISE=1",
            deck,
        )

    def test_noinit_precedes_the_control_block(self):
        # `.options` is a deck-level directive: it must land before `.control`,
        # not inside it.
        tb = options_testbench(self)
        deck = runner_mod.compose_deck(tb, fake_pdk(), make_point())
        lines = deck.splitlines()
        noinit_idx = lines.index(".options noinit")
        self.assertLess(noinit_idx, lines.index(".control"))


class ProgressTraceFilterTests(unittest.TestCase):
    """Issue #317: the log write path drops ngspice's `` Reference value :
    <float>`` transient solver progress trace. It is not suppressible by any
    netlist directive, so the two write sites through which raw ngspice text
    reaches a log -- ``runner.run_point`` (local backend) and
    ``report.write_device_corner_log`` (device-level evidence plumbing) --
    both go through one shared ``runner.filter_progress_trace``. The batch
    backend is deliberately uncovered: its log is a klt CLI wrapper around
    klt's own JSON report, and raw ngspice text never reaches that write.

    Fixture text only, never a live run: the trace is non-deterministic
    run-to-run (the same deck printed 5 lines then 4 at different times,
    issue #317), so any assertion on a live run's line count would be flaky
    by construction.
    """

    TRACE_LINES = [
        " Reference value :  4.83720e+00\n",
        " Reference value :  2.15000e-03\n",
        " Reference value :  9.99851e+02\n",
        " Reference value :  1.00000e-09\n",
    ]

    # Every line class the filter must preserve byte for byte: the title,
    # the temp/solver lines, every `Warning:`/`Error:` line, every `m_*`
    # line (`let`/`print` form and `meas` form alike) and `No. of Data
    # Rows`. Modelled on a committed corner log.
    KEPT_LINES = [
        "\n",
        "Note: No compatibility mode selected!\n",
        "\n",
        "Circuit: * cml-driver-eye @ tt_27c_3.30v_742p5mbps"
        " -- generated by sim/harness, do not edit\n",
        "\n",
        "Doing analysis at TEMP = 27.000000 and TNOM = 27.000000\n",
        "\n",
        "Using SPARSE 1.3 as Direct Linear Solver\n",
        "Warning: diode_nd2ps_06v0: IKR too small - model effect disabled!\n",
        "Error: unknown vector v(nonsense)\n",
        "m_trise  = 8.00000e-10 targ=6.10e-08 trig=6.02e-08\n",
        "m_swing_dc = 5.0449668753e-01\n",
        "No. of Data Rows : 1234\n",
        "Note: Simulation executed from .control section \n",
    ]

    def _fixture(self) -> tuple[str, str]:
        """A committed-log-shaped ngspice output, and the exact text that
        must survive it: the same kept lines, in the same order, with the
        trace lines gone and every other byte unchanged."""
        kept, trace = list(self.KEPT_LINES), list(self.TRACE_LINES)
        pieces = (
            kept[0:3]
            + trace[0:2]
            + kept[3:7]
            + [trace[2]]
            + kept[7:11]
            + [trace[3]]
            + kept[11:]
        )
        return "".join(pieces), "".join(kept)

    def test_trace_lines_are_dropped_and_the_rest_is_byte_identical(self):
        fixture, expected = self._fixture()
        self.assertEqual(runner_mod.filter_progress_trace(fixture), expected)

    def test_every_kept_line_survives_byte_for_byte(self):
        fixture, _ = self._fixture()
        filtered = runner_mod.filter_progress_trace(fixture)
        for line in self.KEPT_LINES:
            self.assertIn(line, filtered)

    def test_text_without_trace_lines_is_byte_identical(self):
        text = "".join(self.KEPT_LINES)
        self.assertEqual(runner_mod.filter_progress_trace(text), text)

    def test_a_line_merely_containing_the_phrase_survives(self):
        # Negative match: the anchor is the *whole line*, leading space
        # through end of line. A warning quoting the phrase, or the phrase
        # under any spacing/sign/number-shape variation, must come through
        # untouched -- this is what stops the filter widening silently.
        near_misses = [
            "Reference value :  1.00000e+00\n",  # no leading space
            " Reference value : 1.00000e+00\n",  # one space after the colon
            " Reference value :  1.00000e+00 \n",  # trailing space
            "Warning: last Reference value :  1.00000e+00 was negative\n",
            " Reference value :  -1.00000e+00\n",  # negative mantissa
            " Reference value :  1e+00\n",  # no fractional part
        ]
        text = "".join(near_misses)
        self.assertEqual(runner_mod.filter_progress_trace(text), text)

    def test_empty_text_passes_through(self):
        # A run whose ngspice output was empty wrote an empty log before
        # this filter existed too; the filter adds no new empty-log path
        # beyond the trace-only degenerate case documented on the helper.
        self.assertEqual(runner_mod.filter_progress_trace(""), "")

    def test_only_trace_lines_filters_to_empty(self):
        # Documented degenerate case: the evidence store's non-empty guard
        # rejects the result loudly at ingest, exactly as it rejects an
        # ngspice run that printed nothing at all.
        self.assertEqual(
            runner_mod.filter_progress_trace("".join(self.TRACE_LINES)), ""
        )

    def test_keep_true_returns_the_text_verbatim(self):
        fixture, _ = self._fixture()
        self.assertEqual(
            runner_mod.filter_progress_trace(fixture, keep=True), fixture
        )


class ProgressTraceOptionTests(unittest.TestCase):
    """Issue #317: the ``"reftrace=1"`` manifest ``options`` entry keeps the
    solver progress trace. It is consumed by ``_prepare_options`` -- never
    emitted, since ngspice has no directive for it -- exactly the way
    ``"noinit=0"`` is consumed for the node table (issue #305), so both
    escape hatches share the one mechanism: a manifest ``options`` entry.
    """

    def test_reftrace_entry_is_consumed_not_emitted(self):
        deck_opts, body_opts = both_options_lines(self, options=["reftrace=1"])
        for opts in (deck_opts, body_opts):
            self.assertEqual(opts, [".options noinit"])

    def test_reftrace_entry_is_whitespace_and_case_insensitive(self):
        deck_opts, body_opts = both_options_lines(self, options=[" RefTrace = 1 "])
        for opts in (deck_opts, body_opts):
            self.assertEqual(opts, [".options noinit"])

    def test_reftrace_composes_with_the_noinit_zero_hatch(self):
        deck_opts, body_opts = both_options_lines(self, options=["noinit=0", "reftrace=1"])
        for opts in (deck_opts, body_opts):
            self.assertEqual(opts, [])

    def test_reftrace_leaves_an_explicitly_worded_noinit_in_place(self):
        deck_opts, body_opts = both_options_lines(
            self, options=["reftrace=1", "NoInit", "gmin=1e-13"]
        )
        for opts in (deck_opts, body_opts):
            self.assertEqual(opts, [".options NoInit", ".options gmin=1e-13"])

    def test_a_consumed_entry_keeps_duplicates_order_and_the_default(self):
        deck_opts, body_opts = both_options_lines(
            self, options=["gmin=1e-13", " RefTrace = 1 ", "gmin=1e-13", "method=gear"]
        )
        for opts in (deck_opts, body_opts):
            self.assertEqual(
                opts,
                [
                    ".options gmin=1e-13",
                    ".options gmin=1e-13",
                    ".options method=gear",
                    ".options noinit",
                ],
            )

    def test_local_grid_classifies_options_once_and_matches_standalone_output(self):
        points = [make_point(temp_c=t) for t in (-40.0, 125.0)]
        pdk = fake_pdk()
        trace = " Reference value :  1.234e-09\n"
        measurement = "m_vout = 3.3\n"
        proc = subprocess.CompletedProcess([], 0, trace + measurement, "warning\n")
        for options, expected_log in (
            (["method=gear"], measurement + "\nwarning\n"),
            (["NoInit = 0", " REFTRACE = 1 "], proc.stdout + "\n" + proc.stderr),
        ):
            with self.subTest(options=options), mock.patch.object(
                runner_mod.subprocess, "run", return_value=proc
            ):
                tb = options_testbench(self, options=options)
                workdir = make_temp_dir(self)
                standalone = workdir / "standalone"
                runner_mod.run_point(tb, pdk, points[0], standalone)
                log = (standalone / f"{points[0].corner_id}.log").read_bytes()
                self.assertEqual(log, expected_log.encode())
                with mock.patch.object(
                    runner_mod, "_normalized_option", wraps=runner_mod._normalized_option
                ) as normalize:
                    results = runner_mod.run_grid(tb, pdk, points, workdir, jobs=2)
                self.assertEqual(normalize.call_args_list, [mock.call(o) for o in options])
                for result in results:
                    deck = runner_mod.compose_deck(tb, pdk, result.point)
                    self.assertEqual((workdir / result.deck).read_bytes(), deck.encode())
                    self.assertEqual((workdir / result.log).read_bytes(), log)


def _options_lines(text: str) -> list[str]:
    """The ``.options`` lines of a composer's output."""
    return [ln.strip() for ln in text.splitlines() if ln.strip().startswith(".options")]


def _method_lines(text: str) -> list[str]:
    """The ``.options method=`` lines of a composer's output."""
    return [ln for ln in _options_lines(text) if ln.startswith(".options method=")]


#: A one-rate transient manifest whose options name no integration method:
#: the shape ``--solver-method`` is for.
SOLVER_METHOD_TRANSIENT = {
    "rates_mbps": [742.5],
    "transient": {"tstep_s": 2e-12, "tstop_s": 5e-9, "reltol": 1e-6},
    "analyses": [SHORT_TRAN_LINE],
}


class SolverMethodOptionTests(unittest.TestCase):
    """Issue #796: ``--solver-method`` opts a run into ngspice's ``trap`` or
    ``gear`` transient integration through the one shared
    ``_prepare_options``, so the local deck, the batch body and the envelope
    body cannot disagree on the method a deck asks for. Absent, nothing
    renders differently -- every bench's decks and the cited schematic
    envelopes stay byte-identical -- which is what lets a pre-/post-layout
    pair run matched without re-qualifying the signoff baseline (the issue's
    option (a)). The simulator probe uses a small PDK-free circuit.
    """

    def _bench(self, *, solver_method: str | None = None, **extra) -> tb_mod.Testbench:
        """A transient bench with a DUT, loaded through the real loader with
        ``--solver-method``'s value when one is given."""
        plain = dut_testbench(self, **{**SOLVER_METHOD_TRANSIENT, **extra})[0]
        if solver_method is None:
            return plain
        return tb_mod.load(plain.directory, solver_method=solver_method)

    def _all_paths(self, tb: tb_mod.Testbench) -> tuple[list[str], list[str], list[str]]:
        """``.options`` lines of the local deck, the batch body and the
        envelope body for the same testbench."""
        pdk, point = fake_pdk(), make_point(rate_mbps=742.5)
        return (
            _options_lines(runner_mod.compose_deck(tb, pdk, point)),
            _options_lines(batch_mod.compose_body(tb, pdk, point)),
            _options_lines(envelope_mod.compose_body(tb, tb.directory)),
        )

    def test_absent_flag_renders_no_method_line_on_any_path(self):
        deck, body, envelope = self._all_paths(self._bench(options=["gmin=1e-13"]))
        expected = [".options gmin=1e-13", ".options reltol=1e-06", ".options noinit"]
        self.assertEqual((deck, body, envelope), (expected, expected, expected))

    def test_gear_is_emitted_exactly_once_on_all_three_paths(self):
        deck, body, envelope = self._all_paths(self._bench(solver_method="gear"))
        for path, opts in zip(("deck", "batch body", "envelope body"), (deck, body, envelope)):
            self.assertEqual(_method_lines("\n".join(opts)), [".options method=gear"], path)
            self.assertEqual(opts.count(".options method=gear"), 1, path)

    def test_trap_is_emitted_exactly_once_on_all_three_paths(self):
        for opts in self._all_paths(self._bench(solver_method="trap")):
            self.assertEqual(_method_lines("\n".join(opts)), [".options method=trap"])

    def test_the_method_line_follows_the_other_options(self):
        deck, body, envelope = self._all_paths(
            self._bench(solver_method="gear", options=["gmin=1e-13"])
        )
        expected = [
            ".options gmin=1e-13",
            ".options reltol=1e-06",
            ".options noinit",
            ".options method=gear",
        ]
        self.assertEqual((deck, body, envelope), (expected, expected, expected))

    def test_a_bench_wording_noinit_itself_keeps_its_wording_beside_the_method(self):
        deck, body, _ = self._all_paths(
            self._bench(solver_method="gear", options=["NoInit"])
        )
        for opts in (deck, body):
            self.assertEqual(opts, [".options NoInit", ".options reltol=1e-06", ".options method=gear"])

    def test_the_method_line_follows_both_includes_on_every_path(self):
        tb = self._bench(solver_method="gear")
        point, pdk = make_point(rate_mbps=742.5), fake_pdk()
        for text in (
            runner_mod.compose_deck(tb, pdk, point),
            batch_mod.compose_body(tb, pdk, point),
            envelope_mod.compose_body(tb, tb.directory),
        ):
            self.assertGreater(text.index(".options method=gear"), text.rindex(".include"))

    @unittest.skipUnless(shutil.which("ngspice"), "ngspice is needed to query the integrator")
    def test_ngspice_reports_the_recorded_method_on_every_path(self):
        point = make_point(rate_mbps=742.5)
        pdk = metadata_pdk(self)
        pdk.design_include.parent.mkdir(parents=True)
        pdk.design_include.write_text("* empty design include\n")
        pdk.model_lib.write_text("".join(
            f".lib {section}\n.endl {section}\n" for section in point.corner.sections
        ))
        analysis = "tran 1e-9 4e-9"
        for selected, options, dut_option, bench_option, expected in (
            ("gear", [], ".options method=trap", "", "gear"),
            ("trap", [], "", ".option method=gear", "trap"),
            (None, ["reltol=1e-5 method=trap", "method=gear method=trap"], "", "", "gear"),
            (None, ["method=gear", "method=trap reltol=1e-5"], "", "", "trap"),
        ):
            tb = self._bench(
                analyses=[analysis], transient={"tstep_s": 1e-9, "tstop_s": 4e-9},
                options=options, dut_body=dut_option + "\n",
            )
            tb.netlist.write_text(f"V1 in 0 1\nR1 in out 1k\nC1 out 0 1p\n{bench_option}\n")
            tb = tb_mod.load(tb.directory, solver_method=selected)
            self.assertEqual(tb.provenance()["solver_method"], expected)
            local = runner_mod.compose_deck(tb, pdk, point)
            control = f".control\n{analysis}\noption\nquit\n.endc\n.end\n"
            for path, deck in (
                ("local", local.replace(".endc", "option\nquit\n.endc")),
                ("batch", batch_mod.compose_body(tb, pdk, point) + control),
                ("envelope", envelope_mod.compose_body(tb, tb.directory) + control),
            ):
                with self.subTest(path=path, selected=selected, options=options):
                    run = subprocess.run(
                        ["ngspice", "-n", "-b"], input=deck, text=True,
                        capture_output=True, cwd=tb.directory, timeout=10,
                    )
                    self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                    label = "GEAR" if expected == "gear" else "TRAPEZOIDAL"
                    self.assertRegex(run.stdout, rf"(?im)^\s*Integration Method\s*=\s*{label}\s*$")

    def test_the_method_line_precedes_the_control_block(self):
        deck = runner_mod.compose_deck(self._bench(solver_method="gear"), fake_pdk(), make_point(rate_mbps=742.5))
        lines = deck.splitlines()
        self.assertLess(lines.index(".options method=gear"), lines.index(".control"))

    def test_the_method_line_changes_nothing_else_in_the_deck_or_body(self):
        plain = self._bench()
        geared = dataclasses.replace(plain, solver_method="gear")
        pdk, point = fake_pdk(), make_point(rate_mbps=742.5)
        for compose in (runner_mod.compose_deck, batch_mod.compose_body):
            with self.subTest(composer=compose.__module__):
                without = compose(plain, pdk, point).splitlines()
                with_method = compose(geared, pdk, point).splitlines()
                self.assertEqual(
                    [ln for ln in with_method if ln != ".options method=gear"], without
                )

    def test_an_unknown_method_is_refused_at_load(self):
        plain = self._bench()
        with self.assertRaises(ValueError) as refused:
            tb_mod.load(plain.directory, solver_method="euler")
        message = str(refused.exception)
        self.assertIn("--solver-method 'euler'", message)
        for accepted in ("trap", "gear"):
            self.assertIn(accepted, message)
        self.assertIn(str(plain.directory / tb_mod.MANIFEST_NAME), message)

    def test_the_cli_rejects_an_unknown_method(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as exit:
            cli_mod.build_parser().parse_args(["x", "--solver-method", "euler"])
        self.assertEqual(exit.exception.code, 2)
        self.assertIn("invalid choice", err.getvalue())

    def test_the_cli_hands_the_flag_to_the_loader(self):
        parser = cli_mod.build_parser()
        self.assertIsNone(parser.parse_args(["x"]).solver_method)
        self.assertEqual(
            parser.parse_args(["x", "--solver-method", "gear"]).solver_method, "gear"
        )
        seen = []
        load = tb_mod.load

        def spy(directory, dut=None, solver_method=None):
            seen.append((dut, solver_method))
            # Stop the run at the loader: nothing past it is under test here,
            # and ``main`` turns this into a clean exit.
            raise report_mod.RecordExists("loader spy")

        directory = str(self._bench().directory)
        with (
            mock.patch.object(tb_mod, "load", side_effect=spy),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            cli_mod.main([directory, "--solver-method", "gear"])
            cli_mod.main([directory, "--dut", "other.spice", "--solver-method", "trap"])
            cli_mod.main([directory])
        self.assertEqual(seen, [(None, "gear"), ("other.spice", "trap"), (None, None)])

    def test_a_manifest_method_entry_conflicts_with_the_flag(self):
        # Strict: a bench that selects its method at the manifest layer, where
        # the whole-grid envelope sees it, is never overridden or duplicated
        # from the command line -- whatever value the flag carries.
        for options in (
            ["method=trap"], ["method=gear"], [" Method = Gear "],
            ["gmin=1e-13", "method trap"], ["reltol=1e-5 METHOD=trap abstol=1e-12"],
        ):
            with self.subTest(options=options):
                plain = self._bench(options=options)
                with self.assertRaises(ValueError) as refused:
                    tb_mod.load(plain.directory, solver_method="gear")
                message = str(refused.exception)
                self.assertIn("--solver-method 'gear'", message)
                self.assertIn(repr(options[-1]), message)
                self.assertIn("two .options method=", message)
                self.assertIn(str(plain.directory / tb_mod.MANIFEST_NAME), message)

    def test_a_conflict_on_a_directly_built_testbench_is_refused_before_any_point_runs(self):
        # ``load`` is the early gate; ``_prepare_options`` is the authoritative
        # one for a Testbench built directly, and both grids and all three
        # composers pass through it before a worker or a byte is produced.
        tb = dataclasses.replace(self._bench(options=["method=trap"]), solver_method="gear")
        pdk, point = fake_pdk(), make_point(rate_mbps=742.5)
        workdir = make_temp_dir(self)
        with mock.patch.object(runner_mod, "_run_grid_points") as run_points:
            for grid in (runner_mod.run_grid, batch_mod.run_grid):
                with self.subTest(grid=grid.__module__), self.assertRaises(ValueError):
                    grid(tb, pdk, [point], workdir)
            run_points.assert_not_called()
        # ``run_grid`` seeds the scratch ``.spiceinit`` before it prepares the
        # options (``_ensure_local_startup``); no deck or log is ever written.
        self.assertEqual(sorted(workdir.glob("*.spice")), [])
        self.assertEqual(sorted(workdir.glob("*.log")), [])
        for compose in (
            runner_mod.compose_deck,
            batch_mod.compose_body,
            lambda t, *_: envelope_mod.compose_body(t, t.directory),
        ):
            with self.subTest(composer=compose.__module__), self.assertRaises(ValueError):
                compose(tb, pdk, point)
        with mock.patch.object(runner_mod.subprocess, "run") as ngspice:
            with self.assertRaises(ValueError):
                runner_mod.run_point(tb, pdk, point, workdir / "point")
            ngspice.assert_not_called()

    def test_an_unknown_method_on_a_directly_built_testbench_is_refused_too(self):
        tb = dataclasses.replace(self._bench(), solver_method="euler")
        with self.assertRaises(ValueError):
            runner_mod.compose_deck(tb, fake_pdk(), make_point(rate_mbps=742.5))

    def test_the_flag_on_a_bench_that_runs_no_tran_analysis_is_refused(self):
        # The method selects a transient integrator; on an op/ac bench the
        # deck directive would do nothing and the record would never show it.
        plain = options_testbench(self)
        with self.assertRaises(ValueError) as refused:
            tb_mod.load(plain.directory, solver_method="gear")
        self.assertIn("no 'tran' analysis", str(refused.exception))
        dc_bench = dataclasses.replace(
            tb_mod.load(SIM_DIR / "esd-clamp-cv"), solver_method="gear"
        )
        with self.assertRaises(ValueError):
            runner_mod._prepare_options(dc_bench)

    def test_a_per_rate_tran_window_accepts_the_flag(self):
        plain = per_rate_testbench(self)
        tb = tb_mod.load(plain.directory, solver_method="gear")
        for rate in tb.rates_mbps:
            deck = runner_mod.compose_deck(tb, fake_pdk(), make_point(rate_mbps=rate))
            self.assertEqual(_method_lines(deck), [".options method=gear"])

    def test_the_effective_method_comes_from_the_flag_or_the_manifest(self):
        self.assertEqual(self._bench(solver_method="gear").effective_solver_method, "gear")
        self.assertEqual(self._bench(options=["Method = Gear "]).effective_solver_method, "gear")
        self.assertEqual(self._bench().effective_solver_method, "")

    def test_manifest_method_follows_ngspice_option_precedence(self):
        for options, expected in (
            (["reltol=1e-5 method=gear"], "gear"),
            (["method=gear reltol=1e-5"], "gear"),
            (["method=trap", "method=gear"], "gear"),
            (["method=gear method=trap"], "gear"),
            (['reltol=1e-5, Method = "GEAR"'], "gear"),
            (["reltol=1e-5 ; method=gear", "xmethod=trap"], ""),
        ):
            with self.subTest(options=options):
                self.assertEqual(self._bench(options=options).effective_solver_method, expected)

    def test_provenance_names_the_effective_method_only_when_one_is_in_effect(self):
        self.assertEqual(self._bench(solver_method="gear").provenance()["solver_method"], "gear")
        self.assertEqual(self._bench(options=["method=trap"]).provenance()["solver_method"], "trap")
        self.assertNotIn("solver_method", self._bench().provenance())
        # The flag adds one key and touches nothing else.
        plain = self._bench()
        geared = dataclasses.replace(plain, solver_method="gear")
        self.assertEqual(
            {k: v for k, v in geared.provenance().items() if k != "solver_method"},
            plain.provenance(),
        )

    def test_transient_settings_name_the_method_only_when_one_is_in_effect(self):
        transient = {"tstep_s": 2e-12, "tstop_s": 5e-9}

        def settings(testbench: dict) -> str:
            record = {"grid": {"rates_mbps": [742.5]}, "testbench": testbench}
            lines = report_mod._operating_point_lines(record)
            return [ln for ln in lines if ln.startswith("- **Transient settings**")][0]

        self.assertIn("method=gear", settings({"transient": transient, "solver_method": "gear"}))
        self.assertNotIn("method=", settings({"transient": transient}))
        # A solver setting, so it follows the tolerances -- before any
        # per-rate window or stimulus pattern, which are not solver settings.
        self.assertTrue(
            settings({"transient": transient, "solver_method": "gear"}).endswith(
                "vntol=n/a method=gear"
            )
        )
        self.assertIn(
            "vntol=n/a method=gear tstop-per-rate=",
            settings(
                {
                    "transient": {
                        **transient,
                        "tstop_s_by_rate": {"742.5": 5e-9},
                        "pattern": "prbs7",
                    },
                    "solver_method": "gear",
                }
            ),
        )


class SolverMethodCliTests(unittest.TestCase):
    """Issue #796: the corner CLI threads ``--solver-method`` into the
    loaded testbench, names the effective method in its startup report and
    the record, and refuses a conflicting flag before any grid point runs."""

    def _bench(self, **extra) -> tb_mod.Testbench:
        return dut_testbench(self, **{**SOLVER_METHOD_TRANSIENT, **extra})[0]

    def _cli(self, tb: tb_mod.Testbench, *extra: str) -> dict:
        """The real CLI on ``tb``'s directory with every backend stubbed (the
        ``CliCoverageCheckTests`` recipe). Returns the exit code, captured
        output, the record ``build_record`` returned, and whether the grid
        was dispatched."""
        seen = {"record": None, "dispatched": False}
        build_record = report_mod.build_record

        def build(*args, **kwargs):
            seen["record"] = build_record(*args, **kwargs)
            return seen["record"]

        def grid(tb_, pdk_, points_, workdir_, **kwargs):
            seen["dispatched"] = True
            return [
                runner_mod.PointResult(
                    point=p, status="ok", measurements={"vout": 1.0}, dut_sha256=tb_.dut_sha256
                )
                for p in points_
            ]

        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(cli_mod, "find_pdk", return_value=fake_pdk()),
            mock.patch.object(runner_mod, "ngspice_version", return_value="ngspice-47"),
            mock.patch.object(runner_mod, "run_grid", side_effect=grid),
            mock.patch.object(batch_mod, "run_grid", side_effect=grid),
            mock.patch.object(report_mod, "build_record", side_effect=build),
            mock.patch.object(evidence_store_mod, "preflight"),
            mock.patch.object(
                evidence_store_mod, "store_run", return_value={"manifest": "m", "entries": []}
            ),
            mock.patch.object(report_mod, "write_netlist_snapshot", return_value=Path("s")),
            mock.patch.object(report_mod, "write_record", return_value=Path("r")),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = cli_mod.main([str(tb.directory), *extra])
        return {
            "code": code,
            "out": out.getvalue(),
            "err": err.getvalue(),
            "record": seen["record"],
            "dispatched": seen["dispatched"],
        }

    @staticmethod
    def _settings_line(record: dict) -> str:
        lines = report_mod._operating_point_lines(record)
        return [ln for ln in lines if ln.startswith("- **Transient settings**")][0]

    def test_the_startup_report_and_the_record_name_the_selected_method(self):
        run = self._cli(self._bench(), "--solver-method", "gear")
        self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
        self.assertTrue(run["dispatched"])
        self.assertIn("solver    : method=gear  (--solver-method, every point)", run["out"])
        self.assertEqual(run["record"]["testbench"]["solver_method"], "gear")
        self.assertIn("method=gear", self._settings_line(run["record"]))

    def test_rateless_transient_method_survives_markdown_rendering(self):
        tb = options_testbench(self, analyses=["tran 1n 4n"])
        for args in (("--solver-method", "gear"), ()):
            with self.subTest(args=args):
                run = self._cli(tb, *args)
                self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
                markdown = report_mod.render_record(run["record"], tb.experiment)
                self.assertNotIn("**Operating point**", markdown)
                if args:
                    self.assertIn("- **Transient settings**: method=gear\n", markdown)
                else:
                    self.assertNotIn("**Transient settings**", markdown)

    def test_a_manifest_named_method_is_reported_as_such(self):
        run = self._cli(self._bench(options=["method=gear"]))
        self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
        self.assertIn("solver    : method=gear  (manifest options)", run["out"])
        self.assertEqual(run["record"]["testbench"]["solver_method"], "gear")
        self.assertIn("method=gear (manifest options)", self._settings_line(run["record"]))

    def test_a_flag_free_run_reports_and_records_no_method(self):
        run = self._cli(self._bench())
        self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
        self.assertNotIn("solver    :", run["out"])
        self.assertNotIn("solver_method", run["record"]["testbench"])
        self.assertNotIn("method=", self._settings_line(run["record"]))

    def test_a_conflicting_flag_is_refused_before_the_grid_runs(self):
        run = self._cli(self._bench(options=["method=trap"]), "--solver-method", "gear")
        self.assertEqual(run["code"], cli_mod.EXIT_ENVIRONMENT)
        self.assertIn("--solver-method 'gear'", run["err"])
        self.assertIn("'method=trap'", run["err"])
        self.assertFalse(run["dispatched"])
        self.assertIsNone(run["record"])

    def test_a_flag_on_an_op_bench_is_refused_before_the_grid_runs(self):
        run = self._cli(options_testbench(self), "--solver-method", "gear")
        self.assertEqual(run["code"], cli_mod.EXIT_ENVIRONMENT)
        self.assertIn("no 'tran' analysis", run["err"])
        self.assertFalse(run["dispatched"])

    def test_a_dry_run_names_the_method_on_stderr_and_prints_the_same_requests(self):
        # The method rides in each point's circuit body, which a preview does
        # not compose; the request JSON is the flag's neither way.
        plain = self._bench()
        geared = tb_mod.load(plain.directory, solver_method="gear")
        run = self._cli(geared, "--backend", "batch", "--dry-run", "--solver-method", "gear")
        self.assertEqual(run["code"], cli_mod.EXIT_OK, run["err"])
        self.assertIn("method=gear", run["err"])
        self.assertIn(".options method=", run["err"])
        points = list(corners_mod.resolve_grid(plain).points)
        self.assertEqual(run["out"], batch_mod.dry_run_text(plain, fake_pdk(), points))
        self.assertNotIn("method=", run["out"])


class DeviceCornerLogTraceFilterTests(unittest.TestCase):
    """Issue #317: ``write_device_corner_log`` applies the same shared
    filter, so the Monte Carlo path (its one non-test caller,
    ``cml-driver-mismatch/run_mc.py``, which passes the raw ``s.log``) is
    covered before it can regress -- with ``keep_progress_trace=True``
    returning the log verbatim for a device-level debug run.

    Issue #345: the writer takes a *flat* destination directory -- a
    manifest-forward bench passes ``evidence_store.stage_dir(...)`` (whose
    record-id path component already encodes the run, and whose
    ``store_run`` globs the directory flat), so the writer must not add a
    ``<record-id>/`` level of its own.
    """

    def setUp(self):
        self.tmp = make_temp_dir(self)
        self.record_id = "20260101-000000-abc1234"
        self.header = f"* record-id : {self.record_id}\n"
        self.log = (
            "Circuit: * cml_driver_mismatch @ tt_27c_3.30v"
            " -- generated by sim/harness, do not edit\n"
            " Reference value :  4.83720e+00\n"
            "m_swing_dc = 5.0449668753e-01\n"
            "No. of Data Rows : 999\n"
        )

    def _write(self, **kwargs) -> str:
        path = report_mod.write_device_corner_log(
            self.tmp, "tt_27c_3.30v", self.header, self.log, **kwargs,
        )
        return path.read_text(encoding="utf-8")

    def test_device_corner_log_drops_the_trace_by_default(self):
        written = self._write()
        self.assertEqual(
            written,
            self.header
            + "Circuit: * cml_driver_mismatch @ tt_27c_3.30v"
            + " -- generated by sim/harness, do not edit\n"
            + "m_swing_dc = 5.0449668753e-01\n"
            + "No. of Data Rows : 999\n",
        )

    def test_device_corner_log_keeps_the_trace_when_asked(self):
        written = self._write(keep_progress_trace=True)
        self.assertEqual(written, self.header + self.log)

    def test_device_corner_log_writes_flat_no_record_subdir(self):
        # The stage dir's record-id component already encodes the run and
        # store_run globs flat, so a nested <record-id>/ level would hide
        # the staged logs from the store. The log lands at the top level.
        self._write()
        self.assertEqual(
            [p.name for p in self.tmp.iterdir()], ["tt_27c_3.30v.log"]
        )


class DeviceEvidenceAppendOnlyTests(unittest.TestCase):
    """Issue #95: ``write_device_netlist_snapshot`` must refuse a collision
    instead of silently overwriting via ``shutil.copyfile``.
    """

    def setUp(self):
        self.tmp = make_temp_dir(self)
        self.snapshot_dir = self.tmp / "netlist-snapshots"
        self.deck = b"* deck\n"

    def test_write_device_netlist_snapshot_refuses_a_collision(self):
        record = "20260101-000000-abc1234"
        report_mod.write_device_netlist_snapshot(self.snapshot_dir, record, self.deck)
        with self.assertRaises(report_mod.RecordExists):
            report_mod.write_device_netlist_snapshot(self.snapshot_dir, record, self.deck)


class ExclusiveCreateEvidenceWriterTests(unittest.TestCase):
    """Issue #575: the record and snapshot writers claim their destination by
    creating it exclusively, so one operation both makes the file and enforces
    the append-only collision rule.

    A check-then-write writer can pass its own existence check twice: two
    same-ID writers then both report success and the file holds bytes from
    both inputs. Here two writers race for one destination and exactly one
    must win, whichever reaches it first.
    """

    RECORD_ID = "20260101-000000-abc1234"
    TAGS = ("a", "b")

    #: The part of a deck a text-mode copy would alter: CRLF line endings, a
    #: NUL, and a byte that is not UTF-8. :meth:`_deck` prefixes a title line.
    BINARY_BODY = b"\xff\x00M0 d g s b nm w=1u l=0.28u\r\n"

    def setUp(self):
        self.tmp = make_temp_dir(self)

    @classmethod
    def _deck(cls, tag: str) -> bytes:
        return f"* deck {tag}\r\n".encode("ascii") + cls.BINARY_BODY

    def _text_bytes(self, text: str) -> bytes:
        """The bytes ``Path.write_text`` produces for ``text``: what the text
        writers wrote before they claimed their destination exclusively."""
        reference = self.tmp / "reference"
        reference.write_text(text)
        data = reference.read_bytes()
        reference.unlink()
        return data

    def _race(self, dest: Path, write) -> dict[str, tuple[object, BaseException | None]]:
        """Run ``write(tag)`` for both tags at once against ``dest``.

        The two writers are released together, and a writer that has just
        looked ``dest`` up is held at one barrier until the other has too, so
        a check-then-write implementation is forced into the race instead of
        winning or losing it by scheduling luck. An exclusive create never
        looks the name up, so the barrier is inert for it.

        Returns ``{tag: (returned path, exception)}``.
        """
        looked = threading.Barrier(len(self.TAGS))
        released = threading.Barrier(len(self.TAGS))
        real_exists = Path.exists

        def exists_then_hold(path: Path, **kwargs) -> bool:
            there = real_exists(path, **kwargs)
            if path == dest:
                try:
                    looked.wait(timeout=10)
                except threading.BrokenBarrierError:
                    pass
            return there

        outcomes: dict[str, tuple[object, BaseException | None]] = {}

        def run(tag: str) -> None:
            try:
                released.wait(timeout=10)
                outcomes[tag] = (write(tag), None)
            except BaseException as exc:
                outcomes[tag] = (None, exc)

        threads = [threading.Thread(target=run, args=(tag,)) for tag in self.TAGS]
        with mock.patch.object(Path, "exists", exists_then_hold):
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=30)
        self.assertFalse(any(thread.is_alive() for thread in threads), "a writer hung")
        self.assertEqual(len(outcomes), len(self.TAGS), "a writer finished without an outcome")
        return outcomes

    def _assert_one_winner(self, dest: Path, write, expected: dict[str, bytes]) -> None:
        """Both writers aim at ``dest``; ``expected`` maps each tag to the
        bytes its input alone leaves there."""
        outcomes = self._race(dest, write)
        winners = {tag: path for tag, (path, exc) in outcomes.items() if exc is None}
        losers = {tag: exc for tag, (path, exc) in outcomes.items() if exc is not None}
        self.assertEqual(
            len(winners),
            1,
            f"exactly one writer may claim {dest.name}; "
            f"returned: {sorted(winners)}; raised: {losers!r}",
        )
        [(winner, path)] = winners.items()
        self.assertEqual(path, dest)
        [exc] = losers.values()
        self.assertIsInstance(exc, report_mod.RecordExists)
        self.assertEqual(dest.read_bytes(), expected[winner])

    def _record(self, tb: tb_mod.Testbench, vout: float) -> dict:
        """A complete PVT record of one ``tt`` sweep measuring ``vout``."""
        results = [
            runner_mod.PointResult(
                point=make_point("tt", temp_c, 3.3),
                status="ok",
                measurements={"vout": vout},
                message="",
            )
            for temp_c in (-40.0, 27.0, 125.0)
        ]
        return report_mod.build_record(
            tb=tb,
            points=[r.point for r in results],
            results=results,
            env=report_mod.environment(
                fake_pdk(),
                "ngspice-47",
                self.tmp,
                {"commit": "x", "short": "x", "branch": "main", "dirty": False},
            ),
            record_id=self.RECORD_ID,
            started_utc="2026-01-01T00:00:00Z",
            wall_seconds=1.0,
        )

    def _pvt_testbench(self, slug: str, body: str, dut: Path | None = None) -> tb_mod.Testbench:
        """An op-point testbench loaded from ``<tmp>/sim/<slug>/testbench`` --
        the repo's own layout, so a snapshot's ``source`` line is
        ``sim/<slug>/testbench/frag.spice`` as it is for a real record. A
        ``dut`` is named by the manifest as the testbench's second input."""
        directory = self.tmp / "sim" / slug / "testbench"
        directory.mkdir(parents=True)
        (directory / "frag.spice").write_text(body)
        manifest = {"netlist": "frag.spice", "analyses": ["op"], "measure": {"vout": "v(out)"}}
        if dut is not None:
            manifest["dut"] = str(dut)
        (directory / tb_mod.MANIFEST_NAME).write_text(json.dumps(manifest))
        return tb_mod.load(directory)

    def test_device_record_same_id_race_has_one_winner(self):
        records = self.tmp / "records"
        bodies = {tag: f"# Record\n\nbody {tag}\n" for tag in self.TAGS}
        self._assert_one_winner(
            records / f"{self.RECORD_ID}.md",
            lambda tag: report_mod.device_write_record(records, self.RECORD_ID, bodies[tag]),
            {tag: body.encode("utf-8") for tag, body in bodies.items()},
        )

    def test_device_snapshot_same_id_race_has_one_winner(self):
        snapshots = self.tmp / "netlist-snapshots"
        decks = {tag: self._deck(tag) for tag in self.TAGS}
        self._assert_one_winner(
            snapshots / f"{self.RECORD_ID}.spice",
            lambda tag: report_mod.write_device_netlist_snapshot(
                snapshots, self.RECORD_ID, decks[tag]
            ),
            decks,
        )

    def test_pvt_snapshot_same_id_race_has_one_winner(self):
        experiment = self.tmp / "exp"
        benches = {}
        for tag in self.TAGS:
            benches[tag] = self._pvt_testbench(f"exp-{tag}", f"* fragment {tag}\n")
        alone = {}
        for tag, tb in benches.items():
            alone[tag] = report_mod.write_netlist_snapshot(
                tb, self.tmp / f"alone-{tag}", self.RECORD_ID
            ).read_bytes()
        self._assert_one_winner(
            experiment / report_mod.SNAPSHOT_DIR / f"{self.RECORD_ID}.spice",
            lambda tag: report_mod.write_netlist_snapshot(
                benches[tag], experiment, self.RECORD_ID
            ),
            alone,
        )

    def test_pvt_record_same_id_race_has_one_winner(self):
        """The Markdown names its experiment directory, so each reference is
        written alone under a directory also called ``exp``."""
        experiment = self.tmp / "exp"
        records = {}
        for i, tag in enumerate(self.TAGS):
            tb = self._pvt_testbench(f"exp-{tag}", f"* fragment {tag}\n")
            records[tag] = self._record(tb, 1.0 + i)
        alone = {}
        for tag, record in records.items():
            alone[tag] = report_mod.write_record(
                record, self.tmp / f"alone-{tag}" / "exp"
            ).read_bytes()
        self.assertNotEqual(alone["a"], alone["b"])
        self._assert_one_winner(
            experiment / report_mod.RECORDS_DIR / f"{self.RECORD_ID}.md",
            lambda tag: report_mod.write_record(records[tag], experiment),
            alone,
        )

    def test_pvt_snapshot_bytes_are_the_composed_netlist(self):
        """The header, the verbatim testbench fragment and -- when the DUT is
        a separate file -- the DUT folded in after it, in ``write_text``'s
        bytes, at the path the caller is handed back."""
        dut = self.tmp / "dut.spice"
        dut.write_text(".subckt dut\n.ends\n")
        for name, with_dut in (("plain", False), ("with-dut", True)):
            with self.subTest(with_dut=with_dut):
                tb = self._pvt_testbench(name, "* fragment\nV1 in 0 DC 1\n")
                tb.dut = dut if with_dut else None
                path = report_mod.write_netlist_snapshot(tb, self.tmp / name, self.RECORD_ID)
                self.assertEqual(
                    path, self.tmp / name / "netlist-snapshots" / f"{self.RECORD_ID}.spice"
                )
                expected = (
                    f"* Frozen netlist snapshot for record {self.RECORD_ID}\n"
                    f"* source     : sim/{name}/testbench/frag.spice\n"
                    f"* sha256     : {tb.netlist_sha256}\n"
                    "* This is a verbatim copy taken at record time. Do not edit.\n"
                    "* fragment\nV1 in 0 DC 1\n"
                )
                if with_dut:
                    expected += (
                        "\n"
                        "* ---------------------------------------------------------------\n"
                        f"* DUT netlist included by this testbench ({tb.dut_provenance_class})\n"
                        f"* source     : {tb.dut_path}\n"
                        f"* sha256     : {tb.dut_sha256}\n"
                        "* ---------------------------------------------------------------\n"
                        "\n"
                        ".subckt dut\n.ends\n"
                    )
                self.assertEqual(path.read_bytes(), self._text_bytes(expected))

    def _write_snapshot_replacing_sources(
        self, tb: tb_mod.Testbench, replacements: dict[Path, bytes]
    ) -> tuple[Path, list[Path]]:
        """Write ``tb``'s snapshot while each path in ``replacements`` is
        overwritten on disk the moment the writer first reads it, so every
        later read of that path sees the replacement, as it would after an
        edit landing mid-write.

        Returns the snapshot path and the paths replaced before the writer
        returned -- a missing path means the writer never read it through
        ``Path``, and the caller's snapshot proves nothing.
        """
        replaced: list[Path] = []
        real_read_text, real_read_bytes = Path.read_text, Path.read_bytes

        def replace_after_first_read(path: Path, data: str | bytes) -> str | bytes:
            if path in replacements and path not in replaced:
                path.write_bytes(replacements[path])
                replaced.append(path)
            return data

        def read_text(path: Path, *args, **kwargs):
            return replace_after_first_read(path, real_read_text(path, *args, **kwargs))

        def read_bytes(path: Path):
            return replace_after_first_read(path, real_read_bytes(path))

        with (
            mock.patch.object(Path, "read_text", autospec=True, side_effect=read_text),
            mock.patch.object(Path, "read_bytes", autospec=True, side_effect=read_bytes),
        ):
            snapshot = report_mod.write_netlist_snapshot(tb, self.tmp / "exp", self.RECORD_ID)
        return snapshot, replaced

    def _read_text(self, data: bytes) -> str:
        """What ``Path.read_text`` makes of ``data``: the default encoding,
        and ``\\r\\n`` / ``\\r`` as ``\\n``."""
        reference = self.tmp / "reference"
        reference.write_bytes(data)
        return reference.read_text()

    def _snapshot_digests(self, snapshot: Path) -> list[str]:
        """The ``* sha256`` headers of a snapshot, in the order written."""
        return re.findall(r"^\* sha256     : ([0-9a-f]{64})$", snapshot.read_text(), re.MULTILINE)

    def test_pvt_snapshot_digests_describe_the_text_under_them_when_a_source_changes(self):
        """Issue #639: each source is read once. A file replaced on disk the
        moment the writer has read it leaves the snapshot holding what that
        read returned -- every digest header describes the text under it,
        never a later file the writer never hashed."""
        dut = self.tmp / "dut.spice"
        tb = self._pvt_testbench("exp", "")
        tb.dut = dut
        as_read = {
            tb.netlist: b"* fragment as read\r\nV1 in 0 DC 1\r",
            dut: b".subckt dut\n* as read\n.ends\n",
        }
        for path, data in as_read.items():
            path.write_bytes(data)
        snapshot, replaced = self._write_snapshot_replacing_sources(
            tb, {path: data.replace(b"as read", b"REPLACED") for path, data in as_read.items()}
        )
        self.assertCountEqual(replaced, as_read, "a source was never replaced during the write")
        for path in as_read:
            self.assertIn(b"REPLACED", path.read_bytes())
        self.assertNotIn("REPLACED", snapshot.read_text())
        self.assertEqual(
            self._snapshot_digests(snapshot),
            [hashlib.sha256(data).hexdigest() for data in as_read.values()],
        )
        self.assertEqual(
            snapshot.read_text(),
            f"* Frozen netlist snapshot for record {self.RECORD_ID}\n"
            f"* source     : sim/exp/testbench/frag.spice\n"
            f"* sha256     : {hashlib.sha256(as_read[tb.netlist]).hexdigest()}\n"
            "* This is a verbatim copy taken at record time. Do not edit.\n"
            "* fragment as read\nV1 in 0 DC 1\n"
            "\n"
            "* ---------------------------------------------------------------\n"
            f"* DUT netlist included by this testbench ({tb.dut_provenance_class})\n"
            f"* source     : {tb.dut_path}\n"
            f"* sha256     : {hashlib.sha256(as_read[dut]).hexdigest()}\n"
            "* ---------------------------------------------------------------\n"
            "\n"
            ".subckt dut\n* as read\n.ends\n",
        )

    def test_pvt_snapshot_text_is_what_read_text_makes_of_the_hashed_bytes(self):
        """The text under each digest is ``read_text``'s decoding of the
        hashed bytes -- the default encoding, CRLF and CR read as LF -- while
        the digest covers the bytes as stored."""
        dut = self.tmp / "dut.spice"
        dut_deck = b".subckt dut\r\n.ends\r\n"
        tb = self._pvt_testbench("mixed", "")
        tb.dut = dut
        dut.write_bytes(dut_deck)

        for name, fragment in (
            ("ascii", b"* fragment\r\n* C\rV1 in 0 DC 1\n"),
            ("non-ascii", "* fragment\r\n* °C\rV1 in 0 DC 1\n".encode("utf-8")),
        ):
            with self.subTest(fixture=name):
                tb.netlist.write_bytes(fragment)
                experiment = self.tmp / name
                dest = experiment / report_mod.SNAPSHOT_DIR / f"{self.RECORD_ID}.spice"
                try:
                    fragment_text = self._read_text(fragment)
                except UnicodeDecodeError as reference_error:
                    with self.assertRaises(UnicodeDecodeError) as error:
                        report_mod.write_netlist_snapshot(tb, experiment, self.RECORD_ID)
                    self.assertEqual(error.exception.args, reference_error.args)
                    self.assertFalse(dest.exists())
                    continue

                snapshot = report_mod.write_netlist_snapshot(tb, experiment, self.RECORD_ID)
                expected = (
                    f"* Frozen netlist snapshot for record {self.RECORD_ID}\n"
                    f"* source     : sim/mixed/testbench/frag.spice\n"
                    f"* sha256     : {hashlib.sha256(fragment).hexdigest()}\n"
                    "* This is a verbatim copy taken at record time. Do not edit.\n"
                    f"{fragment_text}\n"
                    "* ---------------------------------------------------------------\n"
                    f"* DUT netlist included by this testbench ({tb.dut_provenance_class})\n"
                    f"* source     : {tb.dut_path}\n"
                    f"* sha256     : {hashlib.sha256(dut_deck).hexdigest()}\n"
                    "* ---------------------------------------------------------------\n"
                    f"\n{self._read_text(dut_deck)}"
                )
                self.assertEqual(snapshot.read_bytes(), self._text_bytes(expected))

    def test_corner_cli_record_and_snapshot_cite_one_capture_of_each_source(self):
        """Issue #654: the corner CLI captures the fragment and the DUT once,
        where it collects the record's provenance; the Markdown cites that
        capture's digests and the snapshot freezes its text. A source an edit
        replaces while the logs are stored -- after the record is built --
        reaches neither output."""
        dut = self.tmp / "dut.spice"
        dut.write_text(".subckt dut\n* as captured\n.ends\n")
        tb = self._pvt_testbench("exp", "* fragment as captured\nV1 in 0 DC 1\n", dut=dut)
        sources = {tb.netlist: tb.netlist.read_bytes(), dut: dut.read_bytes()}

        def ok_grid(tb_, pdk_, points_, workdir_, **kwargs):
            # Stamped with the DUT digest the real grid's decks would cite
            # (issue #710), so publication sees the run as consistent.
            return [
                runner_mod.PointResult(
                    point=p, status="ok", measurements={"vout": 1.0}, dut_sha256=tb_.dut_sha256
                )
                for p in points_
            ]

        def store_replacing(bench, record_id, stage, repo_root):
            for path, data in sources.items():
                path.write_bytes(data.replace(b"as captured", b"REPLACED"))
            return {"manifest": "manifests/artifacts/none.manifest.json", "entries": []}

        git = {"commit": "c" * 40, "short": "abc1234", "branch": "main", "dirty": False}
        with (
            mock.patch.object(cli_mod, "find_pdk", return_value=fake_pdk()),
            mock.patch.object(cli_mod, "REPO_ROOT", self.tmp),
            mock.patch.object(cli_mod, "SIM_DIR", self.tmp / "sim"),
            mock.patch.object(cli_mod, "WORK_DIR", self.tmp / "sim" / ".work"),
            mock.patch.object(
                evidence_store_mod, "STAGE_ROOT", self.tmp / "sim" / ".work" / ".stage"
            ),
            mock.patch.object(evidence_store_mod, "preflight"),
            mock.patch.object(evidence_store_mod, "store_run", side_effect=store_replacing),
            mock.patch.object(report_mod, "git_provenance", return_value=git),
            mock.patch.object(runner_mod, "ngspice_version", return_value="ngspice-47"),
            mock.patch.object(runner_mod, "run_grid", side_effect=ok_grid),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            code = cli_mod.main(
                [
                    str(tb.directory),
                    "--corners",
                    "tt",
                    "--temps",
                    "27",
                    "--supply-tol",
                    "0",
                    "--subset-reason",
                    "one point exercises the publication path",
                ]
            )
        self.assertEqual(code, cli_mod.EXIT_OK)

        [record_path] = (self.tmp / "sim" / "exp" / report_mod.RECORDS_DIR).glob("*.md")
        snapshot = self.tmp / "sim" / "exp" / report_mod.SNAPSHOT_DIR / f"{record_path.stem}.spice"
        captured = {path: hashlib.sha256(data).hexdigest() for path, data in sources.items()}
        replaced = [
            hashlib.sha256(data.replace(b"as captured", b"REPLACED")).hexdigest()
            for data in sources.values()
        ]
        for path in sources:
            self.assertIn(b"REPLACED", path.read_bytes(), "the edit never landed")
        text = record_path.read_text()
        self.assertIn(f"- Testbench netlist sha256: `{captured[tb.netlist]}`", text)
        self.assertIn(f"- DUT netlist: `{tb.dut_path}` sha256 `{captured[dut]}`", text)
        self.assertNotIn("REPLACED", text)
        frozen = snapshot.read_text()
        self.assertEqual(self._snapshot_digests(snapshot), [captured[tb.netlist], captured[dut]])
        for data in sources.values():
            self.assertIn(data.decode(), frozen)
        for digest in replaced:
            self.assertNotIn(digest, text + frozen)

    def test_pvt_record_bytes_are_the_rendered_markdown(self):
        record = self._record(self._pvt_testbench("exp", "* fragment\n"), 1.0)
        path = report_mod.write_record(record, self.tmp / "exp")
        self.assertEqual(path, self.tmp / "exp" / "records" / f"{self.RECORD_ID}.md")
        self.assertEqual(
            path.read_bytes(), self._text_bytes(report_mod.render_record(record, "exp"))
        )

    def test_device_record_bytes_are_the_utf8_body(self):
        body = "# Record\n\n−40 / 27 / 125 °C, × every rate\n"
        path = report_mod.device_write_record(self.tmp / "records", self.RECORD_ID, body)
        self.assertEqual(path, self.tmp / "records" / f"{self.RECORD_ID}.md")
        self.assertEqual(path.read_bytes(), body.encode("utf-8"))

    def test_device_snapshot_bytes_are_the_verbatim_deck(self):
        snapshots = self.tmp / "netlist-snapshots"
        path = report_mod.write_device_netlist_snapshot(
            snapshots, self.RECORD_ID, self._deck("a")
        )
        self.assertEqual(path, snapshots / f"{self.RECORD_ID}.spice")
        self.assertEqual(path.read_bytes(), self._deck("a"))

    def test_an_input_failure_claims_no_destination(self):
        """The inputs are read or rendered before the destination is claimed,
        so a failure before the payload exists raises and leaves no empty
        evidence file behind."""
        deck_path = self.tmp / "deck.spice"
        tb = self._pvt_testbench("exp", "* fragment\n")
        tb.netlist.unlink()
        for name, write, dest, error in (
            (
                "record that does not render",
                lambda: report_mod.write_record({"record_id": self.RECORD_ID}, self.tmp / "exp"),
                self.tmp / "exp" / "records" / f"{self.RECORD_ID}.md",
                KeyError,
            ),
            (
                "testbench netlist that cannot be read",
                lambda: report_mod.write_netlist_snapshot(tb, self.tmp / "exp", self.RECORD_ID),
                self.tmp / "exp" / "netlist-snapshots" / f"{self.RECORD_ID}.spice",
                FileNotFoundError,
            ),
            (
                "deck of the wrong type",
                lambda: report_mod.write_device_netlist_snapshot(
                    self.tmp, self.RECORD_ID, deck_path
                ),
                self.tmp / f"{self.RECORD_ID}.spice",
                TypeError,
            ),
            (
                "record body that is not text",
                lambda: report_mod.device_write_record(self.tmp, self.RECORD_ID, None),
                self.tmp / f"{self.RECORD_ID}.md",
                TypeError,
            ),
        ):
            with self.subTest(name):
                with self.assertRaises(error):
                    write()
                self.assertFalse(dest.exists(), f"{dest} was claimed before the payload existed")


class LocalGridStartupTests(unittest.TestCase):
    """Issue #415: ``run_grid`` seeds the grid work directory's
    ``.spiceinit`` from ``pdk.GF180_NGSPICE_INIT`` before any ngspice child
    launches, so the local backend binds gf180mcu MOS model bins by width
    per finger on a host with no ``~/.spiceinit``. No PDK, no ngspice: the
    subprocess is a stub that records the startup file's contents at the
    moment ngspice would start, which is the only moment that matters --
    ngspice applies a working-directory ``.spiceinit`` before opening the
    deck, and a ``set`` inside the deck's ``.control`` block is too late
    for model binding.
    """

    _STARTUP_TEXT = "set wnflag=1\nset num_threads=1\n"

    def _tb(self) -> tb_mod.Testbench:
        return load_testbench(
            self,
            {"netlist": "frag.spice", "measure": {"swing": "v(a)"}, "analyses": ["op"]},
        )

    def _run_grid_with_stub_ngspice(self, workdir, *, points, jobs):
        startup_at_launch = []

        def fake_run(cmd, **kwargs):
            startup = Path(kwargs["cwd"]) / ".spiceinit"
            startup_at_launch.append(
                startup.read_text() if startup.is_file() else None
            )
            return subprocess.CompletedProcess(
                cmd, 0, stdout="m_swing = 6.9043645202e-01\n", stderr=""
            )

        with mock.patch.object(runner_mod.subprocess, "run", side_effect=fake_run):
            results = runner_mod.run_grid(
                self._tb(), fake_pdk(), points, Path(workdir), jobs=jobs
            )
        return results, startup_at_launch

    def test_ngspice_launches_with_the_pdk_startup_file_in_its_cwd(self):
        tmp = make_temp_dir(self)
        points = [make_point()]
        results, startup_at_launch = self._run_grid_with_stub_ngspice(
            tmp, points=points, jobs=1
        )
        self.assertEqual([r.status for r in results], ["ok"])
        self.assertEqual(startup_at_launch, [self._STARTUP_TEXT])

    def test_parallel_points_share_one_startup_file_and_leave_home_alone(self):
        tmp = make_temp_dir(self)
        home = make_temp_dir(self)
        points = [make_point(corner=name) for name in ("tt", "ss")]
        with mock.patch.dict(os.environ, {"HOME": str(home)}):
            results, startup_at_launch = self._run_grid_with_stub_ngspice(
                tmp, points=points, jobs=2
            )
        self.assertEqual([r.status for r in results], ["ok", "ok"])
        # Both parallel children saw the complete two-line startup in order,
        # never a truncated file -- run_grid writes it once, before the pool.
        self.assertEqual(startup_at_launch, [self._STARTUP_TEXT] * 2)
        # The host's home directory is never the lever: the startup file is
        # the grid work directory's, and nothing is written under $HOME.
        self.assertEqual(list(home.iterdir()), [])


class LocalPointResultTests(unittest.TestCase):
    """Issue #580: the local ``run_point`` builds one ``PointResult`` for
    every completed ngspice run, so the run metadata a record carries --
    parsed values, deck and log names, elapsed time -- never depends on the
    outcome; only the status, the missing list and the diagnostic message
    do. No PDK, no ngspice: the subprocess is a stub replaying a fixed
    transcript and exit code for each outcome a run can produce --
    complete measurements (exit zero or not), partial measurements (with or
    without an ngspice diagnostic) and a timeout.
    """

    _TIMEOUT_S = 5
    _VOUT = "m_vout = 6.9043645202e-01\n"
    _COMPLETE = _VOUT + "m_idd = -1.2345678901e-03\nm_vin = 3.3\n"
    _ALL_MEASURED = {"vout": 0.69043645202, "idd": -0.0012345678901, "vin": 3.3}
    _ONLY_VOUT = {"vout": 0.69043645202}
    _REST_MISSING = ["idd", "vin"]

    def setUp(self):
        self.workdir = make_temp_dir(self)
        self.log_dir = self.workdir / "logs"
        self.point = make_point()
        self.tb = load_testbench(
            self,
            {
                "netlist": "frag.spice",
                "measure": {"vout": "v(out)", "idd": "-i(vdd)", "vin": "v(in)"},
                "analyses": ["op"],
            },
        )

    def _replay(self, *, stdout="", stderr="", returncode=0, timed_out=False):
        """``run_point`` on one point against a stubbed ngspice that answers
        with the given transcript and exit code, or times out. The log the
        point writes is checked against the transcript before the result is
        handed back: completed runs log their output verbatim, a timeout
        logs its one-line notice."""
        def fake_run(cmd, **kwargs):
            if timed_out:
                raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
            return subprocess.CompletedProcess(
                cmd, returncode, stdout=stdout, stderr=stderr
            )

        with mock.patch.object(runner_mod.subprocess, "run", side_effect=fake_run):
            result = runner_mod.run_point(
                self.tb,
                fake_pdk(),
                self.point,
                self.workdir,
                timeout_s=self._TIMEOUT_S,
                log_dir=self.log_dir,
            )
        self.assertGreaterEqual(result.seconds, 0.0)
        log = self.log_dir / f"{self.point.corner_id}.log"
        expected_log = (
            f"TIMEOUT after {self._TIMEOUT_S}s\n"
            if timed_out
            else stdout + "\n" + stderr
        )
        self.assertEqual(log.read_text(), expected_log)
        return result

    def _assert_result(self, result, *, status, measurements, missing, message):
        """Every field of ``result`` matches, the elapsed time aside: that
        is the stubbed run's own and is only bounded in ``_replay``."""
        expected = runner_mod.PointResult(
            point=self.point,
            status=status,
            measurements=measurements,
            missing=missing,
            deck=f"{self.point.corner_id}.spice",
            log=f"{self.point.corner_id}.log",
            message=message,
        )
        expected.seconds = result.seconds
        self.assertEqual(result, expected)

    def test_complete_measurements_with_exit_zero_are_ok(self):
        self._assert_result(
            self._replay(stdout=self._COMPLETE),
            status="ok",
            measurements=self._ALL_MEASURED,
            missing=[],
            message="",
        )

    def test_complete_measurements_with_a_nonzero_exit_are_still_ok(self):
        self._assert_result(
            self._replay(stdout=self._COMPLETE, returncode=1),
            status="ok",
            measurements=self._ALL_MEASURED,
            missing=[],
            message="",
        )

    def test_a_measurement_after_a_bare_form_feed_is_still_parsed(self):
        # The measurement reader keeps ``splitlines()`` semantics, like the
        # diagnostic reader below: it separates on more than ``\n``, so this
        # measurement is found after a form feed with no newline before it.
        self._assert_result(
            self._replay(
                stdout="m_vout = 6.9043645202e-01\x0cm_idd = -1.2345678901e-03\nm_vin = 3.3\n"
            ),
            status="ok",
            measurements=self._ALL_MEASURED,
            missing=[],
            message="",
        )

    def test_partial_measurements_with_a_diagnostic_quote_its_first_line(self):
        self._assert_result(
            self._replay(
                stdout=self._VOUT,
                stderr=(
                    "Warning from checkvalid: vector i(vdd) is not available"
                    " or has zero length.\n"
                    'Error: RHS "-i(vdd)" invalid\n'
                    'Error: RHS "v(in)" invalid\n'
                ),
            ),
            status="failed",
            measurements=self._ONLY_VOUT,
            missing=self._REST_MISSING,
            message='Error: RHS "-i(vdd)" invalid',
        )

    def test_partial_measurements_with_a_diagnostic_after_a_bare_form_feed_quote_it(self):
        # ``splitlines()`` separates on more than ``\n``: the line scan finds
        # this diagnostic on its own, with no newline for an anchored prefix
        # match to sit after.
        self._assert_result(
            self._replay(
                stdout=self._VOUT,
                stderr='spice: before\x0cError: RHS "-i(vdd)" invalid',
            ),
            status="failed",
            measurements=self._ONLY_VOUT,
            missing=self._REST_MISSING,
            message='Error: RHS "-i(vdd)" invalid',
        )

    def test_partial_measurements_without_a_diagnostic_cite_the_exit_code(self):
        self._assert_result(
            self._replay(stdout=self._VOUT),
            status="failed",
            measurements=self._ONLY_VOUT,
            missing=self._REST_MISSING,
            message="ngspice exit 0, no measurements parsed",
        )

    def test_a_timeout_is_an_error_with_the_timeout_message(self):
        self._assert_result(
            self._replay(timed_out=True),
            status="error",
            measurements={},
            missing=[],
            message=f"ngspice timed out after {self._TIMEOUT_S}s",
        )


class LocalGridResultCollectionTests(unittest.TestCase):
    """Issue #518: the local ``run_grid`` accounts for each completed point
    one way, through the worker's return, so the list it hands back is in
    grid order whatever order the points finished in -- while ``on_result``
    still fires inside the worker that finished the point, so a later
    point's progress is not held behind an earlier, slower one. No PDK, no
    ngspice: the stubbed subprocess holds the grid's first point until the
    second point's callback has fired, which pins completion order opposite
    to grid order.
    """

    _OK_STDOUT = "m_vout = 6.9043645202e-01\n"

    def _run(self, workdir, *, points, jobs, fake_run, on_result):
        with mock.patch.object(runner_mod.subprocess, "run", side_effect=fake_run):
            return runner_mod.run_grid(
                options_testbench(self),
                fake_pdk(),
                points,
                workdir,
                jobs=jobs,
                timeout_s=5,
                on_result=on_result,
                log_dir=workdir / "logs",
            )

    def test_parallel_results_keep_grid_order_while_callbacks_follow_completion(self):
        workdir = make_temp_dir(self)
        points = [make_point(temp_c=t) for t in (-40.0, 27.0)]
        second_reported = threading.Event()
        callbacks = []

        def on_result(result):
            callbacks.append(result)
            if result.point.corner_id == points[1].corner_id:
                second_reported.set()

        def fake_run(cmd, **kwargs):
            if Path(cmd[-1]).stem == points[0].corner_id:
                second_reported.wait(timeout=10)
                return subprocess.CompletedProcess(
                    cmd, 0, stdout=self._OK_STDOUT, stderr=""
                )
            raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

        results = self._run(
            workdir, points=points, jobs=2, fake_run=fake_run, on_result=on_result
        )

        self.assertEqual(
            [r.point.corner_id for r in results], [p.corner_id for p in points]
        )
        self.assertEqual([r.status for r in results], ["ok", "error"])
        self.assertIn("timed out after 5s", results[1].message)
        self.assertEqual(
            [r.point.corner_id for r in callbacks],
            [p.corner_id for p in reversed(points)],
        )
        logs = workdir / "logs"
        self.assertIn(
            "m_vout = 6.9043645202e-01",
            (logs / f"{points[0].corner_id}.log").read_text(),
        )
        self.assertEqual(
            (logs / f"{points[1].corner_id}.log").read_text(), "TIMEOUT after 5s\n"
        )
        self.assertEqual(
            [r.log for r in results], [f"{p.corner_id}.log" for p in points]
        )

    def test_serial_grid_returns_each_point_once_in_grid_order(self):
        points = [make_point(temp_c=t) for t in (-40.0, 27.0, 125.0)]

        def fake_run(cmd, **kwargs):
            if Path(cmd[-1]).stem == points[1].corner_id:
                raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
            return subprocess.CompletedProcess(
                cmd, 0, stdout=self._OK_STDOUT, stderr=""
            )

        for jobs in (0, 1):
            with self.subTest(jobs=jobs):
                callbacks = []
                results = self._run(
                    make_temp_dir(self),
                    points=points,
                    jobs=jobs,
                    fake_run=fake_run,
                    on_result=callbacks.append,
                )
                self.assertEqual(
                    [r.point.corner_id for r in results], [p.corner_id for p in points]
                )
                self.assertEqual([r.status for r in results], ["ok", "error", "ok"])
                self.assertEqual(
                    [r.point.corner_id for r in callbacks],
                    [p.corner_id for p in points],
                )

    def test_empty_grid_returns_an_empty_list(self):
        def fake_run(cmd, **kwargs):
            self.fail(f"ngspice launched for an empty grid: {cmd}")

        for jobs in (1, 2):
            with self.subTest(jobs=jobs):
                results = self._run(
                    make_temp_dir(self),
                    points=[],
                    jobs=jobs,
                    fake_run=fake_run,
                    on_result=None,
                )
                self.assertEqual(results, [])

    def test_empty_grid_prepares_no_commands_or_options(self):
        def fake_run(cmd, **kwargs):
            self.fail(f"ngspice launched for an empty grid: {cmd}")

        for jobs in (1, 2):
            with (
                self.subTest(jobs=jobs),
                counted_preparations() as prepared,
                mock.patch.object(runner_mod, "_prepare_options") as options,
            ):
                results = self._run(
                    make_temp_dir(self),
                    points=[],
                    jobs=jobs,
                    fake_run=fake_run,
                    on_result=None,
                )
                self.assertEqual(results, [])
                self.assertEqual(prepared.call_count, 0)
                options.assert_not_called()


class LocalGridCommandPreparationTests(unittest.TestCase):
    """Issue #656: the local ``run_grid`` prepares the ``.control`` commands
    that depend on the testbench alone -- the ``save`` line naming the
    vectors ``tb.measure`` reads, then every ``meas``/``let`` declaration
    followed by every ``print`` it needs -- once per grid, and every point's
    deck takes that preparation. Each deck still selects its own analysis
    lines by its rate, between the two shared sections. The grid used to
    scan and classify the same expressions for every point it composed a
    deck for: 5,040 classifications for the 90-point eye-realmux grid.
    ``compose_deck`` and ``run_point`` called standalone, handed no
    preparation, still make their own.

    No PDK, no ngspice: the subprocess is a stub answering every point with
    a complete transcript, and each deck it was handed is compared with what
    standalone ``compose_deck`` renders for the same point.
    """

    RAW_TRISE = "TRIG v(vdiff) VAL=-0.4 RISE=1 TARG v(vdiff) VAL=0.4 RISE=1"

    def setUp(self):
        # Raw and vector entries interleaved, so the shared section carries
        # a `meas`, `let`s and their `print`s and the save line several
        # vectors; the two rates map to different `.tran` windows, so the
        # analysis between the shared sections differs per point.
        self.tb = per_rate_testbench(
            self,
            measure={
                "trise": self.RAW_TRISE,
                "swing": "vecmax(v(outp))-vecmin(v(outn))",
                "icc": "i(vsens)",
            },
        )
        self.points = [
            make_point(rate_mbps=742.5, temp_c=-40.0),
            make_point(rate_mbps=270.0, temp_c=125.0),
        ]

    @contextlib.contextmanager
    def stubbed_ngspice(self):
        """Replace ngspice with a stub answering every point with a complete
        transcript for the ``setUp`` bench."""

        def fake_run(cmd, **kwargs):
            return subprocess.CompletedProcess(
                cmd,
                0,
                stdout=(
                    "m_trise  = 8.00000e-10 targ=1.00000e-09 trig=2.00000e-10\n"
                    "m_swing = 6.9043645202e-01\n"
                    "m_icc = -1.2345678901e-03\n"
                ),
                stderr="",
            )

        with mock.patch.object(runner_mod.subprocess, "run", side_effect=fake_run):
            yield

    def standalone_decks(self) -> dict[str, str]:
        """Each point's deck as standalone ``compose_deck`` renders it: the
        reference the grid's own decks must reproduce, byte for byte."""
        return {
            p.corner_id: runner_mod.compose_deck(self.tb, fake_pdk(), p)
            for p in self.points
        }

    def test_grid_prepares_once_and_each_deck_matches_standalone_composition(self):
        expected = self.standalone_decks()
        fast, slow = (p.corner_id for p in self.points)
        self.assertIn(f"  {SHORT_TRAN_LINE}", expected[fast].splitlines())
        self.assertIn(f"  {DEFAULT_TRAN_LINE}", expected[slow].splitlines())
        for jobs in (1, 2):
            with self.subTest(jobs=jobs):
                workdir = make_temp_dir(self)
                with self.stubbed_ngspice(), counted_preparations() as prepared:
                    results = runner_mod.run_grid(
                        self.tb, fake_pdk(), self.points, workdir, jobs=jobs
                    )
                self.assertEqual(prepared.call_count, 1)
                self.assertEqual([r.status for r in results], ["ok", "ok"])
                self.assertEqual(
                    {
                        p.corner_id: (workdir / f"{p.corner_id}.spice").read_text()
                        for p in self.points
                    },
                    expected,
                )

    def test_grid_classifies_each_expression_once_across_all_its_points(self):
        with self.stubbed_ngspice(), mock.patch.object(
            runner_mod, "_is_raw_meas_expr", wraps=runner_mod._is_raw_meas_expr
        ) as classify:
            runner_mod.run_grid(
                self.tb, fake_pdk(), self.points, make_temp_dir(self), jobs=2
            )
        self.assertEqual(
            classify.call_args_list,
            [mock.call(expr) for expr in self.tb.measure.values()],
        )

    def test_standalone_point_and_composer_prepare_their_own_commands(self):
        point = self.points[0]
        workdir = make_temp_dir(self)
        with self.stubbed_ngspice(), counted_preparations() as prepared:
            runner_mod.run_point(self.tb, fake_pdk(), point, workdir)
            deck = runner_mod.compose_deck(self.tb, fake_pdk(), point)
        self.assertEqual(prepared.call_count, 2)
        self.assertEqual((workdir / f"{point.corner_id}.spice").read_text(), deck)

    def test_prepared_commands_are_immutable_and_reproduce_the_standalone_decks(self):
        prepared = runner_mod._control_commands(self.tb)
        self.assertIsInstance(prepared.save, tuple)
        self.assertIsInstance(prepared.measure, tuple)
        expected = self.standalone_decks()
        for point in self.points:
            with self.subTest(rate_mbps=point.rate_mbps):
                self.assertEqual(
                    runner_mod.compose_deck(self.tb, fake_pdk(), point, prepared),
                    expected[point.corner_id],
                )


class PdkVersionTests(unittest.TestCase):
    """Issue #675: ``Pdk.version`` reads ``SOURCES`` once per lookup and
    parses both formats from that one text -- the named ``open_pdks`` entry
    when there is one, otherwise the legacy first line -- and keeps the
    ``unknown`` fallback. The legacy form used to read the file a second
    time once the named scan came up empty."""

    def test_named_entry_is_taken_from_the_one_read(self):
        with counted_sources_reads() as reads:
            version = metadata_pdk(self, NAMED_SOURCES).version
        self.assertEqual(version, "9a8b7c6d")
        self.assertEqual(len(reads), 1)

    def test_legacy_first_line_comes_from_the_same_read(self):
        pdk = metadata_pdk(self, LEGACY_SOURCES + "not a version line\n")
        with counted_sources_reads() as reads:
            version = pdk.version
        self.assertEqual(version, "legacy-install-2024-08-11")
        self.assertEqual(len(reads), 1)

    def test_missing_file_is_unknown_and_reads_nothing(self):
        with counted_sources_reads() as reads:
            version = metadata_pdk(self).version
        self.assertEqual(version, "unknown")
        self.assertEqual(reads, [])

    def test_blank_file_is_unknown(self):
        with counted_sources_reads() as reads:
            version = metadata_pdk(self, " \n\n").version
        self.assertEqual(version, "unknown")
        self.assertEqual(len(reads), 1)


class LocalGridPdkVersionTests(unittest.TestCase):
    """Issue #675: the local ``run_grid`` resolves the client PDK's version
    once, before any point's worker starts, and every deck takes that string
    for its ``pdk=`` provenance annotation. The grid used to read the PDK's
    ``SOURCES`` file for every point it composed a deck for, and twice per
    point when the file has no named ``open_pdks`` entry: 90 and 180 reads
    for the 90-point eye-mask grid. Nothing caches the string beyond the
    grid, so a later grid over the same ``Pdk`` observes a changed
    installation. ``compose_deck`` and ``run_point`` called standalone,
    handed no version, still read the current one themselves.

    No PDK, no ngspice: ``SOURCES`` is a file in a temporary directory and
    the subprocess is a stub answering every point with a complete
    transcript; each deck the grid wrote is compared with what standalone
    ``compose_deck`` renders for the same point and ``Pdk``.
    """

    FORMATS = (
        ("named", NAMED_SOURCES, "9a8b7c6d", 1),
        ("legacy", LEGACY_SOURCES, "legacy-install-2024-08-11", 1),
        ("missing", None, "unknown", 0),
    )

    def setUp(self):
        # Both rates and a rateless point, so the decks differ in their
        # analysis line while sharing the one annotation.
        self.tb = per_rate_testbench(self)
        self.points = [
            make_point(temp_c=-40.0, rate_mbps=742.5),
            make_point(temp_c=27.0, rate_mbps=270.0),
            make_point(temp_c=125.0),
        ]

    @contextlib.contextmanager
    def stubbed_ngspice(self):
        """Replace ngspice with a stub answering every point with a complete
        transcript for the ``setUp`` bench."""
        stdout = "".join(f"m_{name} = 1.0\n" for name in self.tb.measure)

        def fake_run(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")

        with mock.patch.object(runner_mod.subprocess, "run", side_effect=fake_run):
            yield

    def standalone_decks(self, pdk) -> dict[str, str]:
        """Each point's deck as standalone ``compose_deck`` renders it for
        ``pdk``: the reference the grid's own decks must reproduce, byte for
        byte."""
        return {p.corner_id: runner_mod.compose_deck(self.tb, pdk, p) for p in self.points}

    def counted_grid_run(self, pdk, jobs: int) -> tuple[list, dict[str, str], list]:
        """Run the ``setUp`` grid over ``pdk``; returns the results, the
        decks written and the ``SOURCES`` reads made."""
        workdir = make_temp_dir(self)
        with self.stubbed_ngspice(), counted_sources_reads() as reads:
            results = runner_mod.run_grid(self.tb, pdk, self.points, workdir, jobs=jobs)
        decks = {p.corner_id: (workdir / f"{p.corner_id}.spice").read_text() for p in self.points}
        return results, decks, reads

    def assert_grid_output(self, pdk, version: str, *, reads: int):
        """Serial and parallel workers alike: the grid makes ``reads``
        ``SOURCES`` reads, and every deck it wrote is byte-identical to its
        standalone rendering and carries ``version``."""
        expected = self.standalone_decks(pdk)
        for jobs in (1, 2):
            with self.subTest(jobs=jobs):
                results, decks, seen = self.counted_grid_run(pdk, jobs)
                self.assertEqual(len(seen), reads)
                self.assertEqual([r.status for r in results], ["ok"] * len(self.points))
                self.assertEqual(decks, expected)
                for deck in decks.values():
                    self.assertIn(f"  pdk=gf180mcuD@{version}", deck)

    def test_grid_reads_once_and_each_deck_matches_standalone_composition(self):
        for name, sources, version, reads in self.FORMATS:
            with self.subTest(sources=name):
                self.assert_grid_output(metadata_pdk(self, sources), version, reads=reads)

    def test_standalone_point_and_composer_read_the_current_version_themselves(self):
        pdk = metadata_pdk(self, NAMED_SOURCES)
        point = self.points[0]
        workdir = make_temp_dir(self)
        with self.stubbed_ngspice(), counted_sources_reads() as reads:
            result = runner_mod.run_point(self.tb, pdk, point, workdir)
            deck = runner_mod.compose_deck(self.tb, pdk, point)
        self.assertEqual(result.status, "ok")
        self.assertEqual(len(reads), 2)
        self.assertEqual((workdir / f"{point.corner_id}.spice").read_text(), deck)
        self.assertIn("  pdk=gf180mcuD@9a8b7c6d", deck)

    def test_empty_grid_reads_no_metadata(self):
        pdk = metadata_pdk(self, NAMED_SOURCES)
        workdir = make_temp_dir(self)
        with self.stubbed_ngspice(), counted_sources_reads() as reads:
            results = runner_mod.run_grid(self.tb, pdk, [], workdir, jobs=2)
        self.assertEqual(results, [])
        self.assertEqual(reads, [])

    def test_later_grid_observes_a_changed_sources_file(self):
        pdk = metadata_pdk(self, NAMED_SOURCES)
        _, first, reads = self.counted_grid_run(pdk, jobs=2)
        self.assertEqual(len(reads), 1)
        (pdk.path / "SOURCES").write_text(LEGACY_SOURCES)
        _, second, reads = self.counted_grid_run(pdk, jobs=2)
        # Read again for the new grid, which now carries the changed version.
        self.assertEqual(len(reads), 1)
        self.assertEqual(second, self.standalone_decks(pdk))
        for deck in second.values():
            self.assertIn("  pdk=gf180mcuD@legacy-install-2024-08-11", deck)
        self.assertNotEqual(second, first)
        (pdk.path / "SOURCES").unlink()
        _, third, reads = self.counted_grid_run(pdk, jobs=2)
        self.assertEqual(reads, [])
        for deck in third.values():
            self.assertIn("  pdk=gf180mcuD@unknown", deck)


class LocalGridDutPreparationTests(unittest.TestCase):
    """Issue #710: the local ``run_grid`` reads and hashes the DUT once,
    before any point's worker starts, and every deck takes the provenance
    comment and include rendered from that read -- alongside the control
    commands, option lines and PDK version the grid already shares. The grid
    used to read and hash the same DUT file for every point it composed a
    deck for: 90 reads of the post-layout extracted DUT for the 90-point eye
    grid. Nothing caches the preparation beyond the grid, so a later grid
    over the same ``Testbench`` observes an edited DUT. ``compose_deck`` and
    ``run_point`` called standalone, handed no preparation, still read the
    current DUT themselves.

    Because ngspice opens the included file by path, each result carries the
    digest its deck cited (``PointResult.dut_sha256``) whatever the point's
    outcome, and a publication refuses to record when the DUT no longer
    hashes to it (``CliDutDriftTests``).

    No PDK, no ngspice: the DUT is a file in a temporary directory, the
    subprocess is a stub answering every point with a transcript, and each
    deck the grid wrote is compared with what standalone ``compose_deck``
    renders for the same point.
    """

    def setUp(self):
        self.tb, self.dut = dut_testbench(self)
        self.points = [
            make_point(temp_c=-40.0),
            make_point(temp_c=27.0),
            make_point(temp_c=125.0),
        ]

    @contextlib.contextmanager
    def stubbed_ngspice(self, outcome=None):
        """Replace ngspice with a stub answering every point with a complete
        transcript, except the corner ids ``outcome`` maps to ``"failed"``
        (no measurements) or ``"timeout"``."""
        outcome = outcome or {}

        def fake_run(cmd, **kwargs):
            corner_id = Path(cmd[-1]).stem
            if outcome.get(corner_id) == "timeout":
                raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
            stdout = "" if outcome.get(corner_id) == "failed" else "m_vout = 1.0\n"
            return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")

        with mock.patch.object(runner_mod.subprocess, "run", side_effect=fake_run):
            yield

    def standalone_decks(self) -> dict[str, str]:
        """Each point's deck as standalone ``compose_deck`` renders it: the
        reference the grid's own decks must reproduce, byte for byte."""
        return {p.corner_id: runner_mod.compose_deck(self.tb, fake_pdk(), p) for p in self.points}

    def counted_grid_run(self, jobs: int, outcome=None) -> tuple[list, dict[str, str], list]:
        """Run the ``setUp`` grid; returns the results, the decks written and
        the DUT reads made."""
        workdir = make_temp_dir(self)
        with self.stubbed_ngspice(outcome), counted_byte_reads(self.dut) as reads:
            results = runner_mod.run_grid(
                self.tb, fake_pdk(), self.points, workdir, jobs=jobs, timeout_s=5
            )
        decks = {p.corner_id: (workdir / f"{p.corner_id}.spice").read_text() for p in self.points}
        return results, decks, reads

    def test_grid_reads_the_dut_once_and_each_deck_matches_standalone_composition(self):
        expected = self.standalone_decks()
        digest = hashlib.sha256(self.dut.read_bytes()).hexdigest()
        for jobs in (1, 2):
            with self.subTest(jobs=jobs):
                results, decks, reads = self.counted_grid_run(jobs)
                self.assertEqual(len(reads), 1)
                self.assertEqual([r.status for r in results], ["ok"] * len(self.points))
                self.assertEqual(decks, expected)
                self.assertEqual([r.dut_sha256 for r in results], [digest] * len(self.points))
                for deck in decks.values():
                    self.assertIn(f"* provenance: schematic  sha256 {digest}", deck)
                    self.assertIn(f'.include "{self.dut}"', deck)

    def test_every_point_is_handed_the_grids_one_preparation(self):
        handed = []
        run_point = runner_mod.run_point

        def spy(tb, pdk, point, workdir, *args, dut, **kwargs):
            handed.append(dut)
            return run_point(tb, pdk, point, workdir, *args, dut=dut, **kwargs)

        with self.stubbed_ngspice(), mock.patch.object(runner_mod, "run_point", side_effect=spy):
            results = runner_mod.run_grid(
                self.tb, fake_pdk(), self.points, make_temp_dir(self), jobs=2
            )
        self.assertEqual([r.status for r in results], ["ok"] * len(self.points))
        self.assertEqual(len(handed), len(self.points))
        for dut in handed[1:]:
            self.assertIs(dut, handed[0])
        digest = hashlib.sha256(self.dut.read_bytes()).hexdigest()
        self.assertEqual(
            handed[0],
            runner_mod.PreparedDut(
                (
                    f"* provenance: schematic  sha256 {digest}",
                    f'.include "{self.dut}"',
                ),
                digest,
            ),
        )

    def test_every_result_carries_the_digest_its_deck_cited_whatever_its_outcome(self):
        outcome = {self.points[1].corner_id: "failed", self.points[2].corner_id: "timeout"}
        digest = hashlib.sha256(self.dut.read_bytes()).hexdigest()
        results, decks, _ = self.counted_grid_run(jobs=2, outcome=outcome)
        self.assertEqual([r.status for r in results], ["ok", "failed", "error"])
        self.assertEqual([r.dut_sha256 for r in results], [digest] * len(self.points))
        for deck in decks.values():
            self.assertIn(f"* provenance: schematic  sha256 {digest}", deck)
        # The stamp is the publication's check, not part of the record: the
        # testbench provenance carries the DUT digest once.
        for result in results:
            self.assertNotIn("dut_sha256", result.as_dict())

    def test_standalone_point_and_composer_read_the_current_dut_themselves(self):
        point = self.points[0]
        workdir = make_temp_dir(self)
        with self.stubbed_ngspice(), counted_byte_reads(self.dut) as reads:
            result = runner_mod.run_point(self.tb, fake_pdk(), point, workdir)
            deck = runner_mod.compose_deck(self.tb, fake_pdk(), point)
        self.assertEqual(result.status, "ok")
        self.assertEqual(len(reads), 2)
        self.assertEqual(result.dut_sha256, hashlib.sha256(self.dut.read_bytes()).hexdigest())
        self.assertEqual((workdir / f"{point.corner_id}.spice").read_text(), deck)

    def test_a_testbench_without_a_dut_reads_nothing_and_cites_nothing(self):
        self.tb = options_testbench(self)
        results, decks, reads = self.counted_grid_run(jobs=2)
        self.assertEqual(reads, [])
        self.assertEqual([r.status for r in results], ["ok"] * len(self.points))
        self.assertEqual([r.dut_sha256 for r in results], [""] * len(self.points))
        self.assertEqual(decks, self.standalone_decks())
        for deck in decks.values():
            self.assertNotIn("provenance:", deck)
            self.assertNotIn("device under test", deck)

    def test_empty_grid_reads_no_dut(self):
        with self.stubbed_ngspice(), counted_byte_reads(self.dut) as reads:
            results = runner_mod.run_grid(
                self.tb, fake_pdk(), [], make_temp_dir(self), jobs=2
            )
        self.assertEqual(results, [])
        self.assertEqual(reads, [])

    def test_later_grid_observes_changed_dut_bytes(self):
        original = hashlib.sha256(self.dut.read_bytes()).hexdigest()
        _, first, reads = self.counted_grid_run(jobs=2)
        self.assertEqual(len(reads), 1)
        self.dut.write_text(".subckt dut_under_test\n* edited\n.ends\n")
        results, second, reads = self.counted_grid_run(jobs=2)
        # Read again for the new grid, which now cites the edited bytes.
        self.assertEqual(len(reads), 1)
        edited = hashlib.sha256(self.dut.read_bytes()).hexdigest()
        self.assertNotEqual(edited, original)
        self.assertEqual(second, self.standalone_decks())
        for deck in second.values():
            self.assertIn(f"* provenance: schematic  sha256 {edited}", deck)
        self.assertEqual({r.dut_sha256 for r in results}, {edited})
        self.assertNotEqual(second, first)

    def test_prepared_lines_preserve_an_extracted_duts_class_path_and_digest(self):
        """The tracked post-layout pad-ring DUT renders exactly as before the
        grid shared it: the ``extracted`` class read off its ``layout/``
        path, the repo-relative include and the digest of its bytes."""
        dut = SIM_DIR.parent / "layout" / "sim" / "gf180_tmds_pad_ring_assembly_dut.spice"
        tb = dataclasses.replace(self.tb, dut=dut)
        prepared = runner_mod._prepare_dut(tb)
        digest = hashlib.sha256(dut.read_bytes()).hexdigest()
        self.assertEqual(
            prepared,
            runner_mod.PreparedDut(
                (
                    f"* provenance: extracted  sha256 {digest}",
                    f'.include "{dut}"',
                ),
                digest,
            ),
        )
        self.assertEqual(runner_mod._dut_lines(tb), list(prepared.lines))
        self.assertIsInstance(prepared.lines, tuple)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            prepared.sha256 = "0" * 64


class SharedGridWorkerLoopTests(unittest.TestCase):
    """Issue #538: the shared ``_run_grid_points`` worker loop returns results
    in input order while firing ``on_result`` inside whichever worker finished
    the point, across serial (``jobs <= 1``) and parallel (``jobs > 1``) counts.
    """

    def test_worker_counts_return_input_order_for_mixed_results(self):
        points = [make_point(temp_c=t) for t in (-40.0, 27.0, 125.0)]
        statuses = {
            points[0].corner_id: "ok",
            points[1].corner_id: "error",
            points[2].corner_id: "failed",
        }

        def run_one(point):
            return runner_mod.PointResult(point=point, status=statuses[point.corner_id])

        for jobs in (0, 1, 2, 8):
            with self.subTest(jobs=jobs):
                callbacks = []
                results = runner_mod._run_grid_points(
                    points, run_one, jobs=jobs, on_result=callbacks.append
                )
                self.assertEqual(
                    [r.point.corner_id for r in results],
                    [p.corner_id for p in points],
                )
                self.assertEqual([r.status for r in results], ["ok", "error", "failed"])
                self.assertCountEqual(
                    [r.point.corner_id for r in callbacks],
                    [p.corner_id for p in points],
                )

    def test_empty_grid_never_calls_worker_or_callback(self):
        def run_one(point):
            self.fail(f"worker called for empty grid: {point}")

        def on_result(result):
            self.fail(f"callback called for empty grid: {result}")

        for jobs in (0, 1, 2, 8):
            with self.subTest(jobs=jobs):
                self.assertEqual(
                    runner_mod._run_grid_points(
                        [], run_one, jobs=jobs, on_result=on_result
                    ),
                    [],
                )

    def test_parallel_callbacks_fire_in_completion_order_while_results_keep_input_order(self):
        points = [make_point(temp_c=t) for t in (-40.0, 27.0)]
        for jobs in (2, 8):
            with self.subTest(jobs=jobs):
                second_reported = threading.Event()
                callbacks = []

                def on_result(result):
                    callbacks.append(result)
                    if result.point.corner_id == points[1].corner_id:
                        second_reported.set()

                def run_one(point):
                    if point.corner_id == points[0].corner_id:
                        self.assertTrue(second_reported.wait(timeout=10))
                        return runner_mod.PointResult(point=point, status="ok")
                    return runner_mod.PointResult(
                        point=point, status="error", message="boom"
                    )

                results = runner_mod._run_grid_points(
                    points, run_one, jobs=jobs, on_result=on_result
                )
                self.assertEqual(
                    [r.point.corner_id for r in results],
                    [p.corner_id for p in points],
                )
                self.assertEqual([r.status for r in results], ["ok", "error"])
                self.assertEqual(
                    [r.point.corner_id for r in callbacks],
                    [p.corner_id for p in reversed(points)],
                )

    def test_none_callback_is_allowed(self):
        points = [make_point(temp_c=t) for t in (-40.0, 27.0)]
        for jobs in (1, 2):
            with self.subTest(jobs=jobs):
                results = runner_mod._run_grid_points(
                    points,
                    lambda p: runner_mod.PointResult(point=p, status="ok"),
                    jobs=jobs,
                    on_result=None,
                )
                self.assertEqual(
                    [r.point.corner_id for r in results],
                    [p.corner_id for p in points],
                )


class ManifestGridResolverTests(unittest.TestCase):
    def _transient_tb(self) -> tb_mod.Testbench:
        return load_testbench(
            self,
            {
                "netlist": "frag.spice",
                "analyses": [DEFAULT_TRAN_LINE],
                "measure": {"vout": "v(out)"},
                "rates_mbps": [742.5, 270.0],
                "transient": {"tstep_s": 2e-12, "tstop_s": 20e-9},
            },
        )

    def _dc_tb(self) -> tb_mod.Testbench:
        return load_testbench(
            self,
            {
                "netlist": "frag.spice",
                "analyses": ["op"],
                "measure": {"vout": "v(out)"},
            },
        )

    def test_resolve_grid_uses_manifest_defaults_with_rate_axis(self):
        tb = self._transient_tb()
        grid = corners_mod.resolve_grid(tb)
        self.assertEqual([c.name for c in grid.corners], ["tt", "ff", "ss", "fs", "sf"])
        self.assertEqual(grid.temperatures_c, (-40.0, 27.0, 125.0))
        self.assertEqual(grid.nominal_supply_v, 3.3)
        self.assertEqual(grid.supply_tolerance, 0.1)
        self.assertEqual(grid.supplies, (2.97, 3.3, 3.63))
        self.assertEqual(grid.rates_mbps, (742.5, 270.0))
        self.assertEqual(len(grid.points), 90)
        self.assertEqual(grid.points[0].corner_id, "tt_-40c_2.97v_742p5mbps")
        self.assertEqual(grid.points[1].corner_id, "tt_-40c_2.97v_270mbps")
        self.assertEqual(grid.points[-1].corner_id, "sf_125c_3.63v_270mbps")

    def test_resolve_grid_omits_rate_axis_for_dc_bench(self):
        tb = self._dc_tb()
        grid = corners_mod.resolve_grid(tb)
        self.assertIsNone(grid.rates_mbps)
        self.assertEqual(len(grid.points), 45)
        self.assertTrue(all(p.rate_mbps is None for p in grid.points))
        self.assertEqual(grid.points[0].corner_id, "tt_-40c_2.97v")
        self.assertEqual(grid.points[-1].corner_id, "sf_125c_3.63v")

    def test_resolve_grid_corner_precedence(self):
        tb = self._dc_tb()
        from_corners = corners_mod.resolve_grid(
            tb, corners=["ff", "tt"], corner_set="full"
        )
        self.assertEqual([c.name for c in from_corners.corners], ["ff", "tt"])

        from_set = corners_mod.resolve_grid(tb, corner_set="full")
        self.assertEqual(
            [c.name for c in from_set.corners],
            ["tt", "ff", "ss", "fs", "sf", "res_ff", "res_ss", "bjt_ff", "bjt_ss"],
        )

        from_manifest = corners_mod.resolve_grid(tb)
        self.assertEqual(
            [c.name for c in from_manifest.corners],
            ["tt", "ff", "ss", "fs", "sf"],
        )

    def test_resolve_grid_preserves_explicit_axis_order_and_zero_tolerance(self):
        tb = self._transient_tb()
        grid = corners_mod.resolve_grid(
            tb,
            corners=["ff", "tt"],
            temperatures_c=[125.0, -40.0],
            nominal_supply_v=3.2,
            supply_tolerance=0.0,
            rates_mbps=[270.0, 742.5],
        )
        self.assertEqual(grid.supplies, (3.2,))
        self.assertEqual(grid.nominal_supply_v, 3.2)
        self.assertEqual(grid.supply_tolerance, 0.0)
        self.assertEqual(
            [p.corner_id for p in grid.points],
            [
                "ff_125c_3.20v_270mbps",
                "ff_125c_3.20v_742p5mbps",
                "ff_-40c_3.20v_270mbps",
                "ff_-40c_3.20v_742p5mbps",
                "tt_125c_3.20v_270mbps",
                "tt_125c_3.20v_742p5mbps",
                "tt_-40c_3.20v_270mbps",
                "tt_-40c_3.20v_742p5mbps",
            ],
        )

    def test_resolve_grid_rejects_empty_rates_override(self):
        tb = self._transient_tb()
        with self.assertRaises(ValueError):
            corners_mod.resolve_grid(tb, rates_mbps=[])

    def test_cli_explicit_overrides_and_corner_precedence_in_dry_run(self):
        captured: dict[str, list[corners_mod.PvtPoint]] = {}

        def fake_dry_run(tb_, pdk_, points_, timeout_, stage_model_inputs=False):
            captured["points"] = list(points_)
            return ""

        with (
            mock.patch.object(cli_mod, "find_pdk", return_value=fake_pdk()),
            mock.patch.object(batch_mod, "dry_run_text", side_effect=fake_dry_run),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            rc = cli_mod.main(
                [
                    "cml-driver-eye",
                    "--backend",
                    "batch",
                    "--dry-run",
                    "--corner-set",
                    "full",
                    "--corners",
                    "ff",
                    "tt",
                    "--temps",
                    "125",
                    "-40",
                    "--supply",
                    "3.2",
                    "--supply-tol",
                    "0",
                    "--rates",
                    "270",
                    "742.5",
                ]
            )
        self.assertEqual(rc, cli_mod.EXIT_OK)
        self.assertEqual(
            [p.corner_id for p in captured["points"]],
            [
                "ff_125c_3.20v_270mbps",
                "ff_125c_3.20v_742p5mbps",
                "ff_-40c_3.20v_270mbps",
                "ff_-40c_3.20v_742p5mbps",
                "tt_125c_3.20v_270mbps",
                "tt_125c_3.20v_742p5mbps",
                "tt_-40c_3.20v_270mbps",
                "tt_-40c_3.20v_742p5mbps",
            ],
        )

    def test_cli_summary_reports_resolved_axes(self):
        tb = self._transient_tb()
        stdout = io.StringIO()

        def fake_run_grid(tb_, pdk_, points_, workdir_, **kwargs):
            return [
                runner_mod.PointResult(
                    point=p, status="ok", measurements={"vout": 1.0}
                )
                for p in points_
            ]

        with (
            mock.patch.object(cli_mod, "find_pdk", return_value=fake_pdk()),
            mock.patch.object(runner_mod, "ngspice_version", return_value="ngspice-47"),
            mock.patch.object(runner_mod, "run_grid", side_effect=fake_run_grid),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            rc = cli_mod.main(
                [
                    str(tb.directory),
                    "--no-write",
                    "--corners",
                    "ff",
                    "tt",
                    "--temps",
                    "125",
                    "-40",
                    "--supply",
                    "3.2",
                    "--supply-tol",
                    "0",
                    "--rates",
                    "270",
                    "742.5",
                ]
            )
        self.assertEqual(rc, cli_mod.EXIT_OK)
        text = stdout.getvalue()
        self.assertIn("corners   : ff, tt", text)
        self.assertIn("temps (C) : 125, -40", text)
        self.assertIn("supply (V): 3.2 (nominal 3.2 +/-0%)", text)
        self.assertIn("rate (Mbps/lane): 270, 742.5", text)
        self.assertIn("points    : 8", text)


class ConsoleGridLinesTests(unittest.TestCase):
    def _transient_tb(self) -> tb_mod.Testbench:
        return load_testbench(
            self,
            {
                "netlist": "frag.spice",
                "analyses": [DEFAULT_TRAN_LINE],
                "measure": {"vout": "v(out)"},
                "rates_mbps": [742.5, 270.0],
                "transient": {"tstep_s": 2e-12, "tstop_s": 20e-9},
            },
        )

    def _dc_tb(self) -> tb_mod.Testbench:
        return load_testbench(
            self,
            {
                "netlist": "frag.spice",
                "analyses": ["op"],
                "measure": {"vout": "v(out)"},
            },
        )

    def test_axes_keep_their_resolved_order_and_a_zero_tolerance_lists_one_rail(self):
        grid = corners_mod.resolve_grid(
            self._transient_tb(),
            corners=["ff", "tt"],
            temperatures_c=[125.0, -40.0],
            nominal_supply_v=3.2,
            supply_tolerance=0.0,
            rates_mbps=[270.0, 742.5],
        )
        self.assertEqual(
            report_mod.console_grid_lines(grid, 3),
            [
                "corners   : ff, tt",
                "temps (C) : 125, -40",
                "supply (V): 3.2 (nominal 3.2 +/-0%)",
                "rate (Mbps/lane): 270, 742.5",
                "points    : 8  (jobs=3)",
            ],
        )

    def test_manifest_defaults_list_every_rail_and_no_rate_row_for_a_dc_bench(self):
        grid = corners_mod.resolve_grid(self._dc_tb())
        self.assertEqual(
            report_mod.console_grid_lines(grid, 8),
            [
                "corners   : tt, ff, ss, fs, sf",
                "temps (C) : -40, 27, 125",
                "supply (V): 2.97, 3.3, 3.63 (nominal 3.3 +/-10%)",
                "points    : 45  (jobs=8)",
            ],
        )

    def test_sorted_corners_and_supplies_alphabetizes_corners_and_lists_rails_once(self):
        grid = corners_mod.resolve_grid(
            self._dc_tb(), corners=["tt", "ff", "ss", "fs", "sf"], supply_tolerance=1e-9
        )
        self.assertEqual(
            report_mod.console_grid_lines(grid, 8),
            [
                "corners   : tt, ff, ss, fs, sf",
                "temps (C) : -40, 27, 125",
                "supply (V): 3.3, 3.3, 3.3 (nominal 3.3 +/-1e-07%)",
                "points    : 45  (jobs=8)",
            ],
        )
        self.assertEqual(
            report_mod.console_grid_lines(grid, 8, sort_corners_and_supplies=True),
            [
                "corners   : ff, fs, sf, ss, tt",
                "temps (C) : -40, 27, 125",
                "supply (V): 3.3 (nominal 3.3 +/-1e-07%)",
                "points    : 45  (jobs=8)",
            ],
        )

    def test_sorted_corners_and_supplies_leaves_temperatures_and_rates_in_resolved_order(self):
        grid = corners_mod.resolve_grid(
            self._transient_tb(),
            corners=["ss", "tt", "ff"],
            temperatures_c=[27.0, -40.0, 125.0],
            rates_mbps=[742.5, 270.0, 742.5],
        )
        self.assertEqual(
            report_mod.console_grid_lines(grid, 4, sort_corners_and_supplies=True),
            [
                "corners   : ff, ss, tt",
                "temps (C) : 27, -40, 125",
                "supply (V): 2.97, 3.3, 3.63 (nominal 3.3 +/-10%)",
                "rate (Mbps/lane): 742.5, 270, 742.5",
                "points    : 81  (jobs=4)",
            ],
        )


class SummarizeTests(unittest.TestCase):
    """The summary of the ``evaluate_results`` verdict: the one PVT summary
    behind the console lines, the record's spread table and the grid-level
    spread checks. The evaluator selects the grid's ``ok`` results once for
    the summary, the limits and the count (issue #666), so each case here
    reads the summary through it. Issue #606: a corner id is formatted for
    the two extrema of each measurement alone, so these pin what that
    summary must keep -- the first sample on a tie, the status and
    missing-measurement filters, the undefined spread at a zero mean, and
    the field set a record publishes.
    """

    @staticmethod
    def _ok(point, measurements):
        return runner_mod.PointResult(point=point, status="ok", measurements=measurements)

    def _verdict(self, results, *names, checks=None) -> dict:
        """The evaluator's verdict on a bench that measures each of
        ``names`` from its own node and holds them to ``checks``."""
        tb = load_testbench(
            self,
            {
                "netlist": "frag.spice",
                "analyses": ["op"],
                "measure": {name: f"v({name})" for name in names},
                "checks": checks or {},
            },
        )
        return report_mod.evaluate_results(tb, results, expected_points=len(results))

    def test_repeated_extrema_report_the_first_sample_at_each_tie(self):
        results = [
            self._ok(make_point("ff", 125.0, 3.63), {"vout": 2.0}),
            self._ok(make_point("ss", -40.0, 2.97), {"vout": 0.5}),
            self._ok(make_point("sf", 27.0, 3.3), {"vout": 0.5}),
            self._ok(make_point("tt", 27.0, 3.3), {"vout": 2.0}),
        ]
        self.assertEqual(
            self._verdict(results, "vout")["summary"]["vout"],
            {
                "n": 4,
                "min": 0.5,
                "min_at": "ss_-40c_2.97v",
                "max": 2.0,
                "max_at": "ff_125c_3.63v",
                "mean": 1.25,
                "spread_pct": 120.0,
            },
        )

    def test_an_unsuccessful_point_supplies_neither_an_extreme_nor_a_limit_reading(self):
        """A failed and an errored point carry out-of-limit readings; only
        the two ``ok`` points reach the summary, the limits and the count,
        which agree on two."""
        results = [
            self._ok(make_point("tt", 27.0, 3.3), {"vout": 1.0}),
            runner_mod.PointResult(
                point=make_point("ss", -40.0, 2.97),
                status="failed",
                measurements={"vout": -9.0},
                message="Error: missing vdiff",
            ),
            runner_mod.PointResult(
                point=make_point("ff", 125.0, 3.63),
                status="error",
                measurements={"vout": 9.0},
                message="ngspice exited 1",
            ),
            self._ok(make_point("sf", 27.0, 3.3), {"vout": 3.0}),
        ]
        verdict = self._verdict(results, "vout", checks={"vout": {"min": 0.0, "max": 5.0}})
        self.assertEqual(
            verdict["summary"],
            {
                "vout": {
                    "n": 2,
                    "min": 1.0,
                    "min_at": "tt_27c_3.30v",
                    "max": 3.0,
                    "max_at": "sf_27c_3.30v",
                    "mean": 2.0,
                    "spread_pct": 100.0,
                },
            },
        )
        self.assertEqual(
            (verdict["n_ok"], verdict["failures"], verdict["status"]), (2, [], "error")
        )

    def test_a_point_without_the_measurement_is_left_out_of_it_alone(self):
        results = [
            self._ok(make_point("ss", -40.0, 3.3), {"vout": 1.0, "ileak": 0.5}),
            self._ok(make_point("tt", 27.0, 3.3), {"ileak": 1.5}),
            self._ok(make_point("ff", 125.0, 3.3), {"vout": 3.0}),
        ]
        self.assertEqual(
            self._verdict(results, "vout", "ileak", "vdiff")["summary"],
            {
                "vout": {
                    "n": 2,
                    "min": 1.0,
                    "min_at": "ss_-40c_3.30v",
                    "max": 3.0,
                    "max_at": "ff_125c_3.30v",
                    "mean": 2.0,
                    "spread_pct": 100.0,
                },
                "ileak": {
                    "n": 2,
                    "min": 0.5,
                    "min_at": "ss_-40c_3.30v",
                    "max": 1.5,
                    "max_at": "tt_27c_3.30v",
                    "mean": 1.0,
                    "spread_pct": 100.0,
                },
                "vdiff": {"n": 0},
            },
        )

    def test_a_zero_mean_leaves_the_spread_undefined(self):
        results = [
            self._ok(make_point("ss", -40.0, 3.3), {"vdiff": -1.0}),
            self._ok(make_point("ff", 125.0, 3.3), {"vdiff": 1.0}),
        ]
        self.assertEqual(
            self._verdict(results, "vdiff")["summary"]["vdiff"],
            {
                "n": 2,
                "min": -1.0,
                "min_at": "ss_-40c_3.30v",
                "max": 1.0,
                "max_at": "ff_125c_3.30v",
                "mean": 0.0,
                "spread_pct": None,
            },
        )

    def test_only_the_extrema_corner_ids_are_formatted(self):
        points = [
            make_point(corner, temp, vdd)
            for corner in ("tt", "ss")
            for temp in (-40.0, 125.0)
            for vdd in (3.3, 3.63)
        ]
        results = [
            self._ok(point, {"vout": float(i), "ileak": float(7 - i)})
            for i, point in enumerate(points)
        ]
        names = ["vout", "ileak", "absent"]
        formatted = []
        corner_id = corners_mod.PvtPoint.corner_id

        class CountingCornerId:
            """A data descriptor, so it outranks the id a point caches in its
            instance ``__dict__`` and every read of it is recorded."""

            def __get__(self, point, owner=None):
                formatted.append(point)
                return corner_id.__get__(point, owner)

            def __set__(self, point, value):
                raise AttributeError("corner_id is read-only")

        with mock.patch.object(corners_mod.PvtPoint, "corner_id", CountingCornerId()):
            summary = self._verdict(results, *names)["summary"]

        self.assertEqual(summary, self._verdict(results, *names)["summary"])
        self.assertEqual(
            [point.corner_id for point in formatted],
            ["tt_-40c_3.30v", "ss_125c_3.63v", "ss_125c_3.63v", "tt_-40c_3.30v"],
        )


class ConsoleSummaryLinesTests(unittest.TestCase):
    HEADER = f"  {'measurement':<16}{'min':>16}{'max':>16}{'mean':>16}{'spread %':>12}"

    def test_formats_numeric_missing_undefined_spread_and_ordered_failures(self):
        p_lo = make_point("ss", -40.0, 2.97)
        p_hi = make_point("ff", 125.0, 3.63)
        results = [
            runner_mod.PointResult(
                point=p_lo,
                status="ok",
                measurements={"vout": 0.5, "vdiff": -1.0, "ileak": 1.25e-6},
            ),
            runner_mod.PointResult(
                point=p_hi,
                status="ok",
                measurements={"vout": 2.5, "vdiff": 1.0, "ileak": 2.5e-6},
            ),
        ]
        tb = load_testbench(
            self,
            {
                "netlist": "frag.spice",
                "analyses": ["op"],
                "measure": {
                    "vout": "v(out)",
                    "vdiff": "v(diff)",
                    "missing_meas": "v(missing)",
                    "ileak": "v(ileak)",
                },
                "checks": {
                    "vout": {"min": 1.0, "max": 2.0, "max_spread_pct": 50.0},
                    "vdiff": {"min_spread_pct": 5.0},
                    "missing_meas": {"max_spread_pct": 10.0},
                },
            },
        )
        verdict = report_mod.evaluate_results(tb, results, expected_points=len(results))
        summary, failures = verdict["summary"], verdict["failures"]

        expected_body = [
            f"  {'vout':<16}{'0.5':>16}{'2.5':>16}{'1.5':>16}{'133.333':>12}",
            f"  {'vdiff':<16}{'-1':>16}{'1':>16}{'0':>16}{'n/a':>12}",
            f"  {'missing_meas':<16}{'no data':>16}",
            f"  {'ileak':<16}{'1.250000e-06':>16}{'2.500000e-06':>16}{'1.875000e-06':>16}{'66.6667':>12}",
            "  CHECK FAIL vout min=1 got 0.5 at ss_-40c_2.97v",
            "  CHECK FAIL vout max=2 got 2.5 at ff_125c_3.63v",
            "  CHECK FAIL vout max_spread_pct=50 got 133.333 at grid",
            "  CHECK FAIL vdiff min_spread_pct=5 got n/a at grid",
            "  CHECK FAIL missing_meas max_spread_pct=10 got n/a at grid",
        ]

        self.assertEqual(
            report_mod.console_summary_lines(summary, failures),
            [self.HEADER, *expected_body],
        )
        self.assertEqual(
            report_mod.console_summary_lines(summary, failures, include_header=True),
            [self.HEADER, *expected_body],
        )
        self.assertEqual(
            report_mod.console_summary_lines(summary, failures, include_header=False),
            expected_body,
        )

    def test_empty_summary_and_failures_with_and_without_header(self):
        self.assertEqual(report_mod.console_summary_lines({}, []), [self.HEADER])
        self.assertEqual(
            report_mod.console_summary_lines({}, [], include_header=False), []
        )


class ConsoleProgressRowTests(unittest.TestCase):
    MEASURES = ["vout", "vdiff", "ileak"]

    def test_ok_row_follows_manifest_order_and_skips_omitted_and_unrequested_readings(self):
        result = runner_mod.PointResult(
            point=make_point("ss", -40.0, 2.97),
            status="ok",
            measurements={"ileak": 1.25e-6, "spurious": 9.0, "vout": 0.5},
        )
        self.assertEqual(
            report_mod.console_progress_row(result, 1, 27, self.MEASURES),
            "[  1/27] ok   ss_-40c_2.97v" + " " * 20 + "vout=0.5  ileak=1.250000e-06",
        )

    def test_ok_row_without_readings_keeps_the_separator_after_the_point_id(self):
        result = runner_mod.PointResult(point=make_point(), status="ok", measurements={})
        self.assertEqual(
            report_mod.console_progress_row(result, 2, 27, self.MEASURES),
            "[  2/27] ok   tt_27c_3.30v" + " " * 21,
        )

    def test_failed_row_carries_the_point_message(self):
        result = runner_mod.PointResult(
            point=make_point("ff", 125.0, 3.63),
            status="failed",
            message="Error: fixture failure",
        )
        self.assertEqual(
            report_mod.console_progress_row(result, 3, 27, self.MEASURES),
            "[  3/27] FAIL ff_125c_3.63v" + " " * 20 + "Error: fixture failure",
        )

    def test_error_row_keeps_a_long_point_id_intact(self):
        corner = corners_mod.Corner(name="x" * 24, sections=("typical",))
        point = corners_mod.PvtPoint(corner=corner, temp_c=125.0, vdd=3.63)
        self.assertGreater(len(point.corner_id), 32)
        result = runner_mod.PointResult(
            point=point, status="error", message="ngspice exited 1"
        )
        self.assertEqual(
            report_mod.console_progress_row(result, 4, 27, self.MEASURES),
            f"[  4/27] ERR  {point.corner_id} ngspice exited 1",
        )

    def test_completed_count_is_at_least_three_digits_wide(self):
        result = runner_mod.PointResult(point=make_point(), status="ok", measurements={})
        self.assertEqual(
            report_mod.console_progress_row(result, 1000, 1000, self.MEASURES),
            "[1000/1000] ok   tt_27c_3.30v" + " " * 21,
        )


class EvaluateResultsTests(unittest.TestCase):
    """``evaluate_results``: the one PVT verdict behind the record status and
    the runner exit codes (issue #553)."""

    def _tb(self) -> tb_mod.Testbench:
        return load_testbench(
            self,
            {
                "netlist": "frag.spice",
                "analyses": ["op"],
                "measure": {"vout": "v(out)"},
                "checks": {"vout": {"min": 0, "max": 2, "max_spread_pct": 10.0}},
            },
        )

    @staticmethod
    def _results(*values) -> list[runner_mod.PointResult]:
        """One ``tt`` point per value, in order; ``None`` did not complete."""
        temps = (-40.0, 27.0, 125.0)
        return [
            runner_mod.PointResult(
                point=make_point("tt", temps[i], 3.3),
                status="ok" if value is not None else "failed",
                measurements={} if value is None else {"vout": value},
                message="" if value is not None else "Error: fixture failure",
            )
            for i, value in enumerate(values)
        ]

    def test_a_complete_grid_within_spec_passes(self):
        tb = self._tb()
        results = self._results(1.0, 1.0, 1.0)
        verdict = report_mod.evaluate_results(tb, results, expected_points=len(results))
        self.assertEqual(verdict["status"], "pass")
        self.assertEqual(verdict["n_ok"], 3)
        self.assertEqual(verdict["failures"], [])
        self.assertEqual(
            verdict["summary"],
            {
                "vout": {
                    "n": 3,
                    "min": 1.0,
                    "min_at": "tt_-40c_3.30v",
                    "max": 1.0,
                    "max_at": "tt_-40c_3.30v",
                    "mean": 1.0,
                    "spread_pct": 0.0,
                },
            },
        )

    def test_a_violated_check_fails_a_complete_grid(self):
        tb = self._tb()
        results = self._results(3.0, 1.0, 1.0)
        verdict = report_mod.evaluate_results(tb, results, expected_points=len(results))
        self.assertEqual(verdict["status"], "fail")
        self.assertEqual(verdict["n_ok"], 3)
        self.assertEqual(
            verdict["failures"],
            [
                {
                    "measurement": "vout",
                    "kind": "max",
                    "limit": 2,
                    "value": 3.0,
                    "at": "tt_-40c_3.30v",
                },
                {
                    "measurement": "vout",
                    "kind": "max_spread_pct",
                    "limit": 10.0,
                    "value": 120.0,
                    "at": "grid",
                },
            ],
        )

    def test_an_incomplete_grid_is_an_error_even_when_a_check_fails(self):
        tb = self._tb()
        results = self._results(None, 1.0, 3.0)
        verdict = report_mod.evaluate_results(tb, results, expected_points=3)
        self.assertEqual(verdict["status"], "error")
        self.assertEqual(verdict["n_ok"], 2)
        self.assertTrue(verdict["failures"])

    def test_the_expected_point_count_decides_whether_a_grid_is_complete(self):
        tb = self._tb()
        results = self._results(1.0, 1.0, 1.0)
        complete = report_mod.evaluate_results(tb, results, expected_points=len(results))
        short = report_mod.evaluate_results(tb, results, expected_points=len(results) + 1)
        self.assertEqual(complete["status"], "pass")
        self.assertEqual(short["status"], "error")
        self.assertEqual(short["n_ok"], len(results))
        self.assertEqual(short["failures"], [])

    def test_build_record_publishes_the_verdict_of_the_results_it_is_supplied(self):
        """The record's status, points ok, summary and checks are the
        evaluator's. ``points`` holds one point more than ``results``: record
        construction classifies the results it is supplied, where the Spot
        runner is judged against the grid it requested."""
        tb = self._tb()
        for values, status in (
            ((1.0, 1.0, 1.0), "pass"),
            ((3.0, 1.0, 1.0), "fail"),
            ((None, 1.0, 3.0), "error"),
        ):
            with self.subTest(status=status):
                results = self._results(*values)
                record = report_mod.build_record(
                    tb=tb,
                    points=[r.point for r in results] + [make_point("ff", 125.0, 3.63)],
                    results=results,
                    env=report_mod.environment(
                        fake_pdk(),
                        "ngspice-47",
                        make_temp_dir(self),
                        {"commit": "x", "branch": "main", "dirty": False},
                    ),
                    record_id="r",
                    started_utc="t",
                    wall_seconds=1.0,
                )
                verdict = report_mod.evaluate_results(
                    tb, results, expected_points=len(results)
                )
                self.assertEqual(record["status"], status)
                self.assertEqual(record["status"], verdict["status"])
                self.assertEqual(record["grid"]["points"], 4)
                self.assertEqual(record["grid"]["points_ok"], verdict["n_ok"])
                self.assertEqual(record["summary"], verdict["summary"])
                self.assertEqual(record["checks"]["passed"], not verdict["failures"])
                self.assertEqual(record["checks"]["failures"], verdict["failures"])

    def test_build_record_publishes_the_environment_it_is_supplied(self):
        """``env`` is used as given -- the caller sampled it where the run
        happened -- and record construction probes no host of its own. A
        batch run's backend and staging summary land in the record's copy,
        not in the caller's dict."""
        tb = self._tb()
        results = self._results(1.0, 1.0, 1.0)
        env = {
            **report_mod.runtime_metadata(),
            "ngspice": "ngspice-47",
            "pdk": fake_pdk().provenance(),
            "git": {"commit": "x", "short": "x", "branch": "main", "dirty": False},
        }
        supplied = dict(env)

        def refused(name):
            return mock.patch.object(
                report_mod, name, side_effect=AssertionError(f"{name}() probed the host")
            )

        with refused("environment"), refused("runtime_metadata"), refused("git_provenance"):
            common = dict(
                tb=tb, points=[r.point for r in results], results=results, env=env,
                record_id="r", started_utc="t", wall_seconds=1.0,
            )
            local = report_mod.build_record(**common)
            batch = report_mod.build_record(**common, backend="batch")
        self.assertEqual(local["environment"], supplied)
        self.assertEqual(
            {key: value for key, value in batch["environment"].items() if key not in supplied},
            {"backend": "batch", "models_staged": None},
        )
        self.assertEqual(env, supplied)

    def test_build_record_publishes_the_conformance_it_is_supplied(self):
        """``conformance`` is the caller's own matrix check -- the corner CLI
        passes the one that admitted the run -- published as the record's
        ``matrix`` field without a second check over the same points."""
        tb = self._tb()
        results = self._results(1.0, 1.0, 1.0)
        conformance = {"full": False, "missing": ["supply: missing 2.97 V, 3.63 V"]}
        with mock.patch.object(
            report_mod,
            "matrix_conformance",
            side_effect=AssertionError("a supplied result was checked again"),
        ):
            record = report_mod.build_record(
                tb=tb,
                points=[r.point for r in results],
                results=results,
                env={},
                record_id="r",
                started_utc="t",
                wall_seconds=1.0,
                conformance=conformance,
            )
        self.assertIs(record["matrix"], conformance)

    def test_build_record_calculates_the_conformance_for_a_caller_that_has_none(self):
        """Without a supplied result the record checks its own points: the
        Spot ``record`` command assembles a record in a process that never
        saw the run's check."""
        tb = self._tb()
        for corners, full in ((["tt"], False), (["tt", "ff", "ss"], False), (["mos"], True)):
            with self.subTest(corners=corners):
                grid = corners_mod.resolve_grid(tb, corners=corners)
                results = [
                    runner_mod.PointResult(point=p, status="ok", measurements={"vout": 1.0})
                    for p in grid.points
                ]
                record = report_mod.build_record(
                    tb=tb,
                    points=list(grid.points),
                    results=results,
                    env={},
                    record_id="r",
                    started_utc="t",
                    wall_seconds=1.0,
                )
                self.assertEqual(
                    record["matrix"], report_mod.matrix_conformance(tb, list(grid.points))
                )
                self.assertEqual(record["matrix"]["full"], full)

    def test_build_record_publishes_the_testbench_provenance_it_is_supplied(self):
        """``testbench_provenance`` is used as given -- the Spot ``record``
        command passes the dict it compared with the receipt -- and record
        construction then collects none of its own. Omitted, the record
        collects the testbench's, as the corner CLI's does."""
        tb = self._tb()
        results = self._results(1.0, 1.0, 1.0)
        collected = tb.provenance()
        supplied = {**collected, "netlist_sha256": "0" * 64}
        common = dict(
            tb=tb, points=[r.point for r in results], results=results,
            env=report_mod.environment(
                fake_pdk(), "ngspice-47", make_temp_dir(self),
                {"commit": "x", "branch": "main", "dirty": False},
            ),
            record_id="r", started_utc="t", wall_seconds=1.0,
        )
        with mock.patch.object(
            tb_mod.Testbench,
            "provenance",
            side_effect=AssertionError("Testbench.provenance() collected a second time"),
        ):
            record = report_mod.build_record(**common, testbench_provenance=supplied)
        self.assertEqual(record["testbench"], supplied)
        self.assertEqual(report_mod.build_record(**common)["testbench"], collected)


def _write_manifest(bench: Path, manifest: dict) -> Path:
    """Write ``manifest`` and its netlist fragment into ``bench``; return the
    manifest path. The caller creates the directory."""
    (bench / "frag.spice").write_text("* fragment\n")
    manifest_path = bench / tb_mod.MANIFEST_NAME
    manifest_path.write_text(json.dumps(manifest))
    return manifest_path


def _experiment(case: unittest.TestCase, name: str = "exp") -> tuple[Path, Path, Path]:
    """A standard-layout fixture in a fresh temporary directory.

    Returns ``(<tmp>/<name>, <tmp>/<name>/testbench, <...>/testbench/tb.json)``.
    """
    exp = make_temp_dir(case) / name
    bench = exp / tb_mod.TESTBENCH_DIRNAME
    bench.mkdir(parents=True)
    manifest = _write_manifest(bench, {"netlist": "frag.spice", "measure": {"vout": "v(out)"}})
    return exp, bench, manifest


class ManifestLocatorTests(unittest.TestCase):
    """One manifest locator feeds both ``load()`` and the CLI (issue #549)."""

    def test_locator_accepts_manifest_testbench_dir_and_experiment_dir(self):
        exp, bench, manifest = _experiment(self)
        self.assertEqual(tb_mod.locate_manifest(manifest), manifest)
        self.assertEqual(tb_mod.locate_manifest(bench), manifest)
        self.assertEqual(tb_mod.locate_manifest(exp), manifest)

    def test_locator_returns_none_when_no_manifest_is_present(self):
        empty = make_temp_dir(self) / "exp"
        empty.mkdir()
        (empty / "notes.txt").write_text("not a manifest\n")
        self.assertIsNone(tb_mod.locate_manifest(empty))
        self.assertIsNone(tb_mod.locate_manifest(empty / "notes.txt"))
        self.assertIsNone(tb_mod.locate_manifest(empty / "missing"))

    def test_locator_follows_a_linked_directory_and_a_symlink_named_tb_json(self):
        exp, bench, manifest = _experiment(self)
        linked_dir = exp.parent / "linked-exp"
        linked_dir.symlink_to(exp, target_is_directory=True)
        self.assertEqual(
            tb_mod.locate_manifest(linked_dir),
            linked_dir / tb_mod.TESTBENCH_DIRNAME / tb_mod.MANIFEST_NAME,
        )
        link_home = exp.parent / "link-home"
        link_home.mkdir()
        linked_manifest = link_home / tb_mod.MANIFEST_NAME
        linked_manifest.symlink_to(manifest)
        self.assertEqual(tb_mod.locate_manifest(linked_manifest), linked_manifest)
        self.assertEqual(tb_mod.locate_manifest(link_home), linked_manifest)
        # The loader canonicalizes the path it is given: the ``tb.json`` symlink
        # itself resolves onto the real manifest, while the directory holding it
        # stays that directory -- so the netlist is sought beside the symlink.
        self.assertEqual(tb_mod.load(linked_manifest).directory, bench.resolve())
        with self.assertRaises(FileNotFoundError) as caught:
            tb_mod.load(link_home)
        self.assertEqual(
            str(caught.exception),
            f"{link_home.resolve() / tb_mod.MANIFEST_NAME}: netlist "
            f"{(link_home / 'frag.spice').resolve()} does not exist",
        )

    def test_load_keeps_canonicalizing_before_it_locates(self):
        _, bench, _ = _experiment(self)
        differently_named = bench / "other.json"
        differently_named.write_text("{}")
        link_home = make_temp_dir(self) / "link-home"
        link_home.mkdir()
        (link_home / tb_mod.MANIFEST_NAME).symlink_to(differently_named)
        self.assertIsNotNone(tb_mod.locate_manifest(link_home / tb_mod.MANIFEST_NAME))
        with self.assertRaises(FileNotFoundError) as caught:
            tb_mod.load(link_home / tb_mod.MANIFEST_NAME)
        self.assertEqual(
            str(caught.exception), f"no {tb_mod.MANIFEST_NAME} in {differently_named.resolve()}"
        )

    def test_load_reports_the_resolved_directory_when_no_manifest_is_present(self):
        exp = make_temp_dir(self) / "exp"
        exp.mkdir()
        with self.assertRaises(FileNotFoundError) as caught:
            tb_mod.load(exp)
        self.assertEqual(str(caught.exception), f"no {tb_mod.MANIFEST_NAME} in {exp.resolve()}")

    def test_nested_manifest_wins_over_a_direct_one_from_every_entry_path(self):
        exp, bench, nested = _experiment(self)
        nested.write_text(
            json.dumps({"netlist": "frag.spice", "measure": {"vout": "v(out)"}, "name": "nested"})
        )
        direct = _write_manifest(
            exp, {"netlist": "frag.spice", "measure": {"vout": "v(out)"}, "name": "direct"}
        )
        self.assertEqual(tb_mod.locate_manifest(exp), nested)
        self.assertEqual(tb_mod.locate_manifest(direct), nested)
        for entry in (exp, bench, nested, direct):
            with self.subTest(entry=str(entry.relative_to(exp.parent))):
                tb = tb_mod.load(entry)
                self.assertEqual(tb.directory, bench.resolve())
                self.assertEqual(tb.name, "nested")

    def test_located_manifest_with_a_missing_netlist_surfaces_its_own_error(self):
        exp, bench, _ = _experiment(self)
        manifest = _write_manifest(bench, {"netlist": "gone.spice", "measure": {"vout": "v(out)"}})
        self.assertEqual(tb_mod.locate_manifest(exp), manifest)
        with self.assertRaises(FileNotFoundError) as caught:
            tb_mod.load(exp)
        self.assertEqual(
            str(caught.exception),
            f"{manifest.resolve()}: netlist {(bench / 'gone.spice').resolve()} does not exist",
        )


class CliManifestResolutionTests(unittest.TestCase):
    """The CLI picks its candidate through the shared locator (issue #549)."""

    def test_cli_passes_the_first_candidate_the_locator_accepts(self):
        exp, _, _ = _experiment(self)
        self.assertEqual(cli_mod._resolve_tb_path(str(exp)), Path(str(exp)))
        self.assertEqual(
            cli_mod._resolve_tb_path(str(exp / tb_mod.TESTBENCH_DIRNAME)),
            Path(str(exp / tb_mod.TESTBENCH_DIRNAME)),
        )

    def test_cli_falls_back_to_the_sim_directory_for_a_bare_slug(self):
        with contextlib.chdir(make_temp_dir(self)):
            self.assertEqual(
                cli_mod._resolve_tb_path("esd-clamp-cv"), cli_mod.SIM_DIR / "esd-clamp-cv"
            )

    def test_cli_prefers_the_working_directory_over_the_sim_directory(self):
        cwd_exp, _, _ = _experiment(self, name="esd-clamp-cv")
        with contextlib.chdir(cwd_exp.parent):
            self.assertEqual(cli_mod._resolve_tb_path("esd-clamp-cv"), Path("esd-clamp-cv"))

    def test_cli_lists_available_benches_when_no_candidate_matches(self):
        with self.assertRaises(FileNotFoundError) as caught:
            cli_mod._resolve_tb_path("no-such-experiment")
        text = str(caught.exception)
        self.assertIn(
            "no experiment 'no-such-experiment'; tried: no-such-experiment, "
            f"{cli_mod.SIM_DIR / 'no-such-experiment'}.",
            text,
        )
        self.assertIn("Available: ", text)
        for directory in tb_mod.discover(cli_mod.SIM_DIR):
            self.assertIn(directory.name, text)

    def test_cli_has_no_private_manifest_predicate(self):
        self.assertFalse(hasattr(cli_mod, "_has_manifest"))

    def _dry_run(self, argument: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(cli_mod, "find_pdk", return_value=fake_pdk()),
            mock.patch("subprocess.run") as run,
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = cli_mod.main([argument, "--backend", "batch", "--dry-run"])
        run.assert_not_called()
        return code, out.getvalue(), err.getvalue()

    def test_cli_dry_run_output_is_identical_for_every_accepted_input_form(self):
        slug = "esd-clamp-cv"
        exp = cli_mod.SIM_DIR / slug
        bench = exp / tb_mod.TESTBENCH_DIRNAME
        tmp = make_temp_dir(self)
        linked_dir = tmp / "linked-exp"
        linked_dir.symlink_to(exp, target_is_directory=True)
        link_home = tmp / "link-home"
        link_home.mkdir()
        (link_home / tb_mod.MANIFEST_NAME).symlink_to(bench / tb_mod.MANIFEST_NAME)
        forms = {
            "slug": slug,
            "experiment dir": str(exp),
            "testbench dir": str(bench),
            "explicit tb.json": str(bench / tb_mod.MANIFEST_NAME),
            "linked directory": str(linked_dir),
            "symlink named tb.json": str(link_home / tb_mod.MANIFEST_NAME),
        }
        outputs = {}
        for label, form in forms.items():
            with self.subTest(form=label):
                code, out, err = self._dry_run(form)
                self.assertEqual(code, cli_mod.EXIT_OK, err)
                self.assertIn("# point ", out)
                self.assertIn("nothing submitted", err)
                outputs[label] = (out, err)
        self.assertEqual(len(set(outputs.values())), 1, "dry-run output differs across input forms")

    def test_cli_dry_run_resolves_manifest_symlink_with_an_inaccessible_sibling(self):
        exp, _, nested = _experiment(self)
        direct = _write_manifest(
            exp, {"netlist": "gone.spice", "measure": {"vout": "v(out)"}}
        )
        links = exp.parent / "links"
        links.mkdir()
        linked_manifest = links / tb_mod.MANIFEST_NAME
        linked_manifest.symlink_to(direct)
        denied_probe = links / tb_mod.TESTBENCH_DIRNAME / tb_mod.MANIFEST_NAME
        is_file = Path.is_file

        def deny_sibling_probe(path: Path) -> bool:
            if path == denied_probe:
                raise PermissionError(f"cannot access {path}")
            return is_file(path)

        with mock.patch.object(Path, "is_file", deny_sibling_probe):
            result = self._dry_run(str(linked_manifest))

        self.assertEqual(result[0], cli_mod.EXIT_OK, result[2])
        self.assertEqual(result, self._dry_run(str(nested)))

    def test_cli_dry_run_surfaces_a_selected_manifest_missing_its_netlist(self):
        exp, bench, _ = _experiment(self, name="broken-exp")
        _write_manifest(bench, {"netlist": "gone.spice", "measure": {"vout": "v(out)"}})
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(cli_mod, "find_pdk", return_value=fake_pdk()),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = cli_mod.main([str(exp), "--backend", "batch", "--dry-run"])
        self.assertEqual(code, cli_mod.EXIT_ENVIRONMENT)
        self.assertEqual(
            err.getvalue(),
            "error: "
            + f"{(bench / tb_mod.MANIFEST_NAME).resolve()}: netlist "
            f"{(bench / 'gone.spice').resolve()} does not exist\n",
        )
        self.assertEqual(out.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
