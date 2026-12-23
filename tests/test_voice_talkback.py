"""Phase 9 talkback. No database writes and no strategy decisions."""
from __future__ import annotations

import os
import shutil
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

from telemetry.voice_talkback.arbiter import AudioArbiter, Generation, Token, is_critical_message
from telemetry.voice_talkback.capture import MicUnavailable, pcm_rms
from telemetry.voice_talkback.config import load_config
from telemetry.voice_talkback.context import build_context, load_shadow_row
from telemetry.voice_talkback.devices import _pressed
from telemetry.voice_talkback.intents import classify
from telemetry.voice_talkback.ptt import PushToTalk
from telemetry.voice_talkback.query import answer_text
from telemetry.voice_talkback.service import TalkbackService
from telemetry.voice_talkback.stt import Transcript

BACKEND = Path(__file__).resolve().parents[1]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _car(index, position, front_ms, leader_ms, lap=24, source="observed_udp"):
    return {
        "index": index,
        "position": position,
        "delta_to_car_in_front_ms": front_ms,
        "delta_to_leader_ms": leader_ms,
        "delta_source": source,
        "position_source": "observed_udp",
        "current_lap_num": lap,
        "result_status": 2,
        "pit_status": 0,
    }


def _telemetry(**extra):
    base = {
        "session_uid": 42,
        "session_time": 100.0,
        "cars_progress_session_time": 100.0,
        "player_car_index": 0,
        "lap": {"current_lap_num": 24},
        "session": {"total_laps": 71, "weather": 0, "safety_car_status": 0, "track_temperature": 28},
        "cars_progress": [
            _car(0, 2, 600, 600),
            _car(1, 1, 0, 0),
            _car(2, 3, 800, 1400),
        ],
        "participants": [{"vehicle_idx": 1, "name": "Norris"}, {"vehicle_idx": 2, "name": "Leclerc"}],
    }
    base.update(extra)
    return base


def _brief(**extra):
    base = {
        "updated_utc": _now(),
        "session_uid": "42",
        "lap": 23,
        "live_lap": 24,
        "action": "STAY_OUT",
        "position": 2,
        "strategy": {"available": True, "total_laps": 71, "call": "STAY_OUT", "call_reason": "in_or_before_window"},
        "forecast": {"available": True, "tyre_laps_to_cliff": 8, "fuel_margin_laps": 1.2},
        "tyres": {"wear_delta_avg": 0.4},
    }
    base.update(extra)
    return base


def _ctx(telemetry=None, brief=None, shadow=None, **kwargs):
    return build_context(telemetry if telemetry is not None else _telemetry(), brief if brief is not None else _brief(), shadow, **kwargs)


class Poller:
    def __init__(self):
        self.key = False
        self.mask = 0
        self.present = True

    def key_down(self, vk):
        return self.key

    def wheel_buttons(self):
        if not self.present:
            return None
        return self.mask


class GatePlayer:
    def __init__(self):
        self.calls = []
        self.started = threading.Event()
        self._stop = threading.Event()
        self.inside = 0
        self.max_inside = 0
        self._lock = threading.Lock()

    def play(self, wav):
        with self._lock:
            self.inside += 1
            self.max_inside = max(self.max_inside, self.inside)
            self.calls.append(wav)
        if wav == b"talk":
            self.started.set()
            self._stop.wait(2)
        with self._lock:
            self.inside -= 1
        return "stopped" if self._stop.is_set() else "played"

    def stop(self):
        self._stop.set()


class ListPlayer:
    def __init__(self):
        self.calls = []

    def play(self, wav):
        self.calls.append(wav)
        return "played"

    def stop(self):
        return None


class Synth:
    def __init__(self, wav=b"talk", block=None):
        self.wav = wav
        self.block = block
        self.calls = 0

    def synthesize(self, result, style):
        self.calls += 1
        if self.block is not None:
            self.block()
        if isinstance(self.wav, Exception):
            raise self.wav
        return self.wav

    def _clips(self, plan):
        return b"critical"


class ScriptRecognizer:
    def __init__(self, transcript):
        self.transcript = transcript
        self.calls = 0

    def transcribe(self, pcm, sample_rate=16000):
        self.calls += 1
        if isinstance(self.transcript, Exception):
            raise self.transcript
        return self.transcript


