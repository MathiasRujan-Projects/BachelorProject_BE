"""Block 3 race tools: synthetic field and Monza defect regressions."""
from __future__ import annotations

import os
import unittest

os.environ.setdefault("F1_RADIO_PLANNER", "rules")
os.environ.setdefault("F1_PG_ENABLED", "0")

from telemetry.engineer_v2.race_prefetch import infer_get_gap_args, prefetch_args_for_tool
from telemetry.engineer_v2.tools_race import (
    build_race_field,
    compute_target_lap_time,
    evaluate_rejoin_projection,
    resolve_driver,
)
from telemetry.voice_talkback.query import gap_words
from telemetry.voice_talkback import race_answers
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

    def test_gap_trend_behind_losing_to_car_behind(self) -> None:
        telem, brief = _synthetic_20_car()
        session = ToolSession(snapshot=telem, brief=brief)
        report, _ = invoke_tool("get_gap_trend", session, {"target": "behind", "laps": 3})
        self.assertTrue(report.available)
        self.assertGreater(report.result.get("delta_ms") or 0, 0)
        self.assertFalse(report.result.get("gaining_on_target"))

    def test_gap_words_half_second(self) -> None:
        self.assertEqual(gap_words(27500), "27.5 seconds")

    def test_target_lap_catch_math(self) -> None:
        telem, brief = _synthetic_20_car(player_pos=11)
        brief["live_lap"] = 20
        brief["total_laps"] = 53
        field = build_race_field(telem, brief)
        ahead = next(c for c in field.cars if c.get("position") == 10)
        for row in telem["cars_progress"]:
            if row["position"] == 10:
                row["last_lap_time_ms"] = 80110
        field = build_race_field(telem, brief)
        ahead = next(c for c in field.cars if c.get("position") == 10)
        payload = compute_target_lap_time(telem, brief, target=ahead, laps_remaining=34)
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["mode"], "catch")
        self.assertAlmostEqual(int(payload["required_lap_time_ms"]), 80036, delta=2)
        self.assertEqual(int(payload["gap_ms"]), 2500)

    def test_prefetch_gap_with_stroll(self) -> None:
        telem, brief = _synthetic_20_car(player_pos=12)
        for row in telem["participants"]:
            if row.get("race_number") == 18:
                row["name"] = "Lance Stroll"
        args = infer_get_gap_args("gap with Lance Stroll")
        self.assertEqual(args, {"to": "driver", "query": "gap with Lance Stroll"})
        session = ToolSession(snapshot=telem, brief=brief, question="gap with Lance Stroll")
        report, _ = invoke_tool("get_gap", session, prefetch_args_for_tool("get_gap", session.question))
        self.assertTrue(report.available)
        self.assertEqual(report.result.get("target_name"), "Lance Stroll")
        self.assertEqual(report.result.get("target_position"), 8)

    def test_lap_time_ahead_names_opponent_lap(self) -> None:
        telem, brief = _synthetic_20_car(player_pos=6)
        for row in telem["cars_progress"]:
            if row["position"] == 5:
                row["last_lap_time_ms"] = 79123
        for row in telem["participants"]:
            if row["vehicle_idx"] == 5:
                row["name"] = "Rival Ahead"
        te_pa = next(r["last_lap_time_ms"] for r in telem["cars_progress"] if r["position"] == 6)
        ctx = build_context(telem, brief)
        ans = answer_text("lap time of the car ahead last lap", ctx)
        self.assertIn("Rival Ahead", ans.text)
        self.assertIn("one nineteen", ans.text)
        self.assertNotEqual(te_pa, 79123)

    def test_leader_gap_lapped_minutes(self) -> None:
        telem, brief = _synthetic_20_car(player_pos=20)
        for row in telem["cars_progress"]:
            if row["position"] == 20:
                row["delta_to_leader_ms"] = 90500
        session = ToolSession(snapshot=telem, brief=brief)
        report, _ = invoke_tool("get_gap", session, {"to": "leader"})
        self.assertEqual(report.result["gap_ms"], 90500)
        self.assertNotEqual(report.result["gap_ms"], 19 * 2500)

    def test_rejoin_exact_position_constructed(self) -> None:
        telem, brief = _synthetic_20_car(player_pos=5)
        brief["strategy"]["pit_loss"] = {"pit_loss_ms": 22000, "source": "fixed_default"}
        payload = evaluate_rejoin_projection(telem, brief)
        self.assertEqual(payload["status"], "ok")
        expected = int(payload["rejoin_expected"])
        ctx = build_context(telem, brief)
        ans = race_answers.answer_rejoin_traffic(ctx)
        self.assertIn(f"P{expected}", ans.text)
        self.assertIn("not verified", ans.text)
        self.assertNotIn("P2", ans.text)

    def test_gap_trend_spoken_four_cases(self) -> None:
        telem, brief = _synthetic_20_car()
        ctx = build_context(telem, brief)
        cases = [
            ("am I gaining on the car ahead", "Closing on the car ahead", None),
            ("am I losing time to the car ahead", "Not closing on the car ahead", "ahead_open"),
            ("am I gaining on the car behind", "Gaining on the car behind", "behind_pull"),
            ("am I losing time to the car behind", "Losing time to the car behind", None),
        ]
        for question, needle, hist_key in cases:
            brief_case = dict(brief)
            if hist_key == "ahead_open":
                brief_case["gap_history"] = [
                    {"lap": 18, "ahead_ms": 3000, "behind_ms": 2800},
                    {"lap": 19, "ahead_ms": 3200, "behind_ms": 2600},
                    {"lap": 20, "ahead_ms": 3500, "behind_ms": 2400},
                ]
            elif hist_key == "behind_pull":
                brief_case["gap_history"] = [
                    {"lap": 18, "ahead_ms": 3000, "behind_ms": 2400},
                    {"lap": 19, "ahead_ms": 3200, "behind_ms": 2600},
                    {"lap": 20, "ahead_ms": 3500, "behind_ms": 2800},
                ]
            ctx2 = build_context(telem, brief_case)
            ans = race_answers.answer_gap_trend(ctx2, question)
            self.assertIn(needle, ans.text, msg=question)

    def test_car_18_is_stroll(self) -> None:
        telem, brief = _synthetic_20_car()
        for row in telem["participants"]:
            if row.get("race_number") == 18:
                row["name"] = "Lance Stroll"
        field = build_race_field(telem, brief)
        car, kind, _ = resolve_driver("gap with car number 18", field)
        self.assertEqual(kind, "number")
        self.assertEqual(car.get("name"), "Lance Stroll")
        self.assertEqual(car.get("race_number"), 18)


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
        telem, brief = _synthetic_20_car(player_pos=12)
        for row in telem["participants"]:
            if row.get("race_number") == 18:
                row["name"] = "Lance Stroll"
                row["vehicle_idx"] = 8
        ctx = build_context(telem, brief)
        for question, tag in self.QUESTIONS:
            ans = answer_text(question, ctx)
            self.assertNotIn("can't compute", ans.text.lower(), msg=question)
            self.assertNotIn("not available", ans.text.lower(), msg=question)
            if tag == "leader":
                self.assertIn("leader", ans.text.lower())
            if tag == "stroll":
                self.assertIn("Stroll", ans.text)
            if tag == "behind":
                self.assertRegex(ans.text, r"(behind|Gaining|Losing)", ans.text)
            if tag == "target":
                self.assertRegex(ans.text, r"(Target lap|1 minute)", ans.text)
            if tag == "rejoin":
                self.assertRegex(ans.text, r"P\d+")
                self.assertIn("not verified", ans.text)


if __name__ == "__main__":
    unittest.main()