"""P6 orchestrator latency: prefetch, parallel tools, disjoint trace timings."""
from __future__ import annotations

import json
import os
import unittest
from statistics import median
from unittest import mock

os.environ.setdefault("F1_RADIO_PLANNER", "rules")
os.environ.setdefault("F1_PG_ENABLED", "0")
os.environ["F1_ENGINEER_V2_TRACE"] = "0"
os.environ["F1_ENGINEER_V2_RULES_FAST"] = "0"

from telemetry.engineer_v2.context import frame_inputs, load_mock_session  # noqa: E402
from telemetry.engineer_v2.llm import GAP_AHEAD  # noqa: E402
from telemetry.engineer_v2.p6_live_eval_runner import (  # noqa: E402
    LiveEvalBudget,
    LiveEvalCaps,
    LiveEvalGateways,
    default_live_eval_scenarios,
    run_p6_live_eval,
    summarize_stage_latencies,
    synthesize_spoken_line,
)
from telemetry.engineer_v2.tool_orchestrator import (  # noqa: E402
    OpenAiToolController,
    ToolRound,
    ToolScriptLlm,
    run_tool_turn,
)
from telemetry.engineer_v2.tool_prefetch import prefetch_tool_names  # noqa: E402


def _frame():
    frame = next(f for f in load_mock_session()["frames"] if f.get("id") == "green_p6_gap_2_5")
    from telemetry.engineer_v2.context import RaceContextBuilder

    telemetry, brief, shadow = frame_inputs(frame)
    facts = RaceContextBuilder().build(telemetry, brief, shadow)
    return facts, telemetry, brief, shadow


class PrefetchHintTests(unittest.TestCase):
    def test_gap_question_prefetches_telemetry(self) -> None:
        names = prefetch_tool_names(GAP_AHEAD, "What's the gap ahead?")
        self.assertIn("relevant_telemetry", names)


class OneRoundLatencyTests(unittest.TestCase):
    def test_prefetch_allows_single_model_round_for_gap(self) -> None:
        facts, telemetry, brief, shadow = _frame()
        script = ToolScriptLlm(
            rounds=[
                ToolRound(content="Gap ahead is 2.5 seconds."),
            ]
        )
        result = run_tool_turn(
            "What's the gap ahead?",
            facts,
            telemetry,
            brief=brief,
            shadow=shadow,
            deadline_s=5.0,
            controller=script,
            write_trace=False,
        )
        self.assertIsNone(result.fallback_reason)
        self.assertEqual(len(result.llm_calls), 1)
        self.assertGreaterEqual(len(result.tool_rows), 1)


class DisjointTimingTests(unittest.TestCase):
    def test_orchestrator_timings_do_not_double_count_llm(self) -> None:
        facts, telemetry, brief, shadow = _frame()
        script = ToolScriptLlm(
            rounds=[
                ToolRound(tool_calls=[{"id": "c1", "name": "relevant_telemetry", "arguments": {}}]),
                ToolRound(content="Gap ahead is 2.5 seconds."),
            ]
        )
        result = run_tool_turn(
            "Gap ahead?",
            facts,
            telemetry,
            brief=brief,
            shadow=shadow,
            deadline_s=5.0,
            controller=script,
            write_trace=False,
        )
        timings = result.timings
        self.assertAlmostEqual(timings.llm_total_ms, sum(timings.llm_round_ms), places=3)
        self.assertGreater(timings.tool_exec_ms, 0.0)
        self.assertGreaterEqual(timings.orchestration_wall_ms, timings.llm_total_ms)


class OpenAiParallelBodyTests(unittest.TestCase):
    def test_complete_round_requests_parallel_tools(self) -> None:
        provider = mock.MagicMock()
        provider._config.resolved_model.return_value = "gpt-4.1-mini"
        provider._config.temperature = 0.0
        captured: dict[str, object] = {}

        def _capture(body, _key, _timeout):
            captured.update(body)
            return (
                {
                    "choices": [{"message": {"content": "Ok.", "tool_calls": []}}],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1},
                },
                1.0,
            )

        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-test"}, clear=False):
            with mock.patch("telemetry.engineer_v2.llm_openai._post_json", side_effect=_capture):
                controller = OpenAiToolController(provider)
                controller.complete_round([], [], timeout_s=1.0)
        self.assertTrue(captured.get("parallel_tool_calls"))