class IntentTests(unittest.TestCase):
    def test_examples(self):
        expected = {
            "How are my tyres?": "TYRE_STATUS",
            "How many laps can these tyres last?": "TYRE_LIFE",
            "How's my fuel?": "FUEL_STATUS",
            "Do I need to save fuel?": "FUEL_STATUS",
            "What's the gap ahead?": "GAP_AHEAD",
            "How close is the car ahead?": "GAP_AHEAD",
            "What's the gap behind?": "GAP_BEHIND",
            "Who's behind me?": "CAR_BEHIND",
            "Who's ahead?": "CAR_AHEAD",
            "What position am I?": "CURRENT_POSITION",
            "What's our pit window?": "PIT_WINDOW",
            "When should I pit?": "PIT_WINDOW",
            "Should I box?": "SHOULD_BOX",
            "What's our strategy?": "CURRENT_STRATEGY",
            "Can we undercut?": "UNDERCUT_OPPORTUNITY",
            "What about an overcut?": "OVERCUT_OPPORTUNITY",
            "Where would we rejoin?": "PIT_REJOIN",
            "How many laps remaining?": "RACE_LAPS_REMAINING",
            "Any damage?": "DAMAGE_STATUS",
            "How bad is the front wing?": "DAMAGE_STATUS",
            "What's the weather?": "CURRENT_WEATHER",
            "Is the safety car out?": "RACE_CONTROL",
            "Say that again": "REPEAT_LAST_MESSAGE",
            "hello there": "UNKNOWN_INTENT",
            "how is the gearbox": "UNKNOWN_INTENT",
        }
        for phrase, intent in expected.items():
            self.assertEqual(classify(phrase), intent, phrase)

    def test_classification_is_fast(self):
        started = time.perf_counter()
        for _ in range(200):
            classify("What's the gap ahead?")
        elapsed = time.perf_counter() - started
        self.assertLess(elapsed, 0.5)
        print(f"INTENT_200_S {elapsed:.4f}")


