"""Build 2.3 orchestrator — structured context, guards, derived metrics, regen."""
from __future__ import annotations

import os
import unittest
from unittest import mock

os.environ.setdefault("F1_RADIO_PLANNER", "rules")
os.environ.setdefault("F1_PG_ENABLED", "0")
os.environ["F1_ENGINEER_V2_RULES_FAST"] = "0"

from telemetry.engineer_v2.context import RaceContextBuilder, frame_inputs, load_mock_session
from telemetry.engineer_v2.contract import Dialogue, RaceFacts
from telemetry.engineer_v2.derived_metrics import compute_derived_metrics
from telemetry.engineer_v2.dialogue_structured_context import build_structured_dialogue_context
from telemetry.engineer_v2.orchestrator_guards import (
    guard_whatif_no_pit_order,
    tool_rows_include_hypothetical,
)
from telemetry.engineer_v2.orchestrator_prompt import (
    ORCHESTRATOR_PROMPT_VERSION,
    build_orchestrator_messages,
    build_orchestrator_system_prompt,
)
from telemetry.engineer_v2.tool_orchestrator import (
    ToolRound,
    ToolScriptLlm,
    orchestrator_regen_budget_s,
    run_tool_turn,
)
from telemetry.engineer_v2.tools_registry import ToolSession, invoke_tool


def _facts(frame_id: str = "green_p6_gap_2_5") -> tuple[RaceFacts, dict, dict, dict]:
    frame = next(f for f in load_mock_session()["frames"] if f.get("id") == frame_id)
    telemetry, brief, shadow = frame_inputs(frame)
    return RaceContextBuilder().build(telemetry, brief, shadow), telemetry, brief, shadow


class StructuredContextTests(unittest.TestCase):
    def test_prompt_version_bumped(self) -> None:
        self.assertEqual(ORCHESTRATOR_PROMPT_VERSION, "build-2.3-orchestrator-v2")

    def test_structured_context_marks_stale_history(self) -> None:
        facts, _, _, _ = _facts()
        dlg = Dialogue()
        dlg.note_spoken("gap_ahead", text="Two point five seconds.", lap_at_turn=12)
        dlg.note_question("Gap ahead?", "car_ahead")
        ctx = build_structured_dialogue_context(dialogue=dlg, facts=facts, question="What about him?")
        self.assertIn("conversation_history", ctx)
        replies = ctx["conversation_history"][0]["engineer_replies"]
        self.assertTrue(replies[0]["stale_for_live_numbers"])
        self.assertIn(ctx["scenario_under_discussion"], ("rival_pronoun", "follow_up"))

    def test_messages_include_dialogue_context_json(self) -> None:
        facts, _, _, _ = _facts()
        messages = build_orchestrator_messages("Perché?", dialogue=Dialogue(), facts=facts)
        import json

        payload = json.loads(messages[1]["content"])
        self.assertIn("dialogue_context", payload)
        self.assertIn("build-2.3", messages[0]["content"])


class WhatIfGuardTests(unittest.TestCase):
    def test_hypothetical_tool_blocks_imperative_box(self) -> None:
        facts, _, _, _ = _facts()
        rows = [
            {
                "name": "evaluate_stop_counterfactual",
                "available": True,
                "result": {"data_kind": "hypothetical", "delta_s": 1.2},
            }
        ]
        self.assertTrue(tool_rows_include_hypothetical(rows))
        out = guard_whatif_no_pit_order("Box this lap, that is faster.", rows, facts)
        self.assertNotIn("box this lap", out.lower())
        self.assertIn("what-if", out.lower())

    def test_phase5_box_allows_imperative(self) -> None:
        facts, _, brief, shadow = _facts()
        brief = dict(brief)
        brief.setdefault("strategy", {})["call"] = "BOX"
        brief["updated_utc"] = "fresh"
        telemetry, _, _ = frame_inputs(
            next(f for f in load_mock_session()["frames"] if f.get("id") == "green_p6_gap_2_5")
        )
        boxed = RaceContextBuilder().build(telemetry, brief, shadow)
        rows = [{"name": "evaluate_stop_counterfactual", "available": True, "result": {"data_kind": "hypothetical"}}]
        text = guard_whatif_no_pit_order("Box this lap.", rows, boxed)
        self.assertEqual(text, "Box this lap.")


class DerivedMetricsTests(unittest.TestCase):
    def test_laps_to_catch_from_gap_trend(self) -> None:
        facts, _, _, _ = _facts()
        payload = compute_derived_metrics(facts, operation="laps_to_catch", side="ahead")
        self.assertTrue(payload.get("available") or payload.get("laps_to_close") is None)

    def test_tool_invoke_cached_per_turn(self) -> None:
        facts, telemetry, brief, shadow = _facts()
        session = ToolSession.for_turn(
            snapshot=telemetry,
            brief=brief,
            shadow=shadow,
            question="gap?",
            facts=facts,
        )
        first, _ = invoke_tool(
            "compute_derived_metrics",
            session,
            {"operation": "race_laps_remaining"},
        )
        second, _ = invoke_tool(
            "compute_derived_metrics",
            session,
            {"operation": "race_laps_remaining"},
        )
        self.assertIs(first, second)


class RegenerationAndFallbackTests(unittest.TestCase):
    def test_regeneration_after_grounding_violation(self) -> None:
        facts, telemetry, brief, shadow = _facts()
        script = ToolScriptLlm(
            rounds=[
                ToolRound(content="Gap is 999 seconds."),
                ToolRound(content="Gap ahead is two point five seconds."),
            ]
        )
        script._index = 0
        with mock.patch(
            "telemetry.engineer_v2.tool_orchestrator._inject_prefetch",
            return_value=0.0,
        ):
            result = run_tool_turn(
                "gap ahead?",
                facts,
                telemetry,
                brief=brief,
                shadow=shadow,
                deadline_s=5.0,
                controller=script,
                write_trace=False,
            )
        self.assertNotIn("999", result.text)

    def test_orchestrator_regen_budget_default(self) -> None:
        self.assertGreater(orchestrator_regen_budget_s(), 0.5)


class FollowUpDialogueTests(unittest.TestCase):
    def test_dialogue_updated_after_tool_turn(self) -> None:
        facts, telemetry, brief, shadow = _facts()
        dlg = Dialogue()
        script = ToolScriptLlm(
            rounds=[
                ToolRound(tool_calls=[{"id": "1", "name": "relevant_telemetry", "arguments": {}}]),
                ToolRound(content="Gap ahead is two point five seconds."),
            ]
        )
        run_tool_turn(
            "gap ahead?",
            facts,
            telemetry,
            brief=brief,
            shadow=shadow,
            dialogue=dlg,
            deadline_s=4.0,
            controller=script,
            write_trace=False,
        )
        self.assertTrue(dlg.recent_questions)
        self.assertTrue(dlg.recent_spoken)


if __name__ == "__main__":
    unittest.main()