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
from unittest import mock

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
from telemetry.engineer_v2.model_facts import merge_beside_race_facts
from telemetry.engineer_v2.turn import HoldingAck, LiveTurn
from telemetry.engineer_v2.tts_log import InstrumentedRadioSynthesizer
from telemetry.engineer_v2.voice_orchestrator import (
    credential_status,
    feed_kind,
    realtime_disabled,
    render_dynamic,
    render_timeout_s,
    speak_block_reason,
)
from telemetry.engineer_v2.llm_openai import OpenAiLlmProvider
from telemetry.live_message_feed import read_live_messages
from telemetry.radio_delivery import library_voice_id
from telemetry.voice_talkback.audio_bus import claim_event, snapshot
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


class OnceLlm(FakeLlm):
    def __init__(self) -> None:
        super().__init__()
        self.classify_calls = 0
        self.phrase_calls = 0

    def classify_intent(self, question: str, dialogue: Any = None) -> str:
        self.classify_calls += 1
        return super().classify_intent(question, dialogue)

    def phrase(self, draft: str, facts_allowed: Any) -> str:
        self.phrase_calls += 1
        return super().phrase(draft, facts_allowed)


class LateModel:
    """Classify sleeps past the cap and would mutate the dialogue it was given."""

    def __init__(self, pause_s: float) -> None:
        self.pause_s = pause_s
        self.classify_calls = 0
        self.phrase_calls = 0

    def classify_intent(self, question: str, dialogue: Any = None) -> str:
        self.classify_calls += 1
        time.sleep(self.pause_s)
        if dialogue is not None:
            dialogue.last_referent = "tyres"
        return "GAP_BEHIND"

    def phrase(self, draft: str, facts_allowed: Any) -> str:
        self.phrase_calls += 1
        return f"Copy. {draft}"


class SlowLlm:
    def classify_intent(self, question: str, dialogue: Any = None) -> str:
        time.sleep(0.3)
        return "SHOULD_BOX"

    def phrase(self, draft: str, facts_allowed: Any) -> str:
        return draft