class MockedLiveEvalLatencyTests(unittest.TestCase):
    def test_live_eval_stages_disjoint_and_percentiles(self) -> None:
        llm_latencies = [400.0, 900.0]
        llm_idx = {"i": 0}

        def mock_chat(body, _key, _timeout):
            ms = llm_latencies[min(llm_idx["i"], len(llm_latencies) - 1)]
            llm_idx["i"] += 1
            if body.get("tools"):
                return (
                    {
                        "usage": {"prompt_tokens": 50, "completion_tokens": 10},
                        "choices": [
                            {
                                "message": {
                                    "content": "Gap two point five seconds. Tyre wear twenty seven percent.",
                                }
                            }
                        ],
                    },
                    ms,
                )
            return (
                {
                    "usage": {"prompt_tokens": 30, "completion_tokens": 8},
                    "choices": [{"message": {"content": '{"decision":"keep","variant_id":"0"}'}}],
                },
                ms,
            )

        def mock_tts(text: str) -> tuple[int, float]:
            return len(text), 10.0 + 0.05 * len(text)

        scenarios = [
            {
                "id": "driver_gap_a",
                "kind": "driver_tools",
                "frame_index": 2,
                "question": "What's the gap ahead?",
            },
            {
                "id": "driver_gap_b",
                "kind": "driver_tools",
                "frame_index": 2,
                "question": "Gap to car ahead?",
            },
        ]
        caps = LiveEvalCaps(max_turns=2, max_calls_openai=20, max_calls_elevenlabs=20, max_usd_total=5.0)
        gateways = LiveEvalGateways(openai_chat=mock_chat, tts_synthesize=mock_tts)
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
            payload = run_p6_live_eval(live=True, caps=caps, gateways=gateways, scenarios=scenarios)
        turns = payload["turns"]
        self.assertEqual(len(turns), 2)
        for turn in turns:
            stages = turn.get("stages_ms") or {}
            wall = float(stages.get("tool_orchestrator_wall_ms") or 0.0)
            llm = float(stages.get("llm_ms") or 0.0)
            self.assertGreater(llm, 0.0)
            self.assertGreater(wall, 0.0)
            self.assertNotAlmostEqual(wall, llm, delta=0.5)
        summary = summarize_stage_latencies(turns)
        self.assertIsNotNone(summary["llm_ms"]["p50"])
        e2e_vals = [float(t["e2e_ms"]) for t in turns if t.get("e2e_ms") is not None]
        self.assertAlmostEqual(median(e2e_vals), summary["e2e_ms"]["p50"], places=1)


class TtsFirstSentenceTests(unittest.TestCase):
    def test_synthesize_records_first_byte(self) -> None:
        calls: list[str] = []

        def mock_tts(text: str) -> tuple[int, float]:
            calls.append(text)
            return len(text), float(len(text))

        budget = LiveEvalBudget(caps=LiveEvalCaps(max_calls_elevenlabs=5))
        out = synthesize_spoken_line(
            "Gap is 2.5 seconds. Tyres look good.",
            budget=budget,
            gateways=LiveEvalGateways(tts_synthesize=mock_tts),
            live=True,
            orchestration_ms=100.0,
        )
        self.assertEqual(len(calls), 2)
        self.assertNotIn("Gap is 2.5 seconds. Tyres look good.", calls)
        self.assertTrue(calls[0].endswith("."))
        self.assertIn("tts_first_byte_ms", out.get("stages_ms") or {})

    def test_chunked_synthesis_sums_est_cost(self) -> None:
        def mock_tts(text: str) -> tuple[int, float]:
            return len(text), 1.0

        budget = LiveEvalBudget(caps=LiveEvalCaps(max_calls_elevenlabs=5))
        out = synthesize_spoken_line(
            "Gap is 2.5 seconds. Tyres look good.",
            budget=budget,
            gateways=LiveEvalGateways(tts_synthesize=mock_tts),
            live=True,
        )
        self.assertEqual(budget.elevenlabs_calls, 2)
        self.assertGreater(float(out.get("est_cost_usd") or 0.0), 0.0)

    def test_real_gateway_exactly_one_call_per_chunk(self) -> None:
        synth_calls: list[str] = []
        with mock.patch(
            "telemetry.engineer_v2.p6_live_eval_runner.elevenlabs_configured",
            return_value=True,
        ):
            with mock.patch("telemetry.engineer_v2.tts_log.InstrumentedRadioSynthesizer") as Synth:
                instance = Synth.return_value

                def _fake_tts(text: str, style: str = "calm"):
                    synth_calls.append(text)
                    instance.last_record = type(
                        "R",
                        (),
                        {"tts_chars": len(text), "tts_ms": 5.0, "fallback": None},
                    )()
                    return b"\x00\x01"

                instance.synthesize_tts.side_effect = _fake_tts
                budget = LiveEvalBudget(caps=LiveEvalCaps(max_calls_elevenlabs=5))
                synthesize_spoken_line(
                    "First sentence. Second sentence.",
                    budget=budget,
                    gateways=LiveEvalGateways(),
                    live=True,
                )
        self.assertEqual(synth_calls, ["First sentence.", "Second sentence."])
        self.assertEqual(budget.elevenlabs_calls, 2)


