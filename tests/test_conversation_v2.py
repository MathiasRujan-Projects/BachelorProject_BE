"""V1 stays the default. V2 reuses the same grounded answer and the same radio feed."""
from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from telemetry.driver_dna import default_preferences, load_preferences, save_preferences
from telemetry.live_message_feed import read_live_messages
from telemetry.voice_talkback.arbiter import SilentPlayer, Token, is_critical_message
from telemetry.voice_talkback.config import load_config
from telemetry.voice_talkback.context import RaceContext
from telemetry.voice_talkback.dialogue_state import load_dialogue, save_dialogue
from telemetry.voice_talkback.dispatch import V1_ENTRY, answer_driver_request, complete_offline_turn
from telemetry.voice_talkback.query import answer_text
from telemetry.voice_talkback.service import TalkbackService
from telemetry.voice_talkback.stt import Transcript
from telemetry.voice_talkback.understand import Understanding
from telemetry.voice_talkback.v2.orchestrator import ENTRY_POINT
from telemetry.voice_talkback.versioning import ENV_NAME, load_conversation_version, normalize_version

BACKEND = Path(__file__).resolve().parents[1]
QUESTION = "How are my tyres?"


def _ctx() -> RaceContext:
    return RaceContext(
        session_uid="race-1",
        live_lap=19,
        completed_lap=18,
        total_laps=71,
        decision_fresh=True,
        action="STAY_OUT",
        strategy={"available": True, "plan": "stay out", "total_laps": 71},
    )


def _clear_env():
    return patch.dict(os.environ, {ENV_NAME: ""})


