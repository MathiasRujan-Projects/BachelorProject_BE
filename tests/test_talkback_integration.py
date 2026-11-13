"""V2 talkback lifecycle with mocked speech. No network, no paid STT, LLM, or TTS.

Live microphone and speaker hardware are not exercised here. These tests
drive the backend path: audio bytes or text in, one grounded reply out.
"""
from __future__ import annotations

import asyncio
import json
import struct
import tempfile
import threading
import time
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from telemetry.live_message_feed import read_live_messages
from telemetry.radio_delivery import playback_priority
from telemetry.voice_talkback.arbiter import SilentPlayer, is_critical_message
from telemetry.voice_talkback.audio_bus import claim
from telemetry.voice_talkback.config import load_config
from telemetry.voice_talkback.context import RaceContext
from telemetry.voice_talkback.dispatch import answer_driver_request, talkback_delivery
from telemetry.voice_talkback.query import Answer, answer_text
from telemetry.voice_talkback.service import TalkbackService
from telemetry.voice_talkback.stt import Transcript
from telemetry.voice_talkback.understand import Understanding
from telemetry.voice_talkback.v2.contract import PIPELINE, TALKBACK_KIND, TALKBACK_PRIORITY, URGENT_RADIO_PRIORITY
from telemetry.voice_talkback.v2.orchestrator import ENTRY_POINT, guard_phase5_quote

QUESTION = "How are my tyres?"


def _ctx(**kwargs) -> RaceContext:
    base = dict(
        session_uid="race-1",
        live_lap=19,
        completed_lap=18,
        total_laps=71,
        decision_fresh=True,
        action="STAY_OUT",
        strategy={"available": True, "plan": "stay out", "total_laps": 71, "call": "STAY_OUT"},
    )
    base.update(kwargs)
    return RaceContext(**base)


def _pcm() -> bytes:
    return struct.pack("<h", 8000) * 9000


class _Recognizer:
    def __init__(self, text: str = QUESTION) -> None:
        self.text = text
        self.calls = 0

    def transcribe(self, pcm: bytes, sample_rate: int = 16000) -> Transcript:
        self.calls += 1
        return Transcript(self.text, 0.99, "mock-stt", 0.01, True, "")


class _Synth:
    def __init__(self) -> None:
        self.calls = 0

    def synthesize(self, spoken: Answer, style: str) -> bytes:
        self.calls += 1
        return b"RIFFmock"


class _Player:
    def __init__(self) -> None:
        self.calls: list[bytes] = []
        self.stops = 0

    def play(self, wav: bytes) -> str:
        self.calls.append(wav)
        return "played"

    def stop(self) -> None:
        self.stops += 1


class _LLM:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def __call__(self, text: str) -> Understanding:
        self.calls.append(text)
        return Understanding("GAP_AHEAD", source="llm")


def _snapshot() -> dict:
    return {
        "current": {
            "status": "provisional",
            "version": "phase10_prerace_v1",
            "session": {"session_uid": None, "track_id": 19},
            "recommended": {"stops": 2, "pit_laps": [22, 44], "compounds": ["MEDIUM", "HARD"]},
        }
    }


class PipelineContractTests(unittest.TestCase):
    def test_driver_speech_stages_are_ordered(self) -> None:
        self.assertEqual(
            PIPELINE,
            ("ptt", "stt", "understand", "dispatch", "orchestrator", "answer", "synth", "audio"),
        )

    def test_a_requested_reply_is_not_an_automatic_pit_call(self) -> None:
        urgent = playback_priority(
            {"kind": "lap_radio", "action": "BOX", "importance": 2, "source": "automatic", "text": "Box this lap."}
        )
        self.assertEqual(urgent, URGENT_RADIO_PRIORITY)
        delivery = talkback_delivery(
            source="wheel_ptt",
            turn_id="turn-7",
            text="Box at the end of lap 19.",
            session_uid="race-1",
            lap=18,
        )
        self.assertEqual(delivery["kind"], TALKBACK_KIND)
        self.assertEqual(delivery["source"], "wheel_ptt")
        self.assertEqual(delivery["priority"], TALKBACK_PRIORITY)
        self.assertLess(delivery["priority"], urgent)
        self.assertTrue(delivery["solicited"])
        self.assertEqual(delivery["event_id"], "talk_turn-7")
        self.assertTrue(str(delivery["radio_delivery_id"]).startswith("evt_"))
        self.assertNotIn("action", delivery)