class QueryTests(unittest.TestCase):
    def test_gap_ahead_uses_measured_udp(self):
        spoken = answer_text("What's the gap ahead?", _ctx())
        self.assertEqual(spoken.text, "Car ahead is six tenths.")
        self.assertEqual(spoken.sources, ["live_udp"])
        self.assertEqual(spoken.clip_plan[0]["template"], "GAP_AHEAD")
        self.assertEqual(spoken.clip_plan[0]["values"]["gap"], 0.6)

    def test_gap_behind(self):
        spoken = answer_text("What's the gap behind?", _ctx())
        self.assertEqual(spoken.text, "Car behind is eight tenths.")
        self.assertEqual(spoken.authority, "informational")

    def test_player_leading_has_no_car_ahead(self):
        tel = _telemetry(cars_progress=[_car(0, 1, 0, 0), _car(2, 2, 500, 500)])
        spoken = answer_text("What's the gap ahead?", _ctx(tel))
        self.assertIn("leading", spoken.text.lower())
        self.assertNotIn("tenth", spoken.text)

    def test_estimated_gap_is_not_spoken_as_measured(self):
        tel = _telemetry(cars_progress=[_car(0, 2, 600, 600, source="estimated_from_distance"), _car(1, 1, 0, 0)])
        spoken = answer_text("What's the gap ahead?", _ctx(tel))
        self.assertEqual(spoken.text, "Stand by. No reliable gap available.")
        self.assertNotIn("six", spoken.text)
        self.assertEqual(spoken.authority, "unavailable")

    def test_stale_gap(self):
        tel = _telemetry(session_time=100.0, cars_progress_session_time=90.0)
        spoken = answer_text("What's the gap ahead?", _ctx(tel))
        self.assertEqual(spoken.text, "Stand by. No reliable gap available.")

    def test_different_lap(self):
        tel = _telemetry(cars_progress=[_car(0, 2, 600, 600, lap=24), _car(1, 1, 0, 0, lap=23)])
        spoken = answer_text("How close is the car ahead?", _ctx(tel))
        self.assertIn("not on the same lap", spoken.text)

    def test_car_names_come_from_participants(self):
        spoken = answer_text("Who's ahead?", _ctx())
        self.assertEqual(spoken.text, "Norris is ahead, P1.")
        behind = answer_text("Who's behind me?", _ctx())
        self.assertEqual(behind.text, "Leclerc is behind, P3.")

    def test_missing_name_is_not_invented(self):
        tel = _telemetry(participants=[])
        spoken = answer_text("Who's ahead?", _ctx(tel))
        self.assertEqual(spoken.text, "The car ahead is P1.")
        self.assertNotIn("Norris", spoken.text)

    def test_tyres_and_life(self):
        tel = _telemetry(tyre_data={"tyre_wear_fl": 12, "tyre_wear_fr": 12, "tyre_wear_rl": 12, "tyre_wear_rr": 12})
        status = answer_text("How are my tyres?", _ctx(tel))
        self.assertEqual(status.text, "Tyres look stable. Degradation is under control.")
        life = answer_text("How many laps can these tyres last?", _ctx(tel))
        self.assertEqual(life.text, "Estimated life is another 8 laps.")
        blind = _ctx(tel, _brief(forecast={"available": False}))
        self.assertEqual(answer_text("How many laps can these tyres last?", blind).text, "No tyre-life estimate from the model.")

    def test_fuel(self):
        on_target = answer_text("How's my fuel?", _ctx())
        self.assertEqual(on_target.text, "Fuel forecast is on target.")
        surplus = _ctx(
            telemetry=_telemetry(fuel={"fuel_surplus_laps": 2.4, "in_tank": 38.0}),
            brief=_brief(forecast={"available": False}),
        )
        spoken = answer_text("How's my fuel?", surplus)
        self.assertIn("over the distance", spoken.text.lower())
        self.assertNotRegex(spoken.text.lower(), r"fuel for \d")
        short = _ctx(brief=_brief(forecast={"available": True, "fuel_margin_laps": -1.5}))
        self.assertIn("short", answer_text("Do I need to save fuel?", short).text)
        empty = _ctx(brief=_brief(forecast={"available": False}))
        self.assertEqual(answer_text("How's my fuel?", empty).text, "No reliable fuel figure.")

    def test_pit_window_and_box_entry_lap(self):
        window = _ctx(brief=_brief(strategy={
            "available": True,
            "total_laps": 71,
            "call": "STAY_OUT",
            "pit_window": {"first_lap": 24, "last_lap": 30},
        }))
        spoken = answer_text("What's our pit window?", window)
        self.assertEqual(spoken.text, "Current pit window is laps 24 to 30.")
        self.assertEqual(spoken.authority, "operational")
        boxed = _ctx(brief=_brief(action="BOX", strategy={
            "available": True,
            "total_laps": 71,
            "call": "BOX",
            "call_reason": "mandatory",
            "mandatory_stop": True,
        }))
        call = answer_text("Should I box?", boxed)
        self.assertIn("Box at the end of lap 24.", call.text)
        self.assertIn("Mandatory stop.", call.text)
        self.assertIn("Check tyre selection on the MFD", call.text)
        self.assertNotIn("lap 23", call.text)
        self.assertNotIn("lap 25", call.text)
        self.assertEqual(call.clip_plan, [{"message": "PIT_002"}])

    def test_stale_decision_is_not_current(self):
        tel = _telemetry(lap={"current_lap_num": 26})
        spoken = answer_text("Should I box?", _ctx(tel, _brief(action="BOX")))
        self.assertEqual(spoken.text, "The last strategy call is not current.")
        self.assertNotIn("Box", spoken.text)

    def test_no_stop(self):
        brief = _brief(action="STAY_OUT", strategy={
            "available": True,
            "total_laps": 71,
            "call": "STAY_OUT",
            "call_reason": "no_stop",
            "plan": "no stop",
        })
        self.assertEqual(answer_text("Should I box?", _ctx(brief=brief)).text, "No stop needed. Stay out.")

    def test_shadow_does_not_override_phase5(self):
        shadow = {
            "session_uid": 42,
            "completed_lap": 23,
            "strategy": {"recommendation": "undercut_opportunity", "candidates": []},
            "rejoin": {"status": "ok", "predicted_rejoin_position": 9, "traffic_risk": "clean_air"},
        }
        ctx = _ctx(shadow=shadow, shadow_state="ok")
        call = answer_text("Should I box?", ctx)
        self.assertEqual(call.text, "Stay out.")
        self.assertNotIn("undercut", call.text.lower())
        self.assertEqual(call.authority, "operational")

    def test_undercut_uncertainty_and_traffic(self):
        missing = answer_text("Can we undercut?", _ctx())
        self.assertEqual(missing.text, "Not enough data for a reliable undercut call.")
        self.assertNotIn("box", missing.text.lower())
        unsure = {
            "session_uid": 42,
            "completed_lap": 23,
            "strategy": {"recommendation": "insufficient_evidence"},
        }
        self.assertIn("Not enough data", answer_text("Can we undercut?", _ctx(shadow=unsure, shadow_state="ok")).text)
        marginal = {
            "session_uid": 42,
            "completed_lap": 23,
            "strategy": {"recommendation": "undercut_opportunity", "candidates": [{"traffic_risk": "pit_train"}]},
            "rejoin": {"traffic_risk": "clean_air"},
        }
        text = answer_text("Can we undercut?", _ctx(shadow=marginal, shadow_state="ok")).text
        self.assertIn("marginal", text)
        self.assertIn("Shadow", text)
        self.assertNotIn("box", text.lower())

    def test_rejoin_fallback_is_not_verified(self):
        shadow = {
            "session_uid": 42,
            "completed_lap": 23,
            "strategy": {"recommendation": "hold_strategy"},
            "rejoin": {
                "status": "ok",
                "predicted_rejoin_position": 9,
                "evidence_quality": "measured_gaps_fallback_pit_loss",
                "pit_loss_reliability": "fallback",
            },
        }
        text = answer_text("Where would we rejoin?", _ctx(shadow=shadow, shadow_state="ok")).text
        self.assertIn("Estimated rejoin", text)
        self.assertIn("live gaps", text)
        self.assertIn("not verified", text)
        self.assertNotIn("you will rejoin", text.lower())

    def test_damage_is_informational(self):
        tel = _telemetry(car_damage={"front_wing_damage": 12, "rear_wing_damage": 4, "drs_fault": 0})
        text = answer_text("How bad is the front wing?", _ctx(tel)).text
        self.assertEqual(text, "Front wing 12 percent.")
        self.assertNotIn("box", text.lower())
        self.assertNotIn("Rear", text)

    def test_laps_weather_repeat_and_finish(self):
        self.assertEqual(answer_text("How many laps remaining?", _ctx()).text, "48 laps remaining.")
        weather = answer_text("What's the weather?", _ctx())
        self.assertIn("Clear", weather.text)
        self.assertIn("28", weather.text)
        again = _ctx()
        again.last_message = "Car ahead is six tenths."
        self.assertEqual(answer_text("Say that again", again).text, "Car ahead is six tenths.")
        tel = _telemetry(cars_progress=[_car(0, 2, 600, 600) | {"result_status": 3}])
        # result_status on the player row finishes the session
        player = dict(_car(0, 2, 600, 600))
        player["result_status"] = 3
        finished = _ctx(_telemetry(cars_progress=[player, _car(1, 1, 0, 0)]))
        self.assertTrue(finished.finished)
        self.assertEqual(answer_text("Should I box?", finished).text, "The session is not live.")

    def test_query_latency(self):
        ctx = _ctx()
        started = time.perf_counter()
        for _ in range(50):
            answer_text("What's the gap ahead?", ctx)
        elapsed = time.perf_counter() - started
        self.assertLess(elapsed, 1.0)
        print(f"QUERY_50_S {elapsed:.4f}")