class VersionSelectionTests(unittest.TestCase):
    def test_v1_is_the_default(self) -> None:
        self.assertEqual(default_preferences()["race_engineer_conversation_version"]["value"], "v1")
        with tempfile.TemporaryDirectory() as tmp:
            with _clear_env():
                self.assertEqual(load_conversation_version(Path(tmp)), "v1")

    def test_invalid_version_falls_back_to_v1(self) -> None:
        self.assertEqual(normalize_version("gpt"), "v1")
        self.assertEqual(normalize_version(None), "v1")
        self.assertEqual(normalize_version("V2"), "v2")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            saved = save_preferences({"race_engineer_conversation_version": "nope"}, backend=root)
            self.assertEqual(saved["race_engineer_conversation_version"]["value"], "v1")
            with _clear_env():
                self.assertEqual(load_conversation_version(root), "v1")
            with patch.dict(os.environ, {ENV_NAME: "later"}):
                self.assertEqual(load_conversation_version(root), "v1")

    def test_v2_is_selected_from_the_profile(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            save_preferences({"race_engineer_conversation_version": "v2"}, backend=root)
            self.assertEqual(load_preferences(root)["race_engineer_conversation_version"]["value"], "v2")
            with _clear_env():
                self.assertEqual(load_conversation_version(root), "v2")


class DispatcherTests(unittest.TestCase):
    def test_v1_answer_matches_the_existing_pipeline(self) -> None:
        ctx = _ctx()
        direct = answer_text(QUESTION, ctx)
        routed = answer_driver_request(QUESTION, ctx, version="v1")
        self.assertEqual(routed.text, direct.text)
        self.assertEqual(routed.intent, direct.intent)
        self.assertEqual(routed.sources, direct.sources)
        self.assertEqual(routed.authority, direct.authority)
        self.assertEqual(routed.details["conversation"]["version"], "v1")
        self.assertEqual(routed.details["conversation"]["entry_point"], V1_ENTRY)

    def test_v2_reuses_the_grounded_answer_and_the_same_context(self) -> None:
        ctx = _ctx()
        before = json.dumps(ctx.strategy)
        direct = answer_text(QUESTION, ctx)
        routed = answer_driver_request(QUESTION, ctx, version="v2")
        self.assertEqual(routed.text, direct.text)
        self.assertEqual(routed.intent, direct.intent)
        self.assertEqual(routed.sources, direct.sources)
        self.assertEqual(json.dumps(ctx.strategy), before)
        self.assertEqual(ctx.action, "STAY_OUT")
        self.assertEqual(routed.details["conversation"]["entry_point"], ENTRY_POINT)
        names = {item["name"] for item in routed.details["v2_tools"]}
        self.assertIn("operational_strategy", names)
        self.assertIn("degradation_estimate", names)
        self.assertTrue(all(item["session_uid"] == "race-1" for item in routed.details["v2_tools"]))

    def test_version_is_read_once_for_the_turn(self) -> None:
        calls = {"n": 0}

        def reader() -> str:
            calls["n"] += 1
            return "v2" if calls["n"] == 1 else "v1"

        service = TalkbackService(load_config(), context_provider=_ctx)
        service.version_reader = reader
        result = service.ask_text(QUESTION)
        self.assertEqual(calls["n"], 1)
        self.assertEqual(result["conversation_version"], "v2")
        self.assertEqual(result["input_source"], "typed")
        self.assertEqual(result["entry_point"], ENTRY_POINT)

    def test_typed_and_voice_use_the_selected_version(self) -> None:
        service = TalkbackService(load_config(), context_provider=_ctx)
        service.version_reader = lambda: "v2"
        service.config.wheel_button = 22
        typed = service.ask_text(QUESTION)
        token = Token(service.gate.read(), "race-1", service.gate)
        voice = service._answer_text(QUESTION, token, Transcript(QUESTION, 1.0, "test", 0.01, True, ""))
        self.assertEqual(typed["input_source"], "typed")
        self.assertEqual(voice["input_source"], "wheel_ptt")
        self.assertEqual(typed["conversation_version"], "v2")
        self.assertEqual(voice["conversation_version"], "v2")
        self.assertEqual(typed["text"], voice["text"])
        self.assertEqual(voice["entry_point"], ENTRY_POINT)

    def test_offline_typed_fallback_uses_the_dispatcher(self) -> None:
        source = (BACKEND / "main.py").read_text(encoding="utf-8")
        self.assertIn("complete_offline_turn", source)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.jsonl"
            with patch.dict(os.environ, {ENV_NAME: "v2"}):
                spoken = complete_offline_turn(QUESTION, _ctx(), log_path=path)
            self.assertEqual(spoken.details["conversation"]["version"], "v2")
            row = json.loads(path.read_text(encoding="utf-8").splitlines()[-1])
            self.assertEqual(row["conversation_version"], "v2")
            self.assertEqual(row["input_source"], "typed")
            self.assertEqual(row["recognized_text"], QUESTION)
            self.assertEqual(row["text"], spoken.text)
            self.assertEqual(row["entry_point"], ENTRY_POINT)

    def test_dialogue_stays_session_scoped_when_the_version_changes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "dialogue.json"
            save_dialogue("race-1", Understanding("PIT_PROPOSAL", lap=21), path=path)
            save_preferences({"race_engineer_conversation_version": "v2"}, backend=Path(tmp) / "profile")
            self.assertEqual(load_dialogue("race-1", path=path).lap, 21)
            self.assertIsNone(load_dialogue("other-race", path=path))
            service = TalkbackService(load_config(), context_provider=_ctx)
            service.dialogue_path = path
            service.version_reader = lambda: "v1"
            service.ask_text("Can I pit on lap 21?")
            self.assertEqual(load_dialogue("race-1", path=path).lap, 21)
            service.version_reader = lambda: "v2"
            self.assertEqual(load_dialogue("race-1", path=path).intent, "PIT_PROPOSAL")
            service.ask_text("What about lap 23?")
            self.assertEqual(load_dialogue("race-1", path=path).lap, 23)
            self.assertEqual(load_dialogue("race-1", path=path).intent, "PIT_PROPOSAL")

    def test_v2_failure_is_logged_and_the_next_question_still_runs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "events.jsonl"
            service = TalkbackService(load_config(), context_provider=_ctx, log_path=log_path)
            service.version_reader = lambda: "v2"
            with patch("telemetry.voice_talkback.v2.orchestrator.answer_v2", side_effect=RuntimeError("v2 down")):
                failed = service.ask_text(QUESTION)
            self.assertEqual(failed["fallback_reason"], "v2_error")
            self.assertEqual(failed["text"], answer_text(QUESTION, _ctx()).text)
            self.assertEqual(failed["conversation_version"], "v2")
            recovered = service.ask_text(QUESTION)
            self.assertIsNone(recovered["fallback_reason"])
            self.assertEqual(recovered["entry_point"], ENTRY_POINT)
            lines = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(lines[0]["fallback_reason"], "v2_error")
            self.assertEqual(service.failures, 0)

    def test_a_context_failure_does_not_stop_the_worker(self) -> None:
        calls = {"n": 0}

        def provider():
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("context down")
            return _ctx()

        service = TalkbackService(load_config(), context_provider=provider)
        service.version_reader = lambda: "v2"
        service.log_path = None
        self.assertTrue(service.start())
        self.assertTrue(service.submit_text(QUESTION))
        self.assertTrue(service.submit_text("Should I box?"))
        deadline = time.time() + 3
        while time.time() < deadline and service.failures < 1:
            time.sleep(0.05)
        deadline = time.time() + 3
        while time.time() < deadline and calls["n"] < 2:
            time.sleep(0.05)
        service.stop()
        self.assertGreaterEqual(service.failures, 1)
        self.assertGreaterEqual(calls["n"], 2)


class RadioBoundaryTests(unittest.TestCase):
    def test_both_versions_publish_on_the_same_feed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "messages.json"
            service = TalkbackService(load_config(), context_provider=_ctx, player=SilentPlayer())
            service.publish_turns = True
            service.feed_path = path
            if service.arbiter is not None:
                service.arbiter.bus_path = Path(tmp) / "owner.json"
            service.version_reader = lambda: "v1"
            first = service.ask_text(QUESTION)
            service.version_reader = lambda: "v2"
            second = service.ask_text(QUESTION)
            feed = read_live_messages(path)
            messages = feed["messages"]
            self.assertEqual(feed["session_uid"], "race-1")
            self.assertEqual(len(messages), 2)
            self.assertEqual([item["context"]["conversation_version"] for item in messages], ["v1", "v2"])
            for item, result in zip(messages, (first, second)):
                self.assertEqual(item["lines"][0], {"who": "driver", "text": QUESTION})
                self.assertEqual(item["lines"][1], {"who": "engineer", "text": result["text"]})
                self.assertEqual(item["lap_number"], 18)
                self.assertEqual(item["live_lap"], 19)
                self.assertEqual(item["kind"], "talkback")
                self.assertFalse(item["speak"])
                self.assertFalse(is_critical_message(item))
                self.assertEqual(item["turn_id"], result["turn_id"])

    def test_a_box_call_still_preempts_while_v2_is_selected(self) -> None:
        feed = {"messages": []}
        service = TalkbackService(
            load_config(),
            context_provider=_ctx,
            player=SilentPlayer(),
            feed_reader=lambda: feed,
        )
        service.version_reader = lambda: "v2"
        if service.arbiter is not None:
            service.arbiter.bus_path = Path(tempfile.gettempdir()) / "v2-owner-test.json"
        self.assertTrue(service.start())
        before = service.gate.read()
        feed["messages"] = [
            {
                "event_id": "box-1",
                "emitted_utc": "t",
                "speak": True,
                "kind": "lap_radio",
                "importance": 5,
                "text": "Box this lap.",
                "source": "automatic",
            }
        ]
        deadline = time.time() + 2
        while time.time() < deadline and service.gate.read() == before:
            time.sleep(0.05)
        service.stop()
        self.assertNotEqual(service.gate.read(), before)
        self.assertTrue(is_critical_message(feed["messages"][0]))

    def test_v2_does_not_open_the_database_or_score_a_lap(self) -> None:
        package = BACKEND / "telemetry" / "voice_talkback"
        text = "\n".join(path.read_text(encoding="utf-8") for path in package.rglob("*.py"))
        self.assertNotIn("def process_completed_lap", text)
        self.assertNotIn("psycopg", text)
        import telemetry.lap_builder as laps

        def refuse(*_args, **_kwargs):
            raise AssertionError("database opened")

        with patch.object(laps, "connect", refuse):
            answer_driver_request("Should I box?", _ctx(), version="v2")


if __name__ == "__main__":
    unittest.main()
