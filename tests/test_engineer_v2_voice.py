"""V2 live turn and the single playback authority.

Fakes only. No OpenAI, no ElevenLabs, no database.
"""
from __future__ import annotations

import json
import os
import struct
import tempfile
import time
import unittest
from pathlib import Path

os.environ["F1_RADIO_PLANNER"] = "rules"
os.environ["F1_PG_ENABLED"] = "0"
os.environ.pop("F1_RADIO_GROW", None)

from telemetry.engineer_v2.context import frame_inputs, load_mock_session
from telemetry.engineer_v2.contract import (
    AUDIO_RECORDED,
    PRIORITY_CRITICAL,
    PRIORITY_CONVERSATION,
    Utterance,
    make_logical_key,
)
from telemetry.engineer_v2.llm import FakeLlm
from telemetry.engineer_v2.turn import LiveTurn
from telemetry.engineer_v2.voice_orchestrator import credential_status
from telemetry.live_message_feed import read_live_messages
from telemetry.radio_delivery import library_voice_id
from telemetry.voice_talkback.audio_bus import snapshot
from telemetry.voice_talkback.config import load_config
from telemetry.voice_talkback.service import TalkbackService
from telemetry.voice_talkback.stt import Transcript

ROOT = Path(__file__).resolve().parents[1]


class _Env:
    def __init__(self, **values: str | None) -> None:
        self.values = values
        self.saved: dict[str, str | None] = {}

    def __enter__(self) -> "_Env":
        for key, value in self.values.items():
            self.saved[key] = os.environ.get(key)
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        return self

    def __exit__(self, *exc: object) -> None:
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


class FakePlayer:
    def __init__(self) -> None:
        self.started: list[Any] = []
        self.stopped: list[str] = []

    def start(self, ticket: Any) -> None:
        self.started.append(ticket)

    def stop(self, event_id: str | None = None) -> None:
        self.stopped.append(str(event_id or ""))


class CountingLlm(FakeLlm):
    def __init__(self) -> None:
        self.calls = 0

    def classify_intent(self, question: str, dialogue: Any = None) -> str:
        self.calls += 1
        return super().classify_intent(question, dialogue)


class SlowLlm:
    def classify_intent(self, question: str, dialogue: Any = None) -> str:
        time.sleep(0.3)
        return "SHOULD_BOX"

    def phrase(self, draft: str, facts_allowed: Any) -> str:
        return draft


class FakeRecognizer:
    def __init__(self, text: str = "How's the car behind?", *, delay: float = 0.0, accepted: bool = True) -> None:
        self.text = text
        self.delay = delay
        self.accepted = accepted
        self.calls = 0

    def transcribe(self, pcm: bytes, sample_rate: int = 16000) -> Transcript:
        self.calls += 1
        if self.delay:
            time.sleep(self.delay)
        return Transcript(self.text if self.accepted else "", 1.0, "fake", self.delay, self.accepted, "")


class FakeMic:
    def __init__(self, pcm: bytes) -> None:
        self.pcm = pcm
        self.calls = 0

    def record_until(self, still_down, max_s: float) -> bytes:
        self.calls += 1
        return self.pcm


def _loud_pcm(seconds: float = 0.3) -> bytes:
    sample = struct.pack("<h", 2000)
    return sample * int(16000 * seconds)


def _frame(index: int):
    telemetry, brief, shadow = frame_inputs(load_mock_session()["frames"][index])
    return dict(telemetry), dict(brief), shadow


class VoiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.feed = root / "messages.json"
        self.bus = root / "owner.json"
        self.claims = root / "claims.json"
        self.log = root / "delivery.jsonl"
        self.player = FakePlayer()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _turn(self, telemetry: dict, brief: dict, **kwargs) -> LiveTurn:
        return LiveTurn(
            llm=kwargs.pop("llm", FakeLlm()),
            player=kwargs.pop("player", self.player),
            snapshot_provider=lambda: telemetry,
            brief_provider=lambda: brief,
            feed_path=self.feed,
            bus_path=self.bus,
            claims_path=self.claims,
            log_path=self.log,
            **kwargs,
        )

    def _voice_on(self) -> _Env:
        return _Env(
            ELEVENLABS_API_KEY="test-key-not-a-real-credential",
            ELEVENLABS_VOICE_ID=library_voice_id(),
            F1_ENGINEER_V2_LLM=None,
        )

    def test_priority_20_is_preempted_and_critical_plays_once(self) -> None:
        telemetry, brief, _shadow = _frame(2)
        with self._voice_on():
            turn = self._turn(telemetry, brief)
            answer = turn.ask_text("How's the car behind?")
            self.assertEqual(len(self.player.started), 1)
            self.assertEqual(self.player.started[0].priority, PRIORITY_CONVERSATION)
            self.assertEqual(self.player.started[0].audio, "dynamic")
            talk_id = answer.event_id
            self.assertTrue(talk_id)
            feed = read_live_messages(self.feed)
            row = next(item for item in feed["messages"] if item.get("event_id") == talk_id)
            self.assertEqual(row["kind"], "talkback")
            self.assertEqual(row["priority"], 20)
            self.assertEqual(row["audio"], "dynamic")
            self.assertEqual(row["text"], answer.text)
            self.assertTrue(row.get("emitted_utc"))

            critical = Utterance(
                text="Safety car.",
                priority=PRIORITY_CRITICAL,
                audio=AUDIO_RECORDED,
                topic="track",
                logical_key=make_logical_key(topic="track", text="Safety car."),
            )
            first = turn.orchestrator.submit(critical, duration_s=4.0)
            owner = snapshot(path=self.bus)
            self.assertEqual(owner["priority"], 40)
            self.assertTrue(owner["generation"])
            again = turn.orchestrator.submit(critical, duration_s=4.0)
            critical_plays = [item for item in self.player.started if item.priority >= PRIORITY_CRITICAL]
            self.assertEqual(len(critical_plays), 1)
            self.assertEqual(critical_plays[0].text, "Safety car.")
            self.assertIn(talk_id, self.player.stopped)
            self.assertFalse(again["granted"])
            self.assertFalse(turn.orchestrator.replay(talk_id)["granted"])
            self.assertFalse(turn.orchestrator.replay(first["event_id"])["granted"])
            self.assertEqual(len(critical_plays), 1)

    def test_ptt_down_queues_non_critical_and_critical_still_plays(self) -> None:
        telemetry, brief, _shadow = _frame(2)
        with self._voice_on():
            turn = self._turn(telemetry, brief)
            turn.set_ptt(True)
            queued = turn.ask_text("How's the car behind?")
            self.assertEqual(queued.playback, "queued")
            self.assertEqual(self.player.started, [])
            critical = Utterance(
                text="Safety car.",
                priority=PRIORITY_CRITICAL,
                audio=AUDIO_RECORDED,
                topic="track",
                logical_key=make_logical_key(topic="track", text="Safety car. ptt"),
            )
            played = turn.orchestrator.submit(critical, duration_s=2.0)
            self.assertTrue(played["granted"])
            self.assertEqual(len(self.player.started), 1)
            self.assertGreaterEqual(self.player.started[0].priority, PRIORITY_CRITICAL)

    def test_missing_keys_use_fake_llm_and_text_only(self) -> None:
        telemetry, brief, _shadow = _frame(2)
        sentinel = "sk-test-sentinel-do-not-log"
        with _Env(
            OPENAI_API_KEY=sentinel,
            OPEN_AI_API_KEY=None,
            ELEVENLABS_API_KEY=None,
            ELEVENLABS_VOICE_ID=None,
            F1_ENGINEER_V2_LLM="openai",
        ):
            turn = self._turn(telemetry, brief, llm=None)
            result = turn.ask_text("How's the car behind?")
            self.assertIn("fake", result.fallback or "")
            self.assertIn("voice_unconfigured", result.fallback or "")
            self.assertEqual(self.player.started, [])
            self.assertEqual(result.voice, "text")
            self.assertTrue(result.text)
            self.assertNotEqual(result.voice, "alloy")
            blob = self.log.read_text(encoding="utf-8")
            self.assertNotIn(sentinel, blob)
            self.assertNotIn("pcm", blob)
            record = json.loads(blob.strip().splitlines()[-1])
            for name in ("stt_ms", "llm_ms", "tts_ms", "total_ms", "fallback", "prompt_tokens", "completion_tokens", "tts_chars", "cache_hit", "voice_id"):
                self.assertIn(name, record, name)
            self.assertIn("fake", record["fallback"])

    def test_stale_telemetry_says_it_does_not_have_the_gap(self) -> None:
        telemetry, brief, _shadow = _frame(2)
        telemetry["cars_progress_session_time"] = float(telemetry["session_time"]) - 30
        turn = self._turn(telemetry, brief, player=None)
        result = turn.ask_text("How's the car behind?")
        self.assertIn("don't have", result.text.lower())
        self.assertNotRegex(result.text, r"\d")

    def test_box_now_does_not_change_the_phase5_action(self) -> None:
        telemetry, brief, _shadow = _frame(2)
        before = json.dumps(brief, sort_keys=True)
        turn = self._turn(telemetry, brief, player=None)
        result = turn.ask_text("box now")
        self.assertEqual(json.dumps(brief, sort_keys=True), before)
        self.assertEqual(brief["action"], "STAY_OUT")
        self.assertIn("Stay out", result.text)
        self.assertNotIn("Box this lap", result.text)

    def test_stt_timeout_says_again_without_calling_the_llm(self) -> None:
        telemetry, brief, _shadow = _frame(2)
        llm = CountingLlm()
        recognizer = FakeRecognizer(delay=0.2)
        turn = self._turn(
            telemetry,
            brief,
            llm=llm,
            player=None,
            recognizer=recognizer,
            stt_cap_s=0.05,
        )
        result = turn.ask_pcm(_loud_pcm())
        self.assertEqual(result.text, "Say again.")
        self.assertEqual(llm.calls, 0)
        self.assertIn("timeout", result.fallback or "")

    def test_llm_cap_uses_the_rules_draft(self) -> None:
        telemetry, brief, _shadow = _frame(2)
        turn = self._turn(telemetry, brief, llm=SlowLlm(), player=None, llm_cap_s=0.05)
        result = turn.ask_text("box now")
        self.assertIn("timeout", result.fallback or "")
        self.assertIn("Stay out", result.text)
        self.assertEqual(brief["action"], "STAY_OUT")

    def test_composed_facts_are_passed_when_the_module_is_available(self) -> None:
        telemetry, brief, _shadow = _frame(2)

        class _Model:
            def fact(self, name: str):
                from telemetry.engineer_v2.contract import Fact

                if name == "tyre_laps_to_cliff":
                    return Fact(12, "phase5_forecast", True, "laps")
                return None

        class _Composed:
            def __init__(self, race):
                self.race = race
                self.model = _Model()

            def fact(self, name: str):
                item = self.race.fact(name)
                return item if item is not None else self.model.fact(name)

            def unknown(self):
                names = list(self.race.unknown)
                if "fuel_margin_laps" not in names:
                    names.append("fuel_margin_laps")
                return names

        def composer(race, **_kwargs):
            return _Composed(race)

        turn = self._turn(telemetry, brief, player=None, composer=composer)
        facts, _snapshot = turn._load_facts()
        self.assertEqual(facts.fact("tyre_laps_to_cliff").value, 12)
        self.assertIn("fuel_margin_laps", list(facts.unknown))
        result = turn.ask_text("box now")
        self.assertIn("Stay out", result.text)
        self.assertEqual(brief["action"], "STAY_OUT")

    def test_intro_is_published_once_per_session(self) -> None:
        telemetry, brief, _shadow = _frame(1)
        turn = self._turn(telemetry, brief, player=None)
        first = turn.announce_intro()
        second = turn.announce_intro()
        self.assertIsNotNone(first)
        self.assertIsNone(second)
        messages = read_live_messages(self.feed)["messages"]
        intros = [row for row in messages if "Catalunya" in str(row.get("text") or "")]
        self.assertEqual(len(intros), 1)
        self.assertIn("not confirmed", intros[0]["text"])
        self.assertEqual(intros[0]["kind"], "talkback")
        self.assertTrue(intros[0].get("event_id"))
        self.assertTrue(intros[0].get("emitted_utc"))

    def test_desktop_ptt_uses_the_existing_mic_and_recognizer(self) -> None:
        telemetry, brief, _shadow = _frame(2)
        mic = FakeMic(_loud_pcm())
        recognizer = FakeRecognizer("How's the car behind?")
        turn = self._turn(telemetry, brief, player=None, recognizer=recognizer)
        turn.microphone = mic
        result = turn.ask_ptt(lambda: False)
        self.assertEqual(mic.calls, 1)
        self.assertEqual(recognizer.calls, 1)
        self.assertTrue(result.text)
        self.assertNotEqual(result.text, "Say again.")

    def test_credential_flags_are_booleans_and_hide_values(self) -> None:
        sentinel = "sk-test-sentinel-do-not-print"
        with _Env(OPENAI_API_KEY=sentinel, ELEVENLABS_API_KEY=sentinel, ELEVENLABS_VOICE_ID="VsQmyFHffusQDewmHB5v"):
            flags = credential_status()
        self.assertTrue(flags["openai_key_configured"])
        self.assertTrue(flags["elevenlabs_key_configured"])
        self.assertTrue(flags["voice_id_configured"])
        blob = json.dumps(flags)
        self.assertNotIn(sentinel, blob)
        self.assertNotIn("VsQmyFHffusQDewmHB5v", blob)
        self.assertTrue(all(isinstance(value, bool) for value in flags.values()))

    def test_talk_route_is_mounted_without_alloy(self) -> None:
        source = (ROOT / "main.py").read_text(encoding="utf-8")
        self.assertIn('@app.post("/api/race-engineer/talk")', source)
        self.assertIn("openai_key_configured", source)
        self.assertIn("voice_id_configured", source)
        talk = source.split('@app.post("/api/race-engineer/talk")', 1)[1].split("@app.", 1)[0]
        self.assertNotIn("alloy", talk.lower())
        self.assertNotIn("connect_realtime", talk)


