"""Multi-part driver answers: slots, coverage, deterministic composer."""
from __future__ import annotations

import os
import unittest
from unittest import mock

os.environ.setdefault("F1_RADIO_PLANNER", "rules")
os.environ.setdefault("F1_PG_ENABLED", "0")
os.environ["F1_ENGINEER_V2_TRACE"] = "0"
os.environ["F1_ENGINEER_V2_RULES_FAST"] = "0"

from telemetry.engineer_v2.context import RaceContextBuilder, frame_inputs, load_mock_session  # noqa: E402
from telemetry.engineer_v2.multipart_compose import (  # noqa: E402
    compose_multipart_answer,
    uncovered_slots,
)
from telemetry.engineer_v2.p6_live_eval_runner import (  # noqa: E402
    LiveEvalCaps,
    LiveEvalGateways,
    run_p6_live_eval,
)
from telemetry.engineer_v2.request_slots import detect_radio_language, extract_request_slots  # noqa: E402
from telemetry.engineer_v2.tool_orchestrator import ToolRound, ToolScriptLlm, run_tool_turn  # noqa: E402


def _frame():
    frame = next(f for f in load_mock_session()["frames"] if f.get("id") == "green_p6_gap_2_5")
    telemetry, brief, shadow = frame_inputs(frame)
    facts = RaceContextBuilder().build(telemetry, brief, shadow)
    return facts, telemetry, brief, shadow


class SlotExtractionTests(unittest.TestCase):
    def test_gap_and_compound_ahead(self) -> None:
        slots = extract_request_slots("What's the gap ahead and their compound?")
        self.assertIn("gap_ahead", slots)
        self.assertIn("opponent_compound_ahead", slots)

    def test_gap_compound_unavailable_slots(self) -> None:
        slots = extract_request_slots("Gap ahead and car ahead compound?")
        self.assertEqual(slots.count("gap_ahead"), 1)

    def test_compose_states_unavailable_compound(self) -> None:
        facts, telemetry, brief, shadow = _frame()
        rows = [
            {
                "name": "relevant_telemetry",
                "available": True,
                "result": {"gap_ahead_ms": 2500},
            },
            {
                "name": "opponent_recent_laps",
                "available": True,
                "result": {"cars": [{"position": 6, "compound_actual": 17}]},
            },
            {"name": "current_race_state", "available": True, "result": {"position": 6}},
        ]
        text = compose_multipart_answer(("gap_ahead", "opponent_compound_ahead"), rows, language="en")
        self.assertRegex(text.lower(), r"not available|compound")

    def test_tyre_and_wear(self) -> None:
        slots = extract_request_slots("Tyre wear and age?")
        self.assertIn("tyre_wear", slots)

    def test_three_part_question(self) -> None:
        slots = extract_request_slots("Gap ahead, tyre wear, and fuel margin?")
        self.assertIn("gap_ahead", slots)
        self.assertIn("tyre_wear", slots)
        self.assertIn("fuel_margin", slots)

    def test_italian_gap_compound(self) -> None:
        q = "Distanza davanti e gomme dell'auto davanti?"
        self.assertEqual(detect_radio_language(q), "it")
        slots = extract_request_slots(q)
        self.assertIn("gap_ahead", slots)
        self.assertIn("opponent_compound_ahead", slots)


