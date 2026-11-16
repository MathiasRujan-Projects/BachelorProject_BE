"""Build 2.1 Block 1: ctypes stability, TTS URL, speech boundary, V2 cues."""
from __future__ import annotations

import importlib
import re
import sys
import threading
import unittest
from unittest import mock

from telemetry.engineer_v2.contract import Fact, RaceFacts
from telemetry.engineer_v2.conversation import ConversationLayer
from telemetry.engineer_v2.contract import Dialogue
from telemetry.engineer_v2.multipart_compose import compose_multipart_answer
from telemetry.engineer_v2.policy import decide, note_policy_spoken
from telemetry.spoken_text import (
    cap_spoken_text,
    looks_like_raw_enum,
    naturalize_spoken_text,
    phase5_action_radio_map,
    prepare_for_tts,
)
from telemetry.voice_talkback.config import TalkbackConfig
from telemetry.voice_talkback.context import build_context
from telemetry.voice_talkback.query import answer_text
from telemetry.voice_talkback.service import TalkbackService
from telemetry.voice_talkback.synth import RadioSynthesizer, _tts_url

devices_mod = importlib.import_module("telemetry.voice_talkback.devices")


class TestButtonMaskTypes(unittest.TestCase):
    def setUp(self) -> None:
        if devices_mod._JOYINFOEX is None:
            self.skipTest("ctypes unavailable")

    def test_joycapsw_matches_win32_layout_size(self) -> None:
        import ctypes

        if devices_mod._JOYCAPSW is None:
            self.skipTest("ctypes unavailable")
        expected = 728 if sys.platform == "win32" else 1376
        self.assertEqual(ctypes.sizeof(devices_mod._JOYCAPSW()), expected)
        fields = {name for name, _ in devices_mod._JOYCAPSW._fields_}
        self.assertIn("wPeriodMin", fields)
        self.assertIn("wMaxButtons", fields)

    def test_structure_types_are_module_level(self) -> None:
        joy = devices_mod._JOYINFOEX()
        caps = devices_mod._JOYCAPSW()
        self.assertIs(type(joy), devices_mod._JOYINFOEX)
        self.assertIs(type(caps), devices_mod._JOYCAPSW)
        before = (type(joy), type(caps))

        class FakeWinmm:
            def joyGetDevCapsW(self, _index, _caps, _size):
                return 1

            def joyGetPosEx(self, _index, ref):
                raise OSError("device gone")

        with mock.patch.object(devices_mod, "_WINMM", FakeWinmm()):
            devices_mod.read_button_mask("winmm", 0)
            devices_mod.list_joysticks()
        after = (type(devices_mod._JOYINFOEX()), type(devices_mod._JOYCAPSW()))
        self.assertEqual(before, after)

    def test_read_button_mask_oserror_returns_none(self) -> None:
        class BrokenWinmm:
            def joyGetPosEx(self, *_args, **_kwargs):
                raise OSError("poll failed")

        with mock.patch.object(devices_mod, "_WINMM", BrokenWinmm()):
            self.assertIsNone(devices_mod.read_button_mask("winmm", 0))

    def test_poll_uses_preallocated_struct(self) -> None:
        poller = devices_mod.WindowsPoller("winmm", 0)
        slots: list = []
        with mock.patch.object(devices_mod, "read_button_mask", side_effect=lambda *_a, **kw: slots.append(kw.get("joy_info")) or 4) as reader:
            poller.wheel_buttons()
            poller.wheel_buttons()
        self.assertEqual(reader.call_count, 2)
        self.assertIs(slots[0], poller._joy_info)
        self.assertIs(slots[1], poller._joy_info)

    def test_list_joysticks_success_path(self) -> None:
        import ctypes

        class FakeWinmm:
            def joyGetDevCapsW(self, index, ref, _size):
                if index != 0:
                    return 1
                caps = ctypes.cast(ref, ctypes.POINTER(devices_mod._JOYCAPSW)).contents
                caps.wNumButtons = 12
                caps.wMid = 0x044F
                caps.wPid = 0xB696
                caps.szPname = "Test Wheel"
                return 0

            def joyGetPosEx(self, index, ref):
                if index != 0:
                    return 1
                info = ctypes.cast(ref, ctypes.POINTER(devices_mod._JOYINFOEX)).contents
                info.dwButtons = 0b1000
                return 0

        with mock.patch.object(devices_mod, "_WINMM", FakeWinmm()):
            found = devices_mod.list_joysticks()
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["buttons"], 12)
        self.assertEqual(found[0]["mask"], 0b1000)
        self.assertEqual(found[0]["down"], [4])

    def test_list_joysticks_reuses_caps_buffer(self) -> None:
        caps_ids: list[int] = []

        class FakeWinmm:
            def joyGetDevCapsW(self, index, caps, _size):
                caps_ids.append(id(caps._obj))
                return 1 if index == 0 else 1

            def joyGetPosEx(self, *_args, **_kwargs):
                return 1

        with mock.patch.object(devices_mod, "_WINMM", FakeWinmm()):
            devices_mod.list_joysticks()
        self.assertGreaterEqual(len(caps_ids), 1)
        self.assertEqual(len(set(caps_ids)), 1)

    def test_read_button_mask_xinput(self) -> None:
        import ctypes

        class FakeXinput:
            def XInputGetState(self, _index, ref):
                state = ctypes.cast(ref, ctypes.POINTER(devices_mod._XINPUT_STATE)).contents
                state.Gamepad.wButtons = 0x1000
                return 0

        with (
            mock.patch.object(devices_mod, "_XINPUT", FakeXinput()),
            mock.patch.object(devices_mod, "_XINPUT_STATE", devices_mod._XINPUT_STATE),
        ):
            self.assertEqual(devices_mod.read_button_mask("xinput", 0), 0x1000)

    def test_discover_swallows_list_errors(self) -> None:
        with (
            mock.patch.object(devices_mod, "list_microphones", side_effect=RuntimeError("boom")),
            mock.patch.object(devices_mod, "list_joysticks", return_value=[]),
            mock.patch.object(devices_mod, "list_xinput", return_value=[]),
        ):
            report = devices_mod.discover()
        self.assertIn("microphones", report["error"][0])
        self.assertEqual(report["joysticks"], [])

    def test_match_controller_and_sample_controllers(self) -> None:
        device = {"api": "winmm", "index": 3, "vendor_id": 1, "product_id": 2, "name": "Wheel"}
        self.assertEqual(devices_mod.match_controller([device], api="winmm", index=3, vendor_id=None, product_id=None), device)
        with (
            mock.patch.object(devices_mod, "list_joysticks", return_value=[{**device, "mask": 5}]),
            mock.patch.object(devices_mod, "list_xinput", return_value=[]),
            mock.patch.object(devices_mod, "read_button_mask", return_value=None),
        ):
            sample = devices_mod.sample_controllers()
        self.assertEqual(sample[0]["mask"], 5)

    def test_listen_for_button_returns_first_transition(self) -> None:
        masks = iter([0, 0, 8])

        def fake_read(_api, _index, **_kwargs):
            return next(masks, None)

        with (
            mock.patch.object(devices_mod, "read_button_mask", side_effect=fake_read),
            mock.patch("time.sleep", return_value=None),
            mock.patch("time.monotonic", side_effect=[0.0, 0.1, 0.2, 0.3, 2.0]),
        ):
            btn = devices_mod.listen_for_button("winmm", 0, seconds=1.0)
        self.assertEqual(btn, 4)

    def test_windows_poller_wheel_none_returns_zero(self) -> None:
        poller = devices_mod.WindowsPoller("winmm", None)
        self.assertEqual(poller.wheel_buttons(), 0)


