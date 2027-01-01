"""Tests for corner IDs and PVT grid resolution."""

from __future__ import annotations

import contextlib
import dataclasses
import io
import sys
import unittest
from pathlib import Path
from unittest import mock

SIM_DIR = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
for _dir in (SIM_DIR, TESTS_DIR):
    if str(_dir) not in sys.path:
        sys.path.insert(0, str(_dir))

from _harness_fixtures import (  # noqa: E402
    dc_testbench,
    fake_pdk,
    load_testbench,
    make_point,
    transient_testbench,
)
from harness import batch as batch_mod  # noqa: E402
from harness import cli as cli_mod  # noqa: E402
from harness import corners as corners_mod  # noqa: E402
from harness import runner as runner_mod  # noqa: E402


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


class ManifestGridResolverTests(unittest.TestCase):
    def test_resolve_grid_uses_manifest_defaults_with_rate_axis(self):
        tb = transient_testbench(self)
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
        tb = dc_testbench(self)
        grid = corners_mod.resolve_grid(tb)
        self.assertIsNone(grid.rates_mbps)
        self.assertEqual(len(grid.points), 45)
        self.assertTrue(all(p.rate_mbps is None for p in grid.points))
        self.assertEqual(grid.points[0].corner_id, "tt_-40c_2.97v")
        self.assertEqual(grid.points[-1].corner_id, "sf_125c_3.63v")

    def test_resolve_grid_keeps_manifest_temperatures_and_converts_an_override(self):
        """Issue #1993: the grid carries the loader's float tuple as loaded,
        and an explicit override -- ``--temps`` -- is the only conversion."""
        tb = load_testbench(
            self,
            {
                "netlist": "frag.spice",
                "measure": {"vout": "v(out)"},
                "corners": ["tt"],
                "supply_tolerance": 0,
                "temperatures_c": [125, -40, 4.5],
            },
        )
        grid = corners_mod.resolve_grid(tb)
        self.assertIs(grid.temperatures_c, tb.temperatures_c)
        self.assertEqual(grid.temperatures_c, (125.0, -40.0, 4.5))
        self.assertEqual(
            [p.corner_id for p in grid.points],
            ["tt_125c_3.30v", "tt_-40c_3.30v", "tt_4.5c_3.30v"],
        )

        overridden = corners_mod.resolve_grid(tb, temperatures_c=[27, -40])
        self.assertEqual(overridden.temperatures_c, (27.0, -40.0))
        self.assertEqual([type(t) for t in overridden.temperatures_c], [float, float])
        self.assertEqual([p.temp_c for p in overridden.points], [27.0, -40.0])

    def test_resolve_grid_corner_precedence(self):
        tb = dc_testbench(self)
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
        tb = transient_testbench(self)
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
        tb = transient_testbench(self)
        with self.assertRaises(ValueError):
            corners_mod.resolve_grid(tb, rates_mbps=[])

    def test_cli_explicit_overrides_and_corner_precedence_in_dry_run(self):
        captured: dict[str, list[corners_mod.PvtPoint]] = {}

        def fake_dry_run(tb_, pdk_, points_, timeout_, stage_model_inputs=False, max_concurrent_jobs=None):
            captured["points"] = list(points_)
            return "", 0

        with (
            mock.patch.object(cli_mod, "find_pdk", return_value=fake_pdk()),
            mock.patch.object(batch_mod, "dry_run_swept_text", side_effect=fake_dry_run),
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
        tb = transient_testbench(self)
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


if __name__ == "__main__":
    unittest.main()