class TalkbackFirstSentenceTests(unittest.TestCase):
    def test_render_dynamic_single_call_when_flag_off(self) -> None:
        from telemetry.engineer_v2.voice_orchestrator import render_dynamic

        calls: list[str] = []

        class _Rec:
            tts_ms = 3.0
            tts_chars = 1
            est_cost_usd = 0.01
            fallback = None

            def public(self):
                return {
                    "tts_ms": self.tts_ms,
                    "tts_chars": self.tts_chars,
                    "tts_cache_hit": False,
                    "tts_est_cost_usd": self.est_cost_usd,
                }

        os.environ.pop("F1_TALKBACK_TTS_FIRST_SENTENCE", None)
        with mock.patch("telemetry.engineer_v2.tts_log.InstrumentedRadioSynthesizer") as Synth:
            inst = Synth.return_value
            inst.last_record = _Rec()

            def _synth(text: str, style: str = "calm"):
                calls.append(text)
                return b"\x00"

            inst.synthesize_tts.side_effect = _synth
            render_dynamic("First part. Second part.", talkback=True)
        self.assertEqual(calls, ["First part. Second part."])

    def test_render_dynamic_chunks_when_flag_on(self) -> None:
        from telemetry.engineer_v2.voice_orchestrator import render_dynamic

        calls: list[str] = []

        class _Rec:
            tts_ms = 3.0
            tts_chars = 1
            est_cost_usd = 0.01
            fallback = None

            def public(self):
                return {"tts_ms": self.tts_ms, "tts_chars": self.tts_chars, "tts_cache_hit": False}

        with mock.patch.dict(os.environ, {"F1_TALKBACK_TTS_FIRST_SENTENCE": "1"}, clear=False):
            with mock.patch("telemetry.engineer_v2.tts_log.InstrumentedRadioSynthesizer") as Synth:
                inst = Synth.return_value
                inst.last_record = _Rec()

                def _synth(text: str, style: str = "calm"):
                    calls.append(text)
                    inst.last_record.tts_chars = len(text)
                    return b"\x00\x01\x02"

                inst.synthesize_tts.side_effect = _synth
                with mock.patch("telemetry.engineer_v2.wav_concat.concat_wav_bytes", return_value=b"\x00"):
                    render_dynamic("First part. Second part.", talkback=True)
        self.assertEqual(calls, ["First part.", "Second part."])

    def test_chunk_failure_falls_back_to_full_line(self) -> None:
        from telemetry.engineer_v2.voice_orchestrator import render_dynamic

        calls: list[str] = []

        class _Rec:
            tts_ms = 1.0
            tts_chars = 3
            est_cost_usd = 0.01
            fallback = None

            def public(self):
                return {"tts_ms": self.tts_ms, "tts_chars": self.tts_chars, "tts_cache_hit": False}

        with mock.patch.dict(os.environ, {"F1_TALKBACK_TTS_FIRST_SENTENCE": "1"}, clear=False):
            with mock.patch("telemetry.engineer_v2.tts_log.InstrumentedRadioSynthesizer") as Synth:
                inst = Synth.return_value
                inst.last_record = _Rec()

                def _synth(text: str, style: str = "calm"):
                    calls.append(text)
                    if text == "First part.":
                        inst.last_record.fallback = "timeout"
                        return None
                    inst.last_record.fallback = None
                    return b"\x00\x01"

                inst.synthesize_tts.side_effect = _synth
                with mock.patch("telemetry.engineer_v2.wav_concat.concat_wav_bytes", return_value=b"\x00"):
                    render_dynamic("First part. Second part.", talkback=True)
        self.assertEqual(calls[-1], "First part. Second part.")

    def test_wav_concat_rejects_mismatched_formats(self) -> None:
        import io
        import wave

        from telemetry.engineer_v2.wav_concat import concat_wav_bytes

        def _wav(rate: int) -> bytes:
            buf = io.BytesIO()
            with wave.open(buf, "wb") as handle:
                handle.setnchannels(1)
                handle.setsampwidth(2)
                handle.setframerate(rate)
                handle.writeframes(b"\x00\x00")
            return buf.getvalue()

        self.assertIsNone(concat_wav_bytes([_wav(16000), _wav(22050)]))


if __name__ == "__main__":
    unittest.main()