class PrimeFeedTests(unittest.TestCase):
    def test_prime_feed_records_event_id_so_startup_does_not_replay(self) -> None:
        feed = {
            "messages": [
                {
                    "event_id": "old-box",
                    "emitted_utc": "t-old",
                    "speak": True,
                    "kind": "lap_radio",
                    "action": "BOX",
                    "importance": 5,
                    "source": "automatic",
                    "text": "Box this lap.",
                }
            ]
        }

        class LocalPlayer:
            def __init__(self) -> None:
                self.calls: list[bytes] = []

            def play(self, wav: bytes, max_s: float | None = None) -> str:
                self.calls.append(wav)
                return "played"

            def stop(self) -> None:
                return None

        player = LocalPlayer()
        service = TalkbackService(load_config(), feed_reader=lambda: feed, player=player)
        service._prime_feed()
        self.assertIn("old-box", service._seen)
        self.assertIn("t-old", service._seen)
        before = service.gate.read()
        self.assertTrue(service.start())
        time.sleep(0.45)
        during = service.gate.read()
        service.stop()
        self.assertEqual(during, before)
        self.assertEqual(player.calls, [])

    def test_v2_live_does_not_play_on_the_desktop_player(self) -> None:
        telemetry, brief, _shadow = _frame(2)

        class LocalPlayer:
            def __init__(self) -> None:
                self.calls: list[bytes] = []
                self.stops = 0

            def play(self, wav: bytes, max_s: float | None = None) -> str:
                self.calls.append(wav)
                return "played"

            def stop(self) -> None:
                self.stops += 1

        player = LocalPlayer()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            service = TalkbackService(load_config(), player=player, feed_reader=lambda: {"messages": []})
            service.engineer_v2_live = True
            service.feed_path = root / "feed.json"
            service.v2_bus_path = root / "bus.json"
            service.v2_claims_path = root / "claims.json"
            service.log_path = root / "events.jsonl"
            service.v2_snapshot_provider = lambda: telemetry
            service.v2_brief_provider = lambda: brief
            result = service.ask_text("How's the car behind?")
        self.assertEqual(player.calls, [])
        self.assertTrue(result.get("text"))
        self.assertFalse(result.get("speak"))
        self.assertNotIn("alloy", json.dumps(result).lower())


if __name__ == "__main__":
    unittest.main()
