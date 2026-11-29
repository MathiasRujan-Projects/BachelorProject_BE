"""Live race lap-compare routing, tool output, and grounding (27 Nov 2026)."""
from __future__ import annotations

import os
import unittest

os.environ.setdefault("F1_RADIO_PLANNER", "rules")
os.environ.setdefault("F1_PG_ENABLED", "0")
os.environ["F1_USERDB_ENABLED"] = "0"
os.environ["F1_ENGINEER_V2_RULES_FAST"] = "1"

from telemetry.engineer_v2.context import RaceContextBuilder
from telemetry.engineer_v2.contract import Dialogue
from telemetry.engineer_v2.grounding_enrich import enrich_tool_row_for_grounding
from telemetry.engineer_v2.speech_numbers import spoken_values_grounded
from telemetry.engineer_v2.tool_orchestrator import (
    EmptyToolController,
    run_tool_turn,
    tool_results_grounded,
    tool_speak_max_tokens,
)
from telemetry.engineer_v2.tools_player_laps import compare_lap_times
from telemetry.engineer_v2.tools_registry import ToolSession
from telemetry.spoken_text import cap_spoken_text, max_spoken_chars
from telemetry.voice_talkback.context import build_context
from telemetry.voice_talkback.fast_path import clamp_spoken, try_rules_fast_answer
from telemetry.voice_talkback.understand import Understanding, understand


def _compare_frame():
    return {
        "telemetry": {
            "session_uid": 1,
            "player_car_index": 20,
            "session_time": 1000.0,
            "cars_progress_session_time": 1000.0,
            "player": {
                "vehicle_idx": 20,
                "position": 5,
                "race_number": 77,
                "last_lap_time_ms": 83100,
                "result_status": 2,
            },
            "cars_progress": [
                {
                    "index": 20,
                    "position": 5,
                    "race_number": 77,
                    "name": "BOTTAS",
                    "last_lap_time_ms": 83100,
                    "result_status": 2,
                },
                {
                    "index": 0,
                    "position": 1,
                    "race_number": 12,
                    "name": "ANTONELLI",
                    "last_lap_time_ms": 81900,
                    "result_status": 2,
                    "delta_to_leader_ms": 0,
                },
                {
                    "index": 3,
                    "position": 4,
                    "race_number": 81,
                    "name": "VERSTAPPEN",
                    "last_lap_time_ms": 82500,
                    "result_status": 2,
                },
            ],
            "participants": [
                {"vehicle_idx": 20, "name": "BOTTAS", "race_number": 77},
                {"vehicle_idx": 0, "name": "ANTONELLI", "race_number": 12},
                {"vehicle_idx": 3, "name": "VERSTAPPEN", "race_number": 81},
            ],
            "session_history_by_car": {
                20: {"laps": [{"lap_number": 10, "lap_time_ms": 83100}], "stints": []},
                0: {"laps": [{"lap_number": 10, "lap_time_ms": 81900}], "stints": []},
                3: {"laps": [{"lap_number": 10, "lap_time_ms": 82500}], "stints": []},
            },
        },
        "brief": {"lap": 9, "live_lap": 10, "position": 5},
        "shadow": {},
    }


