"""Tests for corner IDs, PVT grid resolution and the reader that turns a
request's process entries back into harness corners."""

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
    fake_ngspice,
    fake_pdk,
    load_testbench,
    make_point,
    transient_testbench,
)
from harness import batch as batch_mod  # noqa: E402
from harness import cli as cli_mod  # noqa: E402
from harness import corners as corners_mod  # noqa: E402
from harness import evidence_lint  # noqa: E402
from harness import runner as runner_mod  # noqa: E402
from harness import testbench as tb_mod  # noqa: E402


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

    def test_decimal_temperatures_parse_with_and_without_a_rate(self):
        for temp, label in ((1e-5, "0.00001"), (-1e-5, "-0.00001"), (1234567.0, "1234570")):
            for rate, token in ((None, None), (270.0, "270mbps"), (742.5, "742p5mbps")):
                with self.subTest(temp=temp, rate=rate):
                    point = make_point(temp_c=temp, rate_mbps=rate)
                    suffix = f"_{token}" if token else ""
                    self.assertEqual(point.log_name, f"tt_{label}c_3.30v{suffix}.log")
                    self.assertEqual(evidence_lint._parse_corner_id(point.corner_id), (None, token))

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
    def test_finite_nonpositive_tolerance_keeps_one_rounded_rail(self):
        for tolerance in (0.0, -0.1, -1e308):
            with self.subTest(tolerance=tolerance):
                self.assertEqual(corners_mod.supply_points(3.12345678, tolerance), [3.123457])

    def test_overflow_depends_on_the_combination_of_manifest_and_override(self):
        tb = load_testbench(
            self,
            {
                "netlist": "frag.spice", "measure": {"x": "v(x)"},
                "nominal_supply_v": 1.7e308, "supply_tolerance": 0,
            },
        )
        self.assertEqual(corners_mod.resolve_grid(tb).supplies, (1.7e308,))
        with self.assertRaisesRegex(ValueError, "finite"):
            corners_mod.resolve_grid(tb, supply_tolerance=0.1)
        with self.assertRaisesRegex(ValueError, "finite"):
            corners_mod.resolve_grid(tb, supply_tolerance=float("-inf"))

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

    def test_resolve_grid_refuses_a_rates_override_without_a_rate_axis(self):
        # Issue #1984: an override cannot add the axis a manifest did not
        # declare -- every rate would label the same rate-independent analysis.
        tb = dc_testbench(self)
        for rates in ([270.0, 742.5], [742.5], []):
            with self.subTest(rates=rates):
                with self.assertRaises(ValueError) as caught:
                    corners_mod.resolve_grid(tb, rates_mbps=rates)
                self.assertIn(f"{tb.name}: --rates", str(caught.exception))

    def test_resolve_grid_keeps_custom_override_rates_on_a_rate_bench(self):
        grid = corners_mod.resolve_grid(
            transient_testbench(self),
            corners=["tt"],
            temperatures_c=[27.0],
            supply_tolerance=0.0,
            rates_mbps=[540, 270],
        )
        self.assertEqual(grid.rates_mbps, (540.0, 270.0))
        self.assertTrue(all(type(rate) is float for rate in grid.rates_mbps))
        self.assertEqual(
            [p.corner_id for p in grid.points],
            ["tt_27c_3.30v_540mbps", "tt_27c_3.30v_270mbps"],
        )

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
            mock.patch.object(runner_mod, "find_ngspice", return_value=fake_ngspice()),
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


