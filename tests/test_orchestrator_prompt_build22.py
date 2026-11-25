"""Build 2.2 — orchestrator system prompt, guards, holding ack policy."""
from __future__ import annotations

import os
import unittest
from unittest import mock

os.environ.setdefault("F1_RADIO_PLANNER", "rules")
os.environ.setdefault("F1_PG_ENABLED", "0")

from telemetry.engineer_v2.context import RaceContextBuilder, frame_inputs, load_mock_session  # noqa: E402
from telemetry.engineer_v2.contract import RaceFacts  # noqa: E402
from telemetry.engineer_v2.holding_ack_context import (  # noqa: E402
    holding_ack_category,
    holding_ack_pool,
)
from telemetry.engineer_v2.holding_ack_policy import should_arm_holding_ack  # noqa: E402
from telemetry.engineer_v2.orchestrator_guards import guard_strategy_only  # noqa: E402
from telemetry.engineer_v2.orchestrator_prompt import (  # noqa: E402
    ORCHESTRATOR_PROMPT_VERSION,
    build_orchestrator_messages,
    build_orchestrator_system_prompt,
)
from telemetry.engineer_v2.tool_orchestrator import (  # noqa: E402
    ToolRound,
    ToolScriptLlm,
    run_tool_turn,
    tool_results_grounded,
)
from telemetry.engineer_v2.voice_orchestrator import ack_delay_s  # noqa: E402
from telemetry.phase9_radio import HOLDING_ACK_IDS, next_holding_ack_clip  # noqa: E402


def _facts() -> RaceFacts:
    frame = next(f for f in load_mock_session()["frames"] if f.get("id") == "green_p6_gap_2_5")
    telemetry, brief, shadow = frame_inputs(frame)
    return RaceContextBuilder().build(telemetry, brief, shadow)


class OrchestratorPromptTests(unittest.TestCase):
    def test_versioned_system_prompt_covers_role_and_constraints(self) -> None:
        text = build_orchestrator_system_prompt()
        self.assertIn(ORCHESTRATOR_PROMPT_VERSION, text)
        self.assertIn("Phase 5", text)
        self.assertIn("English", text)
        self.assertIn("Italian", text)
        self.assertNotIn("OPENAI", text.upper())

    def test_messages_use_json_user_payload(self) -> None:
        messages = build_orchestrator_messages("gap ahead?", dialogue=None)
        self.assertEqual(messages[0]["role"], "system")
        self.assertEqual(messages[1]["role"], "user")
        self.assertIn("gap ahead", messages[1]["content"])


class OrchestratorGuardTests(unittest.TestCase):
    def test_rejects_driving_coaching(self) -> None:
        out = guard_strategy_only("Trail brake more into turn three.")
        self.assertIn("strategy", out.lower())
        self.assertNotIn("trail", out.lower())

    def test_strips_push_harder_but_keeps_stay_out(self) -> None:
        out = guard_strategy_only("Push harder on the straights, stay out.")
        self.assertIn("stay out", out.lower())
        self.assertNotIn("push harder", out.lower())

    def test_strips_back_off_but_keeps_undercut_stay_out(self) -> None:
        out = guard_strategy_only("Back off the undercut and stay out.")
        self.assertIn("undercut", out.lower())
        self.assertIn("stay out", out.lower())
        self.assertNotIn("back off", out.lower())

    def test_allows_strategy_wording(self) -> None:
        text = "Tyre wear is twenty-seven percent, stay out."
        self.assertEqual(guard_strategy_only(text), text)

    def test_tool_turn_rejects_ungrounded_number(self) -> None:
        facts = _facts()
        frame = next(f for f in load_mock_session()["frames"] if f.get("id") == "green_p6_gap_2_5")
        telemetry, brief, shadow = frame_inputs(frame)
        script = ToolScriptLlm(
            rounds=[ToolRound(content="Wear is 99 percent on the fronts.")]
        )
        result = run_tool_turn(
            "tyre wear?",
            facts,
            telemetry,
            brief=brief,
            shadow=shadow,
            deadline_s=3.0,
            controller=script,
            write_trace=False,
        )
        self.assertNotIn("99", result.text)

    def test_grounding_helper_unchanged(self) -> None:
        rows = [{"name": "tyre_state", "basis": {}, "result": {"tyre_wear_pct": 27.0}}]
        self.assertTrue(tool_results_grounded("Wear is 27 percent.", rows))


