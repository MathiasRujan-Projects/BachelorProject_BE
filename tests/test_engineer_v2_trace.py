"""Trace JSONL writer and §4.1 schema validation."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from telemetry.engineer_v2.trace import (
    append_trace_record,
    load_trace_schema,
    scrub_secrets,
    trace_schema_path,
    validate_trace_record,
)


def _minimal_driver_record() -> dict:
    return {
        "trace_id": "tr_test000000000000000001",
        "timestamp_utc": "2026-11-14T18:55:00Z",
        "session_uid": "2700679692537707",
        "lap": 18,
        "kind": "driver_turn",
        "trigger": {"driver_text": "Fuel?", "intent": "FUEL", "detector_id": None, "source": "voice"},
        "telemetry_inputs": [
            {"field": "fuel_laps", "value": 1.2, "source": "live_udp", "fresh": True, "age_s": 0.5}
        ],
        "tools_called": [
            {
                "name": "relevant_telemetry",
                "args": {},
                "latency_ms": 0.4,
                "available": True,
                "basis": {"session_uid": "2700679692537707", "live_lap": 19, "decision_fresh": True, "decision_age_s": 1.0},
                "result": {"fuel_laps": 1.2},
                "error": None,
            }
        ],
        "models_used": [{"name": "live_udp", "version": "n/a"}],
        "predicted_outcomes": [],
        "phase5_action": {"action": "STAY_OUT", "decision_fresh": True, "target_lap": 22},
        "evidence": ["live_udp:fuel_laps"],
        "spoken_text": "Fuel is tight, about 1.2 laps left.",
        "guards": {"phase5_text": "allowed", "phase5_quote": "n/a", "grounding": "passed", "reason": None},
        "llm_calls": [],
        "candidates": [],
        "fallback_reason": None,
        "latencies": {
            "stt_ms": 900.0,
            "ack_ms": 1500.0,
            "tts_ms": None,
            "speech_end_to_audio_ms": None,
            "orchestration_ms": None,
        },
    }


class TraceSchemaTests(unittest.TestCase):
    def test_schema_file_lists_required_fields_from_design(self) -> None:
        schema = load_trace_schema()
        self.assertEqual(schema["title"], "EngineerV2TraceRecord")
        required = set(schema["required"])
        self.assertIn("candidates", required)
        self.assertIn("llm_calls", required)
        self.assertIn("latencies", required)
        self.assertTrue(trace_schema_path().is_file())

    def test_minimal_driver_record_validates(self) -> None:
        self.assertEqual(validate_trace_record(_minimal_driver_record()), [])

    def test_missing_candidates_fails(self) -> None:
        row = _minimal_driver_record()
        del row["candidates"]
        errors = validate_trace_record(row)
        self.assertTrue(any("candidates" in item or "missing" in item for item in errors))

    def test_proactive_candidate_shape(self) -> None:
        row = _minimal_driver_record()
        row["kind"] = "proactive_p6"
        row["candidates"] = [
            {
                "detector_id": "sim_alternative_loss",
                "evidence": ["alternative_loss_s=2.4"],
                "spoken_candidate": "Alternative plan is about 2.4 seconds slower.",
                "disposition": "kept",
            }
        ]
        self.assertEqual(validate_trace_record(row), [])

    def test_append_writes_one_json_line(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "trace.jsonl"
            append_trace_record(_minimal_driver_record(), path=path)
            lines = path.read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(len(lines), 1)
            parsed = json.loads(lines[0])
            self.assertEqual(parsed["trace_id"], "tr_test000000000000000001")

    def test_append_rejects_invalid_record(self) -> None:
        bad = _minimal_driver_record()
        bad["guards"]["grounding"] = "invented"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "trace.jsonl"
            with self.assertRaises(ValueError):
                append_trace_record(bad, path=path)
            self.assertFalse(path.exists())

    def test_scrub_secrets_drops_api_key_fields(self) -> None:
        dirty = {"tools_called": [{"result": {"ok": 1}, "openai_api_key": "sk-should-not-appear"}]}
        clean = scrub_secrets(dirty)
        self.assertNotIn("openai_api_key", clean["tools_called"][0])

    def test_scrub_secrets_drops_hyphenated_api_key_names(self) -> None:
        dirty = {"xi-api-key": "leak", "x-api-key": "leak2", "nested": {"Auth-Token": "t"}}
        clean = scrub_secrets(dirty)
        self.assertEqual(clean, {"nested": {}})

    def test_append_scrubs_secrets_in_nested_strings_and_args(self) -> None:
        sk_fragment = "sk-testtrace000000000000000001"
        eleven = "el-test-dummy-elevenlabs-key-99"
        with mock.patch.dict(os.environ, {"ELEVENLABS_API_KEY": eleven}, clear=False):
            row = _minimal_driver_record()
            row["tools_called"][0]["args"] = {"xi-api-key": "should-drop", "note": "keep"}
            row["tools_called"][0]["error"] = f"boom {sk_fragment}"
            row["tools_called"][0]["result"] = {"detail": sk_fragment}
            row["spoken_text"] = f"TTS uses {eleven} ok"
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "trace.jsonl"
                append_trace_record(row, path=path)
                raw = path.read_text(encoding="utf-8")
                self.assertNotIn("xi-api-key", raw)
                self.assertNotIn(sk_fragment, raw)
                self.assertNotIn(eleven, raw)
                parsed = json.loads(raw.strip())
                self.assertEqual(parsed["tools_called"][0]["args"], {"note": "keep"})
                self.assertIn("[REDACTED]", parsed["tools_called"][0]["error"])
                self.assertIn("[REDACTED]", parsed["tools_called"][0]["result"]["detail"])
                self.assertIn("[REDACTED]", parsed["spoken_text"])

    def test_missing_latencies_fails(self) -> None:
        row = _minimal_driver_record()
        del row["latencies"]
        errors = validate_trace_record(row)
        self.assertTrue(any("latencies" in err for err in errors))

    def test_latency_summary_script_on_temp_file(self) -> None:
        import subprocess
        import sys

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "trace.jsonl"
            row = _minimal_driver_record()
            row["latencies"]["tts_ms"] = 2000.0
            row["latencies"]["speech_end_to_audio_ms"] = 5500.0
            append_trace_record(row, path=path)
            proc = subprocess.run(
                [sys.executable, str(Path(__file__).resolve().parents[1] / "scripts" / "trace_latency_summary.py"), "--path", str(path)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("stt_ms", proc.stdout)
            self.assertIn("p50", proc.stdout)


if __name__ == "__main__":
    unittest.main()