class TestTtsUrlLatency(unittest.TestCase):
    def test_eleven_v4_omits_streaming_latency(self) -> None:
        url = _tts_url("voice-id", None)
        self.assertNotIn("optimize_streaming_latency", url)
        url = _tts_url("voice-id", 3)
        self.assertIn("optimize_streaming_latency=3", url)

    def test_v4_model_skips_latency_in_synth(self) -> None:
        synth = RadioSynthesizer(model="eleven_v4", optimize_streaming_latency=3)
        cache = __import__("tempfile").mkdtemp()
        with (
            mock.patch("telemetry.voice_talkback.synth._api_key", return_value="key"),
            mock.patch("telemetry.voice_talkback.synth._voice_id", return_value="vid"),
            mock.patch("telemetry.voice_talkback.synth._cache_dir", return_value=__import__("pathlib").Path(cache)),
            mock.patch(
                "telemetry.radio_delivery.voice_decision",
                return_value={"allow_tts": True, "voice_id": "vid"},
            ),
            mock.patch("telemetry.radio_delivery.log_delivery"),
            mock.patch("telemetry.voice_talkback.stt.pcm_to_wav", return_value=b"RIFF"),
            mock.patch("urllib.request.urlopen") as urlopen,
        ):
            urlopen.return_value.__enter__.return_value.read.return_value = b"\x00" * 8
            result = synth._tts("Hello.", "calm")
        self.assertEqual(result, b"RIFF")
        urlopen.assert_called_once()
        req = urlopen.call_args[0][0]
        self.assertNotIn("optimize_streaming_latency", req.full_url)