class LogNameTests(unittest.TestCase):
    """Issue #1959: one rule names a point's raw log, and a grid that spells
    one name twice is refused before any point runs."""

    def test_log_name_is_the_corner_id_with_a_log_suffix(self):
        self.assertEqual(make_point("ss", -40.0, 2.97).log_name, "ss_-40c_2.97v.log")
        self.assertEqual(
            make_point("tt", 27.0, 3.3, rate_mbps=742.5).log_name,
            "tt_27c_3.30v_742p5mbps.log",
        )

    def test_a_grid_without_a_repeated_log_name_yields_its_points_in_order(self):
        grid = corners_mod.resolve_grid(transient_testbench(self))
        points = grid.points_with_distinct_logs()
        self.assertEqual(points, list(grid.points))
        self.assertTrue(all(a is b for a, b in zip(points, grid.points)))

    def test_name_limit_includes_the_longer_deck_suffix(self):
        tb = dc_testbench(self)

        def grid_at(temp):
            return corners_mod.resolve_grid(
                tb, corners=["tt"], temperatures_c=[temp], supply_tolerance=0.0
            )

        [point] = grid_at(1e-237).points_with_distinct_logs()
        self.assertEqual(len(point.deck_name.encode()), 255)
        grid = grid_at(1e-238)
        [point] = grid.points
        self.assertEqual(len(point.deck_name.encode()), 256)
        self.assertEqual(len(point.log_name.encode()), 254)
        with self.assertRaisesRegex(corners_mod.PointNameError, r"\.spice.*255"):
            grid.points_with_distinct_logs()

    def test_a_tight_supply_tolerance_spells_one_log_for_three_points(self):
        """``--supply-tol .001``: 3.2967, 3.3 and 3.3033 V are all ``3.30v``."""
        tb = transient_testbench(self)
        grid = corners_mod.resolve_grid(
            tb, corners=["tt"], temperatures_c=[27.0], supply_tolerance=0.001, rates_mbps=[270.0]
        )
        self.assertEqual(len(grid.points), 3)
        with self.assertRaises(corners_mod.LogNameCollision) as refused:
            grid.points_with_distinct_logs()
        message = str(refused.exception)
        self.assertIn("3 grid points would write one log, tt_27c_3.30v_270mbps.log", message)
        self.assertIn(
            "tt 27.0c 3.2967v 270.0mbps, tt 27.0c 3.3v 270.0mbps, tt 27.0c 3.3033v 270.0mbps",
            message,
        )
        self.assertIsInstance(refused.exception, ValueError)

    def test_axes_that_differ_only_past_the_ids_digits_share_a_log(self):
        """27 and 27.00001 C both print ``27c``; 270 and 270.00001 Mbps both
        print ``270mbps``."""
        tb = transient_testbench(self)
        for overrides, name in (
            ({"temperatures_c": [27.0, 27.00001]}, "tt_27c_3.30v_742p5mbps.log"),
            ({"temperatures_c": [27.0], "rates_mbps": [270.0, 270.00001]}, "tt_27c_3.30v_270mbps.log"),
        ):
            with self.subTest(name=name):
                grid = corners_mod.resolve_grid(
                    tb, corners=["tt"], supply_tolerance=0.0, **overrides
                )
                with self.assertRaises(corners_mod.LogNameCollision) as refused:
                    grid.points_with_distinct_logs()
                self.assertIn(f"2 grid points would write one log, {name}", str(refused.exception))

    def test_an_exact_repeat_of_an_axis_value_is_refused(self):
        tb = dc_testbench(self)
        grid = corners_mod.resolve_grid(
            tb, corners=["tt"], temperatures_c=[27.0, 27.0], supply_tolerance=0.0
        )
        self.assertEqual(len(grid.points), 2)
        with self.assertRaisesRegex(
            corners_mod.LogNameCollision, "tt_27c_3.30v.log: tt 27.0c 3.3v, tt 27.0c 3.3v"
        ):
            grid.points_with_distinct_logs()

    def test_the_first_repeated_log_name_in_grid_order_is_the_one_reported(self):
        """Two collisions: ``ff`` at index 0 repeats before ``tt`` does, and
        every point sharing the reported name is listed, later ones too."""
        tb = transient_testbench(self)
        grid = corners_mod.resolve_grid(
            tb,
            corners=["ff", "tt"],
            temperatures_c=[27.0, 27.00001],
            supply_tolerance=0.0,
            rates_mbps=[742.5],
        )
        self.assertEqual(
            [p.corner_id for p in grid.points],
            ["ff_27c_3.30v_742p5mbps"] * 2 + ["tt_27c_3.30v_742p5mbps"] * 2,
        )
        with self.assertRaises(corners_mod.LogNameCollision) as refused:
            grid.points_with_distinct_logs()
        message = str(refused.exception)
        self.assertIn(
            "ff_27c_3.30v_742p5mbps.log: ff 27.0c 3.3v 742.5mbps, ff 27.00001c 3.3v 742.5mbps",
            message,
        )
        self.assertNotIn("tt_27c", message)

    def test_interleaved_repeats_report_the_log_that_repeats_first(self):
        """27, 125, 125, 27, 125: 27 C appears first but 125 C repeats first,
        and the 125 C point after the 27 C repeat is still listed."""
        tb = transient_testbench(self)
        grid = corners_mod.resolve_grid(
            tb,
            corners=["tt"],
            temperatures_c=[27.0, 125.0, 125.00001, 27.00001, 125.00002],
            supply_tolerance=0.0,
            rates_mbps=[270.0],
        )
        with self.assertRaises(corners_mod.LogNameCollision) as refused:
            grid.points_with_distinct_logs()
        message = str(refused.exception)
        self.assertIn(
            "3 grid points would write one log, tt_125c_3.30v_270mbps.log: "
            "tt 125.0c 3.3v 270.0mbps, tt 125.00001c 3.3v 270.0mbps, tt 125.00002c 3.3v 270.0mbps",
            message,
        )
        self.assertNotIn("tt_27c", message)

    def test_the_resolver_keeps_every_point_for_the_generators_that_write_no_logs(self):
        """The envelope and PEX generators resolve a grid and count its points;
        the refusal belongs to the conversion, not to ``resolve_grid``."""
        tb = transient_testbench(self)
        grid = corners_mod.resolve_grid(
            tb, corners=["tt"], temperatures_c=[27.0], supply_tolerance=0.001, rates_mbps=[270.0]
        )
        self.assertEqual(len(grid.points), 3)
        self.assertEqual(grid.supplies, (3.2967, 3.3, 3.3033))

    def test_every_shipped_benchs_default_grid_spells_distinct_log_names(self):
        """No shipped manifest collides at its own axes, so the refusal is a
        no-op on every default grid."""
        benches = sorted(SIM_DIR.glob("*/testbench/tb.json"))
        self.assertTrue(benches)
        total = 0
        for manifest in benches:
            with self.subTest(bench=manifest.parent.parent.name):
                grid = corners_mod.resolve_grid(tb_mod.load(manifest.parent))
                total += len(grid.points_with_distinct_logs())
        self.assertEqual(total, 765)


