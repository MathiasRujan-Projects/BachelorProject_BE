"""Live race lap-compare routing, tool output, and grounding (27 Nov 2026)."""
from __future__ import annotations

import os
import unittest

os.environ.setdefault("F1_RADIO_PLANNER", "rules")
os.environ.setdefault("F1_PG_ENABLED", "0")
os.environ["F1_USERDB_ENABLED"] = "0"

from telemetry.engineer_v2.speech_numbers import spoken_values_grounded
from telemetry.engineer_v2.tool_orchestrator import tool_results_grounded, tool_speak_max_tokens
from telemetry.engineer_v2.tools_player_laps import compare_lap_times
from telemetry.engineer_v2.tools_registry import ToolSession
from telemetry.voice_talkback.context import build_context
from telemetry.voice_talkback.fast_path import clamp_spoken, try_rules_fast_answer
from telemetry.voice_talkback.understand import understand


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
    def test_routing_compare_leader(self) -> None:
        q = "compare my last lap with the leader"
        self.assertEqual(understand(q).intent, "RIVAL_LAP_DELTA")

    def test_routing_difference_car_number(self) -> None:
        q = "what's the difference between my lap and car number 81"
        self.assertEqual(understand(q).intent, "RIVAL_LAP_DELTA")

    def test_routing_faster_than_verstappen(self) -> None:
        q = "am I faster than Verstappen"
        self.assertEqual(understand(q).intent, "RIVAL_LAP_DELTA")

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

    def test_fast_path_leader_compare_speech(self) -> None:
        frame = _compare_frame()
        ctx = build_context(frame["telemetry"], frame["brief"], frame["shadow"])
        ans = try_rules_fast_answer("compare my last lap with the leader", ctx)
        self.assertIsNotNone(ans)
        low = ans.text.lower()
        self.assertIn("antonelli", low)
        self.assertIn("1.2", ans.text)
        self.assertIn("slower", low)

    def test_grounding_negative_ms_vs_decimal_seconds(self) -> None:
        row = {
            "name": "compare_lap_times",
            "result": {"delta_ms": -461, "delta_s": -0.461, "player": {"last_lap_s": 83.1}},
        }
        from telemetry.engineer_v2.grounding_enrich import enrich_tool_row_for_grounding

        enriched = enrich_tool_row_for_grounding(row)
        self.assertTrue(
            spoken_values_grounded("About 0.5 seconds faster.", enriched["result"]),
        )
        self.assertTrue(
            tool_results_grounded(
                "Gain of 0.461 seconds on that lap.",
                [enriched],
                question="isn't it 0.461?",
            )
        )

    def test_clamp_spoken_sentence_boundary(self) -> None:
        text = "First sentence here. Second sentence follows with detail."
        clipped = clamp_spoken(text, limit=28)
        self.assertTrue(clipped.endswith("."))
        self.assertNotIn("...", clipped)
        self.assertEqual(clipped, "First sentence here.")

    def test_tool_speak_default_tokens(self) -> None:
        self.assertEqual(tool_speak_max_tokens(), 120)


if __name__ == "__main__":
    unittest.main()