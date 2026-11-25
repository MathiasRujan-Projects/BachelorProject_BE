"""One radio event is queued once, played once, and a failure does not silence the next."""
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from telemetry.live_message_feed import publish_live_message, read_live_messages, update_playback
from telemetry.radio_clips import RadioClips
from telemetry.radio_delivery import (
    delivery_log_to,
    playback_priority,
    system_tts_allowed,
    voice_decision,
)
from telemetry.radio_voice import session_body
from telemetry.voice_talkback.arbiter import AudioArbiter, Generation, SilentPlayer, Token
from telemetry.voice_talkback.audio_bus import claim, claim_event, finish_event, release
from telemetry.voice_talkback import synth as synth_mod
from telemetry.voice_talkback.synth import RadioSynthesizer


def _states(path: Path) -> list[str]:
    if not path.exists():
        return []
    return [json.loads(line)["state"] for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


class DeliveryIdentityTests(unittest.TestCase):
    def test_one_call_is_stored_once_and_logged(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            feed = Path(folder) / "messages.json"
            log = Path(folder) / "delivery.jsonl"
            with delivery_log_to(log):
                publish_live_message(
                    lap_number=12,
                    text="Box this lap.",
                    action="BOX",
                    kind="lap_radio",
                    session_uid=7,
                    importance=5,
                    speak=True,
                    clips=[{"message": "PIT_002"}],
                    context={"radio_code": "box"},
                    path=feed,
                )
                publish_live_message(
                    lap_number=12,
                    text="Box, box.",
                    action="BOX",
                    kind="damage",
                    session_uid=7,
                    importance=5,
                    speak=True,
                    clips=[{"message": "PIT_002"}],
                    context={"radio_code": "box"},
                    path=feed,
                )
            messages = read_live_messages(feed)["messages"]
            self.assertEqual(len(messages), 1)
            self.assertEqual(messages[0]["action"], "BOX")
            self.assertEqual(messages[0]["priority"], 40)
            self.assertTrue(str(messages[0]["event_id"]).startswith("evt_"))
            self.assertIn("generated", _states(log))
            self.assertIn("queued", _states(log))
            self.assertIn("duplicate", _states(log))

    def test_the_same_wording_stays_one_row_after_the_window(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            feed = Path(folder) / "messages.json"
            publish_live_message(
                lap_number=4,
                text="Box, box.",
                action="BOX",
                kind="lap_radio",
                session_uid=1,
                path=feed,
            )
            raw = json.loads(feed.read_text(encoding="utf-8"))
            raw["messages"][0]["emitted_utc"] = "2020-01-01 00:00:00 UTC"
            feed.write_text(json.dumps(raw), encoding="utf-8")
            publish_live_message(
                lap_number=4,
                text="Box, box.",
                action="BOX",
                kind="lap_radio",
                session_uid=1,
                path=feed,
            )
            self.assertEqual(len(read_live_messages(feed)["messages"]), 1)

    def test_a_later_rephrase_of_the_same_call_is_a_new_event(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            feed = Path(folder) / "messages.json"
            kwargs = dict(
                lap_number=9,
                action="BOX",
                session_uid=3,
                clips=[{"message": "PIT_002"}],
                context={"radio_code": "box"},
                path=feed,
            )
            publish_live_message(text="Box this lap.", kind="lap_radio", **kwargs)
            raw = json.loads(feed.read_text(encoding="utf-8"))
            raw["messages"][0]["emitted_utc"] = "2020-01-01 00:00:00 UTC"
            feed.write_text(json.dumps(raw), encoding="utf-8")
            publish_live_message(text="Box, box. Front wing too.", kind="damage", **kwargs)
            messages = read_live_messages(feed)["messages"]
            self.assertEqual(len(messages), 2)
            self.assertNotEqual(messages[0]["event_id"], messages[1]["event_id"])

    def test_an_explicit_event_id_is_kept(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            feed = Path(folder) / "messages.json"
            publish_live_message(lap_number=1, text="Copy.", event_id="box-1", path=feed)
            self.assertEqual(read_live_messages(feed)["messages"][0]["event_id"], "box-1")

    def test_playback_status_is_logged_with_the_id(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            feed = Path(folder) / "messages.json"
            log = Path(folder) / "delivery.jsonl"
            with delivery_log_to(log):
                publish_live_message(lap_number=2, text="Safety car.", event_id="sc-1", kind="track", path=feed)
                self.assertTrue(update_playback("sc-1", "playing", feed))
                self.assertTrue(update_playback("sc-1", "played", feed))
                self.assertTrue(update_playback("sc-1", "failed", feed))
            self.assertEqual(read_live_messages(feed)["messages"][0]["playback"], "failed")
            self.assertIn("started", _states(log))
            self.assertIn("completed", _states(log))
            self.assertIn("failed", _states(log))

    def test_concurrent_publishes_do_not_drop_or_duplicate(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            feed = Path(folder) / "messages.json"
            threads = [
                threading.Thread(
                    target=publish_live_message,
                    kwargs={
                        "lap_number": index,
                        "text": f"Pace note {index}.",
                        "kind": "lap_radio",
                        "action": "STAY_OUT",
                        "session_uid": 1,
                        "event_id": f"pace-{index}",
                        "path": feed,
                    },
                )
                for index in range(12)
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(5)
            ids = [row["event_id"] for row in read_live_messages(feed)["messages"]]
            self.assertEqual(len(ids), 12)
            self.assertEqual(len(set(ids)), 12)


class PlaybackClaimTests(unittest.TestCase):
    def test_the_same_id_is_not_played_twice_and_a_failure_can_retry(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            claims = Path(folder) / "claims.json"
            log = Path(folder) / "delivery.jsonl"
            with delivery_log_to(log):
                self.assertTrue(claim_event("evt", "logic", "browser", path=claims)["granted"])
                finish_event("evt", "played", owner="browser", path=claims)
                again = claim_event("evt", "logic", "browser", path=claims)
                self.assertFalse(again["granted"])
                self.assertEqual(again["reason"], "duplicate_event")
                self.assertTrue(claim_event("bad", "other", "browser", path=claims)["granted"])
                finish_event("bad", "failed", owner="browser", path=claims)
                self.assertTrue(claim_event("bad", "other", "talkback", path=claims)["granted"])
                self.assertTrue(claim_event("next", "fresh", "browser", path=claims)["granted"])
            self.assertIn("started", _states(log))
            self.assertIn("completed", _states(log))
            self.assertIn("failed", _states(log))

    def test_two_players_cannot_both_claim_one_event(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "claims.json"
            self.assertTrue(claim_event("same", "same-logical", "browser", path=path)["granted"])
            denied = claim_event("same", "same-logical", "talkback", path=path)
            self.assertFalse(denied["granted"])
            self.assertEqual(denied["reason"], "duplicate_event")

    def test_same_owner_concurrent_claim_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "claims.json"
            results: list[bool] = []
            gate = threading.Lock()
            ready = threading.Barrier(8)

            def grab() -> None:
                ready.wait(timeout=5)
                granted = bool(claim_event("same", "same-logical", "browser", path=path)["granted"])
                with gate:
                    results.append(granted)

            threads = [threading.Thread(target=grab) for _ in range(8)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(5)
            self.assertTrue(all(results))
            import json

            self.assertEqual(len(json.loads(path.read_text())["events"]), 1)

    def test_equal_priority_does_not_start_a_second_player(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "owner.json"
            first = claim("browser", 40, 5, path=path)
            second = claim("talkback", 40, 5, path=path)
            self.assertTrue(first["granted"])
            self.assertFalse(second["granted"])

    def test_urgent_calls_preempt_commentary(self) -> None:
        low = playback_priority({"kind": "lap_radio", "importance": 2, "action": "STAY_OUT"})
        box = playback_priority(
            {"kind": "damage", "action": "BOX", "importance": 5, "context": {"radio_code": "box"}}
        )
        flag = playback_priority(
            {"kind": "track", "action": "STAND_BY", "context": {"radio_code": "track:red_flag"}}
        )
        self.assertEqual(box, 40)
        self.assertEqual(flag, 40)
        self.assertGreater(box, low)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "owner.json"
            claim("browser", low, 5, path=path)
            urgent = claim("talkback", box, 5, path=path)
            self.assertTrue(urgent["granted"])
            self.assertTrue(urgent["preempted"])

    def test_a_poisoned_claim_cannot_hold_the_radio(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "owner.json"
            path.write_text(
                json.dumps({"owner": "browser", "priority": 40, "generation": "old", "until": time.time() + 10**9}),
                encoding="utf-8",
            )
            self.assertTrue(claim("talkback", 15, 1, path=path)["granted"])
            capped = Path(folder) / "cap.json"
            claim("browser", 10, 100000, path=capped)
            until = json.loads(capped.read_text(encoding="utf-8"))["until"]
            self.assertLessEqual(until - time.time(), 90.5)
            self.assertGreater(until, time.time())


class ArbiterRecoveryTests(unittest.TestCase):
    def test_one_playback_error_does_not_block_the_next_message(self) -> None:
        class Boom:
            def __init__(self) -> None:
                self.calls = 0

            def play(self, wav: bytes, max_s: float | None = None) -> str:
                self.calls += 1
                if self.calls == 1:
                    raise RuntimeError("device")
                return "played"

            def stop(self) -> None:
                return None

        with tempfile.TemporaryDirectory() as folder:
            gate = Generation()
            player = Boom()
            arbiter = AudioArbiter(player, gate)
            arbiter.bus_path = Path(folder) / "owner.json"
            token = Token(gate.read(), "1", gate)
            self.assertEqual(arbiter.play(b"RIFFone", token, "1"), "error")
            self.assertFalse(arbiter.critical)
            self.assertEqual(arbiter.play(b"RIFFtwo", token, "1"), "played")
            self.assertEqual(player.calls, 2)

    def test_critical_audio_does_not_play_over_another_owner(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            owner = Path(folder) / "owner.json"
            held = claim("browser", 40, 30, path=owner)
            player = SilentPlayer()
            gate = Generation()
            arbiter = AudioArbiter(player, gate)
            arbiter.bus_path = owner
            self.assertEqual(arbiter.preempt(b"RIFF"), "deferred")
            self.assertEqual(player.played, [])
            self.assertFalse(arbiter.critical)
            release("browser", held["generation"], path=owner)
            token = Token(gate.read(), "1", gate)
            self.assertEqual(arbiter.play(b"RIFF", token, "1"), "played")
            self.assertEqual(player.played, [len(b"RIFF")])


class VoiceLockTests(unittest.TestCase):
    def test_race_radio_does_not_use_system_tts(self) -> None:
        self.assertFalse(system_tts_allowed())
        source = Path(synth_mod.__file__).read_text(encoding="utf-8")
        self.assertNotIn("pyttsx3", source)
        self.assertNotIn("win32com", source)
        self.assertNotIn("speechSynthesis", source)
        self.assertEqual(session_body()["session"]["audio"]["output"]["voice"], "alloy")

    def test_a_different_or_invalid_voice_is_not_spoken(self) -> None:
        library = "VsQmyFHffusQDewmHB5v"
        with patch.dict(
            os.environ,
            {
                "ELEVENLABS_API_KEY": "test-key",
                "ELEVENLABS_VOICE_ID": "DifferentVoiceId0001",
                "F1_ENGINEER_VOICE_ID": library,
            },
        ):
            self.assertEqual(voice_decision()["reason"], "voice_mismatch")
            self.assertFalse(voice_decision()["allow_tts"])
            with patch("urllib.request.urlopen", side_effect=AssertionError("network")):
                self.assertIsNone(RadioSynthesizer()._tts("Box this lap.", "calm"))
        with patch.dict(
            os.environ,
            {"ELEVENLABS_API_KEY": "test-key", "ELEVENLABS_VOICE_ID": "alloy", "F1_ENGINEER_VOICE_ID": library},
        ):
            self.assertEqual(voice_decision()["reason"], "voice_invalid")
            with patch("urllib.request.urlopen", side_effect=AssertionError("network")):
                self.assertIsNone(RadioSynthesizer()._tts("Box this lap.", "calm"))
        with patch.dict(os.environ, {"ELEVENLABS_API_KEY": "", "ELEVENLABS_VOICE_ID": ""}, clear=False):
            os.environ.pop("ELEVENLABS_API_KEY", None)
            os.environ.pop("ELEVENLABS_VOICE_ID", None)
            self.assertEqual(voice_decision()["reason"], "voice_unconfigured")

    def test_the_configured_voice_is_used_and_authoritative_clips_are_not_replaced(self) -> None:
        library = "VsQmyFHffusQDewmHB5v"

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args) -> bool:
                return False

            def read(self) -> bytes:
                return b"\x00\x02" * 160

        with tempfile.TemporaryDirectory() as folder:
            cache = Path(folder) / "cache"
            cache.mkdir()
            with patch.dict(
                os.environ,
                {"ELEVENLABS_API_KEY": "test-key", "ELEVENLABS_VOICE_ID": library, "F1_ENGINEER_VOICE_ID": library},
            ):
                with patch("telemetry.voice_talkback.synth._cache_dir", return_value=cache):
                    with patch("urllib.request.urlopen", return_value=Response()) as opened:
                        wav = RadioSynthesizer()._tts("Gap ahead is one second.", "calm")
            self.assertIsNotNone(wav)
            self.assertTrue(bytes(wav).startswith(b"RIFF"))
            request = opened.call_args.args[0]
            self.assertIn(library, request.full_url)

        class ClipsOnly(RadioSynthesizer):
            def _tts(self, text: str, style: str):
                raise AssertionError("different voice")

            def _clips(self, plan):
                return None

        self.assertIsNone(
            ClipsOnly().synthesize(SimpleNamespace(clip_plan=[{"message": "PIT_002"}], text="Box, box."), "calm")
        )

        class Dynamic(RadioSynthesizer):
            def _tts(self, text: str, style: str):
                return b"dynamic"

            def _clips(self, plan):
                return None

        spoken = Dynamic().synthesize(
            SimpleNamespace(clip_plan=[{"template": "GAP_AHEAD", "values": {"gap": 1.2}}], text="Gap ahead."),
            "calm",
        )
        self.assertEqual(spoken, b"dynamic")

        class Recorded(RadioSynthesizer):
            def _tts(self, text: str, style: str):
                raise AssertionError("tts")

            def _clips(self, plan):
                return b"clip"

        self.assertEqual(
            Recorded().synthesize(SimpleNamespace(clip_plan=[{"message": "PIT_002"}], text="Box, box."), "calm"),
            b"clip",
        )

    def test_a_missing_library_reports_authoritative_clips(self) -> None:
        clips = RadioClips(Path("does-not-exist-radio-library"))
        status = clips.status()
        self.assertFalse(status["ready"])
        self.assertIn("PIT_002", status["missing_authoritative"])


if __name__ == "__main__":
    unittest.main()