class LapCompareLiveFixes(unittest.TestCase):
    def setUp(self) -> None:
        os.environ["F1_ENGINEER_V2_RULES_FAST"] = "1"

    def test_live_turn_previous_lap_car_81_opponent_only(self) -> None:
        q = "previous lap time of car number 81"
        self.assertEqual(understand(q).intent, "OPPONENT_LAP")

    def test_live_turn_previous_lap_car_81_compared_to_mine(self) -> None:
        q = "previous lap time of car number 81 compared to mine"
        self.assertEqual(understand(q).intent, "RIVAL_LAP_DELTA")

    def test_routing_compare_leader(self) -> None:
        q = "compare my last lap with the leader"
        self.assertEqual(understand(q).intent, "RIVAL_LAP_DELTA")

    def test_routing_difference_car_number(self) -> None:
        q = "what's the difference between my lap and car number 81"
        self.assertEqual(understand(q).intent, "RIVAL_LAP_DELTA")

    def test_routing_faster_than_verstappen(self) -> None:
        q = "am I faster than Verstappen"
        self.assertEqual(understand(q).intent, "RIVAL_LAP_DELTA")

    def test_routing_was_i_faster_or_slower_than_leader(self) -> None:
        q = "was I faster or slower than the leader"
        self.assertEqual(understand(q).intent, "RIVAL_LAP_DELTA")

    def test_routing_how_much_slower_was_i_than_verstappen(self) -> None:
        q = "how much slower was I than Verstappen"
        self.assertEqual(understand(q).intent, "RIVAL_LAP_DELTA")

    def test_follow_up_faster_or_slower_my_last_lap(self) -> None:
        prev = Understanding("OPPONENT_LAP")
        q = "is it faster or slower than my last lap"
        self.assertEqual(understand(q, prev).intent, "RIVAL_LAP_DELTA")

    def test_follow_up_was_it_faster_or_slower(self) -> None:
        prev = Understanding("RIVAL_LAP_DELTA")
        self.assertEqual(understand("was it faster or slower", prev).intent, "RIVAL_LAP_DELTA")

    def test_italian_compare_phrasings(self) -> None:
        cases = [
            "confronta il mio giro con il leader",
            "differenza tra il mio giro e la macchina 81",
            "sono più veloce di Verstappen",
            "il mio giro contro Leclerc",
        ]
        for q in cases:
            with self.subTest(q=q):
                self.assertEqual(understand(q).intent, "RIVAL_LAP_DELTA", q)
        self.assertNotEqual(understand("rispetto alla macchina 81").intent, "RIVAL_LAP_DELTA")
        self.assertNotEqual(
            understand("il distacco rispetto alla macchina 81").intent, "RIVAL_LAP_DELTA"
        )

    def test_routing_previous_lap_stays_single(self) -> None:
        q = "my previous lap time"
        self.assertEqual(understand(q).intent, "PLAYER_LAP_HISTORY")

    def test_compare_tool_fields_and_delta(self) -> None:
        frame = _compare_frame()
        session = ToolSession(
            snapshot=frame["telemetry"], brief=frame["brief"], question="compare with the leader"
        )
        report = compare_lap_times(session, {"query": "leader", "mode": "last"})
        self.assertTrue(report.available)
        res = report.result or {}
        self.assertEqual(res["rival"]["race_number"], 12)
        self.assertEqual(res["player"]["last_lap_time_ms"], 83100)
        self.assertEqual(res["rival"]["last_lap_time_ms"], 81900)
        self.assertAlmostEqual(float(res["delta_s"]), 1.2, places=2)
        self.assertEqual(res["delta_sign"], "player_slower")

    def test_zero_lap_ms_not_used(self) -> None:
        frame = _compare_frame()
        frame["telemetry"]["cars_progress"][1]["last_lap_time_ms"] = 0
        frame["telemetry"]["session_history_by_car"][0] = {
            "laps": [
                {"lap_number": 9, "lap_time_ms": 130000, "is_outlap": True},
                {"lap_number": 10, "lap_time_ms": 81900},
            ],
            "stints": [],
        }
        session = ToolSession(snapshot=frame["telemetry"], brief=frame["brief"], question="leader")
        report = compare_lap_times(session, {"query": "leader", "mode": "last"})
        self.assertTrue(report.available)
        self.assertEqual(report.result["rival"]["last_lap_time_ms"], 81900)

    def test_fast_path_leader_compare_speech(self) -> None:
        frame = _compare_frame()
        ctx = build_context(frame["telemetry"], frame["brief"], frame["shadow"])
        ans = try_rules_fast_answer("compare my last lap with the leader", ctx)
        self.assertIsNotNone(ans)
        low = ans.text.lower()
        self.assertIn("antonelli", low)
        self.assertIn("1.2", ans.text)
        self.assertIn("slower", low)

    def test_player_leading_leader_question(self) -> None:
        frame = _compare_frame()
        frame["telemetry"]["player"]["position"] = 1
        frame["telemetry"]["cars_progress"][0]["index"] = 20
        frame["telemetry"]["cars_progress"][0]["position"] = 1
        frame["telemetry"]["cars_progress"][1]["position"] = 2
        frame["telemetry"]["player_car_index"] = 20
        session = ToolSession(snapshot=frame["telemetry"], brief=frame["brief"], question="leader")
        report = compare_lap_times(session, {"query": "leader", "mode": "last"})
        if report.available:
            self.assertNotEqual(
                report.result["rival"]["vehicle_idx"],
                report.result["player"]["vehicle_idx"],
            )
            self.assertTrue(report.result.get("player_leading_compare_p2"))

    def test_grounding_negative_ms_vs_decimal_seconds(self) -> None:
        row = {
            "name": "compare_lap_times",
            "result": {"delta_ms": -461, "delta_s": -0.461, "player": {"last_lap_s": 83.1}},
        }
        enriched = enrich_tool_row_for_grounding(row)
        self.assertTrue(spoken_values_grounded("About 0.5 seconds faster.", enriched["result"]))
        self.assertTrue(
            tool_results_grounded(
                "Gain of 0.461 seconds on that lap.",
                [enriched],
                question="isn't it 0.461?",
            )
        )

    def test_grounding_rejects_llm_invented_two_seconds_unquoted_question(self) -> None:
        row = {
            "name": "compare_lap_times",
            "result": {
                "delta_s": 1.214,
                "delta_ms": 1214,
                "position": 2,
                "rival": {"position": 2, "race_number": 2, "last_lap_s": 82.5},
            },
        }
        enriched = enrich_tool_row_for_grounding(row)
        allowed = enriched["result"]
        question = "is it faster or slower than my last lap"
        self.assertFalse(spoken_values_grounded("2 seconds slower.", allowed))
        self.assertTrue(spoken_values_grounded("1.2 seconds slower.", allowed))
        self.assertFalse(
            tool_results_grounded("2 seconds slower.", [enriched], question=question)
        )
        self.assertTrue(
            spoken_values_grounded(
                "You were 81.9 on that lap.",
                {"player": {"last_lap_s": 81.903}, "spoken_phrases": ["81.9"]},
            )
        )

    def test_grounding_rejects_driver_wrong_second_guess(self) -> None:
        row = {
            "name": "compare_lap_times",
            "result": {
                "delta_s": 1.214,
                "delta_ms": 1214,
                "rival": {"position": 2, "race_number": 2},
            },
        }
        enriched = enrich_tool_row_for_grounding(row)
        self.assertFalse(
            tool_results_grounded(
                "Yes, 2 seconds slower.",
                [enriched],
                question="was I 2 seconds slower?",
            )
        )

    def test_grounding_rejects_unsupported_driver_lap_quote(self) -> None:
        row = {
            "name": "compare_lap_times",
            "result": {"player": {"last_lap_s": 81.903}},
        }
        enriched = enrich_tool_row_for_grounding(row)
        self.assertFalse(
            tool_results_grounded(
                "You did 80.0.",
                [enriched],
                question="wasn't I 80.0?",
            )
        )

    def test_spoken_phrase_strip_preserves_81903(self) -> None:
        allowed = {"spoken_phrases": ["81.9"], "rival": {"last_lap_s": 81.903}}
        self.assertTrue(
            spoken_values_grounded("Antonelli 81.903 on that lap.", allowed),
        )

    def test_clamp_spoken_sentence_boundary(self) -> None:
        text = "First sentence here. Second sentence follows with detail."
        clipped = clamp_spoken(text, limit=28)
        self.assertTrue(clipped.endswith("."))
        self.assertNotIn("...", clipped)
        self.assertEqual(clipped, "First sentence here.")

    def test_tts_cap_default_and_sentence_boundary(self) -> None:
        self.assertGreaterEqual(max_spoken_chars(), 320)
        long = (
            "You were 83.1, Antonelli 81.9, so 1.2 seconds slower. "
            "Pit lap excluded and we stay on plan."
        )
        capped = cap_spoken_text(long, max_chars=72)
        self.assertLessEqual(len(capped), 72)
        self.assertTrue(capped.endswith("."))
        self.assertEqual(capped, "You were 83.1, Antonelli 81.9, so 1.2 seconds slower.")
        long227 = long + " " + ("Extra padding text here. " * 5)
        capped227 = cap_spoken_text(long227, max_chars=227)
        self.assertLessEqual(len(capped227), 227)
        self.assertTrue(capped227.endswith("."))

    def test_tool_speak_default_tokens(self) -> None:
        self.assertEqual(tool_speak_max_tokens(), 120)

    def test_orchestrator_live_follow_up_car_81_lap_compare(self) -> None:
        frame = _compare_frame()
        facts = RaceContextBuilder().build(frame["telemetry"], frame["brief"], frame["shadow"])
        dlg = Dialogue()
        first = run_tool_turn(
            "previous lap time of car number 81",
            facts,
            frame["telemetry"],
            brief=frame["brief"],
            shadow=frame["shadow"],
            dialogue=dlg,
            deadline_s=4.0,
            controller=EmptyToolController(),
            write_trace=False,
        )
        self.assertIn("verstappen", first.text.lower())
        self.assertIn("twenty-two point five", first.text.lower())
        second = run_tool_turn(
            "is it faster or slower than my last lap",
            facts,
            frame["telemetry"],
            brief=frame["brief"],
            shadow=frame["shadow"],
            dialogue=dlg,
            deadline_s=4.0,
            controller=EmptyToolController(),
            write_trace=False,
        )
        low = second.text.lower()
        self.assertIn("verstappen", low)
        self.assertIn("1:23.100", second.text)
        self.assertIn("1:22.500", second.text)
        self.assertIn("0.6", second.text)
        self.assertIn("slower", low)

    def test_orchestrator_weather_clears_lap_rival_memory(self) -> None:
        frame = _compare_frame()
        frame["shadow"] = {"weather_forecast_minutes": 5, "weather_rain_pct": 18}
        frame["telemetry"]["mWeatherForecastSamples"] = [
            {"time_offset": 300, "rain_percentage": 18},
        ]
        facts = RaceContextBuilder().build(frame["telemetry"], frame["brief"], frame["shadow"])
        dlg = Dialogue()
        run_tool_turn(
            "previous lap time of car number 81",
            facts,
            frame["telemetry"],
            brief=frame["brief"],
            shadow=frame["shadow"],
            dialogue=dlg,
            deadline_s=4.0,
            controller=EmptyToolController(),
            write_trace=False,
        )
        self.assertIsNotNone(dlg.last_lap_rival)
        run_tool_turn(
            "how's the weather",
            facts,
            frame["telemetry"],
            brief=frame["brief"],
            shadow=frame["shadow"],
            dialogue=dlg,
            deadline_s=4.0,
            controller=EmptyToolController(),
            write_trace=False,
        )
        self.assertIsNone(dlg.last_lap_rival)
        self.assertIsNone(dlg.last_understood_intent)
        third = run_tool_turn(
            "was it faster or slower",
            facts,
            frame["telemetry"],
            brief=frame["brief"],
            shadow=frame["shadow"],
            dialogue=dlg,
            deadline_s=4.0,
            controller=EmptyToolController(),
            write_trace=False,
        )
        low = third.text.lower()
        self.assertNotIn("verstappen", low)
        self.assertNotIn("0.6", third.text)


if __name__ == "__main__":
    unittest.main()