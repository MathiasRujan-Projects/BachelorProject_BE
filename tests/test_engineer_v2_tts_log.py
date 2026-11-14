"""TTS logging wrapper: stubbed HTTP, voice lock, and secret hygiene."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ["F1_RADIO_PLANNER"] = "rules"
os.environ["F1_PG_ENABLED"] = "0"

from telemetry.engineer_v2.tts_log import (  # noqa: E402
    InstrumentedRadioSynthesizer,
    TtsLogRecord,
    estimate_elevenlabs_cost,
    log_record_safe,
)
from telemetry.radio_delivery import library_voice_id  # noqa: E402
from telemetry.voice_talkback.synth import RadioSynthesizer  # noqa: E402

FAKE_KEY = "xi-test-not-a-real-key"
PCM = b"\x00\x01" * 800


class TtsLogTests(unittest.TestCase):
    def test_stub_pcm_populates_log(self) -> None:
        library = library_voice_id()
        env = {
            "ELEVENLABS_API_KEY": FAKE_KEY,
            "ELEVENLABS_VOICE_ID": library,
        }
        line = "Unique stub line for tts log test 7f3a."
        empty_cache = Path(tempfile.mkdtemp())
        wrapper = InstrumentedRadioSynthesizer(RadioSynthesizer(timeout_s=6.0))
        with mock.patch.dict(os.environ, env, clear=False):
            with mock.patch("telemetry.voice_talkback.synth._cache_dir", return_value=empty_cache):
                with mock.patch(
                    "urllib.request.urlopen",
                    return_value=mock.MagicMock(read=lambda: PCM, __enter__=lambda s: s, __exit__=mock.Mock()),
                ) as opener:
                    wav = wrapper.synthesize_tts(line, "calm")
        self.assertIsNotNone(wav)
        record = wrapper.last_record
        assert record is not None
        self.assertGreater(record.tts_chars, 0)
        self.assertGreater(record.tts_ms, 0)
        self.assertEqual(record.voice_id, library)
        self.assertIsNone(record.fallback)
        self.assertGreater(record.est_cost_usd, 0)
        opener.assert_called_once()

    def test_voice_mismatch_no_http_and_no_audio(self) -> None:
        library = library_voice_id()
        wrong = "DifferentVoiceId0001"
        self.assertNotEqual(wrong, library)
        wrapper = InstrumentedRadioSynthesizer()
        with mock.patch.dict(
            os.environ,
            {"ELEVENLABS_API_KEY": FAKE_KEY, "ELEVENLABS_VOICE_ID": wrong},
            clear=False,
        ):
            with mock.patch("urllib.request.urlopen") as opener:
                wav = wrapper.synthesize_tts("Copy.", "calm")
        self.assertIsNone(wav)
        record = wrapper.last_record
        assert record is not None
        self.assertEqual(record.fallback, "voice_mismatch")
        opener.assert_not_called()

    def test_timeout_fallback(self) -> None:
        library = library_voice_id()
        synth = RadioSynthesizer(timeout_s=0.01)
        wrapper = InstrumentedRadioSynthesizer(synth)
        with mock.patch.dict(
            os.environ,
            {"ELEVENLABS_API_KEY": FAKE_KEY, "ELEVENLABS_VOICE_ID": library},
            clear=False,
        ):
            times = iter([0.0, 10.0])

            def slow(*_a, **_k):
                raise TimeoutError()

            with mock.patch("urllib.request.urlopen", side_effect=slow):
                with mock.patch("telemetry.engineer_v2.tts_log.time.perf_counter", side_effect=lambda: next(times)):
                    wav = wrapper.synthesize_tts("Fuel is marginal.", "calm")
        self.assertIsNone(wav)
        record = wrapper.last_record
        assert record is not None
        self.assertEqual(record.fallback, "timeout")

    def test_logs_never_contain_keys(self) -> None:
        record = TtsLogRecord(
            tts_ms=12.0,
            tts_chars=10,
            cache_hit=False,
            voice_id="VsQmyFHffusQDewmHB5v",
            fallback=None,
        )
        blob = json.dumps(
            log_record_safe(
                record,
                extra={
                    "api_key": FAKE_KEY,
                    "xi-api-key": FAKE_KEY,
                    "OPENAI_API_KEY": "sk-hidden",
                    "ok_field": "visible",
                },
            )
        )
        self.assertNotIn(FAKE_KEY, blob)
        self.assertNotIn("sk-hidden", blob)
        self.assertIn("visible", blob)
        self.assertNotIn("api_key", blob)

    def test_cost_estimate_configurable(self) -> None:
        self.assertGreater(estimate_elevenlabs_cost(100), 0)
        with mock.patch.dict(os.environ, {"F1_ENGINEER_V2_TTS_USD_PER_CHAR": "0.001"}, clear=False):
            self.assertAlmostEqual(estimate_elevenlabs_cost(10), 0.01)


if __name__ == "__main__":
    unittest.main()