class ComposerTests(unittest.TestCase):
    def _tool_rows(self, facts, telemetry, brief, shadow) -> list:
        from telemetry.engineer_v2.tools_registry import ToolSession, invoke_tool

        session = ToolSession(snapshot=telemetry, brief=brief, shadow=shadow, facts=facts)
        rows = []
        for name in ("relevant_telemetry", "tyre_state", "opponent_recent_laps", "current_race_state"):
            report, ms = invoke_tool(name, session, {})
            rows.append(
                {
                    "name": name,
                    "available": report.available,
                    "basis": {},
                    "result": report.result if isinstance(report.result, dict) else {},
                    "latency_ms": ms,
                    "error": report.error,
                }
            )
        return rows

    def test_compose_gap_and_wear(self) -> None:
        facts, telemetry, brief, shadow = _frame()
        rows = self._tool_rows(facts, telemetry, brief, shadow)
        text = compose_multipart_answer(("gap_ahead", "tyre_wear"), rows, language="en")
        self.assertRegex(text.lower(), r"gap")
        self.assertRegex(text.lower(), r"wear|percent")

    def test_uncovered_detects_partial_llm_line(self) -> None:
        slots = ("gap_ahead", "tyre_wear")
        missing = uncovered_slots("Two point five seconds.", slots)
        self.assertIn("tyre_wear", missing)
        self.assertIn("gap_ahead", missing)

    def test_gap_behind_not_covered_by_ahead_only_seconds(self) -> None:
        slots = ("gap_ahead", "gap_behind")
        missing = uncovered_slots("Gap ahead two point five seconds.", slots)
        self.assertIn("gap_behind", missing)
        self.assertNotIn("gap_ahead", missing)

    def test_italian_distacco_mescola_slots(self) -> None:
        from telemetry.engineer_v2.tool_prefetch import prefetch_tool_names

        q = "Distacco davanti e mescola davanti?"
        self.assertEqual(detect_radio_language(q), "it")
        slots = extract_request_slots(q)
        self.assertIn("gap_ahead", slots)
        self.assertIn("opponent_compound_ahead", slots)
        self.assertIn("relevant_telemetry", prefetch_tool_names("UNKNOWN", q))


class OrchestratorMultipartTests(unittest.TestCase):
    def test_no_speech_composes_gap_and_wear(self) -> None:
        facts, telemetry, brief, shadow = _frame()
        script = ToolScriptLlm(rounds=[ToolRound(content="Two point five seconds.")])
        result = run_tool_turn(
            "What's the gap ahead and rear tyre wear?",
            facts,
            telemetry,
            brief=brief,
            shadow=shadow,
            deadline_s=5.0,
            controller=script,
            write_trace=False,
        )
        self.assertRegex(result.text.lower(), r"wear|percent")
        self.assertRegex(result.text.lower(), r"gap|second|point")

    def test_gap_compound_live_eval_fixture_covers_both(self) -> None:
        calls = {"n": 0}

        def mock_chat(body, _key, _timeout):
            calls["n"] += 1
            if body.get("tools") and calls["n"] <= 2:
                return (
                    {
                        "usage": {"prompt_tokens": 80, "completion_tokens": 5},
                        "choices": [
                            {
                                "message": {
                                    "content": "Two point five seconds.",
                                }
                            }
                        ],
                    },
                    50.0,
                )
            return (
                {"usage": {"prompt_tokens": 10, "completion_tokens": 1}, "choices": [{"message": {"content": ""}}]},
                1.0,
            )

        scenario = {
            "id": "driver_gap_compound",
            "kind": "driver_tools",
            "frame_index": 2,
            "question": "What's the gap ahead and rear tyre wear?",
        }
        caps = LiveEvalCaps(max_turns=1, max_calls_openai=10, max_calls_elevenlabs=0, max_usd_total=5.0)
        with mock.patch.dict(
            os.environ,
            {
                "F1_P6_LIVE_EVAL": "1",
                "F1_PG_ENABLED": "0",
                "F1_RADIO_PLANNER": "rules",
                "OPENAI_API_KEY": "sk-test",
                "F1_ENGINEER_V2_TOOLS": "1",
            },
            clear=False,
        ):
            payload = run_p6_live_eval(
                live=True,
                caps=caps,
                gateways=LiveEvalGateways(openai_chat=mock_chat),
                scenarios=[scenario],
            )
        turn = payload["turns"][0]
        spoken = str(turn.get("spoken_text") or "").lower()
        self.assertRegex(spoken, r"gap|second|point")
        self.assertRegex(spoken, r"wear|percent")
        self.assertIsNone(turn.get("fallback_reason"))


if __name__ == "__main__":
    unittest.main()