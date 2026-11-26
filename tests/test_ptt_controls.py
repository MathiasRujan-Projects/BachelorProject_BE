"""Radio-control settings. No database writes and no strategy decisions."""
from __future__ import annotations

import json
import threading
import time
import unittest
import urllib.request
from pathlib import Path

from telemetry.voice_talkback.access import LocalOnly, assert_local
from telemetry.voice_talkback.arbiter import AudioArbiter, Generation, _wav_seconds
from telemetry.voice_talkback.binding import ButtonRegistration
from telemetry.voice_talkback.config import TalkbackConfig
from telemetry.voice_talkback.control import ControlServer
from telemetry.voice_talkback.devices import joystick_display_name, match_controller
from telemetry.voice_talkback.feedback import FeedbackBank, asset_dir
from telemetry.voice_talkback.modes import PttMachine
from telemetry.voice_talkback.profile_radio import apply_profile, default_radio_ptt, normalize_radio_ptt
from telemetry.voice_talkback.service import TalkbackService
from telemetry.voice_talkback.stt import Transcript
from telemetry.driver_dna import load_preferences, save_preferences


class Poller:
    def __init__(self) -> None:
        self.key = False
        self.mask = 0
        self.present = True
        self.api = "winmm"
        self.index = 0

    def key_down(self, vk: int) -> bool:
        return self.key

    def wheel_buttons(self):
        if not self.present:
            return None
        return self.mask


class CountingRecognizer:
    def __init__(self) -> None:
        self.calls = 0

    def transcribe(self, pcm: bytes, sample_rate: int = 16000) -> Transcript:
        self.calls += 1
        return Transcript("tyres", 0.9, "test", 0.01, True, "ok")


def _service(poller: Poller, capture, mode: str = "hold") -> TalkbackService:
    cfg = TalkbackConfig()
    cfg.mode = mode
    cfg.record_timeout_s = 20.0
    cfg.debounce_s = 0.18
    cfg.silence_rms = 0
    cfg.min_record_s = 0.01

    class Ctx:
        session_uid = "1"
        finished = False
        style = "calm"
        last_message = None

    return TalkbackService(
        cfg,
        recognizer=CountingRecognizer(),
        poller=poller,
        capture=capture,
        controller_reader=lambda: [],
        context_provider=lambda: Ctx(),
    )


class ModeTests(unittest.TestCase):
    def test_hold_opens_on_press_and_closes_on_release(self) -> None:
        machine = PttMachine("hold", debounce_s=0.18, timeout_s=20)
        self.assertEqual(machine.poll(True, 0.0), "open")
        self.assertIsNone(machine.poll(True, 0.2))
        self.assertIsNone(machine.poll(True, 1.0))
        self.assertEqual(machine.poll(False, 1.2), "close")
        self.assertFalse(machine.open)

    def test_hold_timeout_waits_for_release(self) -> None:
        machine = PttMachine("hold", timeout_s=20)
        self.assertEqual(machine.poll(True, 0.0), "open")
        self.assertEqual(machine.poll(True, 20.0), "timeout")
        self.assertIsNone(machine.poll(True, 20.2))
        self.assertFalse(machine.open)
        self.assertIsNone(machine.poll(False, 21.0))
        self.assertEqual(machine.poll(True, 21.3), "open")

    def test_toggle_ignores_release_and_bounce(self) -> None:
        machine = PttMachine("toggle", debounce_s=0.18, timeout_s=20)
        self.assertEqual(machine.poll(True, 0.0), "open")
        self.assertIsNone(machine.poll(False, 0.05))
        self.assertTrue(machine.open)
        self.assertIsNone(machine.poll(True, 0.10))
        self.assertTrue(machine.open)
        self.assertIsNone(machine.poll(False, 0.20))
        self.assertEqual(machine.poll(True, 0.40), "close")
        self.assertFalse(machine.open)

    def test_toggle_timeout_closes(self) -> None:
        machine = PttMachine("toggle", timeout_s=5)
        self.assertEqual(machine.timeout_s, 15.0)
        self.assertEqual(machine.poll(True, 1.0), "open")
        self.assertIsNone(machine.poll(False, 1.2))
        self.assertEqual(machine.poll(False, 16.1), "timeout")
        self.assertFalse(machine.open)


