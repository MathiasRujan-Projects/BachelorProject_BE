"""Unit tests for analytics helpers (no database)."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from telemetry.analytics_db import build_race_events  # noqa: E402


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