class RequestCornerTests(unittest.TestCase):
    """``request_corners`` (issues #1938, #2107): a request's process entry
    is the harness corner it names only when it sends that corner's model
    sections, in order. A report carries the name alone, so every reader of
    a report relies on this having been checked on the request."""

    @staticmethod
    def entries(names):
        """The ``corners.process`` block the shared request builder writes
        for ``names``."""
        return [
            {"name": corner.name, "sections": list(corner.sections)}
            for corner in corners_mod.resolve_corners(names)
        ]

    def refusal(self, processes) -> str:
        with self.assertRaises(corners_mod.RequestCornerError) as refused:
            corners_mod.request_corners(processes)
        return str(refused.exception)

    def test_every_harness_corner_is_read_back_in_request_order(self):
        for names in (["full"], ["sf", "tt", "ss"], ["bjt_ss", "res_ff"], ["tt"]):
            with self.subTest(names=names):
                expected = corners_mod.resolve_corners(names)
                self.assertEqual(corners_mod.request_corners(self.entries(names)), expected)
                self.assertEqual(
                    corners_mod.request_corners(self.entries(names)[::-1]), expected[::-1]
                )
        self.assertEqual(corners_mod.request_corners([]), [])

    def test_a_corner_sent_twice_is_returned_twice(self):
        """Which corners a request owes is its caller's to count."""
        slow, typical = self.entries(["ss", "tt"])
        self.assertEqual(
            [corner.name for corner in corners_mod.request_corners([slow, typical, slow])],
            ["ss", "tt", "ss"],
        )

    def test_keys_klt_sim_does_not_read_are_ignored(self):
        """``klt sim`` reads an entry's ``name`` and ``sections`` and nothing
        else, so nothing else decides which models ran."""
        (slow,) = self.entries(["ss"])
        self.assertEqual(
            corners_mod.request_corners([{**slow, "description": "all device families slow"}]),
            [corners_mod.CORNERS["ss"]],
        )

    def test_any_sections_but_the_named_corners_are_refused_with_both_lists(self):
        """Every harness corner, sending everything ``klt sim`` would accept
        or a hand edit could leave in place of its own bundle."""
        bundles = [corner.sections for corner in corners_mod.CORNERS.values()]
        self.assertEqual(len(set(bundles)), len(bundles), "two corners share one bundle")
        for name, corner in corners_mod.CORNERS.items():
            own = list(corner.sections)
            other = corners_mod.CORNERS["tt" if name != "tt" else "ss"]
            diode = own.index("diode_typical") if "diode_typical" in own else own.index(
                f"diode_{name}"
            )
            swapped = list(own)
            swapped[diode] = "diode_ss" if own[diode] == "diode_typical" else "diode_typical"
            cases = {
                "another corner's bundle": list(other.sections),
                "one diode section": swapped,
                "reversed": own[::-1],
                "two families exchanged": [own[1], own[0], *own[2:]],
                "shortened": own[:-1],
                "extended": [*own, own[-1]],
                "only the MOS section": own[:1],
                "empty": [],
                "null": None,
                "one string": " ".join(own),
                "a tuple": tuple(own),
                "a mapping": dict.fromkeys(own),
                "upper case": [section.upper() for section in own],
                "padded": [*own[:-1], own[-1] + " "],
                # klt sim's per-section library form: the same section names,
                # read from a file other than the request's models.lib.
                "a section from its own library": [
                    own[0], *({"lib": "other.ngspice", "section": s} for s in own[1:])
                ],
            }
            for label, sections in cases.items():
                with self.subTest(corner=name, sections=label):
                    self.assertNotEqual(sections, own)
                    self.assertEqual(
                        self.refusal([{"name": name, "sections": sections}]),
                        f"corner {name!r} sends sections {sections!r},"
                        f" not the harness's {own!r}",
                    )
            with self.subTest(corner=name, sections="omitted"):
                self.assertEqual(
                    self.refusal([{"name": name}]),
                    f"corner {name!r} sends sections None, not the harness's {own!r}",
                )

    def test_the_first_offending_entry_is_the_one_named(self):
        typical, fast, slow = self.entries(["tt", "ff", "ss"])
        message = self.refusal(
            [typical, {**fast, "sections": typical["sections"]}, {"name": "ss"}]
        )
        self.assertIn("corner 'ff' sends sections", message)
        self.assertNotIn("'ss'", message.split("not the harness's")[0])

    def test_an_entry_that_names_no_harness_corner_is_refused(self):
        slow = list(corners_mod.CORNERS["ss"].sections)
        known = ", ".join(sorted(corners_mod.CORNERS))
        for name in ("slow", "SS", "ss ", "typical", "mos", "", None, 0, True, ["ss"], {"ss": 1}):
            with self.subTest(name=name):
                self.assertEqual(
                    self.refusal([{"name": name, "sections": slow}]),
                    f"corners.process names {name!r}, which is not a harness corner"
                    f" (known corners: {known})",
                )
        with self.subTest(name="absent"):
            self.assertIn("corners.process names None,", self.refusal([{"sections": slow}]))

    def test_an_entry_that_is_not_a_bundle_is_refused(self):
        """A bare string is ``klt sim``'s one-section corner: ``"ss"`` loads
        the slow MOS section and no passive section at all."""
        for entry in ("ss", None, 3, ["ss", "res_ss"], ("ss",)):
            with self.subTest(entry=entry):
                self.assertEqual(
                    self.refusal([*self.entries(["tt"]), entry]),
                    f"corners.process entry {entry!r} is not a named section bundle",
                )

    def test_a_process_axis_that_is_not_a_list_is_refused(self):
        (slow,) = self.entries(["ss"])
        for processes in (None, {}, slow, "ss", 5, (slow,)):
            with self.subTest(processes=processes):
                self.assertEqual(
                    self.refusal(processes),
                    f"corners.process is {processes!r}, not a list of named section bundles",
                )


