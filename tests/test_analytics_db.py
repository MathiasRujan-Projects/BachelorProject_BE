"""Unit tests for analytics helpers (no database)."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from contextlib import contextmanager  # noqa: E402
from unittest import mock  # noqa: E402

from telemetry import analytics_db  # noqa: E402
from telemetry.analytics_db import build_race_events  # noqa: E402


class _FakeCursor:
    def __init__(self, rows):
        self.rows = rows
        self.executed = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        self.executed.append((sql, params))

    def fetchall(self):
        return self.rows


class _FakePool:
    def __init__(self, rows):
        self.cursor_obj = _FakeCursor(rows)

    @contextmanager
    def connection(self):
        conn = mock.Mock()
        conn.cursor.return_value = self.cursor_obj
        yield conn


class TableSeriesTests(unittest.TestCase):
    def test_partial_tyre_rows_merge_per_timestamp_and_carry_forward(self) -> None:
        rows = [
            (1.0, 80, None),
            (1.0, None, 10.0),
            (2.0, 82, None),
        ]
        pool = _FakePool(rows)
        with mock.patch.object(analytics_db, "get_pool", return_value=pool):
            out = analytics_db._fetch_table_series(
                -5, 0, "tyre_state", ("tyre_temp_surface_fl", "tyre_wear_fl"), 1000
            )
        self.assertEqual(
            out,
            [
                {"session_time": 1.0, "tyre_temp_surface_fl": 80, "tyre_wear_fl": 10.0},
                {"session_time": 2.0, "tyre_temp_surface_fl": 82, "tyre_wear_fl": 10.0},
            ],
        )
        sql, params = pool.cursor_obj.executed[0]
        self.assertIn("FROM tyre_state", sql)
        self.assertEqual(params, (-5, 0))

    def test_time_window_is_bound_as_parameters(self) -> None:
        pool = _FakePool([])
        with mock.patch.object(analytics_db, "get_pool", return_value=pool):
            analytics_db._fetch_table_series(7, 1, "driver_inputs", ("speed",), 100, 10.0, 20.0)
        sql, params = pool.cursor_obj.executed[0]
        self.assertIn("FROM driver_input", sql)
        self.assertIn("session_time >= %s AND session_time <= %s", sql)
        self.assertEqual(params, (7, 1, 10.0, 20.0))

    def test_unknown_table_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            analytics_db._fetch_table_series(1, 0, "lap; DROP TABLE lap", ("x",), 10)


class RaceEventTests(unittest.TestCase):
    def test_red_flag_runs_until_restart_lights_out(self) -> None:
        out = build_race_events(
            safety_car=[(0.0, 0)],
            events=[
                (0.0, "LGOT", None, None),
                (1337.0, "RDFL", None, None),
                (1947.0, "LGOT", None, None),
                (5400.0, "CHQF", None, None),
            ],
            laps=[(12, 1241.0, 1347.0), (14, 1947.0, 2060.0)],
            player_idx=21,
            session_end=5433.0,
        )
        red = [p for p in out["periods"] if p["kind"] == "red_flag"]
        self.assertEqual(len(red), 1)
        self.assertEqual(red[0]["start"], 1337.0)
        self.assertEqual(red[0]["end"], 1947.0)
        self.assertEqual(red[0]["lap"], 12)
        self.assertEqual(red[0]["label"], "Red flag")
        kinds = [m["kind"] for m in out["markers"]]
        self.assertEqual(kinds, ["lights_out", "restart", "chequered"])
        self.assertEqual(out["markers"][1]["label"], "Restart")

    def test_safety_car_and_vsc_periods(self) -> None:
        out = build_race_events(
            safety_car=[(0.0, 0), (100.0, 2), (130.0, 1), (200.0, 0)],
            events=[],
            laps=[(2, 90.0, 210.0)],
            player_idx=21,
            session_end=400.0,
        )
        kinds = [(p["kind"], p["start"], p["end"]) for p in out["periods"]]
        self.assertEqual(
            kinds,
            [
                ("virtual_safety_car", 100.0, 130.0),
                ("safety_car", 130.0, 200.0),
            ],
        )

    def test_yellow_flag_periods_from_sector_flags(self) -> None:
        out = build_race_events(
            safety_car=[(0.0, 0)],
            events=[],
            laps=[(1, 0.0, 100.0)],
            player_idx=21,
            session_end=80.0,
            sector_flags=[(0.0, 0), (10.0, 3), (25.0, 3), (40.0, 1)],
        )
        yellow = [p for p in out["periods"] if p["kind"] == "yellow"]
        self.assertEqual(len(yellow), 1)
        self.assertEqual(yellow[0]["start"], 10.0)
        self.assertEqual(yellow[0]["end"], 40.0)
        self.assertEqual(yellow[0]["label"], "Yellow flag")

    def test_only_player_penalties_with_known_types(self) -> None:
        out = build_race_events(
            safety_car=[],
            events=[
                (12.0, "PENA", 10, {"penalty_type": 5}),
                (50.0, "PENA", 21, {"penalty_type": 5}),
                (60.0, "PENA", 21, {"penalty_type": 99}),
            ],
            laps=[(1, 0.0, 80.0)],
            player_idx=21,
            session_end=80.0,
        )
        self.assertEqual([m["label"] for m in out["markers"]], ["Warning"])
        self.assertEqual(out["markers"][0]["t"], 50.0)


if __name__ == "__main__":
    unittest.main()