class SafetyBoundaryTests(unittest.TestCase):
    def test_a_question_does_not_change_the_phase5_call(self) -> None:
        ctx = _ctx()
        before = json.dumps(ctx.strategy)
        spoken = answer_driver_request("Should I box?", ctx, version="v2")
        self.assertEqual(ctx.action, "STAY_OUT")
        self.assertEqual(json.dumps(ctx.strategy), before)
        self.assertEqual(spoken.text, "Stay out.")
        self.assertEqual(spoken.details["advisory"]["pit_authority"], "phase5")
        self.assertFalse(spoken.details["advisory"]["writes_state"])
        self.assertEqual(spoken.details["advisory"]["quoted_action"], "STAY_OUT")
        self.assertEqual(spoken.details["advisory"]["phase8"]["label"], "NOT_A_PIT_CALL")
        self.assertFalse(spoken.details["advisory"]["phase8"]["operational"])
        self.assertFalse(spoken.details["advisory"]["phase10"]["operational_promoted"])

    def test_an_invented_box_call_is_not_spoken(self) -> None:
        invented = Answer("Box at the end of lap 19.", "SHOULD_BOX", ["phase5"], "operational", [{"message": "PIT_002"}])
        guarded = guard_phase5_quote(invented, _ctx(action="STAY_OUT"))
        self.assertEqual(guarded.text, "No current pit call. I have not changed the plan.")
        self.assertIsNone(guarded.clip_plan)
        kept = guard_phase5_quote(
            Answer("Box at the end of lap 19.", "SHOULD_BOX", ["phase5"], "operational", [{"message": "PIT_002"}]),
            _ctx(action="BOX"),
        )
        self.assertTrue(kept.text.startswith("Box at the end of lap 19."))
        self.assertEqual(kept.clip_plan, [{"message": "PIT_002"}])

    def test_shadow_wording_stays_advisory(self) -> None:
        ctx = _ctx(
            shadow_state="ok",
            shadow_strategy={"recommendation": "undercut_opportunity", "candidates": []},
        )
        spoken = answer_driver_request("Can we undercut?", ctx, version="v2")
        self.assertIn("not a pit call", spoken.text.lower())
        self.assertNotIn("box", spoken.text.lower())
        self.assertEqual(ctx.action, "STAY_OUT")
        self.assertEqual(spoken.details["advisory"]["phase8"]["label"], "NOT_A_PIT_CALL")
        self.assertFalse(spoken.details["advisory"]["phase10"]["operational_promoted"])

    def test_owned_modules_do_not_call_the_decision_engine(self) -> None:
        root = Path(__file__).resolve().parents[1]
        names = [
            "telemetry/voice_talkback/v2/orchestrator.py",
            "telemetry/voice_talkback/v2/contract.py",
            "telemetry/voice_talkback/dispatch.py",
            "telemetry/voice_talkback/service.py",
            "telemetry/voice_talkback/query.py",
            "telemetry/voice_talkback/understand.py",
            "telemetry/voice_talkback/dialogue_state.py",
        ]
        banned = ("decision_engine", "process_completed_lap", "save_snapshot")
        for name in names:
            text = (root / name).read_text(encoding="utf-8")
            for token in banned:
                self.assertNotIn(token, text, name)


