"""PR #83 review blockers — counterfactual, grounding, rivals, session."""
from __future__ import annotations

import os
import unittest
from unittest import mock

os.environ.setdefault("F1_RADIO_PLANNER", "rules")
os.environ.setdefault("F1_PG_ENABLED", "0")
os.environ.setdefault("F1_ENGINEER_V2_TOOLS", "1")

from telemetry.engineer_v2.context import RaceContextBuilder
from telemetry.engineer_v2.grounding_enrich import enrich_lap_ms, patch_ms_fields
from telemetry.engineer_v2.speech_numbers import spoken_values_grounded
from telemetry.engineer_v2.tool_fallback import _speak_counterfactual, polish_driver_speech, scrub_engineer_internals
from telemetry.engineer_v2.tool_orchestrator import (
    ToolRound,
    ToolScriptLlm,
    _enrich_tool_rows_for_grounding,
    run_tool_turn,
    tool_results_grounded,
)
from telemetry.engineer_v2.turn import _ReplyFacts
from telemetry.engineer_v2.conversation import speak_seconds
from telemetry.engineer_v2.contract import RaceFacts
from telemetry.engineer_v2.tools_race import race_session_best_laps
from telemetry.voice_talkback import race_answers
from telemetry.voice_talkback.config import TalkbackConfig
from telemetry.voice_talkback.context import build_context
from telemetry.engineer_v2.grounding_enrich import display_lap_time
from telemetry.voice_talkback.query import answer_text
from telemetry.voice_talkback.service import TalkbackService
from telemetry.voice_talkback.understand import understand
from tests.test_engineer_v2_tools_race import _synthetic_20_car


def _counterfactual_row() -> dict:
    return {
        "name": "evaluate_stop_counterfactual",
        "available": True,
        "result": {
            "delta_s": 16.5,
            "two_stop": True,
            "candidate": {"pit_laps": [19, 33]},
            "status": "evaluated",
        },
    }


class CounterfactualSpeechTests(unittest.TestCase):
    def test_two_stop_counterfactual_line_grounds(self) -> None:
        spoken = _speak_counterfactual(_counterfactual_row())
        self.assertIsNotNone(spoken)
        self.assertIn("19", spoken)
        self.assertIn("33", spoken)
        self.assertIn("16.5", spoken)
        self.assertRegex(spoken, r"Two-stop", spoken)
        rows = _enrich_tool_rows_for_grounding([_counterfactual_row()])
        self.assertTrue(tool_results_grounded(spoken or "", rows))

    def test_orchestrator_timeout_uses_counterfactual_row(self) -> None:
        telem, brief = _synthetic_20_car(player_pos=12)
        brief = {
            **brief,
            "strategy": {
                **brief.get("strategy", {}),
                "available": True,
                "target_lap": 24,
                "call": "STAY_OUT",
                "stops": [{"lap": 24, "compound_name": "C4"}],
            },
            "updated_utc": "2026-01-01T12:00:00Z",
        }
        facts = RaceFacts(session_uid=str(telem["session_uid"]), decision_fresh=True, action="STAY_OUT")
        evaluation = {
            "status": "evaluated",
            "delta_s": 16.5,
            "two_stop": True,
            "candidate": {"pit_laps": [19, 33]},
            "baseline_lap": 24,
            "requested_lap": 19,
        }
        script = ToolScriptLlm(
            rounds=[
                ToolRound(
                    tool_calls=[
                        {
                            "id": "c1",
                            "name": "evaluate_stop_counterfactual",
                            "arguments": {"lap": 19, "two_stop": True},
                        }
                    ]
                ),
                ToolRound(content="wasted time filler phrase"),
            ]
        )
        deadline_s = 8.0
        with mock.patch(
            "telemetry.voice_talkback.counterfactual.evaluate_two_stop",
            return_value=evaluation,
        ):
            result = run_tool_turn(
                "Give me a two-stop strategy",
                facts,
                telem,
                brief=brief,
                deadline_s=deadline_s,
                controller=script,
                write_trace=False,
            )
        lowered = (result.text or "").lower()
        self.assertIn("19", lowered)
        self.assertIn("33", lowered)
        self.assertIn("16.5", result.text or "")


