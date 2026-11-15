"""Voice latency JSONL registration and summary script."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from telemetry.engineer_v2.voice_latency import (
    complete_driver_turn,
    extract_client_timing,
    register_driver_turn,
)


class VoiceLatencyTests(unittest.TestCase):
    def test_register_and_complete_writes_row(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "voice_latency.jsonl"
            register_driver_turn(
                "evt_test_latency",
                trace_id="tr_test",
                question="Gap?",
                speech_end_ms=1_000_000.0,
                stt_ms=120.0,
                orchestration_ms=800.0,
            )
            row = complete_driver_turn("evt_test_latency", tts_ms=450.0, path=path)
            self.assertIsNotNone(row)
            self.assertEqual(row["event_id"], "evt_test_latency")
            self.assertEqual(row["latencies_ms"]["stt_ms"], 120.0)
            self.assertEqual(row["latencies_ms"]["tts_ms"], 450.0)
            self.assertIsNotNone(row["latencies_ms"]["speech_end_to_audio_ms"])
            lines = path.read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(len(lines), 1)
            parsed = json.loads(lines[0])
            self.assertEqual(parsed["trace_id"], "tr_test")

    def test_complete_without_register_writes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "voice_latency.jsonl"
            row = complete_driver_turn("evt_no_register", tts_ms=1.0, path=path)
            self.assertIsNone(row)
            self.assertFalse(path.exists())

    def test_extract_client_timing(self) -> None:
        payload = {"text": "hi", "timing": {"stt_ms": 50, "speech_end_unix_ms": 99}}
        timing = extract_client_timing(payload)
        self.assertEqual(timing["stt_ms"], 50.0)
        self.assertEqual(timing["speech_end_unix_ms"], 99.0)

    def test_summary_script_on_temp_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "voice_latency.jsonl"
            register_driver_turn("evt_a", speech_end_ms=0.0, orchestration_ms=100.0)
            complete_driver_turn("evt_a", tts_ms=200.0, path=path)
            script = Path(__file__).resolve().parents[1] / "scripts" / "voice_latency_summary.py"
            proc = subprocess.run(
                [sys.executable, str(script), "--path", str(path)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("speech_end_to_audio_ms", proc.stdout)
            self.assertIn("p50", proc.stdout)


if __name__ == "__main__":
    unittest.main()