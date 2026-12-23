"""V1 bridge for unknown V2 information questions."""
from __future__ import annotations

import os
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

os.environ["F1_RADIO_PLANNER"] = "rules"
os.environ["F1_PG_ENABLED"] = "0"

from telemetry.engineer_v2.contract import Fact, RaceFacts  # noqa: E402
from telemetry.engineer_v2.llm import FakeLlm  # noqa: E402
from telemetry.engineer_v2.memory import ConversationMemory  # noqa: E402
from telemetry.engineer_v2.conversation import guard_phase5_text  # noqa: E402
from telemetry.engineer_v2.v1_bridge import bridge_question, should_bridge  # noqa: E402
from telemetry.voice_talkback.query import Answer  # noqa: E402
from telemetry.engineer_v2.context import _load_build_context  # noqa: E402

build_context = _load_build_context()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _telemetry(**extra):
    base = {
        "session_uid": 42,
        "session_time": 100.0,
        "cars_progress_session_time": 100.0,
        "cars_damage_session_time": 100.0,
        "player_car_index": 0,
        "lap": {"current_lap_num": 24},
        "session": {"total_laps": 71, "weather": 0, "safety_car_status": 0, "track_temperature": 28},
        "cars_progress": [
            {
                "index": 0,
                "position": 2,
                "delta_to_car_in_front_ms": 600,
                "delta_to_leader_ms": 600,
                "delta_source": "observed_udp",
                "position_source": "observed_udp",
                "current_lap_num": 24,
                "result_status": 2,
                "pit_status": 0,
            }
        ],
        "session_lifecycle": {"phase": "live_confirmed", "binding": {"bound_to_session": True}},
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
        "strategy": {"available": True, "total_laps": 71, "call": "STAY_OUT"},
    }
    base.update(extra)
    return base


def _ctx(tel=None, brief=None):
    return build_context(tel or _telemetry(), brief or _brief(), None)


def _facts(**overrides) -> RaceFacts:
    facts = RaceFacts(
        session_uid="race-a",
        lifecycle_phase="live_confirmed",
        decision_fresh=True,
        action="STAY_OUT",
        reason="early_stint",
        live_lap=Fact(19, "live_udp", True, "laps"),
    )
    for name, value in overrides.items():
        setattr(facts, name, value)
    return facts


class V1BridgeTests(unittest.TestCase):
    def test_should_bridge_only_unknown_questions(self) -> None:
        self.assertTrue(should_bridge(turn_class="question", intent="UNKNOWN"))
        self.assertFalse(should_bridge(turn_class="instruction", intent="UNKNOWN"))
        self.assertFalse(should_bridge(turn_class="question", intent="FUEL"))

    def test_routes_damage_question_through_v1(self) -> None:
        tel = _telemetry(car_damage={"front_wing_damage": 12, "rear_wing_damage": 4})
        ctx = build_context(tel, _brief(), None)
        facts = _facts()
        with tempfile.TemporaryDirectory() as tmp:
            memory = ConversationMemory("race-a", root=Path(tmp), load=False, llm=FakeLlm())
            turn = memory.respond("How bad is the front wing?", facts, ctx=ctx)
        self.assertEqual(turn.route, "v1_bridge")
        self.assertIn("front wing", turn.spoken.lower())
        self.assertIn("12", turn.spoken)

    def test_v1_unanswerable_falls_back_to_say_again(self) -> None:
        ctx = build_context(_telemetry(), _brief(), None)
        facts = _facts()
        with tempfile.TemporaryDirectory() as tmp:
            memory = ConversationMemory("race-a", root=Path(tmp), load=False, llm=FakeLlm())
            turn = memory.respond("how is the gearbox", facts, ctx=ctx)
        self.assertEqual(turn.route, "conversation")
        self.assertEqual(turn.intent, "UNKNOWN")
        self.assertEqual(turn.spoken, "Say again?")

    def test_instruction_is_not_routed_to_v1(self) -> None:
        ctx = build_context(_telemetry(), _brief(action="STAY_OUT"), None)
        facts = _facts()
        with tempfile.TemporaryDirectory() as tmp:
            memory = ConversationMemory("race-a", root=Path(tmp), load=False, llm=FakeLlm())
            turn = memory.respond("Box now.", facts, ctx=ctx)
        self.assertNotEqual(turn.route, "v1_bridge")

    def test_pit_call_guard_on_bridged_answer(self) -> None:
        ctx = _ctx(None, _brief(action="STAY_OUT"))
        facts = _facts(action="STAY_OUT", decision_fresh=False)
        spoken = bridge_question("Should I box?", ctx, facts)
        self.assertIsNotNone(spoken)
        self.assertIn("not changed", spoken.lower())
        self.assertNotRegex(spoken.lower(), r"\bbox this lap\b")

    def test_bridge_timeout_falls_back_to_say_again(self) -> None:
        ctx = build_context(_telemetry(), _brief(), None)
        facts = _facts()

        def slow_answer(*_args, **_kwargs) -> Answer:
            time.sleep(5)
            return Answer("Late.", "DAMAGE_STATUS", ["live_udp"], "informational")

        with mock.patch("telemetry.voice_talkback.query.answer_text", slow_answer):
            self.assertIsNone(bridge_question("how is the gearbox", ctx, facts, timeout_s=0.05))
        with tempfile.TemporaryDirectory() as tmp:
            memory = ConversationMemory("race-a", root=Path(tmp), load=False, llm=FakeLlm())
            with mock.patch("telemetry.voice_talkback.query.answer_text", slow_answer):
                with mock.patch.dict(os.environ, {"F1_ENGINEER_V2_V1_BRIDGE_TIMEOUT_S": "0.05"}):
                    turn = memory.respond("how is the gearbox", facts, ctx=ctx)
        self.assertEqual(turn.route, "conversation")
        self.assertEqual(turn.spoken, "Say again?")

    def test_bridge_exception_falls_back_to_say_again(self) -> None:
        ctx = build_context(_telemetry(), _brief(), None)
        facts = _facts()

        def boom(*_args, **_kwargs) -> Answer:
            raise RuntimeError("v1 down")

        with tempfile.TemporaryDirectory() as tmp:
            memory = ConversationMemory("race-a", root=Path(tmp), load=False, llm=FakeLlm())
            with mock.patch("telemetry.voice_talkback.query.answer_text", boom):
                turn = memory.respond("how is the gearbox", facts, ctx=ctx)
        self.assertEqual(turn.spoken, "Say again?")

    def test_fresh_brief_strips_unauthorized_pit_from_v1_line(self) -> None:
        facts = _facts(action="STAY_OUT", decision_fresh=True)
        held = guard_phase5_text("Pit on lap 28 for fresh tyres.", facts)
        self.assertIn("not changed", held.lower())
        self.assertNotRegex(held.lower(), r"\bpit on lap\b")
        window = guard_phase5_text("The pit window is still open.", facts)
        self.assertIn("pit window", window.lower())


if __name__ == "__main__":
    unittest.main()