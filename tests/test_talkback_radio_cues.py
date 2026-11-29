"""Talkback dynamic answers use the same radio open/close effects as recorded ack clips."""
from __future__ import annotations

import io
import os
import struct
import unittest
import wave
from pathlib import Path
from unittest import mock

os.environ.setdefault("F1_PG_ENABLED", "0")
os.environ.setdefault("F1_RADIO_PLANNER", "rules")
os.environ.setdefault("F1_USERDB_ENABLED", "0")

import telemetry.engineer_v2.tts_log as tts_log  # noqa: E402
from telemetry.engineer_v2.radio_frame import frame_talkback_wav, talkback_radio_cues_enabled  # noqa: E402
from telemetry.engineer_v2.voice_orchestrator import render_dynamic  # noqa: E402
from telemetry.lap_builder import find_backend_dir  # noqa: E402


def _sine_wav(seconds: float = 0.35, rate: int = 16000) -> bytes:
    import math

    frames = int(rate * seconds)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        for index in range(frames):
            value = int(12000 * math.sin(2 * math.pi * 440 * index / rate))
            handle.writeframes(struct.pack("<h", value))
    return buf.getvalue()


class TalkbackRadioCuesTests(unittest.TestCase):
    @staticmethod
    def _library_root() -> Path:
        return find_backend_dir().parent / "ElevenLabs-Radio"

    def _with_library(self):
        root = self._library_root()
        if not root.is_dir():
            self.skipTest("ElevenLabs-Radio library not present")
        return mock.patch.dict(os.environ, {"F1_RADIO_CLIPS_DIR": str(root), "F1_TALKBACK_RADIO_CUES": "1"})

    def test_framing_lengthens_talkback_wav(self) -> None:
        raw = _sine_wav()
        with self._with_library():
            framed = frame_talkback_wav(raw)
        self.assertIsNotNone(framed)
        assert framed is not None
        self.assertGreater(len(framed), len(raw))
        self.assertTrue(framed.startswith(b"RIFF"))
        with wave.open(io.BytesIO(framed), "rb") as handle:
            self.assertEqual(handle.getframerate(), 44100)
            self.assertEqual(handle.getnchannels(), 2)

    def test_framing_can_be_disabled(self) -> None:
        raw = _sine_wav()
        with mock.patch.dict(os.environ, {"F1_TALKBACK_RADIO_CUES": "0"}):
            self.assertFalse(talkback_radio_cues_enabled())
            self.assertEqual(frame_talkback_wav(raw), raw)

    def test_render_dynamic_talkback_applies_framing(self) -> None:
        fake = _sine_wav()
        tool = mock.MagicMock()
        tool.synthesize_tts.return_value = fake
        tool.last_record = None
        with self._with_library():
            with mock.patch.object(tts_log, "InstrumentedRadioSynthesizer", return_value=tool):
                with mock.patch.dict(
                    os.environ,
                    {
                        "ELEVENLABS_API_KEY": "test",
                        "ELEVENLABS_VOICE_ID": "VsQmyFHffusQDewmHB5v",
                    },
                ):
                    wav, measured = render_dynamic("The gap is four tenths.", talkback=True)
        self.assertIsNotNone(wav)
        assert wav is not None
        self.assertGreater(len(wav), len(fake))
        self.assertTrue(measured.get("radio_framed"))

    def test_render_dynamic_non_talkback_skips_framing(self) -> None:
        fake = _sine_wav()
        tool = mock.MagicMock()
        tool.synthesize_tts.return_value = fake
        tool.last_record = None
        with mock.patch.object(tts_log, "InstrumentedRadioSynthesizer", return_value=tool):
            with mock.patch.dict(
                os.environ,
                {
                    "F1_TALKBACK_RADIO_CUES": "1",
                    "ELEVENLABS_API_KEY": "test",
                    "ELEVENLABS_VOICE_ID": "VsQmyFHffusQDewmHB5v",
                },
            ):
                wav, measured = render_dynamic("Push now.", talkback=False)
        self.assertEqual(wav, fake)
        self.assertNotIn("radio_framed", measured)

    def test_final_answer_framing_after_ack_style_render(self) -> None:
        """Recorded ack uses RadioEngine framing; dynamic talkback must match that path."""
        speech_only = _sine_wav()
        with self._with_library():
            answer = frame_talkback_wav(speech_only)
        assert answer is not None
        self.assertGreater(len(answer), len(speech_only))


if __name__ == "__main__":
    unittest.main()