class DelayedModel:
    """Not a FakeLlm, so the live cap applies. The phrase is the model line."""

    def __init__(self, pause_s: float) -> None:
        self.pause_s = pause_s
        self._inner = FakeLlm()

    def classify_intent(self, question: str, dialogue: Any = None) -> str:
        time.sleep(self.pause_s)
        return self._inner.classify_intent(question, dialogue)

    def phrase(self, draft: str, facts_allowed: Any) -> str:
        return f"Copy. {draft}"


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
        kwargs.setdefault("memory_root", Path(self.tmp.name) / "memory")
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
            self.assertEqual(critical_plays[0].kind, "track")
            cut = next(item for item in read_live_messages(self.feed)["messages"] if item.get("event_id") == talk_id)
            self.assertEqual(cut["playback"], "interrupted")
            self.assertIs(cut["speak"], False)
            self.assertEqual(speak_block_reason(talk_id, path=self.feed), "interrupted")

    def test_stale_feed_row_is_refused_and_an_unknown_id_is_not(self) -> None:
        from datetime import datetime, timedelta, timezone

        telemetry, brief, _shadow = _frame(2)
        with self._voice_on():
            turn = self._turn(telemetry, brief)
            answer = turn.ask_text("How's the car behind?")
        self.assertIsNone(speak_block_reason(answer.event_id, path=self.feed))
        later = datetime.now(timezone.utc) + timedelta(seconds=121)
        self.assertEqual(speak_block_reason(answer.event_id, path=self.feed, now=later), "stale")
        self.assertIsNone(speak_block_reason("missing-event", path=self.feed))
        self.assertIsNone(speak_block_reason("speak", path=self.feed))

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
        result = turn.ask_text("Should we box?")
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

    def test_live_llm_cap_defaults_to_five_inside_twelve_seconds(self) -> None:
        from telemetry.engineer_v2.turn import TURN_BUDGET_S, live_llm_cap_s, llm_timeout_s
        from telemetry.engineer_v2.voice_orchestrator import SPEAK_MAX_AGE_S

        with _Env(F1_ENGINEER_V2_LLM_TIMEOUT_S=None, F1_TALKBACK_SYNTH_CAP_S=None):
            self.assertEqual(llm_timeout_s(), 5.0)
            self.assertEqual(live_llm_cap_s(), 5.0)
            self.assertLessEqual(5.0 + 6.0, TURN_BUDGET_S)
        with _Env(F1_ENGINEER_V2_LLM_TIMEOUT_S="30", F1_TALKBACK_SYNTH_CAP_S="6"):
            self.assertEqual(live_llm_cap_s(), 6.0)
        with _Env(F1_ENGINEER_V2_LLM_TIMEOUT_S="9", F1_TALKBACK_SYNTH_CAP_S="8"):
            self.assertEqual(live_llm_cap_s(), 4.0)
        with _Env(F1_ENGINEER_V2_LLM_TIMEOUT_S="nope", F1_TALKBACK_SYNTH_CAP_S="6"):
            self.assertEqual(llm_timeout_s(), 5.0)
            self.assertEqual(live_llm_cap_s(), 5.0)
        self.assertEqual(SPEAK_MAX_AGE_S, 120.0)
        self.assertEqual(TURN_BUDGET_S, 12.0)

    def test_llm_over_the_budget_uses_the_rules_draft(self) -> None:
        telemetry, brief, _shadow = _frame(2)
        with _Env(F1_ENGINEER_V2_LLM_TIMEOUT_S="0.05", F1_TALKBACK_SYNTH_CAP_S="6"):
            turn = self._turn(telemetry, brief, llm=DelayedModel(0.3), player=None, ack_clip=None)
            result = turn.ask_text("How's the car behind?")
        self.assertIn("timeout", result.fallback or "")
        self.assertNotIn("Copy.", result.text)
        self.assertIn("two seconds", result.text.lower())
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
        result = turn.ask_text("Should we box?")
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
        self.assertIn('@app.post("/api/race-engineer/ptt")', source)
        self.assertIn("openai_key_configured", source)
        self.assertIn("voice_id_configured", source)
        self.assertIn("realtime_disabled", source)
        self.assertIn("render_timeout_s", source)
        talk = source.split('@app.post("/api/race-engineer/talk")', 1)[1].split("@app.", 1)[0]
        self.assertNotIn("alloy", talk.lower())
        self.assertNotIn("connect_realtime", talk)
        speak = source.split("def api_radio_speak", 1)[1].split("\ndef ", 1)[0]
        self.assertIn("speak_block_reason", speak)
        self.assertIn('detail="voice_unconfigured"', speak)
        self.assertLess(talk.find("v2_live_enabled()"), talk.find("announce_intro()"))
        self.assertEqual(feed_kind("critical", priority=40), "track")

    def test_browser_claim_is_granted_when_no_local_player_plays(self) -> None:
        telemetry, brief, _shadow = _frame(2)
        turn = self._turn(telemetry, brief, player=None)
        answer = turn.ask_text("How's the car behind?")
        claim = claim_event(str(answer.event_id), "", "browser", path=self.claims)
        self.assertTrue(claim.get("granted"))
        self.assertNotEqual(claim.get("reason"), "duplicate_event")

    def test_browser_claim_is_granted_for_the_intro(self) -> None:
        telemetry, brief, _shadow = _frame(1)
        turn = self._turn(telemetry, brief, player=None)
        intro = turn.announce_intro()
        self.assertIsNotNone(intro)
        claim = claim_event(str(intro["event_id"]), "", "browser", path=self.claims)
        self.assertTrue(claim.get("granted"))
        self.assertNotEqual(claim.get("reason"), "duplicate_event")

    def test_browser_claim_is_granted_for_the_ack(self) -> None:
        telemetry, brief, _shadow = _frame(2)
        with _Env(
            F1_TALKBACK_ACK_S="0.05",
            F1_ENGINEER_V2_LIVE=None,
            F1_ENGINEER_V2_RULES_FAST="0",
            F1_ENGINEER_V2_LLM_TIMEOUT_S="2",
        ):
            turn = self._turn(telemetry, brief, player=None, llm=DelayedModel(0.12), ack_clip=_ACK)
            turn.ask_text(_SLOW_ACK_QUESTION)
            time.sleep(0.2)
        feed = read_live_messages(self.feed)
        ack = next(row for row in feed["messages"] if row.get("kind") == "talkback_ack")
        claim = claim_event(str(ack["event_id"]), "", "browser", path=self.claims)
        self.assertTrue(claim.get("granted"))
        self.assertNotEqual(claim.get("reason"), "duplicate_event")

    def test_flag_off_talk_does_not_announce_the_intro(self) -> None:
        telemetry, brief, _shadow = _frame(1)
        with _Env(F1_ENGINEER_V2_LIVE=None):
            turn = self._turn(telemetry, brief, player=None)
            turn.ask_text("How's the car behind?")
        texts = [str(row.get("text") or "") for row in read_live_messages(self.feed)["messages"]]
        self.assertFalse(any("Catalunya" in text for text in texts))
        with _Env(F1_ENGINEER_V2_LIVE="1"):
            turn = self._turn(telemetry, brief, player=None)
            turn.ask_text("How's the car behind?")
            turn.ask_text("How are the tyres?")
        intros = [
            row
            for row in read_live_messages(self.feed)["messages"]
            if "Catalunya" in str(row.get("text") or "")
        ]
        self.assertEqual(len(intros), 1)

    def test_one_classify_and_one_phrase(self) -> None:
        telemetry, brief, _shadow = _frame(2)
        llm = OnceLlm()
        turn = self._turn(telemetry, brief, llm=llm, player=None)
        turn.ask_text("How's the car behind?")
        self.assertEqual(llm.classify_calls, 1)
        self.assertEqual(llm.phrase_calls, 1)
        instruction = OnceLlm()
        turn = self._turn(telemetry, brief, llm=instruction, player=None)
        turn.ask_text("box now")
        self.assertEqual(instruction.classify_calls, 1)
        self.assertEqual(instruction.phrase_calls, 0)

    def test_timed_out_worker_does_not_mutate_the_live_turn(self) -> None:
        telemetry, brief, _shadow = _frame(2)
        llm = LateModel(0.35)
        with _Env(F1_ENGINEER_V2_LLM_TIMEOUT_S="0.05", F1_TALKBACK_SYNTH_CAP_S="6"):
            turn = self._turn(telemetry, brief, llm=llm, player=None, llm_cap_s=0.05)
            answer = turn.ask_text("How's the car behind?")
        spoken = [item.text for item in turn.dialogue.recent_spoken]
        turns = len(turn.memory.turns) if turn.memory is not None else 0
        time.sleep(0.5)
        self.assertEqual(llm.classify_calls, 1)
        self.assertEqual(llm.phrase_calls, 0)
        self.assertNotIn("Copy.", answer.text)
        self.assertIn("timeout", answer.fallback or "")
        self.assertNotEqual(turn.dialogue.last_referent, "tyres")
        self.assertEqual([item.text for item in turn.dialogue.recent_spoken], spoken)
        self.assertEqual(len(turn.memory.turns), turns)
        self.assertTrue(all("Copy." not in text for text in spoken))

    def test_realtime_is_blocked_only_while_v2_live(self) -> None:
        with _Env(F1_ENGINEER_V2_LIVE="1"):
            blocked = realtime_disabled()
        self.assertIsNotNone(blocked)
        self.assertEqual(blocked[0], 410)
        with _Env(F1_ENGINEER_V2_LIVE=None):
            self.assertIsNone(realtime_disabled())

    def test_synth_cap_is_talkback_only(self) -> None:
        self.assertEqual(render_timeout_s(kind="talkback"), 6.0)
        self.assertEqual(render_timeout_s(kind="", priority=20, dynamic=True), 6.0)
        self.assertEqual(render_timeout_s(kind="track", priority=40, dynamic=False), 6.0)
        self.assertEqual(render_timeout_s(), 6.0)
        with _Env(F1_TALKBACK_SYNTH_CAP_S="8.5"):
            self.assertEqual(render_timeout_s(kind="talkback"), 8.5)
        with _Env(F1_TALKBACK_TTS_MODEL="eleven_flash_v2_5", ELEVENLABS_MODEL_ID="eleven_v4"):
            from telemetry.engineer_v2.voice_orchestrator import talkback_tts_model

            self.assertEqual(talkback_tts_model(), "eleven_flash_v2_5")
        with _Env(F1_TALKBACK_TTS_MODEL=None, ELEVENLABS_MODEL_ID="eleven_v4"):
            from telemetry.engineer_v2.voice_orchestrator import talkback_tts_model

            self.assertEqual(talkback_tts_model(), "eleven_v4")
        self.assertEqual(feed_kind("talkback_ack", priority=20), "talkback_ack")

    def test_openai_fake_transport_and_measured_tts_and_model_facts(self) -> None:
        self.assertTrue(callable(OpenAiLlmProvider))
        self.assertTrue(callable(InstrumentedRadioSynthesizer))
        self.assertTrue(callable(merge_beside_race_facts))
        telemetry, brief, _shadow = _frame(2)
        brief = dict(brief)
        brief["forecast"] = {
            "available": True,
            "tyre_laps_to_cliff": 12,
            "fuel_margin_laps": 2.4,
            "fuel_laps_left": 10.0,
            "wear_rate_pct": 1.5,
            "slope_ms_per_lap": 20.0,
        }
        brief["predictions"] = {
            "next_lap_time_ms": 88000,
            "next_wear_delta": 0.4,
            "next_fuel_kg": 1.6,
            "model_name": "phase4_ridge",
        }
        calls: list[str] = []

        def fake_urlopen(req, timeout=0, context=None):
            body = json.loads(req.data.decode("utf-8"))
            system = body["messages"][0]["content"]
            if "turn_class" in system:
                content = json.dumps({"intent": "FUEL", "turn_class": "question"})
                calls.append("classify")
            else:
                user = json.loads(body["messages"][1]["content"])
                content = user["draft"]
                calls.append("phrase")
            payload = json.dumps(
                {
                    "choices": [{"message": {"content": content}}],
                    "usage": {"prompt_tokens": 11, "completion_tokens": 4},
                }
            ).encode("utf-8")
            response = mock.MagicMock()
            response.read.return_value = payload
            response.__enter__.return_value = response
            response.__exit__.return_value = False
            return response

        turn = self._turn(telemetry, brief, llm=None, player=None)
        with _Env(F1_ENGINEER_V2_LLM="openai", OPENAI_API_KEY="sk-test-not-a-real-key", OPEN_AI_API_KEY=None):
            with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
                fuel = turn.ask_text("How's my fuel?")
        self.assertIn("classify", calls)
        self.assertIn("phrase", calls)
        self.assertIn("margin", fuel.text.lower())
        self.assertIn("two point four", fuel.text.lower())
        self.assertNotIn("sk-test-not-a-real-key", self.log.read_text(encoding="utf-8"))
        record = json.loads(self.log.read_text(encoding="utf-8").strip().splitlines()[-1])
        self.assertGreater(record.get("prompt_tokens") or 0, 0)
        self.assertGreater(record.get("completion_tokens") or 0, 0)
        self.assertIsNotNone(record.get("llm_est_cost_usd"))
        extend = turn.ask_text("Can we extend this stint?")
        self.assertIn("twelve", extend.text.lower())
        self.assertIn("stint length", extend.text.lower())
        self.assertNotIn("not available", extend.text.lower())
        self.assertIn("not changing the call", extend.text.lower())
        self.assertNotIn("box", extend.text.lower())
        predicted = turn.ask_text("What does the model predict?")
        self.assertIn("88000", predicted.text)
        self.assertIn("phase4_ridge", predicted.text)
        self.assertNotIn("box", predicted.text.lower())
        self.assertEqual(brief.get("action"), brief["action"])

        with self._voice_on():
            with mock.patch(
                "telemetry.voice_talkback.synth.RadioSynthesizer._tts",
                return_value=b"RIFFfake",
            ) as synth:
                wav, measured = render_dynamic("Copy. Fuel margin is two point four laps.", "calm", 2.0)
        synth.assert_called_once()
        self.assertEqual(wav, b"RIFFfake")
        self.assertEqual(measured.get("voice_id"), library_voice_id())
        self.assertGreater(measured.get("tts_chars") or 0, 0)
        self.assertIn("tts_ms", measured)
        self.assertIn("cache_hit", measured)

    def test_follow_up_and_confirmed_proposal_stay_stored(self) -> None:
        from telemetry.voice_talkback.context import RaceContext

        telemetry, brief, _shadow = _frame(2)
        before = json.dumps(brief, sort_keys=True)
        basis = {
            "lap": 18,
            "total_laps": 71,
            "anchor_ms": 90000.0,
            "anchor_age": 8.0,
            "tyre_age_at_start": 10.0,
            "slope_ms_per_lap": 80.0,
            "wear_end_pct": 25.0,
            "wear_rate_pct": 1.5,
            "current_compound": 17,
            "pit_loss_ms": 20000.0,
            "pit_loss_source": "circuit",
            "min_stint_laps": 3,
            "compound_rule": "compound_change_not_required",
            "model_version": "phase5_v2",
            "models": {"17": {"fresh_ms": 88000.0, "slope_ms": 40.0, "wear_rate_pct": 1.2}},
            "tyre_labels": {"17": "mediums"},
            "damage_unrepaired_ms": 0.0,
            "damage_repaired_ms": 0.0,
            "repair_ms": 0.0,
        }
        strategy = {
            "available": True,
            "plan": "lap 35 mediums",
            "target_lap": 35,
            "pit_window": {"first_lap": 30, "last_lap": 50},
            "recommended_tyre": "mediums",
            "total_laps": 71,
            "cost_basis": basis,
        }
        ctx = RaceContext(
            session_uid="race-a",
            live_lap=19,
            completed_lap=18,
            total_laps=71,
            decision_fresh=True,
            action="STAY_OUT",
            strategy=strategy,
        )
        turn = self._turn(
            telemetry,
            brief,
            player=None,
            context_provider=lambda *_args: ctx,
        )
        first = turn.ask_text("How's the car behind?")
        follow = turn.ask_text("Is he faster?")
        self.assertNotEqual(follow.text, "Say again?")
        self.assertEqual(turn.dialogue.last_referent, "car_behind")
        self.assertIn("faster", follow.text.lower())
        self.assertNotEqual(follow.text, first.text)
        proposal = turn.ask_text("What if we box on lap 19")
        self.assertEqual(turn.memory.turns[-1].route, "proposal")
        self.assertIn("Phase 5", proposal.text)
        self.assertIsNotNone(turn.memory.pending)
        confirmed = turn.ask_text("yes")
        self.assertEqual(len(turn.memory.confirmed), 1)
        self.assertFalse(turn.memory.confirmed[0].adopted_by_strategy)
        self.assertFalse(turn.memory.confirmed[0].public()["adopted_by_strategy"])
        self.assertIn("switching to the stop on lap 19", confirmed.text)
        self.assertEqual(json.dumps(brief, sort_keys=True), before)
        self.assertEqual(brief["action"], "STAY_OUT")
        self.assertNotIn("strategy_for", (ROOT / "telemetry/engineer_v2/turn.py").read_text(encoding="utf-8"))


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

    def test_v2_critical_marks_the_talkback_row_interrupted(self) -> None:
        from telemetry.live_message_feed import publish_live_message

        with tempfile.TemporaryDirectory() as tmp:
            feed = Path(tmp) / "messages.json"
            publish_live_message(
                lap_number=4,
                text="He's two seconds back.",
                kind="talkback",
                source="engineer_v2",
                event_id="evt_answer",
                speak=True,
                path=feed,
            )
            publish_live_message(
                lap_number=4,
                text="Safety car deployed. Stand by.",
                kind="track",
                source="automatic",
                event_id="evt_sc",
                speak=True,
                path=feed,
            )
            service = TalkbackService(load_config(), player=None)
            service.feed_path = feed
            service.engineer_v2_live = True
            service._v2_preempt_talkback()
            rows = {row["event_id"]: row for row in read_live_messages(feed)["messages"]}
            self.assertEqual(rows["evt_answer"]["playback"], "interrupted")
            self.assertFalse(rows["evt_answer"]["speak"])
            self.assertNotEqual(rows["evt_sc"].get("playback"), "interrupted")
            self.assertTrue(rows["evt_sc"].get("speak"))
        source = (ROOT / "telemetry/voice_talkback/service.py").read_text(encoding="utf-8")
        self.assertNotIn("_v2_session", source)
        with _Env(F1_ENGINEER_V2_TALK_TIMEOUT_S=None):
            self.assertEqual(TalkbackService(load_config(), player=None)._v2_talk_timeout_s(), 13.0)
        with _Env(F1_ENGINEER_V2_TALK_TIMEOUT_S="0"):
            self.assertEqual(TalkbackService(load_config(), player=None)._v2_talk_timeout_s(), 13.0)
        with _Env(F1_ENGINEER_V2_TALK_TIMEOUT_S="20"):
            self.assertEqual(TalkbackService(load_config(), player=None)._v2_talk_timeout_s(), 20.0)

    def test_v2_live_talkback_forwards_and_does_not_publish(self) -> None:
        posted: list[str] = []
        ptt: list[bool] = []

        class LocalPlayer:
            def __init__(self) -> None:
                self.calls: list[bytes] = []

            def play(self, wav: bytes, max_s: float | None = None) -> str:
                self.calls.append(wav)
                return "played"

            def stop(self) -> None:
                return None

        player = LocalPlayer()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            service = TalkbackService(
                load_config(),
                player=player,
                feed_reader=lambda: {"messages": []},
                recognizer=FakeRecognizer("How's the car behind?"),
            )
            service.engineer_v2_live = True
            service.feed_path = root / "feed.json"
            service.log_path = root / "events.jsonl"
            service.v2_talk_poster = lambda text: posted.append(text) or {
                "text": "from-api",
                "speak": True,
                "event_id": "evt_api",
                "voice": "elevenlabs",
            }
            service.v2_ptt_poster = ptt.append
            self.assertTrue(service.start())
            time.sleep(0.2)
            service.stop()
            self.assertEqual(read_live_messages(service.feed_path).get("messages") or [], [])
            result = service.ask_text("How's the car behind?")
            audio = service._v2_ask_pcm(_loud_pcm())
            service._v2_signal_ptt(True)
            service._v2_signal_ptt(False)
        self.assertEqual(player.calls, [])
        self.assertEqual(posted, ["How's the car behind?", "How's the car behind?"])
        self.assertEqual(result.get("text"), "from-api")
        self.assertFalse(result.get("speak"))
        self.assertFalse(audio.get("speak"))
        self.assertEqual(ptt, [True, False])
        self.assertNotIn("alloy", json.dumps(result).lower())


