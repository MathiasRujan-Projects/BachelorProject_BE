"""P6-9 live eval manifest and cap enforcement (mocked; no live HTTP)."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from telemetry.engineer_v2.p6_live_eval import (
    P6_LIVE_EVAL_SCHEMA,
    build_p6_live_eval_manifest,
    write_p6_live_eval_report,
)
from telemetry.engineer_v2.p6_live_eval_budget import LiveEvalBudget, LiveEvalCaps
from telemetry.engineer_v2.p6_live_eval_runner import (
    LiveEvalGateways,
    run_p6_live_eval,
    synthesize_spoken_line,
)


class P6LiveEvalManifestTests(unittest.TestCase):
    def test_manifest_schema(self) -> None:
        payload = build_p6_live_eval_manifest(dry_run=True)
        self.assertEqual(payload["schema"], P6_LIVE_EVAL_SCHEMA)
        self.assertIn("command", payload)

    def test_write_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "p6_live_api_eval.json"
            write_p6_live_eval_report(build_p6_live_eval_manifest(), path=path)
            self.assertTrue(path.is_file())

    def test_dry_run_runner(self) -> None:
        payload = run_p6_live_eval(live=False)
        self.assertTrue(payload.get("dry_run"))


class P6LiveEvalCapTests(unittest.TestCase):
    def test_openai_gateway_stops_at_cap(self) -> None:
        calls: list[int] = []

        def mock_chat(_body, _key, _timeout):
            calls.append(1)
            return (
                {
                    "usage": {"prompt_tokens": 80, "completion_tokens": 20},
                    "choices": [{"message": {"content": '{"decision":"keep","variant_id":"0"}'}}],
                },
                5.0,
            )

        caps = LiveEvalCaps(max_turns=2, max_calls_openai=1, max_usd_total=5.0)
        gateways = LiveEvalGateways(openai_chat=mock_chat)
        scenarios = (
            {"id": "p1", "kind": "proactive_p6", "frame_index": 2},
            {"id": "p2", "kind": "proactive_p6", "frame_index": 2},
        )
        with mock.patch.dict(
            os.environ,
            {
                "F1_P6_LIVE_EVAL": "1",
                "F1_PG_ENABLED": "0",
                "F1_RADIO_PLANNER": "rules",
                "OPENAI_API_KEY": "sk-test",
            },
            clear=False,
        ):
            with mock.patch("telemetry.engineer_v2.llm_openai.api_key", return_value="sk-test"):
                payload = run_p6_live_eval(live=True, caps=caps, gateways=gateways, scenarios=scenarios)
        self.assertEqual(len(calls), 1)
        self.assertEqual(payload.get("aborted_reason"), "max_calls_openai")

    def test_elevenlabs_gateway_stops_at_cap(self) -> None:
        tts_calls: list[str] = []

        def mock_tts(text: str) -> tuple[int, float]:
            tts_calls.append(text)
            return len(text), 1.0

        caps = LiveEvalCaps(max_calls_elevenlabs=1, max_usd_total=5.0)
        budget = LiveEvalBudget(caps=caps)
        gateways = LiveEvalGateways(tts_synthesize=mock_tts)
        synthesize_spoken_line("line one.", budget=budget, gateways=gateways, live=True)
        synthesize_spoken_line("line two.", budget=budget, gateways=gateways, live=True)
        self.assertEqual(len(tts_calls), 1)
        self.assertEqual(budget.aborted_reason, "max_calls_elevenlabs")

    def test_trace_tts_fields_after_synthesize(self) -> None:
        from telemetry.engineer_v2.p6_live_eval_trace import enrich_trace_tts

        trace = {
            "latencies": {
                "stt_ms": None,
                "ack_ms": None,
                "tts_ms": None,
                "speech_end_to_audio_ms": None,
            }
        }
        enrich_trace_tts(trace, tts_ms=12.5, tts_chars=18, tts_est_cost_usd=0.00054)
        self.assertEqual(trace["latencies"]["tts_chars"], 18)
        self.assertAlmostEqual(trace["latencies"]["tts_est_cost_usd"], 0.00054)

    def test_proactive_llm_call_uses_openai_usage(self) -> None:
        from telemetry.engineer_v2.llm_openai import LlmUsage, OpenAiLlmProvider
        from telemetry.engineer_v2.p6_phrase import _llm_call_record

        provider = OpenAiLlmProvider()
        provider.last_proactive_usage = LlmUsage(
            llm_ms=9.0,
            prompt_tokens=120,
            completion_tokens=40,
            model="gpt-4.1-mini",
        )
        row = _llm_call_record("draft line", '{"decision":"keep"}', dropped=False, llm=provider)
        self.assertEqual(row["model"], "gpt-4.1-mini")
        self.assertGreater(row["est_cost_usd"], 0.0)
        self.assertEqual(row["prompt_tokens"], 120)

    def test_tts_missing_config_reported(self) -> None:
        budget = LiveEvalBudget(caps=LiveEvalCaps())
        with mock.patch(
            "telemetry.engineer_v2.p6_live_eval_runner.elevenlabs_configured",
            return_value=False,
        ):
            out = synthesize_spoken_line("Safety car.", budget=budget, gateways=LiveEvalGateways(), live=True)
        self.assertEqual(out.get("skipped"), "missing_config")


if __name__ == "__main__":
    unittest.main()