class MissingDataTests(unittest.TestCase):
    def test_no_live_session_is_explicit(self) -> None:
        with patch("telemetry.prerace_strategy.load_snapshot", return_value={}):
            spoken = answer_text("Should I box?", RaceContext())
        self.assertIn("I don't have a live session yet.", spoken.text)
        self.assertIn("No pre-race plan is on file.", spoken.text)
        self.assertIn("Not a pit call.", spoken.text)
        self.assertNotIn("Box", spoken.text)
        self.assertEqual(spoken.details["lifecycle"]["reason"], "missing_snapshot")
        self.assertFalse(spoken.details["lifecycle"]["operational_promoted"])
        radio = answer_text("Do you copy?", RaceContext())
        self.assertEqual(radio.text, "Copy. I'm here.")

    def test_pre_race_provisional_quotes_no_pit_call(self) -> None:
        ctx = RaceContext(
            lifecycle_phase="pre_race_provisional",
            lifecycle_provisional=True,
            provisional_track_id=19,
            provisional_track_name="Mexico",
        )
        fixture = _snapshot()
        with patch("telemetry.prerace_strategy.load_snapshot", return_value=fixture):
            with patch("telemetry.voice_talkback.v2.tools.load_snapshot", return_value=fixture):
                direct = answer_text("What's the pre-race plan?", ctx)
                routed = answer_driver_request("What's the pre-race plan?", ctx, version="v2")
        self.assertIn("Mexico", direct.text)
        self.assertIn("provisional", direct.text.lower())
        self.assertIn("not promoted", direct.text)
        self.assertIn("Not a pit call.", direct.text)
        self.assertNotIn("22", direct.text)
        self.assertNotIn("Box", direct.text)
        self.assertEqual(direct.details["lifecycle"]["identity"], "provisional")
        self.assertFalse(direct.details["lifecycle"]["operational_promoted"])
        self.assertEqual(routed.text, direct.text)
        self.assertEqual(routed.details["advisory"]["phase10"]["identity"], "provisional_track_match")
        self.assertFalse(routed.details["advisory"]["phase10"]["operational_promoted"])
        self.assertFalse(routed.details["advisory"]["phase10"]["bound_to_session"])
        self.assertEqual(routed.details["conversation"]["fallback_reason"], "pre_race_provisional")
        self.assertEqual(routed.details["conversation"]["entry_point"], ENTRY_POINT)

    def test_stale_shadow_is_not_a_pit_call(self) -> None:
        ctx = _ctx(shadow_state="stale", shadow_strategy={"recommendation": "undercut_opportunity", "candidates": []})
        spoken = answer_driver_request("Can we undercut?", ctx, version="v2")
        self.assertEqual(spoken.text, "Shadow evidence is stale. Not a pit call.")
        self.assertNotIn("box", spoken.text.lower())
        self.assertEqual(ctx.action, "STAY_OUT")
        self.assertEqual(spoken.details["conversation"]["fallback_reason"], "stale_shadow")
        self.assertEqual(spoken.details["advisory"]["phase8"]["state"], "stale")
        self.assertEqual(spoken.details["advisory"]["phase8"]["label"], "NOT_A_PIT_CALL")


