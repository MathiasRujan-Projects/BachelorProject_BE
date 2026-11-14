"""P6-3 tool orchestrator loop and grounding."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("F1_RADIO_PLANNER", "rules")
os.environ.setdefault("F1_PG_ENABLED", "0")
os.environ["F1_ENGINEER_V2_TRACE"] = "0"

from telemetry.engineer_v2.context import frame_inputs, load_mock_session
from telemetry.engineer_v2.contract import RaceFacts
from telemetry.engineer_v2.tool_orchestrator import (
    MAX_MODEL_ROUNDS,
    ToolRound,
    ToolScriptLlm,
    run_tool_turn,
    tool_openai_definitions,
    tool_results_grounded,
)
from telemetry.engineer_v2.tools_registry import tools_v2_enabled


def _live_facts_and_snapshot() -> tuple[RaceFacts, dict]:
    from telemetry.engineer_v2.context import RaceContextBuilder

    frame = next(f for f in load_mock_session()["frames"] if f.get("id") == "green_p6_gap_2_5")
    telemetry, brief, shadow = frame_inputs(frame)
    race = RaceContextBuilder().build(telemetry, brief, shadow)
    return race, telemetry


class ToolGroundingTests(unittest.TestCase):
    def test_rejects_number_not_in_tool_payload(self) -> None:
        rows = [{"name": "tyre_state", "basis": {}, "result": {"tyre_wear_pct": 27.0}}]
        self.assertFalse(tool_results_grounded("Wear is 99 percent.", rows))

    def test_accepts_number_from_tool_payload(self) -> None:
        rows = [{"name": "relevant_telemetry", "basis": {}, "result": {"gap_ahead_s": 2.5}}]
        self.assertTrue(tool_results_grounded("Gap ahead is 2.5 seconds.", rows))


class ToolOrchestratorTests(unittest.TestCase):
    def test_catalog_lists_all_tools_with_free_combine_wording(self) -> None:
        names = {row["function"]["name"] for row in tool_openai_definitions()}
        self.assertIn("relevant_telemetry", names)
        self.assertIn("get_race_facts", names)
        text = json.dumps(tool_openai_definitions())
        self.assertIn("Combine freely", text)

    def test_compound_question_invokes_at_least_three_tools(self) -> None:
        facts, snapshot = _live_facts_and_snapshot()
        frame = next(f for f in load_mock_session()["frames"] if f.get("id") == "green_p6_gap_2_5")
        _, brief, shadow = frame_inputs(frame)
        script = ToolScriptLlm(
            rounds=[
                ToolRound(
                    tool_calls=[
                        {"id": "c1", "name": "relevant_telemetry", "arguments": {}},
                        {"id": "c2", "name": "tyre_state", "arguments": {}},
                        {"id": "c3", "name": "pit_window", "arguments": {}},
                    ]
                ),
                ToolRound(content="Gap ahead is 2500 milliseconds and tyre wear is 27.5 percent."),
            ]
        )
        result = run_tool_turn(
            "Gap, tyres and pit window?",
            facts,
            snapshot,
            brief=brief,
            shadow=shadow,
            deadline_s=5.0,
            controller=script,
            write_trace=False,
        )
        self.assertGreaterEqual(len(result.tool_rows), 3)
        names = {row["name"] for row in result.tool_rows}
        self.assertTrue({"relevant_telemetry", "tyre_state", "pit_window"} <= names)
        self.assertIsNone(result.fallback_reason)

    def test_grounding_failure_falls_back_to_render(self) -> None:
        facts, snapshot = _live_facts_and_snapshot()
        frame = next(f for f in load_mock_session()["frames"] if f.get("id") == "green_p6_gap_2_5")
        _, brief, shadow = frame_inputs(frame)
        script = ToolScriptLlm(
            rounds=[
                ToolRound(tool_calls=[{"id": "c1", "name": "relevant_telemetry", "arguments": {}}]),
                ToolRound(content="Gap ahead is 999 seconds."),
            ]
        )
        result = run_tool_turn(
            "What's the gap?",
            facts,
            snapshot,
            brief=brief,
            shadow=shadow,
            deadline_s=5.0,
            controller=script,
            write_trace=False,
        )
        self.assertEqual(result.fallback_reason, "grounding")
        self.assertNotIn("999", result.text)

    def test_trace_row_includes_tools_and_orchestration_latency(self) -> None:
        facts, snapshot = _live_facts_and_snapshot()
        frame = next(f for f in load_mock_session()["frames"] if f.get("id") == "green_p6_gap_2_5")
        _, brief, shadow = frame_inputs(frame)
        script = ToolScriptLlm(
            rounds=[
                ToolRound(tool_calls=[{"id": "c1", "name": "current_race_state", "arguments": {}}]),
                ToolRound(content="You are in position 6."),
            ]
        )
        with tempfile.TemporaryDirectory() as tmp:
            trace_path = Path(tmp) / "trace.jsonl"
            with mock.patch("telemetry.engineer_v2.trace.default_trace_path", return_value=trace_path):
                result = run_tool_turn(
                    "Where am I?",
                    facts,
                    snapshot,
                    brief=brief,
                    shadow=shadow,
                    deadline_s=5.0,
                    controller=script,
                    write_trace=True,
                )
            lines = trace_path.read_text(encoding="utf-8").strip().splitlines()
        self.assertEqual(len(lines), 1)
        parsed = json.loads(lines[0])
        self.assertGreaterEqual(len(parsed["tools_called"]), 1)
        self.assertIsNotNone(parsed["latencies"]["orchestration_ms"])
        self.assertEqual(parsed["spoken_text"], result.text)

    def test_max_two_model_rounds(self) -> None:
        self.assertEqual(MAX_MODEL_ROUNDS, 2)


class ToolsFlagTests(unittest.TestCase):
    def test_tools_flag_defaults_off(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("F1_ENGINEER_V2_TOOLS", None)
            self.assertFalse(tools_v2_enabled())


if __name__ == "__main__":
    unittest.main()