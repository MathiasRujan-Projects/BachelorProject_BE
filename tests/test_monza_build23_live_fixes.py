"""Monza Build 2.3 live race (30 Nov 2026) defect regressions."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("F1_PG_ENABLED", "0")
os.environ["F1_ENGINEER_V2_RULES_FAST"] = "1"

from telemetry.engineer_v2.contract import Fact, RaceFacts, make_driver_turn_logical_key  # noqa: E402
from telemetry.engineer_v2.conversation import guard_phase5_text  # noqa: E402
from telemetry.engineer_v2.voice_orchestrator import _lap  # noqa: E402
from telemetry.live_message_feed import publish_live_message, read_live_messages  # noqa: E402
from telemetry.strategy_stops import upcoming_stops  # noqa: E402
from telemetry.voice_talkback.audio_bus import claim_event, finish_event, logical_key, reset_playback_claims  # noqa: E402
from telemetry.voice_talkback.context import RaceContext  # noqa: E402
from telemetry.voice_talkback.fast_path import try_rules_fast_answer  # noqa: E402
from telemetry.voice_talkback.understand import understand  # noqa: E402


class TalkbackDedupTests(unittest.TestCase):
    def test_identical_answers_two_turns_both_claim(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "claims.json"
            a = make_driver_turn_logical_key("evt_a")
            b = make_driver_turn_logical_key("evt_b")
            self.assertTrue(claim_event("evt_a", a, "browser", path=path)["granted"])
            finish_event("evt_a", "played", owner="browser", path=path)
            second = claim_event("evt_b", b, "browser", path=path)
            self.assertTrue(second.get("granted"), second.get("reason"))

    def test_feed_logical_key_used_by_message_logical_key(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            feed = Path(folder) / "live_messages.json"
            turn_key = make_driver_turn_logical_key("evt_dup_test")
            publish_live_message(
                lap_number=1,
                text="Loud and clear.",
                kind="talkback",
                session_uid=1,
                event_id="evt_dup_test",
                path=feed,
                context={"logical_key": turn_key, "solicited": True},
            )
            row = read_live_messages(feed)["messages"][-1]
            self.assertEqual(logical_key(row), turn_key)

    def test_session_reset_clears_logical_dedup(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "claims.json"
            text_key = "formation-lap-key"
            claim_event("evt_old", text_key, "browser", path=path)
            finish_event("evt_old", "played", owner="browser", path=path)
            reset_playback_claims(session_uid="new_session", path=path)
            second = claim_event("evt_new", text_key, "browser", path=path)
            self.assertTrue(second.get("granted"), second.get("reason"))


class Phase5ReadOnlyWhileStaleTests(unittest.TestCase):
    def test_when_pitting_with_stale_decision(self) -> None:
        ctx = RaceContext(
            session_uid="1",
            live_lap=9,
            completed_lap=8,
            decision_fresh=False,
            action="STAY_OUT",
            strategy={
                "available": True,
                "plan": "lap 7 softs, lap 13 softs",
                "stops": [{"lap": 7, "compound_name": "softs"}, {"lap": 13, "compound_name": "softs"}],
            },
        )
        facts = RaceFacts(decision_fresh=False, action="STAY_OUT")
        ans = try_rules_fast_answer("When are we pitting?", ctx, facts=facts)
        self.assertIsNotNone(ans)
        assert ans is not None
        self.assertNotIn("not current", ans.text.lower())
        self.assertNotIn("the call isn't current", ans.text.lower())
        self.assertNotEqual(ans.details.get("phase5_guard"), "phase5_text")

    def test_plan_question_not_held_by_phase5_guard(self) -> None:
        stale = RaceFacts(decision_fresh=False, action="STAY_OUT")
        held = guard_phase5_text("The plan stops on lap 13 for soft tyres.", stale)
        self.assertIn("lap 13", held)
        self.assertNotIn("not changed", held.lower())


class MonzaIntentRoutingTests(unittest.TestCase):
    def test_pace_catching_target_boxing(self) -> None:
        self.assertEqual(understand("How's my pace?").intent, "PLAYER_PACE")
        self.assertEqual(understand("How is my pace?").intent, "PLAYER_PACE")
        self.assertEqual(understand("Am I catching Leclerc?").intent, "GAP_TREND")
        self.assertEqual(
            understand("What was the delta between me and Leclerc on lap 10?").intent,
            "RIVAL_LAP_DELTA",
        )
        self.assertEqual(understand("What is my target?").intent, "TARGET_LAP_TIME")
        self.assertEqual(understand("What is our next target?").intent, "TARGET_LAP_TIME")
        self.assertEqual(understand("I'm boxing now.").intent, "DRIVER_PIT_INTENT")

    def test_soft_cannot_last_is_two_stop_not_extend(self) -> None:
        q = "I won't be able to go to the end with the soft tires, I need to stop again after that."
        u = understand(q)
        self.assertEqual(u.intent, "PIT_PROPOSAL")
        self.assertTrue(u.two_stop)


class PostStopStrategyTests(unittest.TestCase):
    def test_upcoming_stops_after_lap7_pit(self) -> None:
        stops = [{"lap": 7}, {"lap": 13}]
        self.assertEqual(len(upcoming_stops(stops, 9)), 1)
        self.assertEqual(int(upcoming_stops(stops, 9)[0]["lap"]), 13)

    def test_strategy_answer_cites_next_stop_lap13(self) -> None:
        ctx = RaceContext(
            session_uid="1",
            live_lap=9,
            completed_lap=8,
            decision_fresh=True,
            action="STAY_OUT",
            strategy={
                "available": True,
                "plan": "lap 7 softs, lap 13 softs",
                "stops": [
                    {"lap": 7, "compound_name": "softs"},
                    {"lap": 13, "compound_name": "softs"},
                ],
                "recommended_tyre": "softs",
                "cost_basis": {"tyre_labels": {"17": "softs"}},
            },
        )
        facts = RaceFacts(decision_fresh=True, action="STAY_OUT")
        ans = try_rules_fast_answer("What is the strategy?", ctx, facts=facts)
        self.assertIsNotNone(ans)
        assert ans is not None
        self.assertIn("13", ans.text)
        self.assertNotRegex(ans.text.lower(), r"\blap\s+7\b")
        self.assertIn("one stop", ans.text.lower())


class TalkbackLapNumberTests(unittest.TestCase):
    def test_lap_from_facts_live_lap_attribute(self) -> None:
        facts = RaceFacts(live_lap=Fact(9, "live_udp", "laps"))
        self.assertEqual(_lap(facts), 9)

    def test_talkback_feed_carries_live_lap(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            feed = Path(folder) / "live_messages.json"
            publish_live_message(
                lap_number=9,
                live_lap=9,
                text="Copy.",
                kind="talkback",
                session_uid=99,
                event_id="evt_lap9",
                path=feed,
                context={"logical_key": make_driver_turn_logical_key("evt_lap9")},
            )
            row = read_live_messages(feed)["messages"][-1]
            self.assertEqual(row.get("lap_number"), 9)
            self.assertEqual(row.get("live_lap"), 9)


if __name__ == "__main__":
    unittest.main()