class LifecycleTests(unittest.TestCase):
    def _service(self, ctx: RaceContext | None = None) -> tuple[TalkbackService, _Recognizer, _Synth, _Player, _LLM]:
        recognizer = _Recognizer()
        synth = _Synth()
        player = _Player()
        llm = _LLM()
        service = TalkbackService(
            load_config(),
            context_provider=lambda: ctx or _ctx(),
            recognizer=recognizer,
            synthesizer=synth,
            player=player,
        )
        service.version_reader = lambda: "v2"
        service.interpreter = llm
        service.config.wheel_button = 4
        if service.arbiter is not None:
            service.arbiter.bus_path = Path(tempfile.mkdtemp()) / "owner.json"
        return service, recognizer, synth, player, llm

    def test_mocked_stt_answers_once_through_v2(self) -> None:
        service, recognizer, synth, player, llm = self._service()
        with tempfile.TemporaryDirectory() as tmp:
            service.feed_path = Path(tmp) / "messages.json"
            service.publish_turns = True
            if service.arbiter is not None:
                service.arbiter.bus_path = Path(tmp) / "owner.json"
            first = service._answer_audio(_pcm())
            second = service._answer_audio(_pcm())
            feed = read_live_messages(service.feed_path)
        self.assertEqual(recognizer.calls, 1)
        self.assertEqual(synth.calls, 1)
        self.assertEqual(player.calls, [b"RIFFmock"])
        self.assertEqual(player.stops, 0)
        self.assertEqual(llm.calls, [])
        self.assertEqual(first["conversation_version"], "v2")
        self.assertEqual(first["input_source"], "wheel_ptt")
        self.assertEqual(first["entry_point"], ENTRY_POINT)
        self.assertEqual(first["playback"], "played")
        self.assertEqual(first["delivery"]["kind"], "talkback")
        self.assertEqual(first["delivery"]["source"], "wheel_ptt")
        self.assertEqual(first["delivery"]["priority"], TALKBACK_PRIORITY)
        self.assertTrue(first["delivery"]["solicited"])
        self.assertEqual(second["playback"], "duplicate")
        self.assertEqual(second["reason"], "duplicate_turn")
        self.assertEqual(len(feed["messages"]), 1)
        row = feed["messages"][0]
        self.assertEqual(row["kind"], "talkback")
        self.assertEqual(row["source"], "wheel_ptt")
        self.assertEqual(row["priority"], TALKBACK_PRIORITY)
        self.assertFalse(row["speak"])
        self.assertFalse(is_critical_message(row))
        self.assertEqual(row["turn_id"], first["turn_id"])
        self.assertEqual(row["event_id"], f"talk_{first['turn_id']}")
        self.assertNotEqual(row["kind"], "lap_radio")

    def test_the_same_turn_id_is_spoken_once(self) -> None:
        service, _recognizer, synth, player, _llm = self._service()
        with tempfile.TemporaryDirectory() as tmp:
            if service.arbiter is not None:
                service.arbiter.bus_path = Path(tmp) / "owner.json"
            self._same_turn(service, synth, player)

    def _same_turn(self, service: TalkbackService, synth: _Synth, player: _Player) -> None:
        results: list[dict] = []

        def ask() -> None:
            results.append(service.ask_text(QUESTION, turn_id="same-turn"))

        threads = [threading.Thread(target=ask) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(2)
        self.assertEqual(len(results), 2)
        self.assertEqual(synth.calls, 1)
        self.assertEqual(player.calls, [b"RIFFmock"])
        self.assertEqual(sorted(item["playback"] for item in results), ["duplicate", "played"])

    def test_an_unknown_phrase_uses_the_mock_interpreter_only(self) -> None:
        service, _recognizer, _synth, _player, llm = self._service()
        known = service.ask_text(QUESTION)
        unknown = service.ask_text("blurgh the thing")
        self.assertEqual(llm.calls, ["blurgh the thing"])
        self.assertEqual(known["intent"], "TYRE_STATUS")
        self.assertEqual(unknown["intent"], "GAP_AHEAD")
        self.assertEqual(unknown["understanding"]["source"], "llm")

    def test_priority_40_blocks_talkback_and_is_not_cut_off(self) -> None:
        player = _Player()
        synth = _Synth()
        service = TalkbackService(load_config(), context_provider=_ctx, synthesizer=synth, player=player)
        service.version_reader = lambda: "v2"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "owner.json"
            if service.arbiter is not None:
                service.arbiter.bus_path = path
            claim("browser", URGENT_RADIO_PRIORITY, 30, path=path)
            result = service.ask_text(QUESTION)
            self.assertTrue(service._speakers_blocked())
            service._session = "other-race"
            service._note_session("race-1")
        self.assertEqual(result["playback"], "deferred")
        self.assertEqual(synth.calls, 0)
        self.assertEqual(player.calls, [])
        self.assertEqual(player.stops, 0)

    def test_a_box_call_without_importance_5_still_preempts(self) -> None:
        feed = {"messages": []}
        player = _Player()
        service = TalkbackService(load_config(), context_provider=_ctx, player=player, feed_reader=lambda: feed)
        service.version_reader = lambda: "v2"
        self.assertTrue(service.start())
        before = service.gate.read()
        feed["messages"] = [
            {
                "event_id": "box-low",
                "emitted_utc": "t-box",
                "speak": True,
                "kind": "lap_radio",
                "action": "BOX",
                "importance": 2,
                "source": "automatic",
                "text": "Box this lap.",
            }
        ]
        deadline = time.time() + 2
        while time.time() < deadline and service.gate.read() == before:
            time.sleep(0.05)
        box_generation = service.gate.read()
        feed["messages"].append(
            {
                "event_id": "sc-1",
                "emitted_utc": "t-sc",
                "speak": True,
                "kind": "lap_radio",
                "importance": 2,
                "source": "automatic",
                "text": "Safety car.",
                "context": {"radio_code": "track:sc_deployed"},
            }
        )
        deadline = time.time() + 2
        while time.time() < deadline and service.gate.read() == box_generation:
            time.sleep(0.05)
        sc_generation = service.gate.read()
        feed["messages"].append(
            {
                "event_id": "talk-1",
                "emitted_utc": "t-talk",
                "speak": True,
                "kind": "talkback",
                "importance": 5,
                "source": "typed",
                "text": "Tyres look stable.",
            }
        )
        time.sleep(0.4)
        after_talkback = service.gate.read()
        service.stop()
        self.assertNotEqual(box_generation, before)
        self.assertNotEqual(sc_generation, box_generation)
        self.assertEqual(after_talkback, sc_generation)
        self.assertFalse(is_critical_message(feed["messages"][0]))
        self.assertGreaterEqual(playback_priority(feed["messages"][0]), URGENT_RADIO_PRIORITY)
        self.assertGreaterEqual(playback_priority(feed["messages"][1]), URGENT_RADIO_PRIORITY)

    def test_a_stale_reply_is_dropped(self) -> None:
        player = _Player()

        class _Bump:
            def synthesize(self, _spoken, _style) -> bytes:
                service.gate.bump()
                return b"RIFFmock"

        service = TalkbackService(load_config(), context_provider=_ctx, synthesizer=_Bump(), player=player)
        service.version_reader = lambda: "v2"
        result = service.ask_text(QUESTION)
        self.assertEqual(result["playback"], "stale")
        self.assertEqual(player.calls, [])


class OfflineAskLifecycleTests(unittest.TestCase):
    """The API fallback and the voice process read one lifecycle."""

    def setUp(self) -> None:
        from telemetry.session_lifecycle import reset_lifecycle
        from telemetry.state import DEFAULT_TELEMETRY

        reset_lifecycle()
        import main

        self.main = main
        self._saved_telemetry = deepcopy(main.telemetry_state._latest)
        main.telemetry_state._latest = deepcopy(DEFAULT_TELEMETRY)

    def tearDown(self) -> None:
        from telemetry.session_lifecycle import reset_lifecycle

        reset_lifecycle()
        self.main.telemetry_state._latest = self._saved_telemetry

    def _voice_context(self, latest: dict, brief: dict):
        service = TalkbackService(load_config())
        with (
            patch("telemetry.voice_talkback.service._get_json", return_value=latest),
            patch("telemetry.race_brief.read_brief", return_value=brief),
            patch("telemetry.voice_talkback.service.load_shadow_row", return_value=("missing", None)),
        ):
            return service._live_context()

    def _fallback(self, text: str, brief: dict) -> tuple[object, dict]:
        from telemetry.voice_talkback.dispatch import complete_offline_turn

        captured: dict = {}

        def spy(question, ctx, previous=None):
            captured["ctx"] = ctx
            return complete_offline_turn(question, ctx, previous=previous)

        with (
            patch("telemetry.voice_talkback.client.talkback_request", return_value=(503, {})),
            patch.object(self.main, "append_note", return_value=brief),
            patch.object(self.main, "publish_live_message"),
            patch.object(self.main, "read_live_messages", return_value={"messages": []}),
            patch("telemetry.voice_talkback.dialogue_state.load_dialogue", return_value=None),
            patch("telemetry.voice_talkback.dialogue_state.save_dialogue"),
            patch("telemetry.voice_talkback.turn_log.append_turn"),
            patch("telemetry.voice_talkback.dispatch.complete_offline_turn", side_effect=spy),
        ):
            result = asyncio.run(self.main.api_race_engineer_ask({"text": text}))
        self.assertIn("ctx", captured)
        return captured["ctx"], result

    def _same_phase(self, text: str, expected: str) -> None:
        from telemetry.voice_talkback.dispatch import answer_driver_request

        brief = {"lap": 4}
        latest = self.main.telemetry_state.get_latest()
        self.assertEqual(latest["session_lifecycle"]["phase"], expected)
        self.assertFalse(latest["session_lifecycle"]["operational_promoted"])
        voice = self._voice_context(latest, brief)
        fallback, result = self._fallback(text, brief)
        self.assertEqual(fallback.lifecycle_phase, voice.lifecycle_phase)
        self.assertEqual(fallback.lifecycle_phase, expected)
        self.assertEqual(fallback.lifecycle_provisional, voice.lifecycle_provisional)
        self.assertEqual(fallback.provisional_track_id, voice.provisional_track_id)
        self.assertEqual(fallback.provisional_track_name, voice.provisional_track_name)
        self.assertEqual(fallback.bound_to_session, voice.bound_to_session)
        self.assertEqual(fallback.bound_session_uid, voice.bound_session_uid)
        self.assertEqual(fallback.bound_track_id, voice.bound_track_id)
        spoken = answer_driver_request(text, voice, source="typed")
        self.assertEqual(result["engineer"], spoken.text)

    def test_offline_ask_reports_the_provisional_phase(self) -> None:
        from telemetry.session_lifecycle import select_provisional_circuit

        chosen = select_provisional_circuit(19, source="manual", track_name="Mexico")
        self.assertTrue(chosen["ok"])
        self._same_phase("What's the pre-race plan?", "pre_race_provisional")

    def test_offline_ask_reports_the_live_confirmed_phase(self) -> None:
        from telemetry.parser import PACKET_ID_SESSION
        from telemetry.session_lifecycle import select_provisional_circuit

        select_provisional_circuit(19, source="manual", track_name="Mexico")
        self.main.telemetry_state.update(
            {
                "packet_id": PACKET_ID_SESSION,
                "session_uid": 42,
                "session": {"track_id": 19, "track_name": "Mexico", "session_type": 15},
                "session_data": {"track_id": 19, "session_type": 15},
            }
        )
        self._same_phase("Should I box?", "live_confirmed")


if __name__ == "__main__":
    unittest.main()