class SavedRequestProcessTests(unittest.TestCase):
    """``saved_request_processes`` (issues #2107, #2184): the process names a
    saved request runs, for a reader that has a report's names and none of
    its sections. ``run_envelope.py verify`` and the duty bench's
    ``compare_realmux.py`` both take the names from here, so what it refuses
    is what neither can pair with another corner's readings."""

    OVERRIDE = "the saved request overrides corners.process with _explicit_points"

    @staticmethod
    def request(names, **keys) -> dict:
        """A saved request sending ``names``' bundles, with ``keys`` beside
        its ``corners``."""
        corners = {"process": RequestCornerTests.entries(names), "temperature_param": "temp_c"}
        return {"corners": corners, **keys}

    def refusal(self, request) -> corners_mod.RequestCornerError:
        with self.assertRaises(corners_mod.RequestCornerError) as refused:
            corners_mod.saved_request_processes(request)
        return refused.exception

    def test_names_come_back_in_request_order_for_any_subset(self):
        """A nominal run sends ``tt`` alone: which corners are owed is the
        caller's to count, so a subset is read as sent."""
        for names in (["tt"], ["ss"], ["sf", "tt", "ss"], ["mos"], ["full"]):
            with self.subTest(names=names):
                expected = [corner.name for corner in corners_mod.resolve_corners(names)]
                request = self.request(names)
                self.assertEqual(corners_mod.saved_request_processes(request), expected)
                request["corners"]["process"].reverse()
                self.assertEqual(corners_mod.saved_request_processes(request), expected[::-1])
        request = self.request(["tt"])
        request["corners"]["process"] = []
        self.assertEqual(corners_mod.saved_request_processes(request), [])

    def test_a_name_sent_twice_is_returned_twice(self):
        request = self.request(["ss", "tt"])
        request["corners"]["process"].append(request["corners"]["process"][0])
        self.assertEqual(corners_mod.saved_request_processes(request), ["ss", "tt", "ss"])

    def test_keys_beside_the_process_axis_do_not_decide_the_names(self):
        request = self.request(["tt", "ss"], netlist="body.spice", backend="batch")
        request["corners"].update(temperature_c=[27.0], params={"vdd_val": [3.3]})
        self.assertEqual(corners_mod.saved_request_processes(request), ["tt", "ss"])

    def test_empty_exclusions_and_top_level_options_leave_the_grid_intact(self):
        for exclude in ([], None):
            with self.subTest(exclude=exclude):
                request = self.request(["tt"], exclude=exclude, options={"timeout_s": 60})
                self.assertEqual(corners_mod.saved_request_processes(request), ["tt"])

    def test_temperature_binding_must_match_the_writer(self):
        request = self.request(["tt"])
        del request["corners"]["temperature_param"]
        self.assertIn("corners.temperature_param", str(self.refusal(request)))
        for binding in (None, "", "rterm", "rate_val", ["temp_c"]):
            with self.subTest(binding=binding):
                request["corners"]["temperature_param"] = binding
                error = str(self.refusal(request))
                self.assertIn("corners.temperature_param", error)
                self.assertIn(repr(binding), error)
                self.assertIn(runner_mod.TEMP_PARAM, error)

    def test_other_ways_to_select_or_expand_points_are_refused(self):
        for field, value in (
            ("_regrade", {"select_corner_ids": ["tt/novdd/27C"]}),
            ("monte_carlo", {"n": 2, "seed": 1, "vary": "process"}),
        ):
            with self.subTest(field=field):
                self.assertIn(field, str(self.refusal(self.request(["tt"], **{field: value}))))
        for key, value in (
            ("units", [{"process": "tt"}]),
            ("supply_v", {"vavcc": [3.0, 3.3]}),
            ("variants", [{"name": "low", "sources": {"vavcc": 3.0}}]),
        ):
            with self.subTest(key=key):
                request = self.request(["tt"])
                request["corners"][key] = value
                self.assertIn(f"corners.{key}", str(self.refusal(request)))

    def test_only_null_explicit_points_leave_the_declared_axis_in_effect(self):
        """``klt sim`` runs the worker points whenever the field is non-null,
        an empty list included, so every such value is an override."""
        self.assertEqual(
            corners_mod.saved_request_processes(self.request(["tt", "ss"], _explicit_points=None)),
            ["tt", "ss"],
        )
        worker = {
            "process": "ss",
            "temperature_c": 125,
            "params": {"temp_c": 125, "vdd_val": 2.97, "rate_val": 270},
            "process_sections": list(corners_mod.CORNERS["tt"].sections),
        }
        for points in ([worker], [], {}, False, 0, "", "ss"):
            with self.subTest(points=points):
                refused = self.refusal(self.request(["tt", "ss"], _explicit_points=points))
                self.assertEqual(str(refused), self.OVERRIDE)

    def test_an_override_is_named_whatever_the_process_axis_sends(self):
        """The worker points run instead of the axis, so the axis is not
        what to report."""
        doctored = self.request(["tt", "ss"], _explicit_points=[])
        doctored["corners"]["process"][1]["sections"] = doctored["corners"]["process"][0]["sections"]
        for request in (doctored, {"_explicit_points": []}, {"corners": None, "_explicit_points": {}}):
            with self.subTest(request=request):
                self.assertEqual(str(self.refusal(request)), self.OVERRIDE)

    def test_a_refused_axis_is_the_saved_requests_in_the_entry_readers_words(self):
        """Every refusal of ``request_corners`` passes through under one
        prefix, with the entry reader's error as its cause."""
        typical, slow = RequestCornerTests.entries(["tt", "ss"])
        for label, processes in (
            ("typical sections as ss", [typical, {**slow, "sections": typical["sections"]}]),
            ("reordered sections", [{**slow, "sections": slow["sections"][::-1]}]),
            ("no sections", [{"name": "ss"}]),
            ("no harness corner", [{"name": "slow", "sections": slow["sections"]}]),
            ("a bare section name", [typical, "ss"]),
            ("a mapping", {"ss": slow["sections"]}),
        ):
            with self.subTest(processes=label):
                with self.assertRaises(corners_mod.RequestCornerError) as entry_refused:
                    corners_mod.request_corners(processes)
                refused = self.refusal({"corners": {"process": processes}})
                self.assertEqual(str(refused), f"the saved request's {entry_refused.exception}")
                self.assertIsInstance(refused.__cause__, corners_mod.RequestCornerError)
                self.assertEqual(str(refused.__cause__), str(entry_refused.exception))
        refused = self.refusal(
            {"corners": {"process": [typical, {**slow, "sections": typical["sections"]}]}}
        )
        self.assertEqual(
            str(refused),
            f"the saved request's corner 'ss' sends sections {typical['sections']!r},"
            f" not the harness's {slow['sections']!r}",
        )

    def test_a_request_without_a_process_axis_is_refused_not_a_crash(self):
        for request in (
            {}, {"corners": None}, {"corners": []}, {"corners": {}},
            {"corners": {"process": None}}, {"_explicit_points": None}, None, [], "request", 0,
        ):
            with self.subTest(request=request):
                self.assertEqual(
                    str(self.refusal(request)),
                    "the saved request's corners.process is None,"
                    " not a list of named section bundles",
                )


if __name__ == "__main__":
    unittest.main()
