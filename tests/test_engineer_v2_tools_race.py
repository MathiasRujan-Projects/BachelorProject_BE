"""Block 3 race tools: synthetic field and Monza defect regressions."""
from __future__ import annotations

import os
import unittest
from unittest import mock

os.environ.setdefault("F1_RADIO_PLANNER", "rules")
os.environ.setdefault("F1_PG_ENABLED", "0")

from telemetry.engineer_v2.race_prefetch import infer_get_gap_args, prefetch_args_for_tool
from telemetry.engineer_v2.race_tool_schemas import RACE_TOOL_PARAMETERS
from telemetry.engineer_v2.tools_race import (
    build_race_field,
    compound_label,
    compute_target_lap_time,
    evaluate_overtake_strategy,
    evaluate_rejoin_projection,
    pit_loss_s,
    resolve_driver,
)
from telemetry.track_position import cars_from_progress, estimate_rejoin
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

    def test_target_lap_catch_math_and_speech(self) -> None:
        telem, brief = _synthetic_20_car(player_pos=11)
        brief["live_lap"] = 20
        brief["total_laps"] = 53
        for row in telem["cars_progress"]:
            if row["position"] == 10:
                row["last_lap_time_ms"] = 80110
        for row in telem["participants"]:
            if row["vehicle_idx"] == 10:
                row["name"] = "Driver 10"
        field = build_race_field(telem, brief)
        ahead = next(c for c in field.cars if c.get("position") == 10)
        payload = compute_target_lap_time(telem, brief, target=ahead)
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["laps_remaining"], 34)
        self.assertEqual(payload["mode"], "catch")
        self.assertEqual(int(payload["required_lap_time_ms"]), 80036)
        self.assertEqual(payload["target_race_number"], 20)
        session = ToolSession(snapshot=telem, brief=brief, question="target lap")
        report, _ = invoke_tool("get_target_lap_time", session, {"query": "target lap"})
        self.assertTrue(report.available)
        self.assertEqual(report.result["target_name"], "Driver 10")
        self.assertEqual(report.result["target_race_number"], 20)
        ctx = build_context(telem, brief)
        spoken = race_answers.answer_target_lap(ctx, "target lap")
        self.assertIn("Driver 10", spoken.text)
        self.assertIn("one twenty point zero three six", spoken.text)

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
        self.assertEqual(report.result.get("gap_ms"), 10000)
        self.assertEqual(report.result.get("target_race_number"), 18)
        ctx = build_context(telem, brief)
        spoken = race_answers.answer_gap_target(ctx, session.question)
        self.assertIn("10 seconds", spoken.text)
        self.assertIn("Lance Stroll", spoken.text)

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
        loss_s, _, rel = pit_loss_s(brief)
        self.assertEqual(rel, "estimate")
        cars = cars_from_progress(telem["cars_progress"])
        model = estimate_rejoin(cars, int(telem["player_car_index"]), loss_s, period="green")
        self.assertIsNotNone(model)
        expected = int(model["rejoin_expected"])
        payload = evaluate_rejoin_projection(telem, brief)
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(int(payload["rejoin_expected"]), expected)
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

    def test_red_bull_team_id_and_carbon_not_team(self) -> None:
        telem, brief = _synthetic_20_car()
        for row in telem["participants"]:
            if row["vehicle_idx"] in (1, 2):
                row["team_id"] = 2
            if row["vehicle_idx"] == 15:
                row["name"] = "Alex Albon"
        field = build_race_field(telem, brief)
        _, kind, trace = resolve_driver("where is red bull", field)
        self.assertEqual(kind, "team_ambiguous")
        self.assertEqual(trace.get("team_id"), 2)
        car2, kind2, _ = resolve_driver("gap with carbon fibre", field)
        self.assertIsNone(car2)
        self.assertEqual(kind2, "missing")
        ctx = build_context(telem, brief)
        spoken = race_answers.answer_gap_target(ctx, "gap with carbon fibre")
        self.assertIn("can't find", spoken.text.lower())

    def test_active_stroll_over_retired_duplicate(self) -> None:
        telem, brief = _synthetic_20_car(player_pos=12)
        for row in telem["participants"]:
            if row["vehicle_idx"] == 8:
                row["name"] = "Lance Stroll"
                row["race_number"] = 18
            if row["vehicle_idx"] == 19:
                row["name"] = "Lance Stroll"
        for row in telem["cars_progress"]:
            if row["vehicle_idx"] == 8:
                row["result_status"] = 2
            if row["vehicle_idx"] == 19:
                row["result_status"] = 4
        field = build_race_field(telem, brief)
        car, kind, trace = resolve_driver("gap with Lance Stroll", field)
        self.assertEqual(kind, "name")
        self.assertEqual(car.get("vehicle_idx"), 8)
        self.assertEqual(car.get("race_number"), 18)
        self.assertTrue(trace.get("active_tiebreak"))

    def test_overtake_speech_uses_pace_not_tyres(self) -> None:
        telem, brief = _synthetic_20_car(player_pos=6)
        for row in telem["cars_progress"]:
            if row["position"] in (4, 5):
                row["last_lap_time_ms"] = 82000
            if row["position"] == 6:
                row["last_lap_time_ms"] = 80120
        for row in telem["participants"]:
            if row["vehicle_idx"] == 5:
                row["name"] = "Driver 5"
        for row in telem["cars_compounds"]:
            if row["index"] in (4, 5):
                row["tyres_age_laps"] = 4
        field = build_race_field(telem, brief)
        ahead = next(c for c in field.cars if c.get("position") == 5)
        self.assertEqual(ahead.get("name"), "Driver 5")
        self.assertEqual(ahead.get("last_lap_time_ms"), 82000)
        payload = evaluate_overtake_strategy(telem, brief)
        row5 = next(r for r in payload["cars_ahead"] if r.get("position") == 5)
        self.assertEqual(row5["recent_lap_time_ms"], 82000)
        self.assertEqual(row5["pace_delta_vs_player_ms"], 1880)
        ctx = build_context(telem, brief)
        ans = answer_text("Should I pass the cars ahead or wait until they pit?", ctx)
        self.assertIn("slower on recent pace", ans.text)
        self.assertNotIn("old enough", ans.text.lower())

    def test_hold_target_lap_speech(self) -> None:
        telem, brief = _synthetic_20_car(player_pos=10)
        brief["live_lap"] = 20
        brief["total_laps"] = 53
        for row in telem["cars_progress"]:
            if row["position"] == 11:
                row["last_lap_time_ms"] = 80110
        for row in telem["participants"]:
            if row["vehicle_idx"] == 11:
                row["name"] = "Driver 11"
        field = build_race_field(telem, brief)
        behind = next(c for c in field.cars if c.get("position") == 11)
        payload = compute_target_lap_time(telem, brief, target=behind)
        self.assertEqual(payload["mode"], "hold")
        self.assertEqual(payload["target_race_number"], 21)
        self.assertEqual(int(payload["required_lap_time_ms"]), 80183)
        ctx = build_context(telem, brief)
        ans = race_answers.answer_target_lap(ctx, "target lap car behind")
        self.assertIn("Driver 11", ans.text)
        self.assertIn("behind at the flag", ans.text)
        self.assertIn("slowest lap", ans.text.lower())
        self.assertIn("one twenty point one eight three", ans.text)

    def test_compound_label_map(self) -> None:
        self.assertEqual(compound_label(16), "C5")
        self.assertEqual(compound_label(20), "C1")
        self.assertEqual(compound_label(17, visual=16), "soft")

    def test_gap_to_verstappen_intent_and_prefetch(self) -> None:
        args = infer_get_gap_args("gap to Verstappen")
        self.assertEqual(args, {"to": "driver", "query": "gap to Verstappen"})
        from telemetry.voice_talkback.understand import understand

        self.assertEqual(understand("gap to Verstappen").intent, "GAP_TARGET")
        telem, brief = _synthetic_20_car(player_pos=12)
        session = ToolSession(snapshot=telem, brief=brief, question="gap to Verstappen")
        report, _ = invoke_tool("get_gap", session, {"to": "driver", "query": session.question})
        self.assertTrue(report.available)
        self.assertEqual(report.result["target_name"], "Max Verstappen")
        self.assertEqual(report.result["target_race_number"], 1)
        self.assertEqual(report.result["gap_ms"], 27500)
        ctx = build_context(telem, brief)
        spoken = race_answers.answer_gap_target(ctx, "gap to Verstappen")
        self.assertIn("Max Verstappen", spoken.text)
        self.assertIn("27.5 seconds", spoken.text)

    def test_evaluate_rejoin_schema_required_empty(self) -> None:
        self.assertEqual(RACE_TOOL_PARAMETERS["evaluate_rejoin"]["required"], [])

    def test_invoke_plan_for_pit_and_get_gap_named(self) -> None:
        from telemetry.strategy_model import fit_prior
        from telemetry.strategy_sim import simulate
        from tests.test_phase5_build21 import _monza_27_scenario
        from tests.test_strategy_model import _race

        race = _monza_27_scenario()
        prior = fit_prior(_race(1, "A") + _race(2, "B") + _race(3, "C"))
        sim = simulate(race[9], race[:10], prior, total_laps=27, session_type=15, track_id=11, weather=0)
        live_brief = {"lap": 10, "strategy": dict(sim), "forecast": {"available": True, "state": sim.get("state") or {}}}
        with mock.patch("telemetry.strategy_model.load_prior", return_value=None):
            report, _ = invoke_tool(
                "plan_for_pit",
                ToolSession(snapshot={}, brief=live_brief),
                {"pit_lap": 18, "compound": "soft"},
            )
        self.assertEqual(report.name, "plan_for_pit")
        result = report.result or {}
        self.assertIn("requested_compound", result)
        self.assertIn("legal", result)
        self.assertIn("explanation", result)
        telem, brief = _synthetic_20_car(player_pos=12)
        for row in telem["participants"]:
            if row.get("race_number") == 18:
                row["name"] = "Lance Stroll"
        gap_rep, _ = invoke_tool(
            "get_gap",
            ToolSession(snapshot=telem, brief=brief, question="gap with Lance Stroll"),
            {"to": "driver", "query": "gap with Lance Stroll"},
        )
        self.assertEqual(gap_rep.result.get("target_name"), "Lance Stroll")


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