class GroundingPropertyTests(unittest.TestCase):
    def test_gap_ms_grounds_as_two_point_five_seconds(self) -> None:
        payload = {"gap_ahead_ms": 2500}
        patch_ms_fields(payload)
        spoken = speak_seconds(2.5)
        allowed = {"tools": [{"result": payload}]}
        self.assertTrue(spoken_values_grounded(spoken, allowed))

    def test_lap_time_spoken_phrase_grounds(self) -> None:
        ms = 82100
        payload = {"last_lap_time_ms": ms, **enrich_lap_ms(ms)}
        patch_ms_fields(payload)
        spoken = display_lap_time(ms)
        allowed = {"tools": [{"result": payload}]}
        self.assertTrue(spoken_values_grounded(spoken, allowed))

    def test_invented_number_rejected(self) -> None:
        payload = {"gap_ahead_ms": 2500}
        patch_ms_fields(payload)
        allowed = {"tools": [{"result": payload}]}
        self.assertFalse(spoken_values_grounded("about nine point nine seconds", allowed))


class RivalSpeechTests(unittest.TestCase):
    def test_undercut_verstappen_names_him(self) -> None:
        telem, brief = _synthetic_20_car(player_pos=12)
        ctx = build_context(telem, brief)
        ans = answer_text("Can we undercut Verstappen?", ctx)
        self.assertIn("Verstappen", ans.text)

    def test_fastest_lap_uses_session_best(self) -> None:
        telem, brief = _synthetic_20_car()
        rows = race_session_best_laps(telem, brief)
        self.assertTrue(rows)
        ctx = build_context(telem, brief)
        ans = answer_text("Fastest lap of the race until now?", ctx)
        self.assertRegex(ans.text, r"Fastest lap so far", ans.text)
        self.assertNotIn("quickest last lap", ans.text.lower())

    def test_rival_lap_delta_computes(self) -> None:
        telem, brief = _synthetic_20_car(player_pos=12)
        ctx = build_context(telem, brief)
        ans = answer_text("Time difference between my last lap and the car behind's last lap?", ctx)
        self.assertRegex(ans.text.lower(), r"faster|slower|matched")

    def test_hamilton_lookup_from_get_driver_row(self) -> None:
        telem, brief = _synthetic_20_car()
        telem["participants"][5]["name"] = "Lewis Hamilton"
        telem["cars_progress"][5]["last_lap_time_ms"] = 71500
        ctx = build_context(telem, brief)
        ans = answer_text("where is Hamilton", ctx)
        self.assertIn("Hamilton", ans.text)
        self.assertRegex(ans.text, r"P\d+")


class ScrubAndUnderstandTests(unittest.TestCase):
    def test_scrub_does_not_leave_on_dot(self) -> None:
        text = scrub_engineer_internals("Stay out on the sim.")
        self.assertNotIn("on .", text)
        self.assertIn("Stay out", text)

    def test_strategy_not_current_scrubbed(self) -> None:
        facts = RaceFacts(decision_fresh=True, action="STAY_OUT")
        text = polish_driver_speech("Stay out. The last strategy call is not current.", facts)
        self.assertNotIn("not current", text.lower())

    def test_training_only_in_weather_context(self) -> None:
        self.assertEqual(understand("Is he training?").intent, "RAIN_ETA")
        self.assertNotEqual(understand("Driver training at the factory").intent, "CURRENT_WEATHER")


class SessionTalkbackTests(unittest.TestCase):
    def test_session_switch_keeps_queue_during_talkback(self) -> None:
        svc = TalkbackService(TalkbackConfig())
        svc._session = "100"
        svc._queue.append({"text": "pending"})
        svc._talkback_in_flight = True
        svc._note_session("200")
        self.assertEqual(len(svc._queue), 1)
        svc._talkback_in_flight = False
        svc._note_session("300")
        self.assertEqual(len(svc._queue), 0)

    def test_damage_visible_before_live_confirmed(self) -> None:
        telem, brief = _synthetic_20_car()
        telem["cars_damage_session_time"] = telem["session_time"]
        telem["car_damage"] = {"front_wing_damage": 40}
        brief = {**brief, "session_uid": telem["session_uid"]}
        built = RaceContextBuilder().build(telem, brief, None)
        self.assertIsNotNone(built.damage)
        ans = answer_text("I broke my wing", build_context(telem, brief))
        self.assertNotEqual(ans.text.lower(), "say again?")


if __name__ == "__main__":
    unittest.main()