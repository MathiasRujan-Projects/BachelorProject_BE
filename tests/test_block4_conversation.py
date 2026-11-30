"""Build 2.1 Block 4: fast path, gate, driver intent, accent fold."""
from __future__ import annotations

import os
import unittest
from unittest import mock
os.environ.setdefault("F1_RADIO_PLANNER", "rules")
os.environ.setdefault("F1_PG_ENABLED", "0")
os.environ["F1_ENGINEER_V2_RULES_FAST"] = "1"

from telemetry.engineer_v2.tools_race import build_race_field, resolve_driver, _fold
from telemetry.voice_talkback.conversation_gate import evaluate_transcript_gate
from telemetry.voice_talkback.context import build_context
from telemetry.engineer_v2.contract import RaceFacts
from telemetry.engineer_v2.tool_orchestrator import EmptyToolController, run_tool_turn
from telemetry.voice_talkback.fast_path import guard_fast_path_text, is_rules_fast_intent, try_rules_fast_answer
from telemetry.engineer_v2.context import frame_inputs, load_mock_session


def _live_facts_and_snapshot():
    from telemetry.engineer_v2.context import RaceContextBuilder

    frame = next(f for f in load_mock_session()["frames"] if f.get("id") == "green_p6_gap_2_5")
    telemetry, brief, shadow = frame_inputs(frame)
    facts = RaceContextBuilder().build(telemetry, brief, shadow)
    return facts, telemetry
from telemetry.voice_talkback.query import answer_text
from telemetry.voice_talkback.understand import understand
from tests.test_engineer_v2_tools_race import _synthetic_20_car
from tests.test_phase5_review_outcomes import PlanForPitToolTests