class HoldingAckSuppressionTests(unittest.TestCase):
    def test_suppress_wins_race_before_feed_publish(self) -> None:
        from telemetry.engineer_v2.voice_orchestrator import VoiceOrchestrator

        orch = VoiceOrchestrator(player=None)
        clip = {"text": "Copy.", "clips": [{"message": "PHASE9_ACK_001"}]}
        answer_id = "evt_answer_race"
        orch.suppress_holding_ack_for_answer(answer_id)
        self.assertIsNone(
            orch.publish_holding_ack(answer_event_id=answer_id, clip=clip, question="strategy?")
        )
        self.assertNotIn(answer_id, orch._holding_ack_by_answer)

    def test_suppress_skips_ack_feed_row(self) -> None:
        from telemetry.engineer_v2.voice_orchestrator import VoiceOrchestrator

        orch = VoiceOrchestrator(player=None)
        clip = {"text": "Copy.", "clips": [{"message": "PHASE9_ACK_001"}]}
        answer_id = "evt_answer_test"
        ack_id = orch.publish_holding_ack(answer_event_id=answer_id, clip=clip, question="gap?")
        self.assertIsNotNone(ack_id)
        self.assertTrue(orch.suppress_holding_ack_for_answer(answer_id))


class HoldingAckPolicyTests(unittest.TestCase):
    def test_default_ack_delay_is_one_point_five(self) -> None:
        self.assertEqual(ack_delay_s(), 1.5)

    def test_rules_fast_gap_skips_ack_arm(self) -> None:
        with mock.patch.dict(os.environ, {"F1_ENGINEER_V2_RULES_FAST": "1"}):
            self.assertFalse(should_arm_holding_ack("gap ahead"))

    def test_compound_question_arms_ack(self) -> None:
        self.assertTrue(should_arm_holding_ack("Gap, tyres and pit window?"))

    def test_category_gap_for_behind_question(self) -> None:
        self.assertEqual(holding_ack_category("How's the car behind?"), "gap")

    def test_category_weather(self) -> None:
        self.assertEqual(holding_ack_category("is it gonna rain"), "weather")

    def test_category_strategy(self) -> None:
        self.assertEqual(holding_ack_category("should we box for mediums"), "strategy")

    def test_contextual_pool_falls_back_to_generic_ids(self) -> None:
        pool = holding_ack_pool("gap")
        self.assertTrue(set(HOLDING_ACK_IDS).issubset(set(pool)))
        # No MP3 in unit test env — must not raise
        self.assertIsNone(next_holding_ack_clip(question="gap to Verstappen"))

    def test_laps_on_hards_does_not_trigger_opponent_compound_slot(self) -> None:
        from telemetry.engineer_v2.request_slots import extract_request_slots

        slots = extract_request_slots("laps on hards")
        self.assertIn("tyre_wear", slots)
        self.assertNotIn("opponent_compound_ahead", slots)


class LapClockGroundingTests(unittest.TestCase):
    def test_colon_lap_time_grounds_on_tool_clock(self) -> None:
        from telemetry.engineer_v2.grounding_enrich import enrich_tool_row_for_grounding
        from telemetry.engineer_v2.speech_numbers import spoken_values_grounded

        rows = [
            enrich_tool_row_for_grounding(
                {
                    "name": "get_player_lap_history",
                    "result": {"last_lap_time_ms": 113449},
                }
            )
        ]
        allowed = {"tools": rows, **rows[0].get("result", {})}
        text = "Last lap one fifty-three point four four nine."
        self.assertTrue(spoken_values_grounded(text, allowed))

    def test_lap_clock_trailing_zero_variant(self) -> None:
        from telemetry.engineer_v2.grounding_enrich import enrich_tool_row_for_grounding
        from telemetry.engineer_v2.speech_numbers import spoken_values_grounded

        rows = [
            enrich_tool_row_for_grounding(
                {"name": "get_player_lap_history", "result": {"last_lap_time_ms": 112_000}}
            )
        ]
        allowed = {"tools": rows, **rows[0].get("result", {})}
        self.assertTrue(spoken_values_grounded("Last lap 1:52.", allowed))


if __name__ == "__main__":
    unittest.main()