_ACK = {
    "text": "Copy.",
    "clips": [{"message": "PHASE9_ACK_001"}],
}

_SLOW_ACK_QUESTION = "If we box next lap what is the gap and tyre wear?"


class _SlowSynth:
    def __init__(self, player: FakePlayer, *, pause_s: float = 0.0, during=None) -> None:
        self.player = player
        self.pause_s = pause_s
        self.during = during
        self.calls = 0

    def __call__(self, text: str) -> bytes:
        self.calls += 1
        if self.during is not None:
            deadline = time.perf_counter() + 2.0
            while time.perf_counter() < deadline:
                if any(getattr(ticket, "kind", "") == "talkback_ack" for ticket in self.player.started):
                    break
                time.sleep(0.01)
            self.during()
        elif self.pause_s:
            time.sleep(self.pause_s)
        return b"fake-wav"


class HoldingAckTests(unittest.TestCase):
    def setUp(self) -> None:
        self._host = VoiceTests("test_priority_20_is_preempted_and_critical_plays_once")
        self._host.setUp()
        self.player = self._host.player
        self.feed = self._host.feed
        self.tmp = self._host.tmp

    def tearDown(self) -> None:
        self._host.tearDown()

    def _turn(self, *args, **kwargs):
        return self._host._turn(*args, **kwargs)

    def _voice_on(self) -> _Env:
        return self._host._voice_on()

    def _acks(self) -> list[Any]:
        return [ticket for ticket in self.player.started if getattr(ticket, "kind", "") == "talkback_ack"]

    def test_ack_plays_when_the_answer_audio_is_slow(self) -> None:
        telemetry, brief, _shadow = _frame(2)
        synth = _SlowSynth(self.player, pause_s=0.25)
        with self._voice_on(), _Env(F1_TALKBACK_ACK_S="0.05", F1_ENGINEER_V2_RULES_FAST="0"):
            turn = self._turn(telemetry, brief, answer_synth=synth, ack_clip=_ACK)
            answer = turn.ask_text(_SLOW_ACK_QUESTION)
        acks = self._acks()
        self.assertEqual(len(acks), 1)
        self.assertEqual(acks[0].text, "Copy.")
        self.assertEqual(acks[0].priority, PRIORITY_CONVERSATION)
        feed = read_live_messages(self.feed)
        row = next(item for item in feed["messages"] if item.get("event_id") == acks[0].event_id)
        self.assertEqual(row["kind"], "talkback_ack")
        self.assertEqual(row["priority"], 20)
        self.assertEqual(row["context"]["answer_event_id"], answer.event_id)
        self.assertEqual(synth.calls, 1)

    def test_ack_is_skipped_when_the_answer_is_fast(self) -> None:
        telemetry, brief, _shadow = _frame(2)
        synth = _SlowSynth(self.player, pause_s=0.01)
        with self._voice_on(), _Env(F1_TALKBACK_ACK_S="1.5"):
            turn = self._turn(telemetry, brief, answer_synth=synth, ack_clip=_ACK)
            turn.ask_text("How's the car behind?")
            time.sleep(0.05)
        self.assertEqual(self._acks(), [])
        self.assertTrue(any(getattr(ticket, "kind", "") != "talkback_ack" for ticket in self.player.started))

    def test_ack_is_not_repeated_for_the_same_turn(self) -> None:
        telemetry, brief, _shadow = _frame(2)
        holder: dict[str, LiveTurn] = {}

        def again() -> None:
            hold = holder["turn"]._hold
            hold._fire(hold._answer_id)

        synth = _SlowSynth(self.player, during=again)
        with self._voice_on(), _Env(F1_TALKBACK_ACK_S="0.05", F1_ENGINEER_V2_RULES_FAST="0"):
            turn = self._turn(telemetry, brief, answer_synth=synth, ack_clip=_ACK)
            holder["turn"] = turn
            turn.ask_text(_SLOW_ACK_QUESTION)
        self.assertEqual(len(self._acks()), 1)

    def test_critical_preempts_the_ack(self) -> None:
        telemetry, brief, _shadow = _frame(2)
        holder: dict[str, LiveTurn] = {}

        def cut() -> None:
            holder["turn"].orchestrator.submit(
                Utterance(
                    text="Box this lap. Safety car.",
                    priority=PRIORITY_CRITICAL,
                    audio=AUDIO_RECORDED,
                    topic="safety",
                )
            )

        synth = _SlowSynth(self.player, during=cut)
        with self._voice_on(), _Env(F1_TALKBACK_ACK_S="0.05", F1_ENGINEER_V2_RULES_FAST="0"):
            turn = self._turn(telemetry, brief, answer_synth=synth, ack_clip=_ACK)
            holder["turn"] = turn
            answer = turn.ask_text(_SLOW_ACK_QUESTION)
        acks = self._acks()
        self.assertEqual(len(acks), 1)
        self.assertIn(acks[0].event_id, self.player.stopped)
        feed = read_live_messages(self.feed)
        row = next(item for item in feed["messages"] if item.get("event_id") == acks[0].event_id)
        self.assertEqual(row["playback"], "interrupted")
        self.assertFalse(row["speak"])
        self.assertTrue(answer.text.strip())

    def test_answer_follows_the_ack(self) -> None:
        telemetry, brief, _shadow = _frame(2)
        synth = _SlowSynth(self.player, pause_s=0.25)
        with self._voice_on(), _Env(F1_TALKBACK_ACK_S="0.05", F1_ENGINEER_V2_RULES_FAST="0"):
            turn = self._turn(telemetry, brief, answer_synth=synth, ack_clip=_ACK)
            answer = turn.ask_text(_SLOW_ACK_QUESTION)
        kinds = [getattr(ticket, "kind", "") for ticket in self.player.started]
        self.assertEqual(kinds[0], "talkback_ack")
        self.assertIn("talkback", kinds[1:])
        answer_ticket = next(ticket for ticket in self.player.started if ticket.event_id == answer.event_id)
        self.assertEqual(answer_ticket.text, answer.text)
        self.assertGreater(
            self.player.started.index(answer_ticket),
            self.player.started.index(self._acks()[0]),
        )

    def test_missing_clip_skips_the_ack(self) -> None:
        from telemetry.phase9_radio import holding_ack_clip

        self.assertIsNone(holding_ack_clip(Path(self.tmp.name)))
        telemetry, brief, _shadow = _frame(2)
        synth = _SlowSynth(self.player, pause_s=0.2)
        with self._voice_on(), _Env(F1_TALKBACK_ACK_S="0.05"):
            turn = self._turn(telemetry, brief, answer_synth=synth, ack_clip=None)
            turn.ask_text("How's the car behind?")
        self.assertEqual(self._acks(), [])
        self.assertEqual(synth.calls, 1)

    def test_slow_model_plays_the_ack_then_the_model_line(self) -> None:
        telemetry, brief, _shadow = _frame(2)
        with self._voice_on(), _Env(
            F1_TALKBACK_ACK_S="0.05",
            F1_ENGINEER_V2_LLM_TIMEOUT_S="2",
            F1_TALKBACK_SYNTH_CAP_S="6",
            F1_ENGINEER_V2_RULES_FAST="0",
        ):
            turn = self._turn(telemetry, brief, llm=DelayedModel(0.25), ack_clip=_ACK)
            answer = turn.ask_text(_SLOW_ACK_QUESTION)
        kinds = [getattr(ticket, "kind", "") for ticket in self.player.started]
        self.assertEqual(kinds[0], "talkback_ack")
        self.assertIn("talkback", kinds[1:])
        self.assertTrue(answer.text.strip())
        self.assertNotIn("timeout", answer.fallback or "")
        self.assertEqual(brief["action"], "STAY_OUT")
        answer_ticket = next(ticket for ticket in self.player.started if ticket.event_id == answer.event_id)
        self.assertGreater(self.player.started.index(answer_ticket), 0)

    def test_an_earlier_ack_timer_cannot_fire_for_the_next_turn(self) -> None:
        published: list[str] = []

        class Recorder:
            def publish_holding_ack(self, answer_event_id, clip, facts=None, question=""):
                published.append(str(answer_event_id))
                return "evt_ack"

        hold = HoldingAck(Recorder(), lambda: _ACK)
        with _Env(F1_TALKBACK_ACK_S="0.2", F1_ENGINEER_V2_RULES_FAST="0"):
            hold.arm("turn-a", time.perf_counter(), None, _SLOW_ACK_QUESTION)
            time.sleep(0.05)
            hold.arm("turn-b", time.perf_counter(), None, _SLOW_ACK_QUESTION)
            hold._fire("turn-a")
            time.sleep(0.35)
        self.assertEqual(published, ["turn-b"])


if __name__ == "__main__":
    unittest.main()