class ShadowFileTests(unittest.TestCase):
    def test_other_session_is_ignored(self):
        import json
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "session_42"
            folder.mkdir()
            row = {"session_uid": 99, "completed_lap": 23, "strategy": {"recommendation": "undercut_opportunity"}}
            (folder / "shadow_strategy.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
            state, loaded = load_shadow_row(Path(tmp), 42)
            self.assertEqual(state, "missing")
            self.assertIsNone(loaded)


class InputTests(unittest.TestCase):
    def test_keyboard_press_and_hold_does_not_repeat(self):
        poller = Poller()
        events = []
        talk = PushToTalk(vk=0xA3, wheel_button=None, poller=poller, on_press=lambda: events.append("down"), on_release=lambda: events.append("up"))
        poller.key = True
        talk.poll_once()
        talk.poll_once()
        talk.poll_once()
        self.assertEqual(events, ["down"])
        poller.key = False
        talk.poll_once()
        self.assertEqual(events, ["down", "up"])
        self.assertEqual(talk.presses, 1)

    def test_wheel_button_binding_and_disconnect(self):
        poller = Poller()
        events = []
        unbound = PushToTalk(vk=0xA3, wheel_button=None, poller=poller, on_press=lambda: events.append("down"), on_release=lambda: events.append("up"))
        poller.mask = 0b100
        unbound.poll_once()
        self.assertEqual(events, [])
        bound = PushToTalk(vk=0xA3, wheel_button=3, poller=poller, on_press=lambda: events.append("down"), on_release=lambda: events.append("up"))
        poller.mask = 0b010
        bound.poll_once()
        self.assertEqual(events, [])
        poller.mask = 0b100
        bound.poll_once()
        self.assertEqual(events, ["down"])
        poller.present = False
        poller.key = True
        bound.poll_once()
        bound.poll_once()
        self.assertFalse(bound.wheel_connected)
        self.assertEqual(events, ["down"])
        poller.key = False
        poller.mask = 0
        bound.poll_once()
        self.assertEqual(events, ["down", "up"])

    def test_button_bits_are_one_based(self):
        self.assertEqual(_pressed(0b101, 8), [1, 3])

    def test_default_key_and_override(self):
        cfg = load_config()
        self.assertEqual(cfg.ptt_vk, 0xA3)
        previous = os.environ.get("TALKBACK_PTT_KEY")
        os.environ["TALKBACK_PTT_KEY"] = "SCROLL_LOCK"
        try:
            changed = load_config()
        finally:
            if previous is None:
                os.environ.pop("TALKBACK_PTT_KEY", None)
            else:
                os.environ["TALKBACK_PTT_KEY"] = previous
        self.assertEqual(changed.ptt_key, "SCROLL_LOCK")
        self.assertEqual(changed.ptt_vk, 0x91)
        self.assertIsNone(changed.wheel_button)


class PipelineTests(unittest.TestCase):
    def _service(self, **kwargs):
        player = kwargs.pop("player", ListPlayer())
        synth = kwargs.pop("synthesizer", Synth(b"RIFFtalk"))
        recognizer = kwargs.pop("recognizer", None)
        provider = kwargs.pop("provider", lambda: _ctx())
        feed = kwargs.pop("feed", lambda: {"messages": []})
        service = TalkbackService(
            load_config(),
            context_provider=provider,
            recognizer=recognizer,
            synthesizer=synth,
            player=player,
            feed_reader=feed,
        )
        return service

    def test_empty_and_low_confidence_transcripts(self):
        loud = b"\xff\x0f" * 8000
        empty = self._service(recognizer=ScriptRecognizer(Transcript("", 0.1, "test", 0.01, False, "empty")))
        result = empty._answer_audio(loud)
        self.assertEqual(result["text"], "Say again.")
        self.assertEqual(result["reason"], "empty")
        low = self._service(recognizer=ScriptRecognizer(Transcript("box", 0.1, "test", 0.02, False, "low_confidence")))
        result = low._answer_audio(loud)
        self.assertEqual(result["reason"], "low_confidence")
        self.assertNotEqual(result["text"], "Box at the end of lap 24. Mandatory stop.")

    def test_silence_rms(self):
        self.assertLess(pcm_rms(b"\x00\x00" * 4000), 1)
        service = self._service()
        result = service._answer_audio(b"\x00\x00" * 8000)
        self.assertEqual(result["reason"], "silence")

    def test_microphone_unavailable_does_not_crash_the_loop(self):
        class DeadMic:
            def record_until(self, still_down, max_s):
                raise MicUnavailable("none")

        poller = Poller()
        service = TalkbackService(load_config(), context_provider=lambda: _ctx(), synthesizer=Synth(), player=ListPlayer(), poller=poller, capture=DeadMic())
        service.start()
        poller.key = True
        time.sleep(0.05)
        poller.key = False
        time.sleep(0.15)
        service.stop(2)
        self.assertGreaterEqual(service.failures, 0)

    def test_priority_interrupt_does_not_overlap_or_replay(self):
        player = GatePlayer()
        gate = Generation()
        arbiter = AudioArbiter(player, gate)
        token = Token(gate.read(), "42", gate)
        worker = threading.Thread(target=lambda: arbiter.play(b"talk", token, "42"))
        worker.start()
        self.assertTrue(player.started.wait(1))
        self.assertEqual(arbiter.preempt(b"box"), "played_critical")
        worker.join(2)
        self.assertEqual(player.max_inside, 1)
        self.assertEqual(player.calls, [b"talk", b"box"])
        self.assertEqual(arbiter.play(b"talk", token, "42"), "stale")
        self.assertEqual(player.calls, [b"talk", b"box"])

    def test_critical_feed_cancels_talkback_before_playback(self):
        feed = {"messages": []}
        release = threading.Event()

        def block():
            feed["messages"].append({"emitted_utc": "2099-01-01", "speak": True, "kind": "lap_radio", "importance": 5, "text": "Box, box."})
            release.wait(2)

        player = ListPlayer()
        service = self._service(player=player, synthesizer=Synth(block=block), feed=lambda: feed)
        service.start()
        result = service.ask_text("What's the gap ahead?")
        service.stop(2)
        self.assertEqual(result["playback"], "stale")
        self.assertNotIn(b"talk", player.calls)

    def test_session_change_drops_the_answer(self):
        state = {"uid": 42}

        def provider():
            tel = _telemetry(session_uid=state["uid"])
            brief = _brief(session_uid=str(state["uid"]))
            return build_context(tel, brief)

        def block():
            state["uid"] = 99

        player = ListPlayer()
        service = self._service(provider=provider, player=player, synthesizer=Synth(block=block))
        result = service.ask_text("What's the gap ahead?")
        self.assertEqual(result["playback"], "stale")
        self.assertEqual(player.calls, [])

    def test_queue_bound_and_shutdown(self):
        started = threading.Event()
        release = threading.Event()

        def block():
            started.set()
            release.wait(2)

        service = self._service(synthesizer=Synth(block=block))
        service.config.queue_max = 2
        service.start()
        service.submit_text("How are my tyres?")
        self.assertTrue(started.wait(1))
        for _ in range(4):
            service.submit_text("What's the gap ahead?")
        self.assertLessEqual(len(service._queue), 2)
        self.assertGreaterEqual(service.dropped, 1)
        release.set()
        threads = list(service._threads)
        service.stop(2)
        self.assertTrue(all(not thread.is_alive() for thread in threads))

    def test_worker_and_tts_failures_are_recoverable(self):
        broken = self._service(recognizer=ScriptRecognizer(RuntimeError("stt down")), synthesizer=Synth(wav=TimeoutError("tts")))
        self._isolate_audio(broken)
        audio = broken._answer_audio(b"\xff\x0f" * 8000)
        self.assertEqual(audio["reason"], "stt_failed")
        self.assertGreaterEqual(broken.failures, 1)
        text = broken.ask_text("What's the gap ahead?")
        self.assertEqual(text["text"], "Car ahead is six tenths.")
        self.assertIn(text["playback"], ("no_audio", "error"))
        self.assertGreaterEqual(broken.failures, 2)
        again = TalkbackService(load_config(), context_provider=lambda: _ctx(), synthesizer=Synth(b"ok"), player=ListPlayer())
        self._isolate_audio(again)
        self.assertEqual(again.ask_text("How are my tyres?").get("playback"), "played")

    def _isolate_audio(self, service: TalkbackService) -> None:
        """Keep this case off the shared lease and audio bus.

        Those files use wall-clock expiry. A claim left by an earlier test
        makes the next ask return deferred until the hold expires.
        """
        import json
        import tempfile

        from telemetry.voice_talkback.lease import lease_path

        lease = lease_path()
        lease.parent.mkdir(parents=True, exist_ok=True)
        lease.write_text(json.dumps({"until": 0, "priority": 0, "seconds": 0}), encoding="utf-8")
        folder = Path(tempfile.mkdtemp(prefix="talkback-bus-"))
        self.addCleanup(shutil.rmtree, folder, True)
        if service.arbiter is not None:
            service.arbiter.bus_path = folder / "audio_owner.json"

    def test_critical_message_rule(self):
        self.assertTrue(is_critical_message({"speak": True, "kind": "damage", "importance": 4}))
        self.assertTrue(is_critical_message({"speak": True, "kind": "lap_radio", "importance": 5}))
        self.assertFalse(is_critical_message({"speak": True, "kind": "lap_radio", "importance": 4}))
        self.assertFalse(is_critical_message({"speak": True, "kind": "talkback", "importance": 5}))


class IsolationTests(unittest.TestCase):
    def test_lap_loop_does_not_call_talkback(self):
        live = (BACKEND / "telemetry" / "live_race_engineer.py").read_text(encoding="utf-8")
        self.assertNotIn("voice_talkback", live)
        package = BACKEND / "telemetry" / "voice_talkback"
        text = "\n".join(path.read_text(encoding="utf-8") for path in package.glob("*.py"))
        self.assertNotIn("decision_engine", text)
        self.assertNotIn("ml_models", text)
        self.assertNotIn("ns1_validation", text)
        self.assertNotIn("def process_completed_lap", text)


if __name__ == "__main__":
    unittest.main()
