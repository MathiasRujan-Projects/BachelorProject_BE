"""Build 2.1 Block 1: ctypes stability, TTS URL, speech boundary, V2 cues."""
from __future__ import annotations

import re
import unittest
from unittest import mock

from telemetry.spoken_text import (
    cap_spoken_text,
    looks_like_raw_enum,
    naturalize_spoken_text,
    prepare_for_tts,
)
import importlib

devices_mod = importlib.import_module("telemetry.voice_talkback.devices")
from telemetry.voice_talkback.synth import _tts_url


class TestButtonMaskTypes(unittest.TestCase):
    def test_joyinfoex_class_is_singleton(self) -> None:
        if devices_mod._JOYINFOEX is None:
            self.skipTest("Windows joystick ctypes not loaded")
        self.assertIs(devices_mod._JOYINFOEX, devices_mod._JOYINFOEX)
        poller = devices_mod.WindowsPoller("winmm", 0)
        self.assertIs(type(poller._joy_info), devices_mod._JOYINFOEX)

    def test_read_button_mask_oserror_returns_none(self) -> None:
        if devices_mod._WINMM is None or devices_mod._JOYINFOEX is None:
            self.skipTest("Windows winmm not loaded")

        class BrokenWinmm:
            def joyGetPosEx(self, *_args, **_kwargs):
                raise OSError("poll failed")

        with mock.patch.object(devices_mod, "_WINMM", BrokenWinmm()):
            self.assertIsNone(devices_mod.read_button_mask("winmm", 0))

    def test_poll_uses_preallocated_struct(self) -> None:
        if devices_mod._WINMM is None or devices_mod._JOYINFOEX is None:
            self.skipTest("Windows winmm not loaded")
        poller = devices_mod.WindowsPoller("winmm", 0)
        seen: list[int] = []

        class FakeWinmm:
            def joyGetPosEx(self, _index, ref):
                seen.append(id(ref._obj))
                return 0

        info_id = id(poller._joy_info)
        with mock.patch.object(devices_mod, "_WINMM", FakeWinmm()):
            devices_mod.read_button_mask("winmm", 0, joy_info=poller._joy_info)
        self.assertEqual(seen, [info_id])


class TestTtsUrlLatency(unittest.TestCase):
    def test_eleven_v4_omits_streaming_latency(self) -> None:
        url = _tts_url("voice-id", None)
        self.assertNotIn("optimize_streaming_latency", url)
        url = _tts_url("voice-id", 3)
        self.assertIn("optimize_streaming_latency=3", url)

    def test_v4_model_skips_latency_param(self) -> None:
        model = "eleven_v4"
        latency = None if str(model).startswith(("eleven_v3", "eleven_v4")) else 3
        url = _tts_url("voice-id", latency)
        self.assertNotIn("optimize_streaming_latency", url)
        legacy = _tts_url("voice-id", 2)
        self.assertIn("optimize_streaming_latency=2", legacy)


class TestSpokenText(unittest.TestCase):
    def test_enums_are_naturalized(self) -> None:
        self.assertEqual(naturalize_spoken_text("MANAGE TYRES."), "Manage the tyres.")
        self.assertEqual(naturalize_spoken_text("NOT_AVAILABLE."), "Copy, checking that.")
        self.assertFalse(looks_like_raw_enum("Manage the tyres."))

    def test_cap_truncates_long_lines(self) -> None:
        long = "First sentence is here. " + ("word " * 200)
        capped = cap_spoken_text(long, max_chars=80)
        self.assertLessEqual(len(capped), 80)

    def test_guard_no_raw_enum_pattern(self) -> None:
        for sample in ("MANAGE TYRES.", "NOT AVAILABLE.", "BOX."):
            out = prepare_for_tts(sample)
            self.assertFalse(re.match(r"^[A-Z_ ]+\.?$", out), msg=out)


class TestV2MicCues(unittest.TestCase):
    def test_play_cue_uses_cue_player_without_v2_disable(self) -> None:
        from telemetry.voice_talkback.config import TalkbackConfig
        from telemetry.voice_talkback.service import TalkbackService

        played: list[bytes] = []

        class FakePlayer:
            def play(self, wav: bytes) -> str:
                played.append(wav)
                return "played"

        class FakeFeedback:
            def wav(self, kind: str) -> bytes:
                return b"wav"

            def status(self):
                return {}

        svc = TalkbackService(
            TalkbackConfig(),
            player=None,
            feedback=FakeFeedback(),
        )
        svc.cue_player = FakePlayer()
        with mock.patch.object(svc, "_v2_live", return_value=True):
            state = svc._play_cue("open", force=True)
        self.assertEqual(state, "played")


if __name__ == "__main__":
    unittest.main()