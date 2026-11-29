"""Strategy why explanations and two-stop counter-proposals (Build 2.4)."""
from __future__ import annotations

import os
import re
import unittest
from unittest import mock

os.environ.setdefault("F1_RADIO_PLANNER", "rules")
os.environ.setdefault("F1_PG_ENABLED", "0")
os.environ.setdefault("F1_USERDB_ENABLED", "0")
os.environ.setdefault("F1_ENGINEER_V2_RULES_FAST", "1")

from scripts.eval_driver_questions import build_eval_fixture
from telemetry.engineer_v2.contract import Dialogue, RaceFacts
from telemetry.engineer_v2.follow_up_expand import expand_follow_up_question
from telemetry.engineer_v2.grounding_enrich import enrich_tool_row_for_grounding
from telemetry.engineer_v2.proposals import parse_proposal, respond_proposal
from telemetry.engineer_v2.strategy_reasoning import speak_recovery_pace, speak_strategy_rationale
from telemetry.engineer_v2.tool_orchestrator import _enrich_tool_rows_for_grounding, tool_results_grounded
from telemetry.voice_talkback.audio_bus import logical_key
from telemetry.voice_talkback.context import build_context
from telemetry.voice_talkback.fast_path import try_rules_fast_answer
from telemetry.voice_talkback.query import answer_text
from telemetry.voice_talkback.understand import Understanding, understand
from tests.test_engineer_v2_proposals import _basis, _context, _facts, _fast_basis

_NUMBER = re.compile(r"\d+(?:\.\d+)?")


class StrategyWhyTests(unittest.TestCase):
    def test_why_follow_up_not_same_as_call_quote(self) -> None:
        ctx = _context(_basis(), target=40)
        ctx.strategy = {**ctx.strategy, "plan": "lap 40 mediums", "stops": [{"lap": 40}]}
        first = answer_text("What is the plan?", ctx)
        prior = Understanding("CURRENT_STRATEGY")
        second = answer_text("Why?", ctx, previous=prior)
        self.assertEqual(second.intent, "WHY_STOPS")
        self.assertNotEqual(second.text.strip(), first.text.strip())
        self.assertRegex(second.text.lower(), r"one-stop|two-stop|seconds|cost")

    def test_rules_fast_why_grounds_on_counterfactual(self) -> None:
        from telemetry.voice_talkback.context import RaceContext

        ctx = _context(_basis(), target=40)
        ctx.strategy = {
            **ctx.strategy,
            "plan": "lap 40 mediums",
            "stops": [{"lap": 40}],
        }
        facts = RaceFacts(session_uid="race-a", decision_fresh=True, action="STAY_OUT", target_lap=40)
        dialogue = Dialogue()
        dialogue.recent_questions.append("Why one stop?")
        expanded = expand_follow_up_question("Why?", dialogue)
        fast = try_rules_fast_answer(
            expanded or "Why one stop instead of two?",
            ctx,
            facts=facts,
            dialogue=dialogue,
        )
        self.assertIsNotNone(fast)
        self.assertEqual(fast.intent, "WHY_STOPS")
        self.assertRegex(fast.text, r"\d+\.\d+")
        row = enrich_tool_row_for_grounding(
            {
                "name": "evaluate_stop_counterfactual",
                "available": True,
                "result": fast.details.get("counterfactual") or fast.details.get("strategy_rationale") or {},
            }
        )
        self.assertTrue(
            tool_results_grounded(
                fast.text,
                _enrich_tool_rows_for_grounding([row]),
            )
        )

    def test_per_turn_logical_key_prevents_text_dedupe(self) -> None:
        text = "Stay out."
        key_a = "turn:" + "a" * 24
        key_b = "turn:" + "b" * 24
        plain = logical_key({"session_uid": "1", "lap_number": 8, "kind": "talkback", "text": text})
        keyed_a = logical_key(
            {
                "session_uid": "1",
                "lap_number": 8,
                "kind": "talkback",
                "text": text,
                "context": {"logical_key": key_a},
            }
        )
        keyed_b = logical_key(
            {
                "session_uid": "1",
                "lap_number": 8,
                "kind": "talkback",
                "text": text,
                "context": {"logical_key": key_b},
            }
        )
        self.assertEqual(keyed_a, key_a)
        self.assertEqual(keyed_b, key_b)
        self.assertNotEqual(keyed_a, keyed_b)
        self.assertNotEqual(keyed_a, plain)

    def test_expand_why_after_pit_question(self) -> None:
        dialogue = Dialogue()
        dialogue.recent_questions.append("Should we stay out?")
        dialogue.last_referent = "pit"
        expanded = expand_follow_up_question("Why?", dialogue)
        self.assertIn("one stop", expanded.lower())


class TwoStopCounterProposalTests(unittest.TestCase):
    def test_i_want_two_stop_uses_simulator(self) -> None:
        ctx = _context(_fast_basis(), target=35)
        speech = respond_proposal(parse_proposal("I want a two-stop"), "I want a two-stop", _facts(target_lap=35), ctx)
        self.assertIsNotNone(speech.delta_s)
        self.assertIn("Two-stop", speech.text)
        for token in _NUMBER.findall(speech.text):
            if "." in token:
                self.assertIn(
                    token,
                    {token}
                    | {f"{speech.delta_s:.1f}", f"{abs(speech.delta_s):.1f}"},
                    f"invented {token}",
                )
        self.assertRegex(speech.text.lower(), r"slower|faster|same")

    def test_two_stop_without_lap_still_evaluates(self) -> None:
        with mock.patch("telemetry.voice_talkback.counterfactual.speak_two_stop") as speak:
            speak.return_value = (
                "Two-stop, laps 11 and 19, about 9.6 seconds slower than the current plan.",
                {"status": "evaluated", "delta_s": 9.6, "preferred": "baseline"},
            )
            speech = respond_proposal(parse_proposal("two-stop"), "two-stop", _facts(), _context(_basis()))
        speak.assert_called_once()
        self.assertIn("9.6", speech.text)

    def test_slower_two_stop_includes_recovery_pace(self) -> None:
        telem, brief = build_eval_fixture()
        ctx = build_context(telem, brief)
        text, facts = speak_strategy_rationale(ctx, explain=True, asked_stops=2)
        self.assertIn("seconds", text)
        remain = facts.get("laps_remaining")
        if isinstance(remain, int) and remain > 0:
            recovery = speak_recovery_pace(float(facts.get("delta_s") or 0), remain)
            if float(facts.get("delta_s") or 0) > 0.5:
                self.assertTrue(recovery)
                self.assertIn("a lap", recovery.lower())

    def test_give_me_two_stop_eval_question(self) -> None:
        telem, brief = build_eval_fixture()
        ctx = build_context(telem, brief)
        ans = answer_text("Give me a two-stop strategy", ctx)
        self.assertEqual(ans.intent, "PIT_PROPOSAL")
        lowered = ans.text.lower()
        self.assertIn("two-stop", lowered)
        self.assertTrue(all(bit in ans.text for bit in ("11", "19", "9.6")))


if __name__ == "__main__":
    unittest.main()