class CaptureTests(unittest.TestCase):
    def test_hold_submits_one_recording(self) -> None:
        poller = Poller()

        class Mic:
            calls = 0

            def record_until(self, still, max_s):
                Mic.calls += 1
                if not still():
                    raise AssertionError("hold should stay open while the key is down")
                poller.key = False
                if still():
                    raise AssertionError("release should close hold mode")
                return b"\x10\x00" * 4000

        service = _service(poller, Mic())
        poller.key = True
        service._ptt_once()
        service._ptt_once()
        self.assertEqual(Mic.calls, 1)
        self.assertEqual(len(service._queue), 1)
        self.assertEqual(service._queue[0]["kind"], "audio")
        service.recognizer.transcribe(service._queue[0]["pcm"], service.config.sample_rate)
        self.assertEqual(service.recognizer.calls, 1)

    def test_toggle_second_press_closes(self) -> None:
        poller = Poller()

        class Mic:
            def record_until(self, still, max_s):
                poller.key = False
                if not still():
                    raise AssertionError("release must not close toggle mode")
                time.sleep(0.2)
                poller.key = True
                if still():
                    raise AssertionError("the second press should close toggle mode")
                return b"\x10\x00" * 4000

        service = _service(poller, Mic(), "toggle")
        poller.key = True
        service._ptt_once()
        self.assertEqual(len(service._queue), 1)
        self.assertFalse(service.machine.open)

    def test_timeout_closes_and_logs(self) -> None:
        poller = Poller()

        class Mic:
            def record_until(self, still, max_s):
                time.sleep(0.05)
                if still():
                    raise AssertionError("timeout should close the microphone")
                return b"\x10\x00" * 4000

        service = _service(poller, Mic())
        service.machine.timeout_s = 0.02
        poller.key = True
        service._ptt_once()
        self.assertEqual(service._close_reason, "timeout")
        self.assertFalse(service.machine.open)
        self.assertTrue(service.machine.ignore_until_release)
        service._ptt_once()
        self.assertEqual(len(service._queue), 1)


class BindingTests(unittest.TestCase):
    def _device(self, mask: int, index: int = 0) -> dict:
        return {
            "api": "winmm",
            "index": index,
            "name": "Driver joystick Microsoft PC",
            "display_name": "Thrustmaster Advanced Mode Racer",
            "vendor_id": 0x44F,
            "product_id": 0xB696,
            "buttons": 26,
            "mask": mask,
        }

    def test_ignores_buttons_already_held(self) -> None:
        reg = ButtonRegistration()
        reg.start([self._device(0b1)], 15, 0.0)
        reg.poll([self._device(0b1)], 1.0)
        self.assertEqual(reg.state, "listening")
        reg.poll([self._device(0)], 1.2)
        reg.poll([self._device(0b100)], 1.4)
        self.assertEqual(reg.state, "detected")
        self.assertEqual(reg.found["button"], 3)

    def test_timeout_cancel_and_rebind(self) -> None:
        reg = ButtonRegistration()
        reg.start([self._device(0)], 15, 0.0)
        reg.poll([self._device(0)], 15.0)
        self.assertEqual(reg.state, "timeout")
        reg.cancel()
        self.assertEqual(reg.state, "idle")
        reg.start([self._device(0)], 15, 20.0)
        reg.poll([self._device(0b10)], 20.1)
        self.assertEqual(reg.found["button"], 2)
        reg.cancel()
        reg.start([self._device(0)], 15, 30.0)
        self.assertEqual(reg.state, "listening")
        self.assertIsNone(reg.found)

    def test_empty_device_list_does_not_invent_a_button(self) -> None:
        reg = ButtonRegistration()
        reg.start([self._device(0)], 15, 0.0)
        reg.poll([], 1.0)
        self.assertEqual(reg.state, "listening")
        reg.poll([], 16.0)
        self.assertEqual(reg.state, "timeout")


class DeviceTests(unittest.TestCase):
    def test_generic_name_keeps_raw_when_oem_is_absent(self) -> None:
        self.assertEqual(joystick_display_name("Wheel", 0x44F, 0xB696), "Wheel")

    def test_match_prefers_vendor_and_survives_a_new_index(self) -> None:
        first = {"api": "winmm", "index": 0, "name": "A", "display_name": "A", "vendor_id": 1, "product_id": 2}
        second = {"api": "winmm", "index": 1, "name": "B", "display_name": "B", "vendor_id": 0x44F, "product_id": 0xB696}
        self.assertEqual(match_controller([first, second], api="winmm", index=0, vendor_id=0x44F, product_id=0xB696)["index"], 1)
        moved = dict(second)
        moved["index"] = 3
        self.assertEqual(match_controller([moved], api="winmm", index=1, vendor_id=0x44F, product_id=0xB696)["index"], 3)
        self.assertIsNone(match_controller([], api="winmm", index=0, vendor_id=0x44F, product_id=0xB696))

    def test_invalid_button_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            normalize_radio_ptt({"mode": "hold", "wheel_button": 0, "ptt_key": "RIGHT_CTRL"})
        with self.assertRaises(ValueError):
            normalize_radio_ptt({"mode": "sticky", "ptt_key": "RIGHT_CTRL"})