class TestSpokenText(unittest.TestCase):
    def test_enums_are_naturalized(self) -> None:
        self.assertEqual(naturalize_spoken_text("MANAGE TYRES."), "Manage the tyres.")
        self.assertEqual(naturalize_spoken_text("NOT_AVAILABLE."), "Copy, checking that.")
        self.assertFalse(looks_like_raw_enum("Manage the tyres."))

    def test_cap_keeps_full_sentences_within_limit(self) -> None:
        sample = "First sentence is here. Second sentence keeps going with extra words past the cut."
        self.assertEqual(cap_spoken_text(sample, max_chars=60), "First sentence is here.")

    def test_cap_does_not_split_decimal(self) -> None:
        sample = "Margin is 1.5 laps over the distance. Second."
        capped = cap_spoken_text(sample, max_chars=40)
        self.assertEqual(capped, "Margin is 1.5 laps over the distance.")

    def test_cap_word_fallback_no_double_period(self) -> None:
        sample = "A. " + "extra ".join(["word"] * 12)
        capped = cap_spoken_text(sample, max_chars=3)
        self.assertEqual(capped, "A.")
        self.assertNotRegex(capped, r"\.\.$")

    def test_guard_every_phase5_map_key(self) -> None:
        for key, expected in phase5_action_radio_map().items():
            if " " in key:
                sample = f"{key}."
            else:
                sample = f"{key}."
            out = prepare_for_tts(sample)
            self.assertEqual(out, expected)
            self.assertFalse(re.match(r"^[A-Z_ ]+\.?$", out), msg=out)


class TestFuelSurplusSpeech(unittest.TestCase):
    def test_negative_udp_surplus_spoken(self) -> None:
        tel = {
            "session_uid": 1,
            "session_time": 1.0,
            "cars_progress_session_time": 1.0,
            "lap": {"current_lap_num": 10},
            "fuel": {"fuel_surplus_laps": -1.2, "in_tank": 20.0},
            "session": {"total_laps": 30},
        }
        ctx = build_context(tel, {"live_lap": 10})
        spoken = answer_text("How's my fuel?", ctx)
        self.assertIn("short by", spoken.text.lower())
        self.assertIn("distance", spoken.text.lower())

    def test_proactive_low_surplus_wording(self) -> None:
        prev = RaceFacts(fuel_surplus_laps=Fact(3.0, "live_udp", True, "laps"))
        now = RaceFacts(fuel_surplus_laps=Fact(1.2, "live_udp", True, "laps"))
        utterance = next(u for u in decide(prev, now, Dialogue(), ptt_down=False) if u.topic == "fuel")
        self.assertIn("only plus", utterance.text.lower())
        self.assertIn("over the distance", utterance.text.lower())

    def test_fuel_respeaks_when_surplus_worsens(self) -> None:
        dialogue = Dialogue()
        prev = RaceFacts(fuel_surplus_laps=Fact(2.0, "live_udp", True, "laps"))
        now = RaceFacts(fuel_surplus_laps=Fact(1.2, "live_udp", True, "laps"))
        first = next(u for u in decide(prev, now, dialogue, ptt_down=False) if u.topic == "fuel")
        note_policy_spoken(dialogue, first, values={"fuel_surplus_laps": 1.2})
        worse = RaceFacts(fuel_surplus_laps=Fact(0.4, "live_udp", True, "laps"))
        again = next((u for u in decide(now, worse, dialogue, ptt_down=False) if u.topic == "fuel"), None)
        self.assertIsNotNone(again)
        same = next((u for u in decide(now, now, dialogue, ptt_down=False) if u.topic == "fuel"), None)
        self.assertIsNone(same)

    def test_multipart_prefers_phase5_margin(self) -> None:
        rows = [
            {
                "name": "relevant_telemetry",
                "available": True,
                "result": {"fuel_surplus_laps": 5.0, "fuel_margin": -1.5},
            }
        ]
        text = compose_multipart_answer(("fuel_margin",), rows, language="en")
        self.assertIn("short by", text.lower())

    def test_conversation_deficit_surplus(self) -> None:
        facts = RaceFacts(fuel_surplus_laps=Fact(-1.5, "live_udp", True, "laps"))
        spoken = ConversationLayer().reply("How's my fuel?", facts, Dialogue())
        self.assertIn("short by", spoken.text.lower())


class TestV2MicCues(unittest.TestCase):
    def test_play_cue_uses_cue_player_without_v2_disable(self) -> None:
        played: list[tuple[bytes, object]] = []

        class FakePlayer:
            def play(self, wav: bytes, max_s=None) -> str:
                played.append((wav, max_s))
                return "played"

        class FakeFeedback:
            def wav(self, kind: str) -> bytes:
                return b"wav"

            def status(self):
                return {}

        svc = TalkbackService(TalkbackConfig(), player=None, feedback=FakeFeedback())
        svc.cue_player = FakePlayer()
        threads: list[threading.Thread] = []
        orig = threading.Thread

        def track(target=None, name=None, daemon=None, args=(), kwargs=None):
            kwargs = kwargs or {}
            thread = orig(target=target, name=name, daemon=daemon, args=args, kwargs=kwargs)
            threads.append(thread)
            return thread

        with mock.patch.object(svc, "_v2_live", return_value=True), mock.patch(
            "telemetry.voice_talkback.service.threading.Thread", side_effect=track
        ):
            state = svc._play_cue("open", force=True)
        self.assertEqual(state, "played")
        for thread in threads:
            thread.join(timeout=2.0)
        self.assertEqual(len(played), 1)
        self.assertEqual(played[0][0], b"wav")
        self.assertIsNone(played[0][1])


if __name__ == "__main__":
    unittest.main()