class Block4ConversationTests(unittest.TestCase):
    def test_radio_check_loud_and_clear(self) -> None:
        telem, brief = _synthetic_20_car()
        ctx = build_context(telem, brief)
        ans = answer_text("radio check", ctx)
        self.assertEqual(understand("radio check").intent, "RADIO_CHECK")
        self.assertEqual(ans.text, "Loud and clear.")

    def test_accent_fold_perez(self) -> None:
        self.assertEqual(_fold("Pérez"), _fold("Perez"))
        telem, brief = _synthetic_20_car()
        for row in telem["participants"]:
            if row["vehicle_idx"] == 15:
                row["name"] = "Sergio Perez"
        field = build_race_field(telem, brief)
        car, kind, _ = resolve_driver("gap with Pérez", field)
        self.assertEqual(kind, "name")
        self.assertIn("Perez", car.get("name") or "")

    def test_empty_transcript_gate(self) -> None:
        from telemetry.voice_talkback.conversation_gate import reset_gate_state

        reset_gate_state()
        line = evaluate_transcript_gate("")
        self.assertTrue(line)
        self.assertEqual(evaluate_transcript_gate(""), "")

    def test_gated_repeat_skips_llm(self) -> None:
        from telemetry.voice_talkback.conversation_gate import reset_gate_state

        reset_gate_state()
        facts, snapshot = _live_facts_and_snapshot()
        frame = next(f for f in load_mock_session()["frames"] if f.get("id") == "green_p6_gap_2_5")
        _, brief, shadow = frame_inputs(frame)
        first = run_tool_turn(
            "",
            facts,
            snapshot,
            brief=brief,
            shadow=shadow,
            deadline_s=3.0,
            controller=EmptyToolController(),
            write_trace=False,
        )
        self.assertEqual(first.intent, "TRANSCRIPT_GATE")
        self.assertTrue(first.text)
        repeat = run_tool_turn(
            "",
            facts,
            snapshot,
            brief=brief,
            shadow=shadow,
            deadline_s=3.0,
            controller=EmptyToolController(),
            write_trace=False,
        )
        self.assertEqual(repeat.intent, "TRANSCRIPT_GATE")
        self.assertEqual(repeat.text, "")
        self.assertEqual(repeat.llm_calls, [])

    def test_fast_path_gap_leader(self) -> None:
        telem, brief = _synthetic_20_car(player_pos=12)
        ctx = build_context(telem, brief)
        q = "gap to the leader"
        self.assertTrue(is_rules_fast_intent(understand(q).intent, q))
        fast = try_rules_fast_answer(q, ctx)
        self.assertIsNotNone(fast)
        assert fast is not None
        self.assertIn("leader", fast.text.lower())

    def test_driver_pit_intent_invokes_plan_for_pit(self) -> None:
        brief = PlanForPitToolTests()._live_brief()
        telem, _ = _synthetic_20_car()
        ctx = build_context(telem, brief)
        q = "box next lap which tyre"
        self.assertEqual(understand(q).intent, "DRIVER_PIT_INTENT")
        with mock.patch("telemetry.strategy_model.load_prior", return_value=None):
            ans = answer_text(q, ctx)
        self.assertEqual(ans.intent, "DRIVER_PIT_INTENT")
        self.assertIn("plan_for_pit", ans.sources)

    def test_box_in_english_not_italian_gate(self) -> None:
        from telemetry.engineer_v2.request_slots import detect_radio_language

        self.assertEqual(detect_radio_language("box next lap which tyre"), "en")
        telem, brief = _synthetic_20_car()
        ctx = build_context(telem, brief)
        with mock.patch("telemetry.strategy_model.load_prior", return_value=None):
            ans = answer_text("box next lap which tyre", ctx)
        self.assertNotIn("Fermata", ans.text)
        self.assertEqual(detect_radio_language("voglio le dure"), "it")

    def test_italian_question_english_answer_by_default(self) -> None:
        telem, brief = _synthetic_20_car()
        ctx = build_context(telem, brief)
        brief_live = PlanForPitToolTests()._live_brief()
        ctx = build_context(telem, brief_live)
        with mock.patch("telemetry.strategy_model.load_prior", return_value=None):
            ans = answer_text("voglio le dure", ctx)
        self.assertNotIn("Fermata", ans.text)
        self.assertIn("Stop lap", ans.text)

    def test_pit_window_not_target_lap_time(self) -> None:
        self.assertEqual(understand("pit window").intent, "PIT_WINDOW")
        self.assertEqual(understand("target lap").intent, "TARGET_LAP_TIME")

    def test_driver_intent_lap_20_and_compound(self) -> None:
        u = understand("I want to pit on lap 20")
        self.assertEqual(u.intent, "DRIVER_PIT_INTENT")
        self.assertEqual(u.lap, 20)
        self.assertEqual(understand("I want mediums").intent, "DRIVER_PIT_INTENT")
        self.assertEqual(understand("I'm coming in").intent, "DRIVER_PIT_INTENT")
        self.assertEqual(understand("metto le medie").intent, "DRIVER_PIT_INTENT")

    def test_fast_path_phase5_guard(self) -> None:
        telem, brief = _synthetic_20_car(player_pos=12)
        brief = {**brief, "action": "STAY_OUT", "decision_fresh": True}
        ctx = build_context(telem, brief)
        stale = RaceFacts(decision_fresh=False, action="STAY_OUT")
        ans = try_rules_fast_answer("what's our pit window", ctx, facts=stale)
        self.assertIsNotNone(ans)
        assert ans is not None
        self.assertNotIn("the call isn't current", ans.text.lower())
        from telemetry.voice_talkback.query import answer_text

        ctx_stale = build_context(telem, {**brief, "decision_fresh": False})
        should = answer_text("should I box?", ctx_stale)
        self.assertIn("not current", should.text.lower())
        fresh_box = RaceFacts(decision_fresh=True, action="BOX", reason="mandatory")
        held, reason = guard_fast_path_text("Stay out now.", fresh_box)
        self.assertEqual(reason, "phase5_text")
        self.assertIn("not changed", held.lower())

    def test_orchestrator_fast_path_guarded(self) -> None:
        with mock.patch.dict(os.environ, {"F1_ENGINEER_V2_RULES_FAST": "1"}, clear=False):
            facts, snapshot = _live_facts_and_snapshot()
            frame = next(f for f in load_mock_session()["frames"] if f.get("id") == "green_p6_gap_2_5")
            _, brief, shadow = frame_inputs(frame)
            stay = RaceFacts(
                decision_fresh=True,
                action="STAY_OUT",
                session_uid=facts.session_uid,
                position=facts.position,
            )
            result = run_tool_turn(
                "gap to the leader",
                stay,
                snapshot,
                brief=brief,
                shadow=shadow,
                deadline_s=3.0,
                controller=EmptyToolController(),
                write_trace=False,
            )
            self.assertEqual(result.intent, "GAP_LEADER")
            self.assertTrue(result.trace_record.get("fast_path"))
            box = RaceFacts(decision_fresh=True, action="BOX", reason="mandatory", session_uid=facts.session_uid)
            guarded = run_tool_turn(
                "should we stay out",
                box,
                snapshot,
                brief={**brief, "action": "BOX"},
                shadow=shadow,
                deadline_s=3.0,
                controller=EmptyToolController(),
                write_trace=False,
            )
            self.assertNotIn("stay out", guarded.text.lower())


if __name__ == "__main__":
    unittest.main()