class ProfileTests(unittest.TestCase):
    def test_roundtrip_and_invalid_mode(self) -> None:
        with self.assertRaises(ValueError):
            save_preferences({"radio_ptt": {"mode": "sticky"}}, backend=Path(self._tmp()))

    def _tmp(self) -> str:
        import tempfile

        self.addCleanup(lambda: None)
        directory = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(directory, ignore_errors=True))
        return directory

    def test_preferences_reload(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            saved = save_preferences(
                {"radio_ptt": {"mode": "toggle", "ptt_key": "PAUSE", "wheel_button": 8, "record_timeout_s": 12, "feedback_open": False}},
                backend=root,
            )
            self.assertTrue(saved["radio_ptt"]["configured"])
            self.assertFalse(saved["live_engineer_affected"])
            loaded = load_preferences(root)
            self.assertEqual(loaded["radio_ptt"]["mode"], "toggle")
            self.assertEqual(loaded["radio_ptt"]["wheel_button"], 8)
            self.assertFalse(loaded["radio_ptt"]["feedback_open"])
            voice = save_preferences({"voice": "female"}, backend=root)
            self.assertEqual(voice["radio_ptt"]["wheel_button"], 8)
            self.assertEqual(voice["voice"]["value"], "female")

    def test_unconfigured_profile_does_not_override_environment(self) -> None:
        cfg = TalkbackConfig()
        cfg.ptt_key = "SCROLL_LOCK"
        cfg.ptt_vk = 0x91
        self.assertFalse(apply_profile(cfg, {"radio_ptt": default_radio_ptt()}))
        self.assertEqual(cfg.ptt_key, "SCROLL_LOCK")
        radio = default_radio_ptt()
        radio["mode"] = "toggle"
        radio["ptt_key"] = "LEFT_CTRL"
        self.assertTrue(apply_profile(cfg, {"radio_ptt": normalize_radio_ptt(radio)}))
        self.assertEqual(cfg.mode, "toggle")
        self.assertEqual(cfg.ptt_vk, 0xA2)

    def test_reload_waits_until_recording_closes(self) -> None:
        poller = Poller()
        service = _service(poller, type("Mic", (), {"record_until": lambda *a, **k: b""})())
        service.mic_state = "recording"
        result = service.reload_profile()
        self.assertFalse(result["applied"])
        self.assertTrue(result["pending"])
        service.mic_state = "closed"
        service._ptt_once()
        self.assertIsNone(service._pending_config)


class FeedbackTests(unittest.TestCase):
    def test_missing_files(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            bank = FeedbackBank(Path(tmp))
            self.assertFalse(bank.status()["open"]["present"])
            self.assertIsNone(bank.wav("open"))

    def test_vendored_files_decode(self) -> None:
        bank = FeedbackBank(asset_dir())
        self.assertTrue(bank.status()["open"]["present"])
        self.assertTrue(bank.status()["close"]["present"])
        opened = bank.wav("open")
        closed = bank.wav("close")
        self.assertTrue(opened.startswith(b"RIFF"))
        self.assertTrue(closed.startswith(b"RIFF"))
        self.assertLess(_wav_seconds(opened), 3.0)
        self.assertGreater(_wav_seconds(opened), 0.5)
        self.assertLess(_wav_seconds(closed), 3.0)
        self.assertGreater(_wav_seconds(closed), 0.5)

    def test_unset_wav_size_does_not_hold_the_output_for_hours(self) -> None:
        pcm = b"\x00\x00" * 2000
        header = b"RIFF" + (0xFFFFFFFF).to_bytes(4, "little")
        header += b"WAVEfmt " + (16).to_bytes(4, "little")
        header += (1).to_bytes(2, "little") + (2).to_bytes(2, "little")
        header += (44100).to_bytes(4, "little") + (176400).to_bytes(4, "little")
        header += (4).to_bytes(2, "little") + (16).to_bytes(2, "little")
        header += b"data" + (0xFFFFFFFF).to_bytes(4, "little")
        seconds = _wav_seconds(header + pcm)
        self.assertLess(seconds, 2.0)

    def test_preview_releases_the_output_after_playback_and_errors(self) -> None:
        class Player:
            def __init__(self) -> None:
                self.calls = 0

            def play(self, wav: bytes) -> str:
                self.calls += 1
                if self.calls == 1:
                    raise RuntimeError("device")
                return "played"

            def stop(self) -> None:
                return None

        arbiter = AudioArbiter(Player(), Generation())
        with self.assertRaises(RuntimeError):
            arbiter.play_effect(b"RIFFbeep")
        self.assertEqual(arbiter.ownership()["owner"], "idle")
        self.assertEqual(arbiter.play_effect(b"RIFFbeep"), "played")
        self.assertEqual(arbiter.ownership()["owner"], "idle")
        self.assertEqual(arbiter.play_effect(b"RIFFagain"), "played")

    def test_critical_call_yields_the_output(self) -> None:
        class Player:
            def __init__(self) -> None:
                self.calls = []

            def play(self, wav: bytes) -> str:
                self.calls.append(wav)
                return "played"

            def stop(self) -> None:
                return None

        player = Player()
        arbiter = AudioArbiter(player, Generation())
        arbiter.critical = True
        self.assertEqual(arbiter.play_effect(b"RIFFbeep"), "critical")
        self.assertEqual(player.calls, [])
        arbiter.critical = False
        arbiter._playback.acquire()
        try:
            self.assertEqual(arbiter.play_effect(b"RIFFbeep"), "busy")
        finally:
            arbiter._playback.release()
        self.assertEqual(player.calls, [])
        arbiter.critical = False
        self.assertEqual(arbiter.play_effect(b"RIFFbeep"), "played")
        self.assertEqual(player.calls, [b"RIFFbeep"])

    def test_disabled_feedback_does_not_play(self) -> None:
        poller = Poller()
        played = []

        class Player:
            def play(self, wav):
                played.append(wav)
                return "played"

            def stop(self):
                return None

        class Mic:
            def record_until(self, still, max_s):
                poller.key = False
                still()
                return b"\x10\x00" * 4000

        service = _service(poller, Mic())
        service.player = Player()
        service.feedback = FeedbackBank(asset_dir())
        service.config.feedback_open = False
        service.config.feedback_close = False
        poller.key = True
        service._ptt_once()
        self.assertEqual(played, [])


class AccessTests(unittest.TestCase):
    def test_loopback_and_local_origin_only(self) -> None:
        assert_local("127.0.0.1", None)
        assert_local("::1", "http://localhost:5174")
        assert_local("127.0.0.1", "http://127.0.0.1:5173")
        with self.assertRaises(LocalOnly):
            assert_local("192.168.0.20", None)
        with self.assertRaises(LocalOnly):
            assert_local("127.0.0.1", "https://example.com")


class ControlTests(unittest.TestCase):
    def test_registration_http_roundtrip(self) -> None:
        state = {"devices": [{"api": "winmm", "index": 0, "name": "Wheel", "display_name": "Thrustmaster Advanced Mode Racer", "mask": 0, "vendor_id": 0x44F, "product_id": 0xB696, "buttons": 26}]}

        class Service(TalkbackService):
            def __init__(self) -> None:
                super().__init__(TalkbackConfig(), controller_reader=lambda: list(state["devices"]), poller=Poller(), capture=object())

        service = Service()
        server = ControlServer(service, 0)
        self.assertTrue(server.start())
        self.addCleanup(server.stop)
        base = f"http://127.0.0.1:{server.port}"

        def post(path: str, body: dict | None = None) -> dict:
            data = json.dumps(body or {}).encode("utf-8")
            request = urllib.request.Request(base + path, data=data, method="POST", headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(request, timeout=2) as response:
                return json.loads(response.read().decode("utf-8"))

        started = post("/register/start", {"timeout_s": 15})
        self.assertTrue(started["ok"])
        self.assertEqual(started["state"], "listening")
        state["devices"][0]["mask"] = 0b1000
        service._ptt_once()
        with urllib.request.urlopen(base + "/register", timeout=2) as response:
            current = json.loads(response.read().decode("utf-8"))
        self.assertEqual(current["state"], "detected")
        self.assertEqual(current["button"]["button"], 4)
        self.assertTrue(post("/register/finish")["ok"])
        self.assertEqual(service.registration.state, "idle")


class WheelFallbackTests(unittest.TestCase):
    def test_keyboard_remains_when_the_wheel_disappears(self) -> None:
        poller = Poller()
        service = _service(poller, object())
        service.config.wheel_button = 4
        service.config.wheel_index = 0
        poller.present = False
        poller.key = True
        self.assertTrue(service._level_down())
        self.assertFalse(service.wheel_connected)
        poller.key = False
        self.assertFalse(service._level_down())


if __name__ == "__main__":
    unittest.main()
