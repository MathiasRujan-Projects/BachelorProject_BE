"""Block 3 race tools: synthetic field and Monza defect regressions."""
from __future__ import annotations

import os
import unittest

os.environ.setdefault("F1_RADIO_PLANNER", "rules")
os.environ.setdefault("F1_PG_ENABLED", "0")

from telemetry.engineer_v2.tools_race import (
    build_race_field,
    evaluate_rejoin_projection,
    resolve_driver,
)
from telemetry.engineer_v2.tools_registry import ToolSession, invoke_tool
from telemetry.voice_talkback.context import build_context
from telemetry.voice_talkback.query import answer_text


def _synthetic_20_car(*, player_pos: int = 12) -> tuple[dict, dict]:
    """20-car grid with measured gaps; player at ``player_pos``."""
    cars = []
    leader_gap = 0
    for pos in range(1, 21):
        g = (pos - 1) * 2500
        cars.append(
            {
                "index": pos,
                "vehicle_idx": pos,
                "position": pos,
                "delta_to_leader_ms": g,
                "delta_to_car_in_front_ms": 2500 if pos > 1 else 0,
                "delta_source": "observed_udp",
                "position_source": "observed_udp",
                "current_lap_num": 20,
                "result_status": 2,
                "pit_status": 0,
                "last_lap_time_ms": 80000 + pos * 10,
                "num_pit_stops": 1 if pos % 5 == 0 else 0,
            }
        )
    participants = [
        {"vehicle_idx": i, "name": f"Driver {i}", "race_number": i + 10, "your_telemetry": 1}
        for i in range(1, 21)
    ]
    participants[0]["name"] = "Max Verstappen"
    participants[0]["race_number"] = 1
    participants[2]["name"] = "Charles Leclerc"
    participants[2]["race_number"] = 16
    participants[player_pos - 1]["name"] = "Player"
    telemetry = {
        "session_uid": 991001,
        "session_time": 100.0,
        "player_car_index": player_pos,
        "cars_progress_session_time": 100.0,
        "cars_compounds_session_time": 100.0,
        "cars_progress": cars,
        "cars_compounds": [
            {"index": i, "tyre_compound_actual": 17, "tyres_age_laps": 8 + (i % 6)} for i in range(1, 21)
        ],
        "participants": participants,
        "session": {"pit_rejoin_position": 2, "safety_car_status": 0},
        "tyre_data": {"tyre_compound_actual": 17, "tyre_age_laps": 12},
    }
    brief = {
        "lap": 19,
        "live_lap": 20,
        "total_laps": 53,
        "gap_history": [
            {"lap": 18, "ahead_ms": 3500, "behind_ms": 2800},
            {"lap": 19, "ahead_ms": 3200, "behind_ms": 2600},
            {"lap": 20, "ahead_ms": 3000, "behind_ms": 2400},
        ],
        "strategy": {
            "pit_loss": {"pit_loss_ms": 18000, "source": "fixed_default"},
            "pit_window": {"first_lap": 24, "last_lap": 28},
        },
    }
    return telemetry, brief


class RaceToolsSyntheticTests(unittest.TestCase):
    def test_standings_leader_gap_cumulative(self) -> None:
        telem, brief = _synthetic_20_car(player_pos=12)
        session = ToolSession(snapshot=telem, brief=brief)
        report, _ = invoke_tool("get_gap", session, {"to": "leader"})
        self.assertTrue(report.available)
        ms = report.result["gap_ms"]
        self.assertEqual(ms, (12 - 1) * 2500)

    def test_get_driver_by_name_and_number(self) -> None:
        telem, brief = _synthetic_20_car()
        field = build_race_field(telem, brief)
        car, kind, _ = resolve_driver("where is Verstappen", field)
        self.assertEqual(kind, "name")
        self.assertEqual(car.get("name"), "Max Verstappen")
        self.assertEqual(car.get("position"), 1)
        car2, kind2, _ = resolve_driver("gap with car number 18", field, to="18")
        car2b, kind2b, _ = resolve_driver("car number 18", field)
        self.assertEqual(kind2b, "number")
        self.assertEqual(car2b.get("race_number"), 18)

    def test_lap_time_ahead_is_opponent_lap_not_pace_delta(self) -> None:
        telem, brief = _synthetic_20_car(player_pos=6)
        ctx = build_context(telem, brief)
        ans = answer_text("lap time of the car ahead last lap", ctx)
        self.assertIn("last lap", ans.text.lower())
        self.assertNotIn("pace", ans.text.lower())

    def test_rejoin_prefers_traffic_over_game_p2(self) -> None:
        telem, brief = _synthetic_20_car(player_pos=12)
        payload = evaluate_rejoin_projection(telem, brief)
        self.assertEqual(payload["status"], "ok")
        self.assertGreaterEqual(int(payload["rejoin_expected"]), 15)
        self.assertEqual(payload["game_pit_rejoin_position"], 2)

    def test_gap_trend_behind_gaining(self) -> None:
        telem, brief = _synthetic_20_car()
        session = ToolSession(snapshot=telem, brief=brief)
        report, _ = invoke_tool("get_gap_trend", session, {"target": "behind", "laps": 3})
        self.assertTrue(report.available)
        self.assertGreater(report.result.get("delta_ms") or 0, 0)


class MonzaRegressionTests(unittest.TestCase):
    QUESTIONS = (
        ("gap to the leader", "leader"),
        ("gap with P8", "P8"),
        ("gap with Lance Stroll", "stroll"),
        ("am I gaining on the car behind", "behind"),
        ("target lap", "target"),
        ("If I pit now which position will I end up", "rejoin"),
    )

    def test_monza_question_list(self) -> None:
        telem, brief = _synthetic_20_car()
        participants = telem["participants"]
        for row in participants:
            if row.get("race_number") == 18:
                row["name"] = "Lance Stroll"
        for row in telem["cars_progress"]:
            if row["position"] == 8:
                row["index"] = 8
        ctx = build_context(telem, brief)
        for question, tag in self.QUESTIONS:
            ans = answer_text(question, ctx)
            self.assertNotIn("not available", ans.text.lower(), msg=question)
            if tag == "leader":
                self.assertIn("leader", ans.text.lower())
            if tag == "rejoin":
                self.assertRegex(ans.text, r"P\d+")


if __name__ == "__main__":
    unittest.main()